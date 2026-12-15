"""MAD Remote, slice 3: the connection layer in mad-remote-bridge.py.

Replays every `conversation` vector of tests/fixtures/mad-remote/protocol-v1.json against a real listener
(loopback, a random port, TLS 1.3, a fake clock), then covers what the vectors cannot say: pools, early TLS
bytes, deadlines, line limits, pairing windows, damaged files, permissions, SIGTERM, logs.

Nothing here uses port 17830, the real key folder, the login manager or a service. Every test works in its
own temporary folder. Waits are on events (a read, an EOF, a process exit), not on fixed sleeps.

Run:  python3 -m unittest tests.test_mad_remote_bridge -v
"""
from __future__ import annotations

import asyncio
import fcntl
import importlib.util
import json
import logging
import os
import shutil
import signal
import socket
import ssl
import stat
import struct
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import mad_remote as mr  # noqa: E402

BRIDGE = ROOT / "mad-remote-bridge.py"
VECTORS = json.loads((ROOT / "tests" / "fixtures" / "mad-remote" / "protocol-v1.json").read_text("utf-8"))
HAVE_OPENSSL = shutil.which("openssl") is not None
T = 5    # seconds a test waits for an event before it calls it a failure

_spec = importlib.util.spec_from_file_location("mad_remote_bridge_under_test", BRIDGE)
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

_IDENTITY = None    # a certificate and key made once for the whole file


def setUpModule():
    global _IDENTITY
    if HAVE_OPENSSL:
        _IDENTITY = Path(tempfile.mkdtemp(prefix="mad-remote-test-identity-"))
        mr.create_identity(_IDENTITY)


def tearDownModule():
    if _IDENTITY is not None:
        shutil.rmtree(_IDENTITY, ignore_errors=True)


class FakeClock:
    def __init__(self, t=0.0):
        self.t = t

    def now(self):
        return self.t


class LogCatcher(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class Cl:
    """A client: a TLS one for the LAN listener or a plain one for the local socket."""

    live: list = []     # every client of the running test: closed at the end

    def __init__(self, r, w):
        self.r, self.w, self.n = r, w, 0
        Cl.live.append(self)

    @classmethod
    async def drop_all(cls):
        for c in cls.live:
            c.w.transport.abort()
        cls.live.clear()
        await asyncio.sleep(0)

    @classmethod
    async def tls(cls, port, tls12=False):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2 if tls12 else ssl.TLSVersion.TLSv1_3
        if tls12:
            ctx.maximum_version = ssl.TLSVersion.TLSv1_2
        return cls(*await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port, ssl=ctx), T))

    @classmethod
    async def plain(cls, port):
        """A TCP connection that never starts TLS."""
        return cls(*await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), T))

    @classmethod
    async def unix(cls, path):
        return cls(*await asyncio.wait_for(asyncio.open_unix_connection(str(path)), T))

    def raw(self, data: bytes):
        self.w.write(data)

    def send(self, obj):
        self.raw(json.dumps(obj).encode() + b"\n")

    async def recv(self):
        """The next message, or None when the connection ended."""
        try:
            line = await asyncio.wait_for(self.r.readline(), T)
        except (ConnectionError, ssl.SSLError):
            return None
        return json.loads(line) if line.endswith(b"\n") else None

    async def call(self, method, **params):
        self.n += 1
        self.send({"id": self.n, "method": method, "params": params})
        return await self.recv()

    async def ended(self):
        """True once the other side has closed (EOF or a reset)."""
        try:
            while await asyncio.wait_for(self.r.read(4096), T):
                pass
        except (ConnectionError, ssl.SSLError):
            pass
        return True

    def drop(self):
        self.w.transport.abort()


def good_token_file(state: Path, token=None):
    token = token or mr.new_token()
    mr.write_secret_file(state / mr.PAIRED_FILE, json.dumps(
        {"version": 1, "token_sha256": mr.token_hash(token)}).encode() + b"\n")
    return token


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Base(unittest.IsolatedAsyncioTestCase):
    """A bridge on loopback in a temporary folder. `make()` can be called once per test."""

    async def asyncSetUp(self):
        errors = []          # errors inside callbacks: asyncio only logs them
        asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: errors.append(ctx))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addAsyncCleanup(Cl.drop_all)

    async def until(self, cond, what="it never happened"):
        end = asyncio.get_running_loop().time() + T
        while not cond():
            if asyncio.get_running_loop().time() > end:
                self.fail(what)
            await asyncio.sleep(0.005)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-bridge-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state = self.tmp / "config"
        self.run_dir = self.tmp / "run"
        self.state.mkdir(mode=0o700)
        for name in (mr.KEY_FILE, mr.CERT_FILE):
            shutil.copy(_IDENTITY / name, self.state / name)
            (self.state / name).chmod(0o600)
        self.clock = FakeClock()
        self.logs = LogCatcher()
        bridge.log.addHandler(self.logs)
        bridge.log.setLevel(logging.INFO)
        self.addCleanup(bridge.log.removeHandler, self.logs)

    async def reset(self):
        """Between two uses of make() in one test: stop the bridge and forget the stored client."""
        await self.b.stop()
        p = self.state / mr.PAIRED_FILE
        if p.is_dir() and not p.is_symlink():
            p.rmdir()
        else:
            p.unlink(missing_ok=True)
        self.clock.t = 0.0

    async def make(self, paired=True, keep=False, **kw):
        self.token = good_token_file(self.state) if paired else None
        opts = dict(state_dir=self.state, run_dir=self.run_dir, bind="127.0.0.1", port=0,
                    clock=self.clock, housekeeping_s=None,
                    login_deadline_s=60)      # longer than T: only the rule under test may close a connection
        opts.update(kw)
        self.b = bridge.Bridge(**opts)
        await self.b.start()
        self.addAsyncCleanup(self.b.stop)
        return self.b

    async def login(self, **extra):
        c = await Cl.tls(self.b.port)
        r = await c.call("login", proto=1, token=self.token, client="test")
        self.assertTrue(r and r["ok"], r)
        return c, r

    def window(self):
        return self.b.local_call("pair_open")["code"]

    def refused(self, port):
        with socket.socket() as s:
            s.settimeout(T)
            return s.connect_ex(("127.0.0.1", port)) != 0


# ---- the recorded conversations ---------------------------------------------------------------------------

class Conversations(Base):
    def sub(self, v, who, ticks, ctx):
        if isinstance(v, dict):
            return {k: self.sub(x, who, ticks, ctx) for k, x in v.items()}
        if isinstance(v, str):
            if v == "<code>":
                return ctx["code"]
            if v == "<other code>":
                return ctx["other"]
            if v.startswith("<tick:"):
                parts = v[6:-1].split(":")
                conn = who if len(parts) == 1 else int(parts[0][4:])
                return ticks[(conn, int(parts[-1]))]
        return v

    async def replay(self, vec):
        ran = []
        code = None
        await self.make(paired=vec["paired"], actions={"sleep": lambda c, r: ran.append(1) or {}})
        if vec["paired"]:
            for step in vec["steps"]:      # the vectors that log in use one known token
                tok = step["send"].get("params", {}).get("token")
                if tok and tok.startswith("NJNU"):
                    good_token_file(self.state, tok)
                    break
        if vec.get("pairing_window") or not vec["paired"]:
            code = self.window()
        ctx = {"code": code, "other": mr.new_code()}
        clients, ticks = {}, {}
        for step in vec["steps"]:
            self.clock.t = step["at_s"]
            n = step["conn"]
            if n not in clients:
                clients[n] = await Cl.tls(self.b.port)
            c = clients[n]
            before = len(ran)
            if "raw_pad" in step["send"]:
                c.raw(b"a" * step["send"]["raw_pad"]["total_bytes"] + b"\n")
            else:
                c.send(self.sub(step["send"], n, ticks, ctx))
            msg = await c.recv()
            self.assertIsNotNone(msg, vec["id"])
            if "id" in msg:
                ticks[(n, msg["id"])] = msg.get("tick")
            exp = step["expect"]
            if "bye" in exp:
                self.assertEqual((msg.get("event"), msg["data"]["reason"]), ("bye", exp["bye"]))
            if "ok" in exp:
                self.assertEqual(msg["ok"], exp["ok"], msg)
            if "code" in exp:
                self.assertEqual(msg["error"]["code"], exp["code"])
            if "not_code" in exp:
                self.assertNotEqual(msg.get("error", {}).get("code"), exp["not_code"])
            if exp.get("has_tick"):
                self.assertTrue(mr.valid_tick(msg.get("tick")))
            if "result_proto" in exp:
                self.assertEqual(msg["result"]["proto"], exp["result_proto"])
            if "supported" in exp:
                self.assertEqual(msg["error"]["supported"], exp["supported"])
            if "action_ran" in exp:
                self.assertEqual(len(ran) > before, exp["action_ran"])
            if exp.get("closed"):
                self.assertTrue(await c.ended())
        for c in clients.values():
            c.drop()

    async def test_every_vector(self):
        self.assertTrue(VECTORS["conversation"])
        for vec in VECTORS["conversation"]:
            with self.subTest(vec["id"]):
                await self.replay(vec)
                await self.reset()


