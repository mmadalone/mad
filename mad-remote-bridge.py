#!/usr/bin/env python3
"""mad-remote-bridge: the helper service a Remote talks to over the LAN (slice 3: the connection layer).

Spec: deck-docs/mad-remote-protocol.md. Shared code: lib/mad_remote.py. asyncio and the standard
library only (no python-gobject).

What is here: the TCP listener (open only while a client is paired or a pairing window is open), the
peer-address rule and the connection pools before any TLS, TLS 1.3, one 3 s deadline for the handshake and
the login, the 45 s silence rule, line limits enforced while reading, a bound on what is queued towards a
client that does not read, login, pair, ping, ticks, `bye`, and the same protocol without TLS on the local
socket. Real actions (sleep, shut down, screen) and the live status are LATER slices: until then they answer
`unsupported` after the tick check, and `caps` is empty.

Early TLS bytes. A client may send its ClientHello before the helper has finished its pre-TLS checks. A
StreamReader would read those bytes into its own buffer and the TLS layer would never see them. So this
file uses no StreamReader: a connection stops reading in `connection_made` (the kernel keeps the bytes)
and `loop.start_tls` resumes reading once the TLS layer is in place.

Local socket methods, not on the LAN (there they answer `unknown_method`):
  status        the helper's own state (a LAN `status` is `unsupported` until slice 6)
  pair_open     open the pairing window, answers {code, fp, port, expires_s}; only the local side may.
                `failed` with the reason if the port cannot be opened
  pair_close    close the window early
  refresh       look at the stored client now: an open LAN connection of a removed pairing gets bye
                `unpaired`, and the port closes (`ctl unpair` uses this)
  restart       the helper ends itself after the answer and systemd starts it again (`ctl ensure` uses
                this). Answers `busy` while a pairing window is open and not yet used

Logs carry an event word, an address and an error class, never received bytes, tokens, codes or the pairing
line. At most LOG_PER_MINUTE lines per word and minute, so nobody on the Wi-Fi can flood the journal.

  mad-remote-bridge.py                  serve
  mad-remote-bridge.py --selfcheck      check on loopback with a temporary identity, exit 0 or 1
  --port N, --bind ADDR                 listener port and address (default 17830, 0.0.0.0)
"""
from __future__ import annotations

import asyncio
import collections
import errno
import faulthandler
import fcntl
import ipaddress
import itertools
import json
import logging
import os
import re
import signal
import socket
import ssl
import stat
import struct
import sys
import tempfile
import termios
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lib import mad_remote as mr  # noqa: E402
from lib import mad_remote_logind  # noqa: E402

VERSION = "1.0.0"
LOGIN_DEADLINE_S = 3.0        # accept to the end of the login, TLS handshake included
SILENCE_S = 45.0              # no line from a logged-in client for this long
TCP_USER_TIMEOUT_MS = 5000
MAX_LOGGED_IN = 4
MAX_WAITING = 4
MAX_WAITING_PER_ADDR = 2
MAX_LOCAL = 8
MAX_QUEUED = 65536            # bytes queued towards one client before it is cut off
MAX_TICKS = 16                # ticks remembered per connection
FLUSH_WAIT_S = 0.3            # how long a goodbye may take to leave the kernel
PAIRED_VERSION = 1
IDLE_S = 30.0                 # between two looks at the stored client when nothing is going on
LOG_PER_MINUTE = 20           # lines per event word and minute, counted apart for the paired client's address
SETTLED_S = 60                # running this long counts as a good start (systemd's restart delay starts over)
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
LOCAL_METHODS = ("status", "pair_open", "pair_close", "refresh", "restart")
RESTART_DELAY_S = 0.1         # after a `restart` was answered: lets the answer leave before the helper ends

PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8"))

MESSAGES = {
    "bad_request": "bad request", "unknown_method": "unknown method", "auth_failed": "wrong token",
    "bad_proto": "protocol version too low", "login_required": "log in first",
    "not_paired": "nothing is paired", "bad_code": "wrong pairing code",
    "pair_used": "pairing code used or void", "pair_expired": "pairing window is closed",
    "expired": "tick missing, old or used", "unsupported": "not available on this Deck",
    "failed": "it did not work",
}

log = logging.getLogger("mad-remote-bridge")


def _log(event: str, addr=None, cls=None, level=logging.INFO) -> None:
    """One line: an event word, an address, an error class. Nothing that was received."""
    log.log(level, "%s addr=%s cls=%s", event, addr or "-", cls or "-")


def _why(e: BaseException) -> str:
    """What went wrong, in words that are safe to log: our own fixed texts, or the name of the system error."""
    if isinstance(e, mr.MadRemoteError):
        return "%s(%s)" % (type(e).__name__, e)
    if isinstance(e, OSError) and e.errno in errno.errorcode:
        return "%s(%s)" % (type(e).__name__, errno.errorcode[e.errno])
    return type(e).__name__


