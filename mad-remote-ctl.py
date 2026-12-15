#!/usr/bin/env python3
"""mad-remote-ctl: set up and look after the MAD Remote helper (mad-remote-bridge.py) on this Deck.

Spec: deck-docs/mad-remote-protocol.md. Standard library only. Talks to the running helper over its local
socket ($XDG_RUNTIME_DIR/mad-remote/ctl.sock) with the same protocol the Remote uses; the socket is the
credential (same user).

  enable           make the key and certificate if missing, write the systemd user unit, enable and start it
  pair             open a pairing window and show the one-line code for the Remote (terminal only)
  unpair           forget the paired Remote and close the port
  disable          stop and disable, move the unit and the key folder to ~/Downloads/_TMP (never delete)
  status [--json]  what the helper says about itself, plus "code stale"
  doctor [--short] checks that work with the helper down; exit 0 fine, 1 warnings, 2 failures
  restart          systemctl --user restart
  ensure           for ES-DE starts, install.sh and deck-post-update.sh: pick up new code, quietly. Does
                   nothing unless the unit exists AND is enabled; never makes keys, never enables

Nothing here deletes anything: whatever goes away is moved to ~/Downloads/_TMP with a RECOVERY.txt.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lib import _running_the_test_suite  # noqa: E402
from lib import fsutil  # noqa: E402
from lib import mad_remote as mr  # noqa: E402
from lib import mad_remote_logind  # noqa: E402

LAUNCHERS = HERE                       # where the helper's code lives (the unit points here); tests change it
PYTHON = "/usr/bin/python3" if os.access("/usr/bin/python3", os.X_OK) else sys.executable
MEM_SLEEP = "/sys/power/mem_sleep"
PROC = Path("/proc")
POLL_S = 1.0                           # `pair` looks at the helper this often
PING_S = 10.0                          # ... and pings at least this often (the spec says every 20 s at most)
SOCKET_TIMEOUT_S = 5.0
OK, WARN, FAIL = 0, 1, 2
_TAGS = {OK: "ok  ", WARN: "warn", FAIL: "FAIL"}


class Down(Exception):
    """The helper does not answer on its local socket."""


# ---- the helper, over the local socket ---------------------------------------------------------------------

class Helper:
    """One local connection: logged in, then call() by call()."""

    def __init__(self, timeout=SOCKET_TIMEOUT_S):
        self.n = 0
        self.buf = b""
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.settimeout(timeout)
        try:
            self.s.connect(str(mr.ctl_socket_path()))
            r = self.call("login", proto=mr.PROTO, client="mad-remote-ctl")
        except (OSError, mr.MadRemoteError, Down):
            self.s.close()
            raise Down() from None
        if not r.get("ok"):
            self.s.close()
            raise Down()

    def close(self):
        self.s.close()

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()

    def call(self, method, **params) -> dict:
        """The reply to one request (pushed events are skipped). Raises Down if the connection ends."""
        self.n += 1
        try:
            self.s.sendall(mr.encode_message({"id": self.n, "method": method, "params": params}))
            while True:
                while b"\n" not in self.buf:
                    chunk = self.s.recv(65536)
                    if not chunk:
                        raise Down()
                    self.buf += chunk
                line, _, self.buf = self.buf.partition(b"\n")
                try:
                    msg = json.loads(line)
                except ValueError:
                    raise Down() from None
                if isinstance(msg, dict) and msg.get("id") == self.n:
                    return msg
                if isinstance(msg, dict) and msg.get("event") == "bye":
                    raise Down()
        except OSError:
            raise Down() from None


def ask(method, **params) -> dict:
    """One call on a fresh connection. Raises Down."""
    with Helper() as h:
        return h.call(method, **params)


def helper_status():
    """The helper's status dict, or None if it does not answer."""
    try:
        r = ask("status")
    except Down:
        return None
    return r["result"]["status"] if r.get("ok") else None


# ---- running other programs --------------------------------------------------------------------------------