# ---- pools, early bytes, deadlines, limits ----------------------------------------------------------------

class Pools(Base):
    async def test_fifty_idle_connections_do_not_block_a_good_login(self):
        await self.make()
        idle = []
        for _ in range(50):
            idle.append(await Cl.plain(self.b.port))
        c, r = await self.login()
        self.assertTrue(r["ok"])
        self.assertLessEqual(sum(not x.logged_in for x in self.b.lan), bridge.MAX_WAITING)
        c.drop()

    async def test_per_address_limit_drops_the_oldest(self):
        await self.make()
        first = await Cl.plain(self.b.port)
        await Cl.plain(self.b.port)
        await Cl.plain(self.b.port)
        self.assertEqual(await asyncio.wait_for(first.r.read(1), T), b"")    # closed, no byte
        self.assertEqual(len([c for c in self.b.lan if not c.logged_in]), 2)

    async def test_fifth_login_drops_the_longest_silent(self):
        await self.make()
        cs = []
        for _ in range(4):
            c, _r = await self.login()
            cs.append(c)
        await cs[0].call("ping")            # connection 0 is no longer the longest silent: 1 is
        c5, _r = await self.login()
        msg = await cs[1].recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "dropped"))
        self.assertTrue(await cs[1].ended())
        self.assertEqual((await cs[0].call("ping"))["ok"], True)
        self.assertEqual(sum(c.logged_in for c in self.b.lan), 4)
        for c in cs + [c5]:
            c.drop()

    async def test_early_client_hello_is_not_lost(self):
        entered, gate = asyncio.Event(), asyncio.Event()

        async def wait():
            entered.set()
            await gate.wait()

        await self.make(pre_tls_wait=wait)
        ctask = asyncio.ensure_future(Cl.tls(self.b.port))      # the client sends its ClientHello at once
        await asyncio.wait_for(entered.wait(), T)
        conn = self.b.lan[0]
        for _ in range(int(T / 0.01)):                           # until the hello sits unread in the kernel
            if struct.unpack("i", fcntl.ioctl(conn.sock.fileno(), termios.FIONREAD, b"\0\0\0\0"))[0] > 0:
                break
            await asyncio.sleep(0.01)
        else:
            self.fail("the ClientHello never arrived")
        self.assertFalse(ctask.done())
        gate.set()
        c = await asyncio.wait_for(ctask, T)
        r = await c.call("login", proto=1, token=self.token)
        self.assertTrue(r["ok"])
        c.drop()

    async def test_slow_client_is_cut_at_the_deadline(self):
        await self.make(login_deadline_s=0.3)
        slow = await Cl.tls(self.b.port)
        slow.raw(b'{"id":1,"method":"login",')           # never finishes the line
        c, _r = await self.login()                         # others are served meanwhile
        self.assertTrue(await slow.ended())
        self.assertEqual((await c.call("ping"))["ok"], True)
        c.drop()

    async def test_no_login_at_all_is_cut_at_the_deadline(self):
        await self.make(login_deadline_s=0.3)
        for mute in (await Cl.tls(self.b.port), await Cl.unix(self.run_dir / mr.SOCKET_FILE)):
            self.assertTrue(await mute.ended())

    async def test_silence_rule(self):
        await self.make(silence_s=0.3)
        c, _r = await self.login()
        msg = await c.recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "timeout"))
        self.assertTrue(await c.ended())

    async def test_ping_keeps_the_connection_alive_past_the_silence_time(self):
        await self.make(silence_s=0.5)
        c, _r = await self.login()
        for _ in range(4):
            await asyncio.sleep(0.2)
            self.assertTrue((await c.call("ping"))["ok"])
        c.drop()

    async def test_line_without_lf_is_cut_while_reading(self):
        await self.make()
        c, _r = await self.login()
        c.raw(b"x" * (mr.MAX_LINE_IN + 1))
        msg = await c.recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "bad_request"))
        self.assertTrue(await c.ended())

    async def test_endless_line_never_grows_the_buffer(self):
        await self.make()
        c, _r = await self.login()
        conn = self.b.lan[0]
        peak = 0
        try:
            for _ in range(200):
                c.raw(b"y" * 8192)
                await c.w.drain()
                peak = max(peak, len(conn.buf))
                if conn.dead:
                    break
                await asyncio.sleep(0)
        except ConnectionError:
            pass
        self.assertLessEqual(peak, mr.MAX_LINE_IN + 8192)
        self.assertTrue(await c.ended())

    async def test_exactly_4096_bytes_passes_and_4097_does_not(self):
        await self.make()
        c, _r = await self.login()
        for size, ok in ((4096, True), (4097, False)):
            head = b'{"id":9,"method":"ping","params":{"x":"'
            tail = b'"}}'
            c.raw(head + b"a" * (size - len(head) - len(tail)) + tail + b"\n")
            msg = await c.recv()
            if ok:
                self.assertTrue(msg["ok"])
            else:
                self.assertEqual(msg["data"]["reason"], "bad_request")
        c.drop()

    async def test_wrong_tls_version_is_refused_and_the_service_goes_on(self):
        await self.make()
        with self.assertRaises((ssl.SSLError, ConnectionError)):
            await Cl.tls(self.b.port, tls12=True)
        c, r = await self.login()
        self.assertEqual(c.w.get_extra_info("ssl_object").version(), "TLSv1.3")
        c.drop()
        self.assertTrue(any(l.startswith("tls_failed") for l in self.logs.lines))

    async def test_plain_text_on_the_tls_port_is_dropped(self):
        await self.make()
        c = await Cl.plain(self.b.port)
        c.send({"id": 1, "method": "login", "params": {}})
        self.assertEqual(await asyncio.wait_for(c.r.read(10), T), b"")

    async def test_non_private_peer_gets_nothing(self):
        await self.make(allowed_nets=())
        c = await Cl.plain(self.b.port)
        try:
            self.assertEqual(await asyncio.wait_for(c.r.read(10), T), b"")
        except ConnectionError:
            pass
        self.assertTrue(any(l.startswith("peer_refused") for l in self.logs.lines))

    def test_peer_rule(self):
        for ok in ("10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.2.50", "169.254.1.1", "127.0.0.1"):
            self.assertTrue(bridge.peer_allowed(ok), ok)
        for bad in ("8.8.8.8", "172.32.0.1", "100.64.0.1", "0.0.0.0", "192.169.0.1", "::1", "fe80::1",
                    "", "nonsense", "1.2.3"):
            self.assertFalse(bridge.peer_allowed(bad), bad)

    async def test_the_queue_towards_a_silent_reader_is_bounded(self):
        class Stub:
            aborted = False

            def write(self, data):
                pass

            def get_write_buffer_size(self):
                return bridge.MAX_QUEUED + 1

            def abort(self):
                self.aborted = True

        await self.make()
        conn = bridge.Conn(self.b, True)
        conn.transport = Stub()
        conn.send({"id": 1})
        self.assertTrue(conn.dead and conn.transport.aborted)

    async def test_ticks_per_connection_are_bounded(self):
        await self.make()
        c, _r = await self.login()
        for i in range(100):
            c.send({"id": i, "method": "ping"})
        for _ in range(100):
            await c.recv()
        self.assertLessEqual(len(self.b.lan[0].ticks), bridge.MAX_TICKS)
        c.drop()


# ---- messages after login --------------------------------------------------------------------------------