class ActionError(Exception):
    """Raised by an action to answer with an error code. The text is shown to people: keep it plain."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.code = code
        self.message = message


class BootClock:
    """CLOCK_BOOTTIME: keeps counting while the Deck sleeps."""

    def now(self) -> float:
        return time.clock_gettime(time.CLOCK_BOOTTIME)


def peer_allowed(addr: str, nets=PRIVATE_NETS) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in nets)


def sd_notify(message: str) -> bool:
    """Tell systemd something (READY=1, WATCHDOG=1, STOPPING=1). No library. False and harmless if there is
    no NOTIFY_SOCKET or it does not answer."""
    path = os.environ.get("NOTIFY_SOCKET", "")
    if not path or path[0] not in "/@":
        return False
    if path[0] == "@":
        path = "\0" + path[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s:
            s.settimeout(1)
            s.connect(path)
            s.sendall(message.encode("ascii"))
        return True
    except OSError:
        return False


def _unsent_bytes(sock) -> int:
    """Bytes the kernel still has to send on this socket (TIOCOUTQ). 0 if it cannot be told."""
    try:
        return struct.unpack("i", fcntl.ioctl(sock.fileno(), termios.TIOCOUTQ, struct.pack("i", 0)))[0]
    except (OSError, ValueError):
        return 0


class _Window:
    """One pairing window: one code, valid until `end` on the clock."""

    def __init__(self, code: str, end: float):
        self.code, self.end = code, end
        self.wrong = collections.Counter()     # per address, so a stranger cannot use up the owner's tries
        self.used = False


class Conn(asyncio.Protocol):
    """One client, on the LAN (TLS) or on the local socket. Written as a Protocol, not with streams, so the
    reads are ours: a line never grows past the limit and nothing is read before TLS is ready."""

    def __init__(self, bridge: "Bridge", local: bool):
        self.b = bridge
        self.local = local
        self.transport = None
        self.sock = None
        self.addr = "local" if local else "-"
        self.buf = bytearray()
        self.logged_in = False
        self.key = None             # the stored hash this client logged in against
        self.dead = False
        self.closing = False
        self.ticks: collections.OrderedDict = collections.OrderedDict()
        self.ready = local          # False until TLS is in place: nothing is parsed before that
        self.accept_seq = self.active_seq = bridge.next_seq()
        self.deadline = self.silence = self.task = None

    # ---- life ----
    def connection_made(self, transport):
        self.transport = transport
        if not self.local:
            transport.pause_reading()     # FIRST: early TLS bytes stay in the kernel (see the module text)
        self.sock = transport.get_extra_info("socket")
        peer = transport.get_extra_info("peername")
        if not self.local:
            self.addr = peer[0] if isinstance(peer, tuple) and peer else "-"
            if self.sock is None or self.sock.family != socket.AF_INET:
                return self.abort("family")
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, TCP_USER_TIMEOUT_MS)
                # asyncio does this only for sockets made with an explicit protocol number. Without it a goodbye
                # waits about 40 ms behind an unconfirmed message, and Wi-Fi is gone 33 ms after the sleep signal.
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
        if not self.b.admit(self):
            return self.abort("refused")
        loop = asyncio.get_running_loop()
        self.deadline = loop.call_later(self.b.login_deadline_s, self.abort, "login_deadline")
        if not self.local:
            self.task = loop.create_task(self._upgrade())

    async def _upgrade(self):
        b = self.b
        try:
            if b.pre_tls_wait is not None:
                await b.pre_tls_wait()
            if self.dead:
                return
            self.transport = await asyncio.get_running_loop().start_tls(
                self.transport, self, b.ctx, server_side=True,
                ssl_handshake_timeout=b.login_deadline_s, ssl_shutdown_timeout=1)
            tls = self.transport.get_extra_info("ssl_object")
            if tls is None or tls.version() != "TLSv1.3":
                raise ssl.SSLError("version")
            self.ready = True      # bytes that came in during the switch were only buffered
            self.data_received(b"")
        except Exception as e:
            if not self.dead:
                self.b.note("tls_failed", self.addr, type(e).__name__)
            self.abort()

    def connection_lost(self, exc):
        if self.logged_in and not self.closing:
            self.b.note("left", self.addr)
        self.dead = self.closing = True
        self._cancel_timers()
        self.b.forget(self)

    def _cancel_timers(self):
        for h in (self.deadline, self.silence):
            if h is not None:
                h.cancel()
        self.deadline = self.silence = None

    def abort(self, why: str = ""):
        """Drop it now, no goodbye, no waiting for a TLS close."""
        if self.dead:
            return
        self.dead = self.closing = True
        self._cancel_timers()
        self.b.forget(self)
        if self.task is not None and self.task is not asyncio.current_task():
            self.task.cancel()
        if why and why != "refused":
            self.b.note("dropped_" + why, self.addr)
        if self.transport is not None:
            self.transport.abort()

    def close_soon(self):
        """Stop talking, wait until the kernel has sent what is queued (or FLUSH_WAIT_S), then abort."""
        if self.closing:
            return
        self.closing = True
        self._cancel_timers()
        self.b.forget(self)
        self._flush(asyncio.get_running_loop().time())

    def _flush(self, t0: float):
        if self.dead:
            return
        loop = asyncio.get_running_loop()
        queued = self.transport.get_write_buffer_size()
        if (queued == 0 and _unsent_bytes(self.sock) == 0) or loop.time() - t0 >= FLUSH_WAIT_S:
            self.abort()
        else:
            loop.call_later(0.01, self._flush, t0)

    def _silent(self):
        self.silence = None
        self.bye("timeout")

    def _arm_silence(self):
        if self.silence is not None:
            self.silence.cancel()
        self.silence = asyncio.get_running_loop().call_later(self.b.silence_s, self._silent)

    # ---- sending ----
    def send(self, obj: dict):
        if self.closing:         # nothing goes out after a goodbye
            return
        self.transport.write(mr.encode_message(obj))
        if self.transport.get_write_buffer_size() > MAX_QUEUED:    # a client that does not read
            self.abort("queue")

    def bye(self, reason: str, **data):
        if self.closing:
            return
        self.b.note("bye_" + reason, self.addr)
        self.send(mr.event("bye", dict(reason=reason, **data)))
        self.close_soon()

    def tick(self) -> str:
        t = mr.new_tick()
        self.ticks[t] = self.b.clock.now()
        while len(self.ticks) > MAX_TICKS:
            self.ticks.popitem(last=False)
        return t

    def take_tick(self, t) -> bool:
        issued = self.ticks.pop(t, None) if isinstance(t, str) else None
        return issued is not None and 0 <= self.b.clock.now() - issued <= mr.TICK_LIFETIME_S

    def ok(self, rid: int, result=None):
        self.send(mr.reply_ok(rid, self.tick(), result))

    def err(self, rid: int, code: str, message: str = "", close=None, **extra):
        self.send(mr.reply_error(rid, self.tick(), code, message or MESSAGES.get(code, ""), **extra))
        if code in mr.CLOSING_CODES if close is None else close:
            self.b.note("refused_" + code, self.addr)
            self.close_soon()

    # ---- receiving ----
    def data_received(self, data: bytes):
        if self.closing:
            return           # read and thrown away, so closing does not reset the connection
        self.buf += data
        while self.ready and not self.closing and not self.transport.is_closing():    # gone: answer nothing more
            i = self.buf.find(b"\n")
            if i < 0:
                if len(self.buf) > mr.MAX_LINE_IN:
                    self.buf.clear()
                    self.bye("bad_request")
                return
            line = bytes(self.buf[:i])
            del self.buf[:i + 1]
            self.b.touch(self)
            if self.logged_in:
                self._arm_silence()
            self.handle_line(line)

    def handle_line(self, line: bytes):
        try:
            obj = mr.decode_line(line)
        except mr.ProtocolError:
            return self.bye("bad_request")
        rid = mr.request_id(obj)
        if rid is None:
            return self.bye("bad_request")
        try:
            req = mr.parse_request(obj, local=self.local)
        except mr.ProtocolError:
            return self.err(rid, "bad_request", close=not self.logged_in)
        if not self.logged_in:
            if req.method == "login":
                return self.do_login(req)
            if req.method == "pair" and not self.local:
                return self.do_pair(req)
            paired = self.local or self.b.read_paired()[0] == "ok"
            return self.err(rid, "login_required" if paired else "not_paired", close=True)
        self.dispatch(req)

    def do_login(self, req):
        b, p = self.b, req.params
        if not self.local:
            state, stored = b.read_paired()
            if state != "ok":
                return self.err(req.id, "not_paired")
            if not mr.tokens_match(p["token"], stored):
                return self.err(req.id, "auth_failed")
            self.key = stored
        if p["proto"] < 1:
            return self.err(req.id, "bad_proto", supported=[mr.PROTO])
        if not self.local:
            live = [c for c in b.lan if c.logged_in and c is not self]
            if len(live) >= MAX_LOGGED_IN:
                min(live, key=lambda c: c.active_seq).bye("dropped")
            b.good_addr = self.addr
            b.last_login = (self.addr, int(time.time()))
            b.note("login", self.addr)
        self.logged_in = True
        if self.deadline is not None:
            self.deadline.cancel()
            self.deadline = None
        self._arm_silence()
        self.ok(req.id, {"proto": min(p["proto"], mr.PROTO), "caps": b.caps(), "bridge": VERSION,
                         "status": b.login_status()})

    def do_pair(self, req):
        code = self.b.try_pair(req.params["code"], req.params["token_sha256"], self)
        if code is not None:
            return self.err(req.id, code, close=True)
        self.ok(req.id)
        self.close_soon()

    def dispatch(self, req):
        m = req.method
        if m == "ping":
            return self.ok(req.id)
        if m in LOCAL_METHODS and (self.local or m == "status"):
            if m == "status" and not self.local:
                return self.err(req.id, "unsupported")
            try:
                return self.ok(req.id, self.b.local_call(m))
            except ActionError as e:
                return self.err(req.id, e.code, e.message)
        if m in mr.ACTION_METHODS:
            if not self.b.still_paired(self):       # the pairing was removed or replaced since the login
                return self.bye("unpaired")
            if not self.take_tick(req.tick):
                return self.err(req.id, "expired")
            action = self.b.actions.get(m)
            if action is None:
                return self.err(req.id, "unsupported")
            try:
                return self.ok(req.id, action(self, req) or {})
            except ActionError as e:
                return self.err(req.id, e.code, e.message)
            except Exception as e:
                self.b.note("action_failed", self.addr, type(e).__name__)
                return self.err(req.id, "failed")
        if m in ("login", "pair"):
            return self.err(req.id, "bad_request")
        self.err(req.id, "unknown_method")


class Bridge:
    """The listeners, the pools and the pairing state. `clock` and `actions` are injected so that tests can
    move time and register a test-only action; the service passes neither, so it has no actions."""

    def __init__(self, *, state_dir=None, run_dir=None, bind="0.0.0.0", port=mr.PORT, clock=None,
                 actions=None, allowed_nets=PRIVATE_NETS, login_deadline_s=LOGIN_DEADLINE_S,
                 silence_s=SILENCE_S, housekeeping_s=1.0, idle_s=IDLE_S, pre_tls_wait=None, local_uid=None,
                 logind=None):
        self.state_dir = Path(state_dir) if state_dir is not None else mr.config_dir()
        self.run_dir = Path(run_dir) if run_dir is not None else mr.run_dir()
        self.bind, self.cfg_port = bind, port
        self.port = None
        self.clock = clock or BootClock()
        self.actions = dict(actions or {})
        self.allowed_nets = allowed_nets
        self.login_deadline_s, self.silence_s = login_deadline_s, silence_s
        self.housekeeping_s, self.idle_s = housekeeping_s, idle_s
        self.pre_tls_wait = pre_tls_wait      # test seam: awaited after the pre-TLS checks, reads paused
        self.local_uid = os.getuid() if local_uid is None else local_uid
        self.logind = logind        # the login manager (lib/mad_remote_logind.py), or None: mode "unknown"
        self.quit = None            # set by serve(): what a `restart` calls to end the helper
        self.started_at = None      # unix time of start(); `ctl ensure` compares it with the unit file's age
        self.code_hash = None       # of the files the helper runs from, taken at start()
        self.lan: list[Conn] = []
        self.local: list[Conn] = []
        self.conns: set[Conn] = set()
        self._seq = itertools.count(1)
        self.win: _Window | None = None
        self.good_addr = None       # the paired client's address: its place in the waiting pool goes last
        self.last_login = None      # (address, unix time), in memory only: not worth a disk write each time
        self.listen_error = None    # why the port could not be opened, None if it could or need not be
        self.stopping = False
        self.ctx = None
        self.fp = None
        self._lan = None        # (socket, server task, server)
        self._unix = None
        self._unix_path = None
        self._unix_ino = None
        self._timer = None
        self._wake = asyncio.Event()
        self._noted = {}            # (event word, about the paired client?) -> [start of the minute, lines]

    # ---- small helpers ----
    def note(self, event: str, addr=None, cls=None):
        """_log, but at most LOG_PER_MINUTE lines per event word and minute. The paired client's address has its
        own count, so strangers cannot hide what happens to the Remote."""
        now = time.monotonic()
        c = self._noted.setdefault((event, addr is not None and addr == self.good_addr), [now, 0])
        if now - c[0] >= 60:
            self._left_out(event, c)
            c[:] = [now, 0]
        c[1] += 1
        if c[1] <= LOG_PER_MINUTE:
            _log(event, addr, cls)

    @staticmethod
    def _left_out(event, c):
        if c[1] > LOG_PER_MINUTE:
            _log("%s left_out=%d" % (event, c[1] - LOG_PER_MINUTE))

    def _flush_notes(self):
        now = time.monotonic()
        for k in [k for k, c in self._noted.items() if now - c[0] >= 60]:
            self._left_out(k[0], self._noted.pop(k))

    def next_seq(self) -> int:
        return next(self._seq)

    def touch(self, c: Conn):
        c.active_seq = next(self._seq)

    def caps(self) -> list[str]:
        out = []
        for m, cap in (("sleep", "sleep"), ("shutdown_confirm", "shutdown"), ("screen", "screen")):
            if m in self.actions and cap not in out:
                out.append(cap)
        return out

    def login_status(self) -> dict:
        return {"bridge": {"version": VERSION}}

    # ---- pools ----
    def peer_allowed(self, addr: str) -> bool:
        return peer_allowed(addr, self.allowed_nets)

    def admit(self, c: Conn) -> bool:
        if self.stopping:
            return False
        if c.local:
            if len(self.local) >= MAX_LOCAL or not self._local_peer_ok(c):
                return False
            self.local.append(c)
            self.conns.add(c)
            return True
        if not self.peer_allowed(c.addr):
            self.note("peer_refused", c.addr)
            return False
        waiting = [x for x in self.lan if not x.logged_in]
        same = [x for x in waiting if x.addr == c.addr]
        if len(same) >= MAX_WAITING_PER_ADDR:
            min(same, key=lambda x: x.accept_seq).abort("evicted")
            waiting = [x for x in waiting if not x.dead]
        if len(waiting) >= MAX_WAITING:
            # Never simply the oldest: that is the Remote in the middle of its handshake when somebody floods the
            # port. First the address with the most places, and the paired client's address only as a last resort.
            n = collections.Counter(x.addr for x in waiting)
            min(waiting, key=lambda x: (x.addr == self.good_addr, -n[x.addr], x.accept_seq)).abort("evicted")
        self.lan.append(c)
        self.conns.add(c)
        return True

    def _local_peer_ok(self, c: Conn) -> bool:
        try:
            _pid, uid, _gid = struct.unpack("3i", c.sock.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        except (OSError, AttributeError, struct.error):
            return False
        return uid == self.local_uid

    def forget(self, c: Conn):
        """Out of the pools. `conns` keeps a closing connection until it is dead, so stop() can wait for it."""
        if c.dead:
            self.conns.discard(c)
        for pool in (self.lan, self.local):
            if c in pool:
                pool.remove(c)

    # ---- the stored client ----
    def read_paired(self):
        """("ok", hash), ("absent", None) or ("damaged", None). A file that cannot be trusted is never
        read as "open to anybody": it is just not a paired client."""
        state, obj = self.read_record()
        return state, obj["token_sha256"] if obj else None

    def read_record(self):
        """The same with the whole record. Besides the hash it says paired_at (unix time), paired_from (the
        client's address), deck_addr (the address of the Deck it used) and cert_fp. All four may be missing."""
        path = self.state_dir / mr.PAIRED_FILE
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except FileNotFoundError:
            return "absent", None
        except OSError:
            return "damaged", None
        try:
            st = os.fstat(fd)
            if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077
                    or st.st_size > 4096):
                return "damaged", None
            data = os.read(fd, 4097)
        except OSError:
            return "damaged", None
        finally:
            os.close(fd)
        try:
            obj = json.loads(data)
            h = obj["token_sha256"]
            ok = obj["version"] == PAIRED_VERSION and isinstance(h, str) and _HEX64_RE.fullmatch(h)
        except (ValueError, KeyError, TypeError, RecursionError):
            return "damaged", None
        return ("ok", obj) if ok else ("damaged", None)

    def still_paired(self, c: Conn) -> bool:
        return c.local or (c.key is not None and c.key == self.read_paired()[1])

    def _window_open(self) -> bool:
        return self.win is not None and self.clock.now() < self.win.end

    def pairing_busy(self) -> bool:
        """A window is open and its code has not been used yet: somebody may be typing it in right now."""
        return self._window_open() and not self.win.used

    def try_pair(self, code, token_sha256, c: Conn):
        """None if the pairing worked, else the error code to answer."""
        w = self.win
        if w is None or self.clock.now() >= w.end:
            return "pair_expired"
        if w.used or w.wrong[c.addr] >= mr.PAIR_MAX_WRONG:
            return "pair_used"
        if not mr.secrets_match(code, w.code):
            w.wrong[c.addr] += 1
            return "bad_code"
        me = c.sock.getsockname() if c.sock is not None else None
        body = json.dumps({"version": PAIRED_VERSION, "token_sha256": token_sha256, "cert_fp": self.fp,
                           "paired_at": int(time.time()), "paired_from": c.addr,
                           "deck_addr": me[0] if isinstance(me, tuple) else None}).encode("ascii") + b"\n"
        try:
            mr.write_secret_file(self.state_dir / mr.PAIRED_FILE, body)
        except (OSError, mr.MadRemoteError) as e:
            self.note("pair_write_failed", c.addr, _why(e))
            return "failed"
        w.used = True
        self.good_addr = c.addr       # at once: the place must not stay reserved for the client just replaced
        self.last_login = None
        self.note("paired", c.addr)
        for other in list(self.lan):
            if other is not c:
                other.bye("paired") if other.logged_in else other.abort("paired")
        self.sync_listener()
        return None

    # ---- local socket methods ----
    def local_call(self, method: str) -> dict:
        if method == "pair_open":
            self.win = _Window(mr.new_code(), self.clock.now() + mr.PAIR_WINDOW_S)
            self.sync_listener()
            if self._lan is None:
                self.win = None
                raise ActionError("failed", "port %d cannot be opened: %s" % (
                    self.cfg_port, self.listen_error or "the helper is stopping"))
            self._wake.set()          # the timer looks every second while a window is open
            return {"code": self.win.code, "fp": self.fp, "port": self.port, "expires_s": mr.PAIR_WINDOW_S}
        if method == "pair_close":
            self.win = None
            self.sync_listener()
            return {}
        if method == "refresh":
            self.sync_listener()
            return {}
        if method == "restart":
            if self.pairing_busy():
                raise ActionError("busy", "a pairing window is open")
            if self.quit is None:
                raise ActionError("unsupported", "this helper cannot end itself")
            asyncio.get_running_loop().call_later(RESTART_DELAY_S, self.quit)
            return {}
        state, rec = self.read_record()
        rec = rec or {}
        w = self.win if self._window_open() else None
        return {"status": {
            "bridge": {"version": VERSION}, "pid": os.getpid(), "started_at": self.started_at,
            "code_hash": self.code_hash,
            "mode": "unknown" if self.logind is None else self.logind.mode(),
            "can_suspend": None if self.logind is None else self.logind.can("Suspend"),
            "can_poweroff": None if self.logind is None else self.logind.can("PowerOff"),
            "paired": state == "ok", "damaged": state == "damaged",
            "listening": self._lan is not None, "port": self.port, "listen_error": self.listen_error,
            "window": None if w is None else {
                "left_s": int(w.end - self.clock.now()), "used": w.used, "wrong_codes": w.wrong.total()},
            "paired_from": rec.get("paired_from"), "paired_at": rec.get("paired_at"),
            "deck_addr": rec.get("deck_addr"), "cert_ok": rec.get("cert_fp") in (None, self.fp),
            "last_login": None if self.last_login is None else {
                "from": self.last_login[0], "at": self.last_login[1]},
            "clients": {"logged_in": sum(c.logged_in for c in self.lan),
                        "waiting": sum(not c.logged_in for c in self.lan)},
        }}

    # ---- listeners ----
    def sync_listener(self):
        """The LAN port is open only while a client is paired or a pairing window is open."""
        if self.stopping:
            return
        stored = self.read_paired()[1]
        if stored is None:
            self.good_addr = None
        for c in [c for c in self.lan if c.logged_in and c.key != stored]:
            c.bye("unpaired")         # its pairing was removed or replaced: the open connection ends too
        if not self._window_open():
            self.win = None
        want = self.win is not None or stored is not None
        if not want:
            self.listen_error = None
        if want and self._lan is None:
            s = None
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind((self.bind, self.cfg_port))
                s.listen(16)
                s.setblocking(False)
            except OSError as e:          # usually another program on the port: stay alive, the timer tries again
                if s is not None:
                    s.close()
                if self.listen_error != _why(e):
                    self.listen_error = _why(e)
                    _log("cannot_listen", "%s:%d" % (self.bind, self.cfg_port), self.listen_error, logging.ERROR)
                return
            self.listen_error = None
            self.port = s.getsockname()[1]
            holder = [s, None, None]
            holder[1] = asyncio.get_running_loop().create_task(self._serve(s, False, holder))
            self._lan = holder
            _log("listening", "%s:%d" % (self.bind, self.port))
        elif not want and self._lan is not None:
            self._close_server(self._lan)
            self._lan = None
            _log("listener_closed")

    async def _serve(self, sock, local: bool, holder):
        holder[2] = await asyncio.get_running_loop().create_server(lambda: Conn(self, local), sock=sock)

    @staticmethod
    def _close_server(holder):
        """Not server.close(): called in the wrong loop round, that leaves a reader behind for the socket number
        (the next listener then stays deaf) or a connection that nobody ever closes."""
        sock, task, _server = holder
        task.cancel()
        asyncio.get_running_loop().remove_reader(sock)
        sock.close()

    def housekeeping(self):
        """Window end, the listener, clients without a pairing, the log's counts. Called by a timer; tests call
        it after moving their clock."""
        self._flush_notes()
        self.sync_listener()

    def _start_unix(self):
        d = mr.ensure_private_dir(self.run_dir)
        path = d / mr.SOCKET_FILE
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            st = None
        if st is not None:
            if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.getuid():
                raise mr.MadRemoteError("the local socket path is taken by something else")
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(1)
                probe.connect(str(path))
            except (ConnectionRefusedError, FileNotFoundError):
                os.unlink(path)           # a stale socket file of our own, nobody listens on it
            except OSError:
                raise mr.MadRemoteError("the local socket does not answer and is not stale") from None
            else:
                raise mr.MadRemoteError("another helper is already running")
            finally:
                probe.close()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
        old = os.umask(0o177)
        try:
            s.bind(str(path))
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        s.listen(8)
        s.setblocking(False)
        self._unix_path, self._unix_ino = path, os.lstat(path).st_ino
        holder = [s, None, None]
        holder[1] = asyncio.get_running_loop().create_task(self._serve(s, True, holder))
        self._unix = holder
        return holder[1]

    # ---- life ----
    async def start(self):
        cert, key = self.state_dir / mr.CERT_FILE, self.state_dir / mr.KEY_FILE
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.num_tickets = 0
        ctx.load_cert_chain(str(cert), str(key))
        self.ctx = ctx
        self.fp = mr.fingerprint_pem(cert.read_text())
        self.good_addr = (self.read_record()[1] or {}).get("paired_from")
        self.started_at = int(time.time())
        self.code_hash = mr.code_hash(HERE)
        await self._start_unix()
        self.sync_listener()
        if self.housekeeping_s:
            self._timer = asyncio.get_running_loop().create_task(self._tick_loop())

    async def _tick_loop(self):
        while True:
            busy = self.win is not None or self.listen_error is not None
            try:
                await asyncio.wait_for(self._wake.wait(), self.housekeeping_s if busy else self.idle_s)
            except TimeoutError:
                pass
            self._wake.clear()
            try:
                self.housekeeping()
            except Exception as e:            # whatever it was, the next round must come
                self.note("housekeeping_failed", cls=_why(e))

    async def stop(self):
        """Say `stopping` to everybody logged in, wait for it to leave (not for a TLS close), go."""
        self.stopping = True
        if self._timer is not None:
            self._timer.cancel()
        for holder in (self._lan, self._unix):
            if holder is not None:
                self._close_server(holder)
        self._lan = self._unix = None
        everyone = list(self.conns)
        for c in everyone:
            if not c.closing:
                c.bye("stopping") if c.logged_in else c.abort()
        end = time.monotonic() + FLUSH_WAIT_S + 0.2
        while any(not c.dead for c in everyone) and time.monotonic() < end:
            await asyncio.sleep(0.01)
        for c in everyone:
            c.abort()
        try:
            if self._unix_path is not None and os.lstat(self._unix_path).st_ino == self._unix_ino:
                os.unlink(self._unix_path)      # our own socket file
        except OSError:
            pass