def run(name, *args, timeout=30):
    """Run a system tool and give back (returncode, stdout). (127, "") if it is missing or hangs.

    Under the test runner the tool must be a stub in a temporary folder: a test can never reach the real
    systemctl or loginctl."""
    exe = shutil.which(name)
    if exe is None:
        return 127, ""
    if _running_the_test_suite():
        tmp = os.path.realpath(tempfile.gettempdir())
        if not os.path.realpath(exe).startswith(tmp + os.sep):
            raise RuntimeError("test run: %s is not a stub" % name)
    try:
        p = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""
    return p.returncode, p.stdout


def systemctl(*args):
    return run("systemctl", "--user", *args)


def is_enabled() -> bool:
    rc, out = systemctl("is-enabled", mr.UNIT_NAME)
    return rc == 0 and out.strip() == "enabled"


def linger_state():
    """"yes", "no" or None (cannot tell)."""
    rc, out = run("loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value")
    out = out.strip()
    return out if rc == 0 and out in ("yes", "no") else None


# ---- moving things away (rule 5) ---------------------------------------------------------------------------

def move_away(paths, tag, note) -> Path:
    """Move `paths` to ~/Downloads/_TMP/_TMP_<tag>-<time>/ with a RECOVERY.txt. Returns that folder."""
    return fsutil.recoverable_delete(paths, tmp_base=mr.tmp_base(), tag=tag, recovery_note=note)


def archive_copy(src: Path, tag, note) -> Path:
    """A copy (the original stays where it is) in a new _TMP folder with a RECOVERY.txt."""
    d = mr.tmp_base() / ("_TMP_%s-%s" % (tag, time.strftime("%Y%m%d-%H%M%S")))
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, d / src.name)
    with open(d / "RECOVERY.txt", "a", encoding="utf-8") as f:
        f.write("%s\n\nA copy of %s was kept here as %s\n" % (note, src, src.name))
    return d


# ---- the unit file -----------------------------------------------------------------------------------------

def write_unit(text) -> None:
    """Put `text` in the unit file (atomically). A different older file is copied to _TMP first."""
    p = mr.unit_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists() and p.read_text(encoding="utf-8", errors="replace") != text:
        d = archive_copy(p, "mad-remote-unit", "The MAD Remote unit file was replaced by a newer one (mad-remote-ctl).")
        print("  the old unit file was copied to %s" % d)
    tmp = p.with_name("%s.new-%s" % (p.name, secrets.token_hex(4)))
    try:
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)      # only our own temp file, if the move did not happen


# ---- the identity (key and certificate) --------------------------------------------------------------------

def identity_state(d: Path) -> str:
    """"ok" (both files load as a pair), "absent" (neither exists) or "broken" (anything else)."""
    key, crt = d / mr.KEY_FILE, d / mr.CERT_FILE
    if not key.exists() and not crt.exists():
        return "absent"
    if key.is_file() and crt.is_file():
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(str(crt), str(key))
            return "ok"
        except (ssl.SSLError, OSError, ValueError):
            pass
    return "broken"


def _stale_scratch(d: Path):
    """Leftovers of a cut-off create_identity or write_secret_file (older than a minute: not in use)."""
    out = []
    try:
        for p in d.iterdir():
            if ".new-" in p.name and time.time() - p.lstat().st_mtime > 60:
                out.append(p)
    except OSError:
        pass
    return out


def make_identity() -> bool:
    """Make sure a working key and certificate exist. True if an OLD identity or pairing was moved away (a
    running helper still holds the old certificate, and a paired Remote is void: its pin is the old one)."""
    d = mr.ensure_private_dir(mr.config_dir())
    state = identity_state(d)
    remains = _stale_scratch(d)
    replaced = False
    if state != "ok":
        old = [p for p in (d / mr.KEY_FILE, d / mr.CERT_FILE) if p.exists() or p.is_symlink()]
        keys = d / mr.PAIRED_FILE
        if keys.exists() or keys.is_symlink():
            old.append(keys)      # a new certificate makes the stored pairing useless
            print("  the old pairing is void: pair again")
        remains += old
        replaced = bool(old)
    if remains:
        dest = move_away(remains, "mad-remote-identity",
                         "Leftovers of a half-made or replaced MAD Remote key and certificate, moved here by "
                         "mad-remote-ctl enable. Nothing needs restoring: enable made a new identity.")
        print("  moved the old files to %s" % dest)
    if state != "ok":
        mr.create_identity(d)
    return replaced