class Messages(Base):
    async def test_error_replies_and_the_stub_actions(self):
        await self.make()
        c, r = await self.login()
        self.assertEqual(r["result"]["caps"], [])
        self.assertEqual(r["result"]["bridge"], bridge.VERSION)
        r = await c.call("nonsense")
        self.assertEqual(r["error"]["code"], "unknown_method")
        r = await c.call("status")
        self.assertEqual(r["error"]["code"], "unsupported")
        r = await c.call("login", proto=1, token=self.token)
        self.assertEqual(r["error"]["code"], "bad_request")
        c.send({"id": 5, "method": "screen", "params": {"target": "moon"}})
        self.assertEqual((await c.recv())["error"]["code"], "bad_request")
        for m in ("pair_open", "pair_close"):                # local only
            self.assertEqual((await c.call(m))["error"]["code"], "unknown_method")
        r = await c.call("sleep")
        self.assertEqual(r["error"]["code"], "expired")
        for m in ("sleep", "shutdown_prepare", "screen"):
            tick = (await c.call("ping"))["tick"]
            r = await c.call(m, tick=tick, target="tv")
            self.assertEqual((r["ok"], r["error"]["code"]), (False, "unsupported"), m)
        c.drop()

    async def test_bad_lines_say_bye_and_never_echo(self):
        await self.make()
        secret = "SECRETSECRETSECRETSECRETSECRETSECRETSECRET"
        for raw in (b"not json " + secret.encode(), b"[1]", b'{"id":1,"x":NaN}', b'{"method":"ping"}',
                    b'{"id":true,"method":"ping"}', b'{"id":1,"method":"ping"}\r', b"\xff\xfe" + secret.encode()):
            c, _r = await self.login()
            c.raw(raw + b"\n")
            msg = await c.recv()
            self.assertEqual(msg["data"]["reason"], "bad_request", raw)
            self.assertNotIn(secret, json.dumps(msg))
            self.assertTrue(await c.ended())

    async def test_bad_shape_before_login_closes_after_login_stays(self):
        await self.make()
        c = await Cl.tls(self.b.port)
        c.send({"id": 1, "method": "login", "params": {"proto": 1, "token": "short"}})
        self.assertEqual((await c.recv())["error"]["code"], "bad_request")
        self.assertTrue(await c.ended())

    async def test_stopping_is_announced(self):
        await self.make()
        c, _r = await self.login()
        stopper = asyncio.ensure_future(self.b.stop())
        msg = await c.recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "stopping"))
        await asyncio.wait_for(stopper, T)
        self.assertFalse(self.run_dir.joinpath(mr.SOCKET_FILE).exists())

    async def test_the_tick_rule_with_a_registered_action(self):
        ran = []
        await self.make(actions={"sleep": lambda c, r: ran.append(r.id) or {}})
        c, r = await self.login()
        self.assertEqual(r["result"]["caps"], ["sleep"])
        t = (await c.call("ping"))["tick"]
        self.clock.t = 3.0
        self.assertTrue((await c.call("sleep", tick=t))["ok"])
        self.assertEqual(len(ran), 1)
        self.assertEqual((await c.call("sleep", tick=t))["error"]["code"], "expired")
        t = (await c.call("ping"))["tick"]
        self.clock.t = 6.5
        self.assertEqual((await c.call("sleep", tick=t))["error"]["code"], "expired")
        self.assertEqual(len(ran), 1)
        c.drop()

    async def test_an_action_that_raises_answers_failed_without_its_text(self):
        def boom(c, r):
            raise RuntimeError("TOPSECRETTEXT")

        await self.make(actions={"sleep": boom})
        c, _r = await self.login()
        t = (await c.call("ping"))["tick"]
        r = await c.call("sleep", tick=t)
        self.assertEqual(r["error"]["code"], "failed")
        self.assertNotIn("TOPSECRETTEXT", json.dumps(r) + "\n".join(self.logs.lines))
        c.drop()

    def test_production_has_no_way_to_turn_on_an_action(self):
        text = BRIDGE.read_text()
        main_src = text[text.index("def main("):]
        self.assertNotIn("actions", main_src)
        self.assertEqual(bridge.Bridge(state_dir="/nonexistent-a", run_dir="/nonexistent-b").actions, {})
        for line in text.splitlines():
            if "environ" in line and "def " not in line:
                self.assertTrue(any(k in line for k in ("NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID")), line)


# ---- pairing ---------------------------------------------------------------------------------------------

class Pairing(Base):
    async def test_no_key_and_no_window_means_nothing_listens(self):
        await self.make(paired=False)
        self.assertIsNone(self.b.port)
        self.assertIsNone(self.b._lan)

    async def test_pairing_through_the_local_socket_and_the_lan(self):
        await self.make(paired=False)
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        self.assertTrue((await loc.call("login", proto=1))["ok"])
        r = (await loc.call("pair_open"))["result"]
        self.assertEqual((r["fp"], r["expires_s"]), (self.b.fp, 300))
        self.assertFalse(self.refused(r["port"]))
        newtoken = mr.new_token()
        c = await Cl.tls(r["port"])
        self.assertEqual(mr.fingerprint_der(c.w.get_extra_info("ssl_object").getpeercert(True)), r["fp"])
        res = await c.call("pair", code=r["code"], token_sha256=mr.token_hash(newtoken))
        self.assertTrue(res["ok"])
        self.assertTrue(await c.ended())
        st = os.stat(self.state / mr.PAIRED_FILE)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.state).st_mode), 0o700)
        self.assertEqual(json.loads((self.state / mr.PAIRED_FILE).read_text())["token_sha256"],
                         mr.token_hash(newtoken))
        c2 = await Cl.tls(r["port"])           # the listener stays: a client is paired now
        self.assertTrue((await c2.call("login", proto=1, token=newtoken))["ok"])
        st = (await loc.call("status"))["result"]["status"]
        self.assertEqual((st["paired"], st["paired_from"], st["clients"]["logged_in"]),
                         (True, "127.0.0.1", 1))
        c2.drop()
        loc.drop()

    async def test_a_new_pairing_drops_every_lan_client_and_kills_the_old_token(self):
        await self.make()
        old, _r = await self.login()
        waiting = await Cl.tls(self.b.port)
        code = self.window()
        newtoken = mr.new_token()
        p = await Cl.tls(self.b.port)
        self.assertTrue((await p.call("pair", code=code, token_sha256=mr.token_hash(newtoken)))["ok"])
        msg = await old.recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "paired"))
        self.assertTrue(await old.ended())
        self.assertTrue(await waiting.ended())
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("login", proto=1, token=self.token))["error"]["code"], "auth_failed")
        c = await Cl.tls(self.b.port)
        self.assertTrue((await c.call("login", proto=1, token=newtoken))["ok"])
        c.drop()

    async def test_the_window_ends_and_the_port_closes_if_nobody_paired(self):
        await self.make(paired=False)
        self.window()
        port = self.b.port
        self.clock.t = 299.9
        self.b.housekeeping()
        self.assertFalse(self.refused(port))
        self.clock.t = 300.0
        self.b.housekeeping()
        self.assertTrue(self.refused(port))
        self.assertIsNone(self.b._lan)

    async def test_the_window_ending_does_not_close_the_port_while_paired(self):
        await self.make()
        self.window()
        self.clock.t = 400
        self.b.housekeeping()
        self.assertFalse(self.refused(self.b.port))
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("pair", code=mr.new_code(), token_sha256="0" * 64))["error"]["code"],
                         "pair_expired")

    async def test_a_wrong_code_does_not_replace_anything(self):
        await self.make()
        before = (self.state / mr.PAIRED_FILE).read_bytes()
        self.window()
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("pair", code=mr.new_code(), token_sha256="1" * 64))["error"]["code"],
                         "bad_code")
        self.assertEqual((self.state / mr.PAIRED_FILE).read_bytes(), before)

    async def test_opening_a_window_again_kills_the_old_code(self):
        await self.make(paired=False)
        old = self.window()
        new = self.window()
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("pair", code=old, token_sha256="1" * 64))["error"]["code"], "bad_code")
        c = await Cl.tls(self.b.port)
        self.assertTrue((await c.call("pair", code=new, token_sha256="1" * 64))["ok"])

    async def test_a_failed_write_keeps_the_code_alive(self):
        await self.make(paired=False)
        code = self.window()
        with mock.patch.object(mr, "write_secret_file", side_effect=OSError("disk")):
            c = await Cl.tls(self.b.port)
            self.assertEqual((await c.call("pair", code=code, token_sha256="1" * 64))["error"]["code"], "failed")
        self.assertEqual(self.b.read_paired()[0], "absent")
        c = await Cl.tls(self.b.port)
        self.assertTrue((await c.call("pair", code=code, token_sha256="1" * 64))["ok"])

    async def test_only_the_local_side_opens_a_window(self):
        await self.make(paired=False)
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        await loc.call("login", proto=1)
        code = (await loc.call("pair_open"))["result"]["code"]
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("pair_open"))["error"]["code"], "not_paired")   # before login
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("login", proto=1, token=mr.new_token()))["error"]["code"], "not_paired")
        port = self.b.port
        self.assertTrue((await loc.call("pair_close"))["ok"])
        self.assertTrue(self.refused(port))              # unpaired and no window: nothing listens
        self.assertNotEqual(code, "")
        loc.drop()


class DamagedFile(Base):
    def damage(self, how):
        p = self.state / mr.PAIRED_FILE
        if p.is_symlink() or p.is_file():
            p.unlink()
        elif p.is_dir():
            p.rmdir()
        good = json.dumps({"version": 1, "token_sha256": mr.token_hash(self.token)}).encode()
        if how == "garbage":
            p.write_bytes(b"\x00\xff{{{")
        elif how == "empty":
            p.write_bytes(b"")
        elif how == "not_object":
            p.write_bytes(b"[1,2]")
        elif how == "short_hash":
            p.write_bytes(json.dumps({"version": 1, "token_sha256": "abc"}).encode())
        elif how == "no_version":
            p.write_bytes(json.dumps({"token_sha256": mr.token_hash(self.token)}).encode())
        elif how == "too_big":
            p.write_bytes(good + b" " * 5000)
        elif how == "open_permissions":
            p.write_bytes(good)
            p.chmod(0o644)
            return
        elif how == "directory":
            p.mkdir()
            return
        elif how == "symlink":
            real = self.tmp / "elsewhere"
            real.write_bytes(good)
            real.chmod(0o600)
            p.symlink_to(real)
            return
        p.chmod(0o600)

    async def test_a_damaged_file_is_never_open_to_anybody(self):
        for how in ("garbage", "empty", "not_object", "short_hash", "no_version", "too_big",
                    "open_permissions", "directory", "symlink"):
            with self.subTest(how):
                await self.make()
                good = self.token
                await self.reset()
                self.token = good
                self.damage(how)
                await self.make(paired=False, keep=True)            # a fresh start with the bad file
                self.assertEqual(self.b.read_paired()[0], "damaged")
                self.assertIsNone(self.b._lan, "the port must stay closed")
                code = self.window()                                 # the user opens a window on purpose
                for tok in (good, "A" * 43, "0" * 43):
                    c = await Cl.tls(self.b.port)
                    r = await c.call("login", proto=1, token=tok)
                    self.assertEqual(r["error"]["code"], "not_paired")
                self.assertEqual(self.b.local_call("status")["status"]["damaged"], True)
                c = await Cl.tls(self.b.port)                        # and pairing repairs it
                r = await c.call("pair", code=code, token_sha256="2" * 64)
                if how == "directory":                               # cannot be replaced: it says so
                    self.assertEqual(r["error"]["code"], "failed")
                    self.assertEqual(self.b.read_paired()[0], "damaged")
                else:
                    self.assertTrue(r["ok"], how)
                    self.assertEqual(self.b.read_paired(), ("ok", "2" * 64))
                await self.reset()

    async def test_a_file_that_goes_bad_while_running_shuts_the_door(self):
        await self.make()
        c, _r = await self.login()
        c.drop()
        self.damage("garbage")
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("login", proto=1, token=self.token))["error"]["code"], "not_paired")
        self.b.housekeeping()
        self.assertTrue(self.refused(self.b.port))