async def serve(bridge: Bridge) -> int:
    await bridge.start()
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    bridge.quit = stop.set
    sd_notify("READY=1")
    settled = loop.call_later(SETTLED_S, sd_notify, "RESTART_RESET=1")
    dog = None
    usec = os.environ.get("WATCHDOG_USEC", "")
    if usec.isdigit() and int(usec) > 0 and os.environ.get("WATCHDOG_PID", str(os.getpid())) == str(os.getpid()):
        async def feed():
            while True:
                if bridge.logind is None or bridge.logind.alive():      # a stuck login manager thread: no food
                    sd_notify("WATCHDOG=1")
                # should the loop ever hang, this says where, shortly before systemd kills the helper
                faulthandler.dump_traceback_later(int(usec) * 0.8 / 1e6, exit=False)
                await asyncio.sleep(int(usec) / 2e6)
        dog = loop.create_task(feed())
    await stop.wait()
    sd_notify("STOPPING=1")
    settled.cancel()
    if dog is not None:
        dog.cancel()
        faulthandler.cancel_dump_traceback_later()
    await bridge.stop()
    return 0


# ---- --selfcheck ---------------------------------------------------------------------------------------

class _Client:
    """A small TLS client for the selfcheck."""

    def __init__(self, r, w):
        self.r, self.w, self.n = r, w, 0

    @classmethod
    async def open(cls, port, tls12=False):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2 if tls12 else ssl.TLSVersion.TLSv1_3
        if tls12:
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        return cls(*await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port, ssl=ctx), 5))

    async def line(self):
        raw = await asyncio.wait_for(self.r.readline(), 5)
        return json.loads(raw) if raw else None

    async def call(self, method, **params):
        self.n += 1
        self.w.write(json.dumps({"id": self.n, "method": method, "params": params}).encode() + b"\n")
        return await self.line()

    async def eof(self):
        try:
            return await asyncio.wait_for(self.r.read(1), 5) == b""
        except (ConnectionError, ssl.SSLError):
            return True

    def drop(self):
        self.w.transport.abort()