# ---- the Deck's address ------------------------------------------------------------------------------------

def default_route_iface(route_file="/proc/net/route"):
    """The interface the default route (lowest metric) leaves by, or None."""
    best = None
    try:
        lines = Path(route_file).read_text().splitlines()[1:]
    except OSError:
        return None
    for line in lines:
        f = line.split()
        try:
            iface, dest, flags, metric = f[0], f[1], int(f[3], 16), int(f[6])
        except (IndexError, ValueError):
            continue
        if dest == "00000000" and flags & 1 and (best is None or metric < best[0]):
            best = (metric, iface)
    return best[1] if best else None


def _iface_ipv4(name):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))     # SIOCGIFADDR
        except OSError:
            return None
    return socket.inet_ntoa(r[20:24])


def ipv4_candidates():
    """[(interface, address)] of every interface with an IPv4 address, loopback left out."""
    out = []
    for _i, name in socket.if_nameindex():
        if name == "lo":
            continue
        a = _iface_ipv4(name)
        if a:
            out.append((name, a))
    return out


def deck_address():
    """(address, all candidates): the address of the default-route interface, or None."""
    cands = ipv4_candidates()
    via = default_route_iface()
    for name, a in cands:
        if name == via:
            return a, cands
    return None, cands


# ---- commands ----------------------------------------------------------------------------------------------

def cmd_enable(_args) -> int:
    print("mad-remote enable")
    try:
        replaced = make_identity()
    except (mr.MadRemoteError, OSError, FileExistsError) as e:
        print("  cannot make the key and certificate: %s" % e)
        return 1
    write_unit(mr.unit_text(LAUNCHERS))
    for args in (("daemon-reload",), ("enable", "--now", mr.UNIT_NAME)):
        rc, _ = systemctl(*args)
        if rc != 0:
            print("  systemctl --user %s failed (exit %d)" % (" ".join(args), rc))
            return 1
    if replaced:
        systemctl("restart", mr.UNIT_NAME)     # a running helper still has the old certificate in memory
    if linger_state() == "no":
        print("  warning: linger is off: the helper stops when you log out and starts again at the next login "
              "(this tool does not change it)")
    _wait_for_helper(5)
    print("")
    return 1 if _doctor_print(short=True) == FAIL else 0