# ---- the local socket and the files -----------------------------------------------------------------------

class LocalSocket(Base):
    async def test_permissions(self):
        await self.make()
        sock = self.run_dir / mr.SOCKET_FILE
        self.assertTrue(stat.S_ISSOCK(os.stat(sock).st_mode))
        self.assertEqual(stat.S_IMODE(os.stat(sock).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.run_dir).st_mode), 0o700)

    async def test_login_without_a_token_only_on_the_local_socket(self):
        await self.make()
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        r = await loc.call("login", proto=1)
        self.assertTrue(r["ok"])
        self.assertEqual((await loc.call("ping"))["ok"], True)
        c = await Cl.tls(self.b.port)
        self.assertEqual((await c.call("login", proto=1))["error"]["code"], "bad_request")
        loc.drop()

    async def test_local_socket_needs_the_same_login_first(self):
        await self.make()
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        r = await loc.call("pair_open")
        self.assertEqual(r["error"]["code"], "login_required")
        self.assertTrue(await loc.ended())

    async def test_another_uid_gets_nothing(self):
        await self.make(local_uid=os.getuid() + 1)
        c = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        try:
            self.assertEqual(await asyncio.wait_for(c.r.read(10), T), b"")
        except ConnectionError:
            pass

    async def test_a_stale_socket_file_is_replaced(self):
        self.run_dir.mkdir(mode=0o700)
        stale = self.run_dir / mr.SOCKET_FILE
        s = socket.socket(socket.AF_UNIX)
        s.bind(str(stale))
        s.close()                                   # the file stays, nobody listens
        self.assertTrue(stale.exists())
        await self.make()
        loc = await Cl.unix(stale)
        self.assertTrue((await loc.call("login", proto=1))["ok"])
        loc.drop()

    async def test_a_live_helper_is_not_replaced(self):
        await self.make()
        other = bridge.Bridge(state_dir=self.state, run_dir=self.run_dir, bind="127.0.0.1", port=0,
                              housekeeping_s=None)
        with self.assertRaises(mr.MadRemoteError):
            await other.start()
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)      # the first one still works
        self.assertTrue((await loc.call("login", proto=1))["ok"])
        loc.drop()

    async def test_something_else_at_the_socket_path_is_left_alone(self):
        self.run_dir.mkdir(mode=0o700)
        p = self.run_dir / mr.SOCKET_FILE
        p.write_text("not a socket")
        b = bridge.Bridge(state_dir=self.state, run_dir=self.run_dir, bind="127.0.0.1", port=0,
                          housekeeping_s=None)
        good_token_file(self.state)
        with self.assertRaises(mr.MadRemoteError):
            await b.start()
        self.assertEqual(p.read_text(), "not a socket")

    async def test_the_socket_file_is_removed_on_stop(self):
        await self.make()
        await self.b.stop()
        self.assertFalse((self.run_dir / mr.SOCKET_FILE).exists())


# ---- logs ------------------------------------------------------------------------------------------------

class Logs(Base):
    async def test_no_secret_in_the_logs(self):
        await self.make(paired=False)
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        await loc.call("login", proto=1)
        info = (await loc.call("pair_open"))["result"]
        newtoken = mr.new_token()
        junk = "JUNKJUNKJUNKJUNKJUNKJUNK"
        c = await Cl.tls(info["port"])
        await c.call("pair", code=mr.new_code(), token_sha256=mr.token_hash(mr.new_token()))      # wrong
        c = await Cl.tls(info["port"])
        self.assertTrue((await c.call("pair", code=info["code"], token_sha256=mr.token_hash(newtoken)))["ok"])
        c = await Cl.tls(info["port"])
        await c.call("login", proto=1, token=mr.new_token())                                      # wrong
        c = await Cl.tls(info["port"])
        c.raw(b"bad " + junk.encode() + b"\n")
        await c.recv()
        c = await Cl.tls(info["port"])
        await c.call("login", proto=1, token=newtoken)
        c.raw(b"z" * 5000)
        await c.recv()
        text = "\n".join(self.logs.lines)
        self.assertTrue(text)
        for secret in (newtoken, info["code"], mr.token_hash(newtoken), junk, info["fp"]):
            self.assertNotIn(secret, text)