async def _selfcheck(tmp: Path) -> list[str]:
    """Run the bridge on loopback with a temporary identity. Returns the names of the checks that failed."""
    failed: list[str] = []

    def check(name, cond):
        if not cond:
            failed.append(name)

    conf = tmp / "config"
    mr.create_identity(conf)
    token = mr.new_token()
    mr.write_secret_file(conf / mr.PAIRED_FILE, json.dumps(
        {"version": PAIRED_VERSION, "token_sha256": mr.token_hash(token)}).encode() + b"\n")
    calls = []

    async def late():
        await asyncio.sleep(0.3)          # the client's ClientHello is already waiting in the kernel

    b = Bridge(state_dir=conf, run_dir=tmp / "run", bind="127.0.0.1", port=0, housekeeping_s=None,
               login_deadline_s=60,        # longer than any wait here: only the rule under test may close
               actions={"sleep": lambda c, r: calls.append(1) or {}}, pre_tls_wait=late)
    await b.start()
    try:
        login = {"proto": 1, "token": token, "client": "selfcheck"}
        c = await _Client.open(b.port)         # opens TLS at once: the hello arrives before the helper is ready
        r = await c.call("login", **login)
        check("early ClientHello", bool(r and r.get("ok") and r["result"]["proto"] == 1))
        check("caps follow the action table", bool(r and r["result"]["caps"] == ["sleep"]))
        check("the service offers no caps", Bridge(state_dir=conf, run_dir=tmp / "run").caps() == [])
        p = await c.call("ping")
        r = await c.call("sleep", tick=p["tick"])
        check("tick accepted", bool(r and r.get("ok")) and calls == [1])
        r = await c.call("sleep", tick=p["tick"])
        check("tick works once", bool(r and r["error"]["code"] == "expired") and calls == [1])
        c.drop()

        c = await _Client.open(b.port)
        r = await c.call("login", proto=1, token=mr.new_token())
        check("wrong token", bool(r and r["error"]["code"] == "auth_failed") and await c.eof())

        c = await _Client.open(b.port)
        c.w.write(b"x" * (mr.MAX_LINE_IN + 1))
        r = await c.line()
        check("oversized line", bool(r and r.get("data", {}).get("reason") == "bad_request") and await c.eof())

        try:
            await _Client.open(b.port, tls12=True)
            check("TLS 1.2 refused", False)
        except (ssl.SSLError, ConnectionError):
            pass

        r, w = await asyncio.open_unix_connection(str(b.run_dir / mr.SOCKET_FILE))
        loc = _Client(r, w)
        r = await loc.call("login", proto=1)
        check("local login", bool(r and r.get("ok")))
        r = await loc.call("pair_open")
        check("local pairing window", bool(r and r.get("ok") and mr.valid_code(r["result"]["code"])))
        r = await loc.call("restart")
        check("no restart in a pairing window", bool(r and r.get("error", {}).get("code") == "busy"))
        r = await loc.call("pair_close")
        r = await loc.call("restart")      # nothing set b.quit here: the answer, not an exit
        check("restart outside a window", bool(r and r.get("error", {}).get("code") == "unsupported"))
        r = await loc.call("refresh")
        check("refresh", bool(r and r.get("ok")))
        r = await loc.call("status")
        check("status has the code hash and the mode", bool(
            r and r["result"]["status"]["code_hash"] == mr.code_hash(HERE)
            and r["result"]["status"]["mode"] == "unknown"))
        check("mode names", [mad_remote_logind.mode_from(*a) for a in (
            ("/s/_1", "gamescope"), ("/s/_1", "KDE"), ("/s/_1", "plasma"), ("/s/_1", "gnome"), ("/", "KDE"))]
              == ["game", "desktop", "desktop", "none", "none"])
        loc.drop()
    finally:
        await b.stop()
    return failed