def _wait_for_helper(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if helper_status() is not None:
            return True
        time.sleep(0.2)
    return False


def cmd_pair(_args) -> int:
    if not sys.stdout.isatty():
        print("pair shows the code on a terminal only (not into a pipe or a file). Run it in a terminal.",
              file=sys.stderr)
        return 2
    try:
        h = Helper()
    except Down:
        print("The helper is not running. Start it with: mad-remote-ctl.py enable", file=sys.stderr)
        return 1
    with h:
        r = h.call("pair_open")
        if not r.get("ok"):
            print("Cannot open the pairing window: %s" % r.get("error", {}).get("message", "unknown reason"))
            return 1
        info = r["result"]
        addr, cands = deck_address()
        if addr is None:
            h.call("pair_close")
            print("Cannot tell the Deck's address (no network with a default route). Connect to the network first.")
            return 1
        line = mr.build_pairing_line(addr, info["port"], info["fp"], info["code"])
        others = [a for _n, a in cands if a != addr]
        if others:
            print("The Deck has several addresses: %s. The one with the default route is used: %s." % (
                ", ".join(a for _n, a in cands), addr))
        print("Paste this line into the Remote's setup field. It works once and for %d minutes:" % (
            info["expires_s"] // 60))
        print("")
        print(line)
        print("")
        print("Waiting for the Remote (Ctrl-C closes the window)...")
        return _wait_for_pairing(h)


def _wait_for_pairing(h: Helper) -> int:
    last_ping = time.monotonic()
    try:
        while True:
            time.sleep(POLL_S)
            if time.monotonic() - last_ping >= PING_S:
                h.call("ping")
                last_ping = time.monotonic()
            st = h.call("status")["result"]["status"]
            w = st.get("window")
            if w is not None and w.get("used"):
                print("paired from %s" % (st.get("paired_from") or "an unknown address"))
                return 0
            if w is None:
                print("expired")
                return 1
    except KeyboardInterrupt:
        try:
            h.call("pair_close")
        except Down:
            pass
        print("closed")
        return 130
    except Down:
        print("The helper went away while waiting.")
        return 1


def cmd_unpair(_args) -> int:
    keys = mr.paired_path()
    if keys.exists() or keys.is_symlink():
        dest = move_away(keys, "mad-remote-unpair",
                         "The MAD Remote pairing (the hash of the Remote's token) was removed by "
                         "mad-remote-ctl unpair. To bring it back: move keys.json back to ~/.config/mad-remote/ "
                         "and run mad-remote-ctl.py restart.")
        print("Pairing removed. The old file is in %s" % dest)
    else:
        print("Nothing was paired.")
    try:
        r = ask("refresh")
    except Down:
        print("The helper is not running; it has nothing paired the next time it starts.")
        return 0
    if r.get("ok"):
        print("The helper has closed the port and dropped the Remote.")
        return 0
    print("The helper did not accept the refresh: %s" % r.get("error", {}).get("message", "?"))
    return 1


def cmd_disable(_args) -> int:
    unit, keys = mr.unit_path(), mr.config_dir()
    things = [p for p in (unit, keys) if p.exists() or p.is_symlink()]
    if not things:
        print("Nothing is installed: no unit file, no key folder.")
        return 0
    if unit.exists():
        rc, _ = systemctl("disable", "--now", mr.UNIT_NAME)
        if rc != 0:
            print("systemctl --user disable --now failed (exit %d). Nothing was moved." % rc)
            return 1
    dest = move_away(things, "mad-remote-off",
                     "MAD Remote was switched off by mad-remote-ctl disable. To switch it on again: move "
                     "mad-remote-bridge.service back to ~/.config/systemd/user/ and the mad-remote folder back to "
                     "~/.config/ (the old key and pairing come with it), or run mad-remote-ctl.py enable for a new "
                     "key and pair again. Then systemctl --user daemon-reload.")
    systemctl("daemon-reload")
    print("MAD Remote is off. The unit file and the key folder are in %s (nothing was deleted)." % dest)
    return 0


def cmd_restart(_args) -> int:
    if not mr.unit_path().exists():
        print("Not installed (no unit file). Run: mad-remote-ctl.py enable")
        return 1
    rc, _ = systemctl("restart", mr.UNIT_NAME)
    print("restarted" if rc == 0 else "systemctl --user restart failed (exit %d)" % rc)
    return 0 if rc == 0 else 1


def code_stale(st):
    """True/False, or None if there is no hash to compare."""
    if not st or not st.get("code_hash"):
        return None
    return st["code_hash"] != mr.code_hash(LAUNCHERS)


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if isinstance(t, (int, float)) else "?"


def cmd_status(args) -> int:
    st = helper_status()
    stale = code_stale(st)
    if args.json:
        print(json.dumps({"running": st is not None, "status": st, "code_stale": stale}, indent=2, sort_keys=True))
        return 0 if st is not None else 1
    if st is None:
        print("The helper is not running (no answer on the local socket).")
        print("  unit file: %s" % ("yes" if mr.unit_path().exists() else "no"))
        return 1
    up = ""
    if st.get("started_at"):
        up = ", up %d min" % max(0, (time.time() - st["started_at"]) // 60)
    print("MAD Remote helper %s (pid %s%s)" % (st["bridge"]["version"], st.get("pid"), up))
    print("  mode: %s" % st.get("mode"))
    print("  paired: %s" % ("DAMAGED (keys.json cannot be trusted: pair again)" if st.get("damaged") else
          ("yes, from %s at %s" % (st.get("paired_from") or "?", _when(st.get("paired_at"))) if st.get("paired")
           else "no")))
    print("  certificate: %s" % ("ok" if st.get("cert_ok") else "CHANGED since pairing: pair again"))
    print("  port: %s" % ("listening on %s" % st["port"] if st.get("listening") else
                          "closed" + ("; %s" % st["listen_error"] if st.get("listen_error") else "")))
    w = st.get("window")
    if w:
        print("  pairing window: %d s left, %s, %d wrong codes" % (
            w["left_s"], "used" if w["used"] else "not used yet", w["wrong_codes"]))
    c = st.get("clients", {})
    print("  clients: %s logged in, %s waiting" % (c.get("logged_in"), c.get("waiting")))
    ll = st.get("last_login")
    if ll:
        print("  last login: from %s at %s" % (ll["from"], _when(ll["at"])))
    print("  login manager (the helper's own answers): CanSuspend %s, CanPowerOff %s" % (
        st.get("can_suspend") or "no answer", st.get("can_poweroff") or "no answer"))
    print("  code: %s" % {True: "STALE: the helper runs older code (run: mad-remote-ctl.py ensure)",
                          False: "current", None: "unknown"}[stale])
    return 0


# ---- ensure --------------------------------------------------------------------------------------------------

def run_selfcheck(timeout=60):
    """(ok, last line) of the NEW code's own --selfcheck. Steam's library paths are dropped from the
    environment: ES-DE may have been started by Steam, and they can break the openssl command line."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP")}
    try:
        p = subprocess.run([PYTHON, "-B", str(LAUNCHERS / "mad-remote-bridge.py"), "--selfcheck"], env=env,
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, type(e).__name__
    tail = (p.stdout.strip().splitlines() or p.stderr.strip().splitlines() or [""])[-1]
    return p.returncode == 0, tail


def cmd_ensure(_args) -> int:
    unit = mr.unit_path()
    if not unit.exists():
        print("mad-remote ensure: not installed, nothing to do")
        return 0
    if not is_enabled():
        print("mad-remote ensure: installed but not enabled, left alone")
        return 0
    want = mr.unit_text(LAUNCHERS)
    unit_changed = unit.read_text(encoding="utf-8", errors="replace") != want
    st = helper_status()
    code_changed = st is not None and code_stale(st) is True
    # a unit written earlier, whose restart was refused as busy: the unit file is newer than the helper
    pending = bool(st and st.get("started_at") and int(unit.stat().st_mtime) > st["started_at"])
    if not (unit_changed or code_changed or pending):
        print("mad-remote ensure: up to date")
        return 0
    ok, why = run_selfcheck()
    if not ok:      # a broken pull must never replace a working helper
        print("mad-remote ensure: the new code fails its selfcheck (%s). The running helper was left alone." % why)
        return 1
    if unit_changed:
        write_unit(want)
        systemctl("daemon-reload")
    if st is None:
        rc, _ = systemctl("try-restart", mr.UNIT_NAME)      # only if it is running (or starting) at all
        print("mad-remote ensure: updated, the helper was not answering (try-restart exit %d)" % rc)
        return 0
    try:
        r = ask("restart")
    except Down:
        print("mad-remote ensure: updated; the helper went away by itself")
        return 0
    if r.get("ok"):
        print("mad-remote ensure: updated, the helper restarts now")
        return 0
    code = r.get("error", {}).get("code")
    if code == "busy":
        print("mad-remote ensure: updated, but the helper is busy (a pairing window is open); "
              "the next ES-DE start tries again")
        return 0
    print("mad-remote ensure: the helper refused to restart (%s)" % code)
    return 1


# ---- doctor --------------------------------------------------------------------------------------------------

def port_owner(port):
    """None if nothing listens on the TCP port, else a short description of who does."""
    inodes = set()
    for f in ("net/tcp",):
        try:
            rows = (PROC / f).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            c = row.split()
            if len(c) > 9 and c[3] == "0A" and int(c[1].rsplit(":", 1)[1], 16) == port:
                inodes.add(c[9])
    if not inodes:
        return None
    for fd in PROC.glob("[0-9]*/fd/*"):
        try:
            tgt = os.readlink(fd)
        except OSError:
            continue
        m = re.fullmatch(r"socket:\[(\d+)\]", tgt)
        if m and m.group(1) in inodes:
            pid = fd.parent.parent.name
            try:
                name = (PROC / pid / "comm").read_text().strip()
            except OSError:
                name = "?"
            return "%s (pid %s)" % (name, pid)
    return "a program this user cannot see"


def _can_from_this_shell(what):
    rc, out = run("busctl", "--system", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                  "org.freedesktop.login1.Manager", "Can" + what)
    m = re.search(r'"([a-z]+)"', out)
    return m.group(1) if rc == 0 and m else None


def _mem_sleep():
    try:
        m = re.search(r"\[(\w+)\]", Path(MEM_SLEEP).read_text())
    except OSError:
        return None
    return m.group(1) if m else None


def _mode_text(m):
    return oct(m & 0o777)


def doctor_checks():
    """[(level, name, text)]. Works with the helper down; changes nothing."""
    out = []

    def add(level, name, text):
        out.append((level, name, text))

    unit = mr.unit_path()
    installed = unit.exists()
    st = helper_status()
    # the unit and systemd
    if not installed:
        add(FAIL, "unit file", "not installed (run: mad-remote-ctl.py enable)")
    else:
        same = unit.read_text(encoding="utf-8", errors="replace") == mr.unit_text(LAUNCHERS)
        add(OK if same else WARN, "unit file", "as generated" if same else "differs from the generated text "
            "(run: mad-remote-ctl.py ensure)")
        rc, o = systemctl("is-enabled", mr.UNIT_NAME)
        enabled = rc == 0 and o.strip() == "enabled"
        add(OK if enabled else WARN, "enabled", o.strip() or "no answer from systemctl")
        rc, o = systemctl("is-active", mr.UNIT_NAME)
        active = o.strip() == "active"
        add(OK if active else (FAIL if enabled else WARN), "active", o.strip() or "no answer from systemctl")
    lg = linger_state()
    add(OK if lg == "yes" else WARN, "linger", {"yes": "on", "no": "off: the helper stops when you log out",
                                              None: "cannot tell"}[lg])
    err = mad_remote_logind.gi_error()
    add(FAIL if err else OK, "python-gobject", err or "importable")
    # the helper itself
    if st is None:
        add(FAIL, "local socket", "the helper does not answer")
    else:
        add(OK, "local socket", "answers (pid %s)" % st.get("pid"))
        stale = code_stale(st)
        add(WARN if stale else OK, "code", "STALE: the helper runs older code (run: mad-remote-ctl.py ensure)"
            if stale else ("current" if stale is False else "unknown"))
        if st.get("damaged"):
            add(FAIL, "paired", "keys.json cannot be trusted (damaged): pair again")
        else:
            add(OK, "paired", "yes, from %s" % (st.get("paired_from") or "?") if st.get("paired")
                else "no (run: mad-remote-ctl.py pair)")
        add(OK if st.get("cert_ok") else FAIL, "certificate",
            "matches the pairing" if st.get("cert_ok") else "changed since pairing: pair again")
        if st.get("listen_error"):
            who = port_owner(mr.PORT)
            add(FAIL, "port %d" % mr.PORT, "cannot listen: %s%s" % (st["listen_error"], "; used by %s" % who if who else ""))
        else:
            add(OK, "port %d" % mr.PORT, "listening" if st.get("listening") else "closed (nothing paired, no window)")
        mode = st.get("mode")
        add(OK if mode in ("game", "desktop", "none") else WARN, "mode",
            mode if mode in ("game", "desktop", "none") else "unknown: the login manager did not answer")
        for what, key in (("Suspend", "can_suspend"), ("PowerOff", "can_poweroff")):
            v = st.get(key)
            add(OK if v == "yes" else WARN, "Can" + what, "%s (the helper's own answer)" % (v or "no answer"))
        now = deck_address()[0]
        was = st.get("deck_addr")
        if now and was and now != was:
            add(WARN, "address", "the Deck is at %s, the Remote paired with %s" % (now, was))
    if st is None:
        who = port_owner(mr.PORT)
        add(WARN if who else OK, "port %d" % mr.PORT, "taken by %s" % who if who else "free")
        for what in ("Suspend", "PowerOff"):
            v = _can_from_this_shell(what)
            add(OK if v == "yes" else WARN, "Can" + what, "%s (asked from this shell; over SSH 'challenge' is "
                "normal, the helper's own answer counts)" % (v or "no answer"))
    # the key folder
    try:
        d = mr.config_dir()
    except mr.MadRemoteError as e:
        add(FAIL, "key folder", "wrong place: %s" % e)
        d = None
    if d is not None:
        if not d.exists():
            add(OK if not installed else FAIL, "key folder", "not made yet (enable makes it)")
        else:
            bad = []
            if d.stat().st_uid != os.getuid() or d.stat().st_mode & 0o077:
                bad.append("folder %s" % _mode_text(d.stat().st_mode))
            for name in (mr.KEY_FILE, mr.CERT_FILE, mr.PAIRED_FILE):
                p = d / name
                if p.exists() and (p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077):
                    bad.append("%s %s" % (name, _mode_text(p.stat().st_mode)))
            ident = identity_state(d)
            if ident == "broken":
                add(FAIL, "key folder", "key and certificate are incomplete (run: mad-remote-ctl.py enable)")
            else:
                add(WARN if bad else OK, "key folder", "modes too wide: " + ", ".join(bad) if bad
                    else "%s, owner and modes fine" % d)
    ms = _mem_sleep()
    add(OK if ms == "deep" else WARN, "mem_sleep", ("deep" if ms == "deep" else "%s (must be deep: s2idle "
        "does not suspend properly on this Deck)" % ms) if ms else "cannot read %s" % MEM_SLEEP)
    return out


def _doctor_print(short) -> int:
    checks = doctor_checks()
    worst = max((c[0] for c in checks), default=OK)
    for level, name, text in checks:
        if short and level == OK:
            continue
        print("[%s] %s: %s" % (_TAGS[level], name, text))
    fails, warns = sum(c[0] == FAIL for c in checks), sum(c[0] == WARN for c in checks)
    print("doctor: %s" % ("all fine" if worst == OK else "%d failure(s), %d warning(s)" % (fails, warns)))
    return worst


def cmd_doctor(args) -> int:
    return _doctor_print(args.short)


# ---- main ----------------------------------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(prog="mad-remote-ctl.py", description="Set up and look after the MAD Remote helper.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, help_ in (
            ("enable", cmd_enable, "make key and unit, enable and start"),
            ("pair", cmd_pair, "show a one-time pairing line (terminal only)"),
            ("unpair", cmd_unpair, "forget the paired Remote, close the port"),
            ("disable", cmd_disable, "stop; move unit and keys to ~/Downloads/_TMP"),
            ("restart", cmd_restart, "restart the helper"),
            ("ensure", cmd_ensure, "pick up new code quietly (for ES-DE starts and updates)")):
        sub.add_parser(name, help=help_).set_defaults(fn=fn)
    s = sub.add_parser("status", help="what the helper says about itself")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    d = sub.add_parser("doctor", help="checks; exit 0 fine, 1 warnings, 2 failures")
    d.add_argument("--short", action="store_true", help="only what is not fine")
    d.set_defaults(fn=cmd_doctor)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except mr.MadRemoteError as e:
        print("mad-remote-ctl: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