class Notify(unittest.TestCase):
    def test_no_socket_is_harmless(self):
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop("NOTIFY_SOCKET", None)
            self.assertFalse(bridge.sd_notify("READY=1"))
        with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": "/nonexistent-dir/x"}):
            self.assertFalse(bridge.sd_notify("READY=1"))
        with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": "relative"}):
            self.assertFalse(bridge.sd_notify("READY=1"))

    def test_message_arrives(self):
        d = tempfile.mkdtemp(prefix="mad-remote-test-notify-")
        self.addCleanup(shutil.rmtree, d, True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind(os.path.join(d, "n"))
            s.settimeout(T)
            with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": os.path.join(d, "n")}):
                self.assertTrue(bridge.sd_notify("READY=1"))
            self.assertEqual(s.recv(100), b"READY=1")


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Service(unittest.IsolatedAsyncioTestCase):
    """The real program as a child process: start, log in, SIGTERM."""

    async def asyncSetUp(self):
        self.addAsyncCleanup(Cl.drop_all)

    async def test_sigterm_says_stopping_and_exits_clean(self):
        tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-svc-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        conf = tmp / "config"
        conf.mkdir(mode=0o700)
        for name in (mr.KEY_FILE, mr.CERT_FILE):
            shutil.copy(_IDENTITY / name, conf / name)
            (conf / name).chmod(0o600)
        token = good_token_file(conf)
        notify = tmp / "notify"
        ns = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        ns.bind(str(notify))
        ns.setblocking(False)
        self.addCleanup(ns.close)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MAD_", "NOTIFY_", "WATCHDOG_"))}
        env.update(MAD_REMOTE_DIR=str(conf), MAD_REMOTE_RUN_DIR=str(tmp / "run"), NOTIFY_SOCKET=str(notify),
                   WATCHDOG_USEC="200000", MAD_DATA_ROOT=str(tmp / "data"))
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", str(BRIDGE), "--port", "0", "--bind", "127.0.0.1", "--no-logind",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE, env=env)
        self.addCleanup(lambda: proc.returncode is None and proc.kill())
        port = None
        stderr = []
        while port is None:
            line = (await asyncio.wait_for(proc.stderr.readline(), T)).decode()
            self.assertTrue(line, "the helper ended: " + "".join(stderr))
            stderr.append(line)
            if line.startswith("listening addr=127.0.0.1:"):
                port = int(line.split(":")[1].split()[0])
        c = await Cl.tls(port)
        self.assertTrue((await c.call("login", proto=1, token=token))["ok"])
        got = []
        loop = asyncio.get_running_loop()
        while "WATCHDOG=1" not in got:
            got.append((await asyncio.wait_for(loop.sock_recv(ns, 100), T)).decode())
        self.assertIn("READY=1", got)
        proc.terminate()
        msg = await c.recv()
        self.assertEqual((msg["event"], msg["data"]["reason"]), ("bye", "stopping"))
        self.assertEqual(await asyncio.wait_for(proc.wait(), T), 0)
        while "STOPPING=1" not in got:
            got.append((await asyncio.wait_for(loop.sock_recv(ns, 100), T)).decode())
        self.assertFalse((tmp / "run" / mr.SOCKET_FILE).exists())
        stderr.append((await proc.stderr.read()).decode())
        text = "".join(stderr)
        for secret in (token, mr.token_hash(token)):
            self.assertNotIn(secret, text)

    def test_selfcheck(self):
        import subprocess
        r = subprocess.run([sys.executable, "-B", str(BRIDGE), "--selfcheck"], capture_output=True, text=True,
                           timeout=60, env={k: v for k, v in os.environ.items() if not k.startswith("MAD_")})
        self.assertEqual((r.returncode, "selfcheck OK" in r.stdout), (0, True), r.stdout + r.stderr)

    def test_bad_options(self):
        import subprocess
        r = subprocess.run([sys.executable, "-B", str(BRIDGE), "--nonsense"], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 2)


class NewFile(unittest.TestCase):
    def test_no_dashes_or_arrows(self):
        for p in (BRIDGE, Path(__file__)):
            text = p.read_text(encoding="utf-8")
            for ch in map(chr, (0x2014, 0x2013, 0x2192, 0x2190, 0x21D2)):
                self.assertNotIn(ch, text, "%s has U+%04X" % (p.name, ord(ch)))

    def test_standard_library_only_and_no_gi(self):
        import ast
        text = BRIDGE.read_text()
        for n in ast.walk(ast.parse(text, feature_version=(3, 11))):
            if isinstance(n, ast.Import):
                for a in n.names:
                    self.assertIn(a.name.split(".")[0], sys.stdlib_module_names, a.name)
            elif isinstance(n, ast.ImportFrom) and not n.level:
                self.assertIn(n.module.split(".")[0], sys.stdlib_module_names | {"lib"}, n.module)
        self.assertNotIn("import gi", text)


# ---- what the tests above did not notice (found by breaking the program on purpose, review of slice 3) ------

class ServiceDefaults(unittest.TestCase):
    """The other tests bring their own clock, times, port and address. These look at what the service really uses."""

    def test_the_clock_counts_the_time_asleep(self):
        b = bridge.Bridge(state_dir="/nonexistent-a", run_dir="/nonexistent-b")
        with mock.patch.object(bridge.time, "clock_gettime", side_effect={bridge.time.CLOCK_BOOTTIME: 12.5}.__getitem__):
            self.assertEqual(b.clock.now(), 12.5)

    def test_what_the_installed_service_starts_with(self):
        seen = []

        async def no_serve(b):
            seen.append(b)
            return 0

        with mock.patch.object(bridge, "serve", no_serve), mock.patch.object(bridge.logging, "basicConfig"):
            self.assertEqual(bridge.main(["--no-logind"]), 0)      # opens nothing: `serve` is replaced; no login manager in tests
        b = seen[0]
        self.assertEqual((b.bind, b.cfg_port, b.login_deadline_s, b.silence_s, b.allowed_nets, b.actions),
                         ("0.0.0.0", 17830, 3, 45, bridge.PRIVATE_NETS, {}))
        self.assertTrue(0 < b.housekeeping_s <= 5)
        self.assertEqual((bridge.TCP_USER_TIMEOUT_MS, bridge.MAX_LOGGED_IN, bridge.MAX_WAITING,
                          bridge.MAX_WAITING_PER_ADDR, bridge.MAX_LOCAL, bridge.MAX_QUEUED, bridge.MAX_TICKS,
                          bridge.FLUSH_WAIT_S), (5000, 4, 4, 2, 8, 65536, 16, 0.3))
        b.actions = dict.fromkeys(mr.ACTION_METHODS)
        self.assertEqual(b.caps(), ["sleep", "shutdown", "screen"])


class LoginDeadline(Base):
    async def test_the_login_deadline_ends_with_the_login(self):
        await self.make(login_deadline_s=1.0)
        c, _r = await self.login()
        await asyncio.sleep(1.2)                 # longer than the deadline, on purpose
        self.assertTrue((await c.call("ping") or {}).get("ok"), "cut off although it had logged in")

    async def test_one_deadline_from_accept_to_login(self):
        await self.make()
        real, seen = bridge.Conn.connection_made, []

        def made(conn, transport):
            real(conn, transport)
            seen.append((conn, conn.deadline, conn.deadline.when()))

        with mock.patch.object(bridge.Conn, "connection_made", made):
            c = await Cl.tls(self.b.port)
        conn, handle, end = seen[0]
        c.raw(b'{"id":1,')
        await self.until(lambda: conn.buf)       # neither the handshake nor a byte moves the deadline
        self.assertEqual((conn.deadline, conn.deadline.when()), (handle, end))


class Ticks(Base):
    async def test_the_newest_ticks_are_the_ones_that_stay(self):
        await self.make(actions={"sleep": lambda c, r: {}})
        c, _r = await self.login()
        ticks = [(await c.call("ping"))["tick"] for _ in range(40)]
        for i, ok in ((-1, True), (-10, True), (0, False)):
            self.assertEqual((await c.call("sleep", tick=ticks[i]))["ok"], ok, "tick %d" % i)

    async def test_an_action_answers_with_its_own_result_code_and_text(self):
        def refuse(c, r):
            raise bridge.ActionError("game_running", "Tekken 7 is running")

        await self.make(actions={"sleep": refuse, "screen": lambda c, r: {"status": {"mode": "game"}}})
        c, _r = await self.login()
        r = await c.call("sleep", tick=(await c.call("ping"))["tick"])
        self.assertEqual(r["error"], {"code": "game_running", "message": "Tekken 7 is running"})
        r = await c.call("screen", target="tv", tick=r["tick"])         # the tick of a refusal is a good one
        self.assertEqual(r.get("result"), {"status": {"mode": "game"}})
        self.assertEqual((await c.call("nonsense"))["error"]["message"], "unknown method")
        self.assertEqual((await c.call("pair", code=mr.new_code(), token_sha256="6" * 64))["error"]["code"], "bad_request")


class AfterTheEnd(Base):
    async def test_nothing_behind_a_fatal_line_is_carried_out(self):
        ran = []
        await self.make(actions={"sleep": lambda c, r: ran.append(r.id) or {}})
        c, _r = await self.login()
        tick = (await c.call("ping"))["tick"]
        c.raw(b"garbage\n" + json.dumps({"id": 9, "method": "sleep", "params": {"tick": tick}}).encode() + b"\n")
        self.assertEqual((await c.recv())["data"]["reason"], "bad_request")
        self.assertIsNone(await c.recv())
        self.assertEqual(ran, [])

    async def test_a_replaced_client_cannot_act_while_its_goodbye_is_on_its_way(self):
        ran = []
        await self.make(actions={"sleep": lambda c, r: ran.append(r.id) or {}})
        old, _r = await self.login()
        conn = self.b.lan[0]
        tick = (await old.call("ping"))["tick"]
        code = self.window()
        p = await Cl.tls(self.b.port)
        with mock.patch.object(bridge, "_unsent_bytes", return_value=1):       # the goodbye needs its full 0.3 s
            self.assertTrue((await p.call("pair", code=code, token_sha256="9" * 64))["ok"])
            old.send({"id": 9, "method": "sleep", "params": {"tick": tick}})
            await self.until(lambda: conn.dead)
        self.assertEqual(ran, [])


class WaitingPool(Base):
    async def connect(self, addr):
        """A connection from another address of this machine (all of 127.x is loopback), once the bridge has it."""
        c = Cl(*await asyncio.wait_for(asyncio.open_connection("127.0.0.1", self.b.port, local_addr=(addr, 0)), T))
        port = c.w.get_extra_info("sockname")[1]
        await self.until(lambda: any(x.sock.getpeername()[1] == port for x in self.b.lan))
        return c

    async def test_the_pool_over_several_addresses(self):
        await self.make()
        cs = [await self.connect(a) for a in ("127.0.0.2", "127.0.0.2", "127.0.0.3", "127.0.0.3")]     # full
        await self.connect("127.0.0.4")
        self.assertTrue(await cs[0].ended())                                        # the oldest of all went
        self.assertEqual([c.addr[-1] for c in self.b.lan], ["2", "3", "3", "4"])
        await self.connect("127.0.0.3")                                             # a third one of that address
        self.assertTrue(await cs[2].ended())                                        # its own oldest, nobody else's
        self.assertEqual([c.addr[-1] for c in self.b.lan], ["2", "3", "4", "3"])
        await self.login()

    async def test_the_local_socket_takes_eight(self):
        await self.make()
        path = self.run_dir / mr.SOCKET_FILE
        cs = [await Cl.unix(path) for _ in range(8)]
        await self.until(lambda: len(self.b.local) == 8)
        self.assertIsNone(await (await Cl.unix(path)).call("login", proto=1))
        self.assertTrue((await cs[0].call("login", proto=1))["ok"])


class Flood(WaitingPool):
    """Strangers with several addresses must not push the Remote out while it is still logging in."""

    async def crowd(self, addrs):
        for a in addrs:
            await self.connect(a)

    def here(self, c):
        port = c.w.get_extra_info("sockname")[1]
        return any(x.sock.getpeername()[1] == port for x in self.b.lan)

    async def test_the_address_with_the_most_places_goes_first(self):
        await self.make()
        remote = await self.connect("127.0.0.1")
        await self.crowd(["127.0.0.2", "127.0.0.3"] * 10)
        self.assertTrue(self.here(remote))

    async def test_the_paired_address_goes_last_even_against_many(self):
        await self.make()
        c, _r = await self.login()
        c.drop()
        await self.until(lambda: not self.b.lan)
        remote = await self.connect("127.0.0.1")
        await self.crowd("127.0.0.%d" % i for i in range(2, 22))
        self.assertTrue(self.here(remote))

    async def test_the_reserved_place_follows_the_pairing_and_survives_a_restart(self):
        await self.make()
        await self.login()
        self.assertEqual(self.b.good_addr, "127.0.0.1")
        p = await self.tls_from("127.0.0.9")
        self.assertTrue((await p.call("pair", code=self.window(), token_sha256="1" * 64))["ok"])
        self.assertEqual(self.b.good_addr, "127.0.0.9")
        port = self.b.port
        await self.b.stop()
        self.b = bridge.Bridge(state_dir=self.state, run_dir=self.run_dir, bind="127.0.0.1", port=port,
                               clock=self.clock, housekeeping_s=None)
        await self.b.start()
        self.addAsyncCleanup(self.b.stop)
        self.assertEqual(self.b.good_addr, "127.0.0.9")
        (self.state / mr.PAIRED_FILE).unlink()
        self.b.housekeeping()
        self.assertIsNone(self.b.good_addr)

    async def tls_from(self, addr):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        return Cl(*await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", self.b.port, ssl=ctx, local_addr=(addr, 0)), T))

    async def test_a_stranger_cannot_use_up_the_owners_tries(self):
        await self.make(paired=False)
        code = self.window()
        for want in ["bad_code"] * 5 + ["pair_used"]:
            c = await self.tls_from("127.0.0.9")
            r = await c.call("pair", code=mr.new_code(), token_sha256="1" * 64)
            self.assertEqual(r["error"]["code"], want)
        c = await self.tls_from("127.0.0.1")
        self.assertTrue((await c.call("pair", code=code, token_sha256="2" * 64))["ok"])


class Revoked(Base):
    """Once the pairing is gone or replaced, a connection that is already open ends and can do nothing more."""

    async def test_a_client_without_its_pairing_is_out(self):
        p = self.state / mr.PAIRED_FILE
        for how in ("gone", "damaged", "other"):
            for act_first in (True, False):
                with self.subTest(how, act_first=act_first):
                    ran = []
                    await self.make(actions={"sleep": lambda c, r: ran.append(1) or {}})  # noqa: B023  (used within this loop round only)
                    c, _r = await self.login()
                    tick = (await c.call("ping"))["tick"]
                    if how == "gone":
                        p.unlink()
                    elif how == "damaged":
                        p.write_bytes(b"{")
                    else:
                        good_token_file(self.state)
                    if act_first:                # before the timer has noticed anything
                        c.send({"id": 9, "method": "sleep", "params": {"tick": tick}})
                    else:
                        self.b.housekeeping()
                    self.assertEqual((await c.recv())["data"]["reason"], "unpaired")
                    self.assertTrue(await c.ended())
                    self.assertEqual(ran, [])
                    await self.reset()

    async def test_it_ends_even_if_the_port_is_in_trouble(self):
        await self.make()
        c, _r = await self.login()
        good_token_file(self.state)
        self.b._close_server(self.b._lan)
        self.b._lan = None
        with mock.patch.object(bridge.socket, "socket", side_effect=OSError(98, "in use")):
            self.b.housekeeping()
        self.assertEqual((await c.recv())["data"]["reason"], "unpaired")


class PortTaken(Base):
    def setUp(self):
        super().setUp()
        self.other = socket.socket()
        self.addCleanup(self.other.close)
        self.other.bind(("127.0.0.1", 0))
        self.other.listen(1)
        self.port = self.other.getsockname()[1]

    async def test_pairing_says_why_and_leaves_no_window_open(self):
        await self.make(paired=False, port=self.port)
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        await loc.call("login", proto=1)
        r = await loc.call("pair_open")
        self.assertEqual(r["error"], {"code": "failed",
                                      "message": "port %d cannot be opened: OSError(EADDRINUSE)" % self.port})
        self.assertIsNone(self.b.win)
        self.other.close()
        self.assertTrue((await loc.call("pair_open"))["ok"])

    async def test_the_helper_stays_alive_says_so_once_and_listens_when_the_port_is_free(self):
        await self.make(port=self.port, housekeeping_s=0.01)
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        await loc.call("login", proto=1)
        s = (await loc.call("status"))["result"]["status"]
        self.assertEqual((s["listening"], s["listen_error"]), (False, "OSError(EADDRINUSE)"))
        await asyncio.sleep(0.15)                 # on purpose: about ten more tries
        self.assertEqual(sum(x.startswith("cannot_listen") for x in self.logs.lines), 1)
        self.other.close()
        await self.until(lambda: self.b._lan is not None, "it never tried again")
        await self.login()
        self.assertIsNone(self.b.listen_error)


class SmallRepairs(Base):
    async def test_small_messages_are_not_held_back(self):
        await self.make()
        await self.login()
        self.assertEqual(self.b.lan[0].sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 1)

    async def test_an_idle_helper_looks_rarely_and_a_window_wakes_it(self):
        await self.make(housekeeping_s=0.01, idle_s=30)
        calls, real = [], self.b.housekeeping
        self.b.housekeeping = lambda: (calls.append(1), real())
        await asyncio.sleep(0.15)
        self.assertEqual(calls, [])
        self.window()
        await self.until(lambda: len(calls) > 3)
        self.assertEqual(bridge.IDLE_S, 30)

    async def test_the_listener_may_close_in_any_loop_round(self):
        await self.make(paired=False, login_deadline_s=0.5)
        for rounds in range(5):
            self.window()
            for _ in range(rounds):
                await asyncio.sleep(0)
            self.b.local_call("pair_close")
            self.window()                         # the next one must not be deaf
            c = await Cl.tls(self.b.port)
            s = socket.socket()                   # and a late client must not hang for ever
            s.setblocking(False)
            self.addCleanup(s.close)
            await asyncio.get_running_loop().sock_connect(s, ("127.0.0.1", self.b.port))
            for _ in range(rounds):
                await asyncio.sleep(0)
            self.b.local_call("pair_close")
            c.drop()
            try:
                self.assertEqual(await asyncio.wait_for(asyncio.get_running_loop().sock_recv(s, 1), T), b"")
            except ConnectionError:
                pass

    async def test_a_burst_from_a_client_that_vanished_is_not_answered(self):
        await self.make()
        loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
        await loc.call("login", proto=1)
        with self.assertNoLogs("asyncio", logging.WARNING):
            loc.raw(b'{"id":1,"method":"ping"}\n' * 2000)
            loc.drop()
            await self.until(lambda: not self.b.conns)

    async def test_stop_waits_for_a_last_answer_that_is_on_its_way(self):
        await self.make()
        c = await Cl.tls(self.b.port)
        await self.until(lambda: self.b.lan and self.b.lan[0].ready)
        conn = self.b.lan[0]
        with mock.patch.object(bridge, "_unsent_bytes", return_value=1):
            c.send({"id": 1, "method": "ping"})                    # refused: it is closing now
            await self.until(lambda: conn.closing)
            await self.b.stop()
        self.assertTrue(conn.dead)
        self.assertEqual((await c.recv())["error"]["code"], "login_required")

    async def test_nothing_is_sent_after_the_goodbye(self):
        await self.make()
        c, _r = await self.login()
        conn = self.b.lan[0]
        conn.bye("timeout")
        conn.ok(7)
        self.assertEqual((await c.recv())["event"], "bye")
        self.assertIsNone(await c.recv())

    async def test_the_log_is_limited_but_never_for_the_remote(self):
        await self.make()
        self.b.good_addr = "192.168.2.204"
        with mock.patch.object(bridge.time, "monotonic", return_value=1000.0) as now:
            for _ in range(500):
                self.b.note("tls_failed", "192.168.2.66", "SSLError")
            self.b.note("tls_failed", "192.168.2.204", "SSLError")
            got = [x for x in self.logs.lines if x.startswith("tls_failed")]
            self.assertEqual(len(got), bridge.LOG_PER_MINUTE + 1)
            self.assertIn("192.168.2.204", got[-1])
            now.return_value = 1061.0
            self.b.housekeeping()
        self.assertIn("tls_failed left_out=480 addr=- cls=-", self.logs.lines)
        self.assertEqual(self.b._noted, {})

    async def test_coming_and_going_is_in_the_log(self):
        await self.make()
        c, _r = await self.login()
        c.drop()
        await self.until(lambda: not self.b.conns)
        self.assertEqual([x for x in self.logs.lines if not x.startswith("listening")],
                         ["login addr=127.0.0.1 cls=-", "left addr=127.0.0.1 cls=-"])


class ForLater(Base):
    async def test_the_stored_record_names_the_certificate_and_both_addresses(self):
        await self.make(paired=False)
        code = self.window()
        c = await Cl.tls(self.b.port)
        self.assertTrue((await c.call("pair", code=code, token_sha256="4" * 64))["ok"])
        rec = self.b.read_record()[1]
        self.assertEqual((rec["cert_fp"], rec["paired_from"], rec["deck_addr"]), (self.b.fp, "127.0.0.1", "127.0.0.1"))
        self.assertLess(abs(time.time() - rec["paired_at"]), 60)
        rec["cert_fp"] = "B" * 43                # a new certificate since the pairing: the Remote's pin is wrong
        (self.state / mr.PAIRED_FILE).write_text(json.dumps(rec))
        self.assertFalse(self.b.local_call("status")["status"]["cert_ok"])

    async def test_a_good_minute_resets_systemds_restart_delay_and_a_hang_says_where(self):
        did, dumps = [], []

        class Fake:
            logind = None

            async def start(self):
                pass

            async def stop(self):
                pass

        with mock.patch.object(bridge, "sd_notify", did.append), mock.patch.object(bridge, "SETTLED_S", 0.05), \
                mock.patch.object(bridge.faulthandler, "dump_traceback_later", lambda t, exit: dumps.append(t)), \
                mock.patch.dict(os.environ, {"WATCHDOG_USEC": "1000000", "WATCHDOG_PID": str(os.getpid())}):
            task = asyncio.ensure_future(bridge.serve(Fake()))
            await self.until(lambda: "RESTART_RESET=1" in did)
            os.kill(os.getpid(), signal.SIGTERM)
            self.assertEqual(await asyncio.wait_for(task, T), 0)
        self.assertTrue(dumps and all(0.5 < t < 1.0 for t in dumps), dumps)      # before systemd's 1 s, every time


class TheReferenceClient(Base):
    """tools/mad_remote_client.py, unchanged and as its own process, against the real listener."""

    async def client(self, *args):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-B", str(ROOT / "tools" / "mad_remote_client.py"), *map(str, args),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(proc.communicate(), 4 * T)
        return proc.returncode, (out + err).decode().strip()

    async def test_pair_and_use(self):
        ran = []
        await self.make(paired=False, actions={"sleep": lambda c, r: ran.append(1) or {}})
        info = self.b.local_call("pair_open")
        line = mr.build_pairing_line("127.0.0.1", info["port"], info["fp"], info["code"])
        me, other = self.tmp / "me.json", self.tmp / "other.json"
        self.assertEqual(await self.client("pair", line, me), (0, "paired"))
        self.assertEqual(await self.client("pair", line, other), (1, "failed: pair_used"))
        self.assertFalse(other.exists())
        code, out = await self.client("call", me, "sleep")
        self.assertEqual((code, json.loads(out)["ok"], ran), (0, True, [1]))
        _code, out = await self.client("call", me, "status")
        self.assertEqual(json.loads(out)["error"]["code"], "unsupported")
        _code, out = await self.client("call", me, "shutdown_confirm", "confirm=12345678")
        self.assertEqual(json.loads(out)["error"]["code"], "unsupported")      # not bad_request: it stays text
        st = json.loads(me.read_text())
        wrong = dict(st, fp="A" * 43)
        me.write_text(json.dumps(wrong))
        self.assertEqual(await self.client("call", me, "ping"), (1, "wrong Deck or paired again"))


class LongRun(Base):
    async def test_housekeeping_runs_by_itself_and_survives_an_error(self):
        await self.make(paired=False, housekeeping_s=0.01)
        real, calls = self.b.housekeeping, []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise OSError("address in use")
            real()

        self.b.housekeeping = flaky
        self.window()
        port = self.b.port
        await self.until(lambda: len(calls) > 2, "housekeeping does not run, or ended at the first error")
        self.assertFalse(self.refused(port))
        self.clock.t = mr.PAIR_WINDOW_S
        await self.until(lambda: self.b._lan is None)
        self.assertTrue(self.refused(port))

    async def test_clients_that_leave_leave_nothing_behind(self):
        await self.make()

        async def visit():
            c, _r = await self.login()
            c.drop()
            self.b.housekeeping()
            await self.until(lambda: not self.b.conns and not self.b.lan, "a client that left is still in the pools")

        await visit()
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(10):
            await visit()
        await self.until(lambda: len(os.listdir("/proc/self/fd")) <= before, "open files pile up")

    async def test_the_same_port_works_again_right_after_a_restart(self):
        await self.make()
        port = self.b.port
        c, _r = await self.login()
        await self.b.stop()                      # the Deck closes first, so the port stays in TIME_WAIT
        self.assertTrue(await c.ended())
        c.drop()
        await self.make(port=port)
        await self.login()


class RawTls:
    """A TLS client on a bare socket with a small window. It reads from the network only when a test tells it to."""

    @classmethod
    async def open(cls, port):
        self = cls()
        self.loop = asyncio.get_running_loop()
        self.s = socket.socket()
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2048)
        self.s.setblocking(False)
        await asyncio.wait_for(self.loop.sock_connect(self.s, ("127.0.0.1", port)), T)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        self.inc, self.out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self.tls, self.text = ctx.wrap_bio(self.inc, self.out), b""
        while True:
            try:
                self.tls.do_handshake()
                return self                      # its last bytes leave together with the first line
            except ssl.SSLWantReadError:
                await self.loop.sock_sendall(self.s, self.out.read())
                self.inc.write(await self.more())

    async def more(self):
        return await asyncio.wait_for(self.loop.sock_recv(self.s, 65536), T)

    async def send(self, *msgs):
        self.tls.write(b"".join(json.dumps(m).encode() + b"\n" for m in msgs))
        await self.loop.sock_sendall(self.s, self.out.read())

    async def lines(self, n=None):
        """The next n messages, or all until the connection ends."""
        while n is None or self.text.count(b"\n") < n:
            try:
                data = self.tls.read(65536)
                if not data:                     # a polite TLS close
                    break
                self.text += data
            except ssl.SSLWantReadError:
                try:
                    data = await self.more()
                except ConnectionError:
                    data = b""
                if not data:
                    break
                self.inc.write(data)
            except ssl.SSLError:
                break
        got, self.text = self.text, b""
        return [json.loads(x) for x in got.split(b"\n") if x]


class Goodbye(Base):
    async def stuck(self):
        """A logged-in client that stopped reading: 100 answers wait in the kernel for it."""
        c = await RawTls.open(self.b.port)
        self.addCleanup(c.s.close)
        await c.send({"id": 1, "method": "login", "params": {"proto": 1, "token": self.token}})
        self.assertTrue((await c.lines(1))[0]["ok"])
        conn = next(x for x in self.b.lan if x.logged_in)
        self.assertEqual(conn.sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT), 5000)
        seq = conn.active_seq
        await c.send(*({"id": i, "method": "ping"} for i in range(100)))
        await self.until(lambda: conn.active_seq >= seq + 100)
        self.assertGreater(bridge._unsent_bytes(conn.sock), 0)
        return c, conn

    async def test_the_goodbye_has_left_the_kernel_before_the_helper_goes_on(self):
        """`stop()` returning means: sent. Sleep (slice 5) builds on that, after it nothing leaves the Deck."""
        await self.make()
        with mock.patch.object(bridge, "FLUSH_WAIT_S", T):       # the number is checked elsewhere: here only that it waits
            c, conn = await self.stuck()
            stopper = asyncio.ensure_future(self.b.stop())
            await asyncio.sleep(0.1)                              # on purpose: time in which it must not end
            self.assertFalse(conn.dead or stopper.done(), "went on while the goodbye was still in the kernel")
            got = await c.lines()
            await asyncio.wait_for(stopper, T)
        self.assertEqual((len(got), got[-1]), (101, {"event": "bye", "data": {"reason": "stopping"}}))

    async def test_a_client_that_never_reads_holds_nothing_up(self):
        await self.make()
        _c, conn = await self.stuck()
        cut, real = [], conn.transport.abort
        conn.transport.abort = lambda: (cut.append(1), real())
        conn.bye("timeout")                                       # one connection by itself
        await self.until(lambda: conn.dead, "it waits for ever")
        self.assertTrue(cut, "closed politely: that waits for the client's answer")
        await self.stuck()
        await asyncio.wait_for(self.b.stop(), 2)                  # systemd gives 5 s

    async def test_a_client_that_never_reads_is_cut_off_before_memory_grows(self):
        """The rule of `test_the_queue_towards_a_silent_reader_is_bounded`, but on a real TLS connection."""
        await self.make()
        c, conn = await self.stuck()
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        try:
            for _ in range(40):                                   # about 370 KB of answers if nobody stops it
                await c.send(*({"id": i, "method": "ping"} for i in range(100)))
                await asyncio.sleep(0)
        except ConnectionError:
            pass
        await self.until(lambda: conn.dead, "never cut off")
        self.assertIn("dropped_queue addr=127.0.0.1 cls=-", self.logs.lines)

    async def test_no_goodbye_in_clear_to_a_connection_without_login(self):
        await self.make()
        c = await Cl.plain(self.b.port)
        await self.until(lambda: self.b.lan)
        await self.b.stop()
        self.assertEqual(await asyncio.wait_for(c.r.read(), T), b"")