def selfcheck() -> int:
    try:
        with tempfile.TemporaryDirectory(prefix="mad-remote-selfcheck-") as d:
            failed = asyncio.run(_selfcheck(Path(d)))
    except Exception as e:
        print("mad-remote-bridge selfcheck FAILED: %s" % type(e).__name__)
        return 1
    if failed:
        print("mad-remote-bridge selfcheck FAILED: " + ", ".join(failed))
        return 1
    print("mad-remote-bridge selfcheck OK (proto %d, version %s)" % (mr.PROTO, VERSION))
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selfcheck" in argv:
        return selfcheck()
    opts = {"bind": "0.0.0.0", "port": mr.PORT}
    use_logind = True
    try:
        while argv:
            a = argv.pop(0)
            if a == "--port":
                opts["port"] = int(argv.pop(0))
            elif a == "--bind":
                opts["bind"] = argv.pop(0)
            elif a == "--no-logind":      # for tests: do not talk to the login manager, mode stays unknown
                use_logind = False
            else:
                raise ValueError
    except (ValueError, IndexError):
        print("usage: mad-remote-bridge.py [--selfcheck] [--port N] [--bind ADDR] [--no-logind]", file=sys.stderr)
        return 2
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")
    lg = None
    try:
        if use_logind:
            lg = mad_remote_logind.Logind()
            lg.start()        # without python-gobject this is the one clear line, then exit 3
        return asyncio.run(serve(Bridge(logind=lg, **opts)))
    except (OSError, ssl.SSLError, mr.MadRemoteError) as e:
        _log("cannot_start", cls=_why(e), level=logging.ERROR)
        return 3
    finally:
        if lg is not None:
            lg.stop()


if __name__ == "__main__":
    sys.exit(main())