class SmallThings(Base):
    async def test_a_line_of_4096_bytes_may_come_in_two_pieces(self):
        await self.make()
        c, _r = await self.login()
        conn = self.b.lan[0]
        head, tail = b'{"id":9,"method":"ping","params":{"x":"', b'"}}'
        c.raw(head + b"a" * (4096 - len(head) - len(tail)) + tail)
        await self.until(lambda: len(conn.buf) == 4096 or conn.closing)
        c.raw(b"\n")
        self.assertTrue((await c.recv() or {}).get("ok"))

    async def test_refused_secrets_stay_out_of_the_log_too(self):
        await self.make()
        token, code = mr.new_token(), mr.new_code()
        self.window()
        await (await Cl.tls(self.b.port)).call("login", proto=1, token=token)
        await (await Cl.tls(self.b.port)).call("pair", code=code, token_sha256="3" * 64)
        text = "\n".join(self.logs.lines)
        for word in ("refused_auth_failed addr=127.0.0.1", "refused_bad_code addr=127.0.0.1"):
            self.assertIn(word, text)
        for secret in (token, code, "3" * 64):
            self.assertNotIn(secret, text)

    async def test_every_field_of_the_local_status(self):
        def has(**want):
            s = self.b.local_call("status")["status"]
            self.assertEqual({k: s[k] for k in want}, want)

        await self.make(paired=False)
        has(bridge={"version": bridge.VERSION}, paired=False, damaged=False, listening=False, port=None, window=None,
            paired_from=None, clients={"logged_in": 0, "waiting": 0})
        code = self.window()
        self.clock.t = 10
        self.token = mr.new_token()
        p = await Cl.tls(self.b.port)
        self.assertTrue((await p.call("pair", code=code, token_sha256=mr.token_hash(self.token)))["ok"])
        self.assertTrue(await p.ended())
        _c, r = await self.login()
        await self.login()
        self.assertEqual(r["result"]["status"]["bridge"], {"version": bridge.VERSION})
        await Cl.plain(self.b.port)
        await self.until(lambda: len(self.b.lan) == 3)
        has(paired=True, listening=True, port=self.b.port, paired_from="127.0.0.1",
            window={"left_s": 290, "used": True, "wrong_codes": 0}, deck_addr="127.0.0.1", cert_ok=True,
            listen_error=None, clients={"logged_in": 2, "waiting": 1})
        s = self.b.local_call("status")["status"]
        self.assertEqual(s["last_login"]["from"], "127.0.0.1")
        for t in (s["paired_at"], s["last_login"]["at"]):
            self.assertLess(abs(time.time() - t), 60)
        self.window()                            # a new window: `used` tells a new pairing from the old one
        self.b.win.wrong["127.0.0.1"] = 5
        has(window={"left_s": 300, "used": False, "wrong_codes": 5}, paired_from="127.0.0.1")
        p = await Cl.tls(self.b.port)            # a void code does not say any more whether a guess is right
        self.assertEqual((await p.call("pair", code=mr.new_code(), token_sha256="7" * 64))["error"]["code"], "pair_used")

    async def test_the_local_socket_before_login_when_nothing_is_paired(self):
        await self.make(paired=False)
        for method, params in (("pair_open", {}), ("pair", dict(code=mr.new_code(), token_sha256="8" * 64))):
            loc = await Cl.unix(self.run_dir / mr.SOCKET_FILE)
            self.assertEqual((await loc.call(method, **params))["error"]["code"], "login_required")

    async def test_nothing_opens_any_more_while_stopping(self):
        await self.make(paired=False)
        self.b.stopping = True
        with self.assertRaises(bridge.ActionError):
            self.b.local_call("pair_open")
        self.assertIsNone(self.b._lan)
        self.assertIsNone(self.b.win)
        self.assertIsNone(await (await Cl.unix(self.run_dir / mr.SOCKET_FILE)).call("login", proto=1))

    async def test_files_that_look_almost_right(self):
        await self.make()
        p = self.state / mr.PAIRED_FILE
        good = json.loads(p.read_text())
        for bad in ({"version": 2}, {"token_sha256": good["token_sha256"] + "0"}, {"token_sha256": 5}):
            p.write_text(json.dumps({**good, **bad}))
            self.assertEqual(self.b.read_paired(), ("damaged", None), bad)
        p.write_text(json.dumps(good))
        self.assertEqual(self.b.read_paired()[0], "ok")
        p.chmod(0o640)
        self.assertEqual(self.b.read_paired()[0], "damaged")
        p.chmod(0o600)
        with mock.patch.object(bridge.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(self.b.read_paired()[0], "damaged")

    async def test_a_key_folder_that_cannot_be_used_is_answered(self):
        await self.make()
        with mock.patch.object(mr, "write_secret_file", side_effect=mr.MadRemoteError("folder is a symlink")):
            c = await Cl.tls(self.b.port)
            r = await c.call("pair", code=self.window(), token_sha256="1" * 64)
            self.assertEqual((r or {}).get("error", {}).get("code"), "failed")
            self.assertTrue(await c.ended())

    async def test_stop_leaves_the_socket_of_a_newer_helper_alone(self):
        await self.make()
        path = self.run_dir / mr.SOCKET_FILE
        path.rename(path.with_name("old"))       # renamed, not deleted: ext4 may give a freed inode number out again
        newer = socket.socket(socket.AF_UNIX)
        self.addCleanup(newer.close)
        newer.bind(str(path))
        await self.b.stop()
        self.assertTrue(path.exists())


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class UnderSystemd(unittest.IsolatedAsyncioTestCase):
    """The real program again: what only systemd and `ctl ensure` see."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-sys-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("MAD_", "NOTIFY_", "WATCHDOG_"))}
        self.env.update(MAD_REMOTE_DIR=str(self.tmp / "config"), MAD_REMOTE_RUN_DIR=str(self.tmp / "run"),
                        MAD_DATA_ROOT=str(self.tmp / "data"))
        self.args = [sys.executable, "-B", str(BRIDGE), "--port", "0", "--bind", "127.0.0.1", "--no-logind"]

    async def test_the_watchdog_is_fed_all_the_time(self):
        shutil.copytree(_IDENTITY, self.tmp / "config")
        ns = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(ns.close)
        ns.bind(str(self.tmp / "n"))
        ns.setblocking(False)
        proc = await asyncio.create_subprocess_exec(      # WATCHDOG_PID is the program's own pid, as systemd sets it
            "/bin/sh", "-c", 'export WATCHDOG_PID=$$; exec "$@"', "sh", *self.args,
            env=dict(self.env, NOTIFY_SOCKET=str(self.tmp / "n"), WATCHDOG_USEC="1000000"),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        self.addCleanup(lambda: proc.returncode is None and proc.kill())
        loop, fed = asyncio.get_running_loop(), []
        while len(fed) < 3:
            if await asyncio.wait_for(loop.sock_recv(ns, 100), T) == b"WATCHDOG=1":
                fed.append(loop.time())
        self.assertLess(fed[2] - fed[0], 1.7)             # twice per period; once per period would take 2.0
        proc.terminate()
        self.assertEqual(await asyncio.wait_for(proc.wait(), T), 0)

    async def test_ready_is_said_after_the_start_and_stopping_before_the_stop(self):
        import signal
        for sig in (signal.SIGTERM, signal.SIGINT):
            did = []

            class Fake:
                async def start(self):
                    did.append("start")  # noqa: B023  (used within this loop round only)

                async def stop(self):
                    did.append("stop")  # noqa: B023  (used within this loop round only)

            with mock.patch.object(bridge, "sd_notify", did.append), mock.patch.dict(os.environ):
                os.environ.pop("WATCHDOG_USEC", None)
                task = asyncio.ensure_future(bridge.serve(Fake()))
                async with asyncio.timeout(T):
                    while len(did) < 2:
                        await asyncio.sleep(0)
                self.assertEqual(signal.getsignal(sig).__module__, "asyncio.unix_events", "not handled")
                signal.raise_signal(sig)
                self.assertEqual(await asyncio.wait_for(task, T), 0)
            self.assertEqual(did, ["start", "READY=1", "STOPPING=1", "stop"])

    def test_an_abstract_notify_socket(self):
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.bind("\0mad-remote-test-%d" % os.getpid())
            s.settimeout(T)
            with mock.patch.dict(os.environ, {"NOTIFY_SOCKET": "@mad-remote-test-%d" % os.getpid()}):
                self.assertTrue(bridge.sd_notify("READY=1"))
            self.assertEqual(s.recv(100), b"READY=1")

    def test_no_certificate_is_one_plain_line_and_exit_3(self):
        import subprocess
        r = subprocess.run(self.args, capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual((r.returncode, r.stderr), (3, "cannot_start addr=- cls=FileNotFoundError(ENOENT)\n"))

    def test_the_selfcheck_can_fail(self):
        import contextlib
        import io
        for broken, word in ((mock.patch.object(bridge.Bridge, "caps", return_value=[]), "caps follow the action table"),
                             (mock.patch.object(bridge, "_selfcheck", side_effect=OSError("SECRET")), "OSError")):
            out = io.StringIO()
            with broken, contextlib.redirect_stdout(out):
                self.assertEqual(bridge.selfcheck(), 1)
            self.assertIn(word, out.getvalue())
            self.assertNotIn("SECRET", out.getvalue())


if __name__ == "__main__":
    unittest.main()
