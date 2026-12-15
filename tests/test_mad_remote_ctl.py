"""MAD Remote, slice 4: mad-remote-ctl.py (enable, pair, unpair, status, doctor, disable, restart, ensure).

Nothing here touches a real folder, a real service or port 17830. Every test gets its own temporary key folder,
unit folder, runtime folder and _TMP folder (through the MAD_REMOTE_* variables), a STUB `systemctl`, `loginctl`
and `busctl` first on PATH that only write down what they were asked, and, where a helper is needed, the real
Bridge class on loopback with a random port, running in a thread of this process. The ctl refuses to run a
real system tool under the test runner.

Run:  python3 -m unittest tests.test_mad_remote_ctl -v
"""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lib import mad_remote as mr  # noqa: E402

HAVE_OPENSSL = shutil.which("openssl") is not None
T = 5


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ctl = _load("mad_remote_ctl_under_test", ROOT / "mad-remote-ctl.py")
_REAL_SELFCHECK = ctl.run_selfcheck
Helper_ = ctl.Helper
bridge = _load("mad_remote_bridge_under_test_ctl", ROOT / "mad-remote-bridge.py")

_IDENTITY = None


def setUpModule():
    global _IDENTITY
    if HAVE_OPENSSL:
        _IDENTITY = Path(tempfile.mkdtemp(prefix="mad-remote-test-ctl-identity-"))
        mr.create_identity(_IDENTITY)


def tearDownModule():
    if _IDENTITY is not None:
        shutil.rmtree(_IDENTITY, ignore_errors=True)


_SYSTEMCTL = r"""#!/bin/sh
# stub: writes down every call; the state files say what the answers are
echo "$*" >> "$MAD_STUB_STATE/calls.log"
case "$*" in
  *is-enabled*) if [ -e "$MAD_STUB_STATE/enabled" ]; then echo enabled; exit 0; else echo disabled; exit 1; fi ;;
  *is-active*)  if [ -e "$MAD_STUB_STATE/active" ]; then echo active; exit 0; else echo inactive; exit 3; fi ;;
  *"enable --now"*) [ -e "$MAD_STUB_STATE/fail_enable" ] && exit 1; touch "$MAD_STUB_STATE/enabled" "$MAD_STUB_STATE/active"; exit 0 ;;
  *"disable --now"*) [ -e "$MAD_STUB_STATE/fail_disable" ] && exit 1; rm -f "$MAD_STUB_STATE/enabled" "$MAD_STUB_STATE/active"; exit 0 ;;
  *) exit 0 ;;
esac
"""
_LOGINCTL = '#!/bin/sh\necho "$*" >> "$MAD_STUB_STATE/calls.log"\ncat "$MAD_STUB_STATE/linger" 2>/dev/null || echo yes\n'
_BUSCTL = '#!/bin/sh\necho "$*" >> "$MAD_STUB_STATE/calls.log"\necho \'s "yes"\'\n'


class Base(unittest.TestCase):
    """Folders, stub tools and environment for one test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-ctl-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.config, self.run_dir = self.tmp / "config", self.tmp / "run"
        self.units, self.trash = self.tmp / "units", self.tmp / "_TMP"
        self.bin, self.state = self.tmp / "bin", self.tmp / "state"
        for d in (self.bin, self.state):
            d.mkdir()
        for name, text in (("systemctl", _SYSTEMCTL), ("loginctl", _LOGINCTL), ("busctl", _BUSCTL)):
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        env = {"MAD_REMOTE_DIR": str(self.config), "MAD_REMOTE_RUN_DIR": str(self.run_dir),
               "MAD_REMOTE_UNIT_DIR": str(self.units), "MAD_REMOTE_TMP_DIR": str(self.trash),
               "MAD_STUB_STATE": str(self.state), "PATH": "%s:%s" % (self.bin, os.environ["PATH"])}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.unit = self.units / mr.UNIT_NAME
        self.mem = self.tmp / "mem_sleep"
        self.mem.write_text("s2idle [deep]\n")
        for patch in (mock.patch.object(ctl, "MEM_SLEEP", str(self.mem)),
                      mock.patch.object(ctl, "_wait_for_helper", lambda s: False),
                      mock.patch.object(ctl, "run_selfcheck", lambda timeout=60: (True, "selfcheck OK")),
                      mock.patch.object(ctl, "ipv4_candidates", lambda: [("wlan0", "192.168.2.50")]),
                      mock.patch.object(ctl, "default_route_iface", lambda route_file="": "wlan0"),
                      mock.patch.object(ctl, "POLL_S", 0.02)):
            patch.start()
            self.addCleanup(patch.stop)

    # ---- helpers ----
    def calls(self):
        p = self.state / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def systemctl_calls(self):
        return [c for c in self.calls() if c.startswith("--user ")]

    def flag(self, name, on=True):
        (self.state / name).touch() if on else (self.state / name).unlink(missing_ok=True)

    def install_identity(self):
        self.config.mkdir(mode=0o700, exist_ok=True)
        for name in (mr.KEY_FILE, mr.CERT_FILE):
            shutil.copy(_IDENTITY / name, self.config / name)
            (self.config / name).chmod(0o600)

    def install_unit(self, enabled=True, text=None):
        self.units.mkdir(parents=True, exist_ok=True)
        self.unit.write_text(mr.unit_text(ctl.LAUNCHERS) if text is None else text)
        self.flag("enabled", enabled)

    def paired_file(self, token=None):
        token = token or mr.new_token()
        mr.write_secret_file(self.config / mr.PAIRED_FILE, json.dumps(
            {"version": 1, "token_sha256": mr.token_hash(token)}).encode() + b"\n")
        return token

    def out(self, fn, *args, **kw):
        """(exit code, text printed) of one ctl command."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = fn(*args, **kw)
        return rc, buf.getvalue()

    def main(self, *argv):
        return self.out(ctl.main, list(argv))

    def trash_dirs(self):
        return sorted(self.trash.iterdir()) if self.trash.exists() else []


# ---- a real helper in a thread --------------------------------------------------------------------------------

class FakeClock:
    def __init__(self, t=0.0):
        self.t = t

    def now(self):
        return self.t


class Runner:
    """The real Bridge on loopback in its own thread, so that the blocking ctl can talk to it."""

    def __init__(self, state_dir, run_dir, **kw):
        self.kw = dict(state_dir=state_dir, run_dir=run_dir, bind="127.0.0.1", port=0, housekeeping_s=None,
                       login_deadline_s=60)
        self.kw.update(kw)
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(T) or self.error:
            raise RuntimeError("the test helper did not start: %r" % (self.error,))

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.b = bridge.Bridge(**self.kw)
            self.loop.run_until_complete(self.b.start())
        except BaseException as e:      # noqa: B902  (reported to the test)
            self.error = e
            self.ready.set()
            return
        self.ready.set()
        self.loop.run_forever()

    def do(self, fn, *args):
        """Run fn(*args) in the helper's loop and wait for the answer."""
        async def go():
            r = fn(*args)
            return await r if asyncio.iscoroutine(r) else r
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(T)

    @property
    def port(self):
        return self.b.port

    def stop(self):
        if self.loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.b.stop(), self.loop).result(T)
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(T)
        self.loop.close()


class Lan:
    """A blocking client on the LAN listener (loopback)."""

    def __init__(self, port):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self.s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", port), T))
        self.s.settimeout(T)
        self.f = self.s.makefile("rb")
        self.n = 0

    def call(self, method, **params):
        self.n += 1
        self.s.sendall(json.dumps({"id": self.n, "method": method, "params": params}).encode() + b"\n")
        return self.line()

    def line(self):
        try:
            raw = self.f.readline()
        except (OSError, ssl.SSLError):
            return None
        return json.loads(raw) if raw else None

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


class WithHelper(Base):
    def start_helper(self, **kw):
        self.install_identity()
        self.token = self.paired_file() if kw.pop("paired", True) else None
        self.h = Runner(self.config, self.run_dir, **kw)
        self.addCleanup(self.h.stop)
        return self.h

    def login(self):
        c = Lan(self.h.port)
        self.addCleanup(c.close)
        r = c.call("login", proto=1, token=self.token, client="test")
        self.assertTrue(r and r["ok"], r)
        return c


class FakeTty(io.StringIO):
    def isatty(self):
        return True


# ---- enable ----------------------------------------------------------------------------------------------------

@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Enable(Base):
    def test_a_first_enable_makes_the_identity_the_unit_and_calls_systemctl(self):
        rc, text = self.main("enable")
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o700)
        for name in (mr.KEY_FILE, mr.CERT_FILE):
            self.assertEqual(stat.S_IMODE((self.config / name).stat().st_mode), 0o600)
        self.assertEqual(ctl.identity_state(self.config), "ok")
        self.assertEqual(self.unit.read_text(), mr.unit_text(ctl.LAUNCHERS))
        self.assertEqual(stat.S_IMODE(self.unit.stat().st_mode), 0o644)
        sc = self.systemctl_calls()
        self.assertEqual(sc[0], "--user daemon-reload")
        self.assertIn("--user enable --now " + mr.UNIT_NAME, sc)
        self.assertNotIn("--user restart " + mr.UNIT_NAME, sc)       # nothing replaced: no restart needed
        self.assertTrue(all(c.split()[1] in ("daemon-reload", "enable", "is-enabled", "is-active") for c in sc), sc)
        self.assertIn("doctor:", text)
        self.assertEqual(self.trash_dirs(), [])
        self.assertEqual(rc, 1)           # no helper answers in this test: doctor has a failure

    def test_a_second_enable_keeps_the_identity_and_the_pairing(self):
        self.main("enable")
        fp = mr.fingerprint_pem((self.config / mr.CERT_FILE).read_text())
        self.paired_file()
        self.main("enable")
        self.assertEqual(mr.fingerprint_pem((self.config / mr.CERT_FILE).read_text()), fp)
        self.assertTrue((self.config / mr.PAIRED_FILE).exists())
        self.assertEqual(self.trash_dirs(), [])

    def test_only_the_key_exists_the_remains_are_moved_and_a_new_identity_is_made(self):
        self.config.mkdir(mode=0o700)
        shutil.copy(_IDENTITY / mr.KEY_FILE, self.config / mr.KEY_FILE)
        old = (self.config / mr.KEY_FILE).read_bytes()
        rc, text = self.main("enable")
        self.assertEqual(ctl.identity_state(self.config), "ok")
        (d,) = self.trash_dirs()
        self.assertEqual((d / mr.KEY_FILE).read_bytes(), old)             # moved, not deleted
        rec = (d / "RECOVERY.txt").read_text()
        self.assertIn(str(self.config / mr.KEY_FILE), rec)
        self.assertIn(str(d), text)
        self.assertIn("--user restart " + mr.UNIT_NAME, self.systemctl_calls())

    def test_only_the_certificate_exists(self):
        self.config.mkdir(mode=0o700)
        shutil.copy(_IDENTITY / mr.CERT_FILE, self.config / mr.CERT_FILE)
        self.main("enable")
        self.assertEqual(ctl.identity_state(self.config), "ok")
        (d,) = self.trash_dirs()
        self.assertTrue((d / mr.CERT_FILE).exists())

    def test_a_key_and_certificate_that_are_not_a_pair_and_a_pairing_that_is_now_void(self):
        other = Path(tempfile.mkdtemp(prefix="mad-remote-test-other-"))
        self.addCleanup(shutil.rmtree, other, True)
        mr.create_identity(other)
        self.config.mkdir(mode=0o700)
        shutil.copy(_IDENTITY / mr.KEY_FILE, self.config / mr.KEY_FILE)
        shutil.copy(other / mr.CERT_FILE, self.config / mr.CERT_FILE)
        self.assertEqual(ctl.identity_state(self.config), "broken")
        self.paired_file()
        _rc, text = self.main("enable")
        self.assertEqual(ctl.identity_state(self.config), "ok")
        self.assertFalse((self.config / mr.PAIRED_FILE).exists())
        self.assertIn("pair again", text)
        (d,) = self.trash_dirs()
        self.assertTrue((d / mr.PAIRED_FILE).exists())
        self.assertTrue((d / "RECOVERY.txt").exists())

    def test_empty_files_after_a_power_cut(self):
        self.config.mkdir(mode=0o700)
        for name in (mr.KEY_FILE, mr.CERT_FILE):
            (self.config / name).write_bytes(b"")
        self.main("enable")
        self.assertEqual(ctl.identity_state(self.config), "ok")
        (d,) = self.trash_dirs()
        self.assertTrue((d / mr.KEY_FILE).exists() and (d / mr.CERT_FILE).exists())

    def test_old_scratch_folders_of_a_cut_off_creation_are_moved_not_deleted(self):
        self.install_identity()
        scratch = self.config / ".new-abc123"
        scratch.mkdir()
        (scratch / "k").write_text("PRIVATE")
        old = time.time() - 3600
        os.utime(scratch, (old, old))
        fresh = self.config / ".new-fresh"
        fresh.mkdir()
        self.main("enable")
        self.assertFalse(scratch.exists())
        self.assertTrue(fresh.exists())                                   # maybe in use right now
        (d,) = self.trash_dirs()
        self.assertEqual((d / ".new-abc123" / "k").read_text(), "PRIVATE")

    def test_a_failing_systemctl_is_reported_and_stops_there(self):
        self.flag("fail_enable")
        rc, text = self.main("enable")
        self.assertEqual(rc, 1)
        self.assertIn("failed", text)

    def test_linger_off_is_a_warning_and_never_changed(self):
        (self.state / "linger").write_text("no\n")
        _rc, text = self.main("enable")
        self.assertIn("linger is off", text)
        self.assertFalse([c for c in self.calls() if "enable-linger" in c or "disable-linger" in c])

    def test_the_unit_that_was_replaced_is_kept(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        self.main("enable")
        self.assertEqual(self.unit.read_text(), mr.unit_text(ctl.LAUNCHERS))
        (d,) = self.trash_dirs()
        self.assertEqual((d / mr.UNIT_NAME).read_text(), "[Unit]\nDescription=old\n")


# ---- disable ---------------------------------------------------------------------------------------------------

@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Disable(Base):
    def test_disable_moves_the_unit_and_the_whole_key_folder_and_deletes_nothing(self):
        self.install_identity()
        self.paired_file()
        self.install_unit()
        key_bytes = (self.config / mr.KEY_FILE).read_bytes()
        keys_bytes = (self.config / mr.PAIRED_FILE).read_bytes()
        unit_text = self.unit.read_text()
        rc, text = self.main("disable")
        self.assertEqual(rc, 0)
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.config.exists())
        (d,) = self.trash_dirs()
        self.assertRegex(d.name, r"^_TMP_mad-remote-off-\d{8}-\d{6}$")
        self.assertEqual((d / self.config.name / mr.KEY_FILE).read_bytes(), key_bytes)
        self.assertEqual((d / self.config.name / mr.PAIRED_FILE).read_bytes(), keys_bytes)
        self.assertEqual((d / mr.UNIT_NAME).read_text(), unit_text)
        rec = (d / "RECOVERY.txt").read_text()
        self.assertIn(str(self.unit), rec)
        self.assertIn(str(self.config), rec)
        self.assertIn(str(d), text)
        sc = self.systemctl_calls()
        self.assertEqual(sc[0], "--user disable --now " + mr.UNIT_NAME)     # stopped BEFORE anything moves
        self.assertEqual(sc[-1], "--user daemon-reload")

    def test_a_systemctl_that_fails_moves_nothing(self):
        self.install_identity()
        self.install_unit()
        self.flag("fail_disable")
        rc, _text = self.main("disable")
        self.assertEqual(rc, 1)
        self.assertTrue(self.unit.exists() and (self.config / mr.KEY_FILE).exists())
        self.assertEqual(self.trash_dirs(), [])

    def test_nothing_installed_nothing_to_do(self):
        rc, text = self.main("disable")
        self.assertEqual(rc, 0)
        self.assertIn("Nothing is installed", text)
        self.assertEqual(self.calls(), [])

    def test_keys_without_a_unit_are_still_moved_without_asking_systemd_to_stop_anything(self):
        self.install_identity()
        self.main("disable")
        self.assertFalse(self.config.exists())
        self.assertFalse([c for c in self.systemctl_calls() if "disable" in c])

    def test_disable_never_deletes(self):
        text = (ROOT / "mad-remote-ctl.py").read_text()
        for needle in ("os.remove", "os.unlink(p", "rmtree", "shutil.rmtree", ".unlink(" ):
            for line in text.splitlines():
                if needle in line and "missing_ok" not in line:
                    self.fail("ctl deletes with %r: %s" % (needle, line.strip()))


# ---- the commands that talk to a real helper -----------------------------------------------------------------------

@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Status(WithHelper):
    def test_status_text_and_json(self):
        self.start_helper()
        rc, text = self.main("status")
        self.assertEqual(rc, 0)
        for word in ("MAD Remote helper", "mode: unknown", "paired: yes", "port: listening on %d" % self.h.port,
                     "code: current", "CanSuspend no answer"):
            self.assertIn(word, text)
        rc, text = self.main("status", "--json")
        data = json.loads(text)
        self.assertEqual((rc, data["running"], data["code_stale"], data["status"]["paired"]), (0, True, False, True))
        self.assertEqual(data["status"]["code_hash"], mr.code_hash(ctl.LAUNCHERS))

    def test_status_says_code_stale_when_the_files_changed(self):
        self.start_helper()
        with mock.patch.object(mr, "code_hash", return_value="0" * 16):
            _rc, text = self.main("status")
            _rc, js = self.main("status", "--json")
        self.assertIn("STALE", text)
        self.assertIs(json.loads(js)["code_stale"], True)

    def test_status_with_the_helper_down(self):
        rc, text = self.main("status")
        self.assertEqual(rc, 1)
        self.assertIn("not running", text)
        rc, text = self.main("status", "--json")
        self.assertEqual((rc, json.loads(text)["running"]), (1, False))

    def test_the_helpers_own_mode_and_answers_are_shown(self):
        class Lg:
            def mode(self):
                return "game"

            def can(self, what):
                return "yes" if what == "Suspend" else "challenge"

        self.start_helper(logind=Lg())
        _rc, text = self.main("status")
        self.assertIn("mode: game", text)
        self.assertIn("CanSuspend yes, CanPowerOff challenge", text)


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Unpair(WithHelper):
    def test_unpair_moves_keys_json_and_the_helper_acts_at_once(self):
        self.start_helper()
        c = self.login()
        self.assertTrue(c.call("ping")["ok"])
        before = (self.config / mr.PAIRED_FILE).read_bytes()
        rc, text = self.main("unpair")
        self.assertEqual(rc, 0)
        (d,) = self.trash_dirs()
        self.assertEqual((d / mr.PAIRED_FILE).read_bytes(), before)
        self.assertIn("RECOVERY", " ".join(p.name for p in d.iterdir()))
        self.assertFalse((self.config / mr.PAIRED_FILE).exists())
        self.assertIn("closed the port", text)
        bye = c.line()                       # no polling needed: the refresh did it
        self.assertEqual((bye["event"], bye["data"]["reason"]), ("bye", "unpaired"))
        self.assertIsNone(self.h.b._lan)
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", self.h.port), 1)

    def test_unpair_when_nothing_is_paired(self):
        self.start_helper(paired=False)
        rc, text = self.main("unpair")
        self.assertEqual(rc, 0)
        self.assertIn("Nothing was paired", text)
        self.assertEqual(self.trash_dirs(), [])

    def test_unpair_with_the_helper_down_still_moves_the_file(self):
        self.install_identity()
        self.paired_file()
        rc, text = self.main("unpair")
        self.assertEqual(rc, 0)
        self.assertIn("not running", text)
        self.assertEqual(len(self.trash_dirs()), 1)


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Pair(WithHelper):
    def pair_in_a_thread(self):
        """ctl pair on a terminal that is not one, in a thread. Returns (thread, output buffer, result list)."""
        buf, res = FakeTty(), []

        def go():
            with contextlib.redirect_stdout(buf):
                res.append(ctl.main(["pair"]))

        t = threading.Thread(target=go, daemon=True)
        t.start()
        self.addCleanup(t.join, T)
        return t, buf, res

    def wait_for_line(self, buf):
        end = time.monotonic() + T
        while time.monotonic() < end:
            for line in buf.getvalue().splitlines():
                if line.startswith("MADR1:"):
                    return mr.parse_pairing_line(line)
            time.sleep(0.01)
        self.fail("no pairing line was printed: " + buf.getvalue())

    def lan_pair(self, line, token=None):
        c = Lan(self.h.port)
        token = token or mr.new_token()
        r = c.call("pair", code=line.code, token_sha256=mr.token_hash(token))
        c.close()
        return r

    def test_it_refuses_to_print_into_a_pipe_and_opens_no_window(self):
        self.start_helper(paired=False)
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            rc = ctl.main(["pair"])
        self.assertEqual(rc, 2)
        self.assertEqual(buf.getvalue(), "")
        self.assertIn("terminal", err.getvalue())
        self.assertIsNone(self.h.do(lambda: self.h.b.local_call("status"))["status"]["window"])
        self.assertTrue(self.h.b.win is None)

    def test_it_refuses_a_file_too(self):
        self.start_helper(paired=False)
        with tempfile.TemporaryFile("w+") as f, contextlib.redirect_stdout(f):
            self.assertEqual(ctl.main(["pair"]), 2)
            f.seek(0)
            self.assertNotIn("MADR1", f.read())

    def test_a_good_pairing_prints_the_line_and_ends_with_paired_from(self):
        self.start_helper(paired=False)
        t, buf, res = self.pair_in_a_thread()
        line = self.wait_for_line(buf)
        self.assertEqual((line.host, line.port), ("192.168.2.50", self.h.port))
        self.assertEqual(line.fp, self.h.b.fp)
        # the helper does not hear the Remote from that address on loopback: connect to the real port instead
        r = self.lan_pair(line)
        self.assertTrue(r["ok"], r)
        t.join(T)
        self.assertEqual(res, [0])
        self.assertIn("paired from 127.0.0.1", buf.getvalue())
        self.assertTrue((self.config / mr.PAIRED_FILE).exists())

    def test_success_is_the_window_being_used_not_the_file_alone(self):
        """An old keys.json with paired_from must not end the wait."""
        self.start_helper()
        mr.write_secret_file(self.config / mr.PAIRED_FILE, json.dumps(
            {"version": 1, "token_sha256": mr.token_hash(mr.new_token()), "paired_from": "10.9.9.9"}).encode() + b"\n")
        t, buf, res = self.pair_in_a_thread()
        self.wait_for_line(buf)
        time.sleep(0.3)
        self.assertTrue(t.is_alive(), "ended without a pairing: " + buf.getvalue())
        self.assertNotIn("paired from", buf.getvalue())
        self.h.do(self.h.b.local_call, "pair_close")
        t.join(T)
        self.assertIn("expired", buf.getvalue())

    def test_a_window_that_ends_unused_prints_expired(self):
        clock = FakeClock()
        self.start_helper(paired=False, clock=clock)
        t, buf, res = self.pair_in_a_thread()
        self.wait_for_line(buf)
        clock.t += mr.PAIR_WINDOW_S + 1
        t.join(T)
        self.assertEqual(res, [1])
        self.assertTrue(buf.getvalue().rstrip().endswith("expired"))

    def test_ctrl_c_closes_the_window(self):
        self.start_helper(paired=False)
        real_sleep = time.sleep
        n = []

        def sleep(s):
            n.append(1)
            if len(n) == 3:
                raise KeyboardInterrupt
            real_sleep(s)

        buf = FakeTty()
        with contextlib.redirect_stdout(buf), mock.patch.object(ctl.time, "sleep", sleep):
            rc = ctl.main(["pair"])
        self.assertEqual(rc, 130)
        self.assertIn("closed", buf.getvalue())
        self.assertTrue(self.h.b.win is None)
        self.assertIsNone(self.h.b._lan)                                  # nothing paired: the port is shut again

    def test_the_helper_is_pinged_at_least_every_20_seconds(self):
        self.start_helper(paired=False)
        seen = []
        real = ctl.Helper.call

        def spy(self_, method, **params):
            seen.append(method)
            return real(self_, method, **params)

        with mock.patch.object(ctl.Helper, "call", spy), mock.patch.object(ctl, "PING_S", 0.0):
            t, buf, res = self.pair_in_a_thread()
            self.wait_for_line(buf)
            time.sleep(0.2)
            self.h.do(self.h.b.local_call, "pair_close")
            t.join(T)
        self.assertIn("ping", seen)
        self.assertLessEqual(ctl.PING_S, 20)

    def test_a_port_that_cannot_be_opened_prints_the_helpers_message(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        self.addCleanup(busy.close)
        self.start_helper(paired=False, port=busy.getsockname()[1])
        buf = FakeTty()
        with contextlib.redirect_stdout(buf):
            rc = ctl.main(["pair"])
        self.assertEqual(rc, 1)
        self.assertIn("cannot be opened", buf.getvalue())
        self.assertNotIn("MADR1", buf.getvalue())

    def test_several_addresses_the_default_route_one_is_used_and_the_rest_named(self):
        self.start_helper(paired=False)
        cands = [("enp1", "10.1.1.7"), ("wlan0", "192.168.2.50"), ("docker0", "172.17.0.1")]
        with mock.patch.object(ctl, "ipv4_candidates", lambda: cands), \
                mock.patch.object(ctl, "default_route_iface", lambda route_file="": "wlan0"):
            t, buf, res = self.pair_in_a_thread()
            line = self.wait_for_line(buf)
            self.h.do(self.h.b.local_call, "pair_close")
            t.join(T)
        self.assertEqual(line.host, "192.168.2.50")
        for a in ("10.1.1.7", "172.17.0.1"):
            self.assertIn(a, buf.getvalue().split("MADR1")[0])

    def test_no_address_at_all_closes_the_window_again(self):
        self.start_helper(paired=False)
        buf = FakeTty()
        with contextlib.redirect_stdout(buf), mock.patch.object(ctl, "ipv4_candidates", lambda: []):
            rc = ctl.main(["pair"])
        self.assertEqual(rc, 1)
        self.assertNotIn("MADR1", buf.getvalue())
        self.assertTrue(self.h.b.win is None)

    def test_helper_down(self):
        buf, err = FakeTty(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            self.assertEqual(ctl.main(["pair"]), 1)
        self.assertIn("not running", err.getvalue())


class Addresses(unittest.TestCase):
    def test_default_route_is_the_lowest_metric_of_the_up_routes(self):
        d = Path(tempfile.mkdtemp(prefix="mad-remote-test-route-"))
        self.addCleanup(shutil.rmtree, d, True)
        f = d / "route"
        f.write_text(
            "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n"
            "wlan0\t00000000\t0102A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
            "enp1\t00000000\t0101010A\t0003\t0\t0\t100\t00000000\t0\t0\t0\n"
            "down0\t00000000\t0101010A\t0002\t0\t0\t1\t00000000\t0\t0\t0\n"
            "wlan0\t0002A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n")
        self.assertEqual(ctl.default_route_iface(str(f)), "enp1")
        f.write_text("Iface\tDestination\n")
        self.assertIsNone(ctl.default_route_iface(str(f)))
        self.assertIsNone(ctl.default_route_iface(str(d / "missing")))

    def test_the_real_functions_do_not_crash_here(self):
        for name, a in ctl.ipv4_candidates():
            self.assertNotEqual(name, "lo")
            socket.inet_aton(a)
        ctl.deck_address()


# ---- doctor ----------------------------------------------------------------------------------------------------

@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Doctor(WithHelper):
    def checks(self):
        return {name: (level, text) for level, name, text in ctl.doctor_checks()}

    def test_with_nothing_installed_it_works_and_exits_2(self):
        rc, text = self.main("doctor")
        self.assertEqual(rc, 2)
        self.assertIn("[FAIL] unit file: not installed", text)
        self.assertIn("[FAIL] local socket: the helper does not answer", text)
        self.assertEqual(self.systemctl_calls(), [])           # an uninstalled unit is not even asked about
        self.assertFalse(self.config.exists() or self.units.exists() or self.run_dir.exists())   # looks only

    def test_the_cans_asked_directly_are_labelled_when_the_helper_is_down(self):
        c = self.checks()
        self.assertIn("asked from this shell", c["CanSuspend"][1])
        self.assertEqual(c["CanSuspend"][0], ctl.OK)

    def test_all_fine_with_a_helper_that_answers(self):
        class Lg:
            def mode(self):
                return "game"

            def can(self, what):
                return "yes"

        self.install_unit()
        self.flag("active")
        self.start_helper(logind=Lg())
        with mock.patch.object(ctl.mad_remote_logind, "gi_error", lambda: None):
            rc, text = self.main("doctor")
        self.assertEqual(rc, 0, text)
        self.assertIn("doctor: all fine", text)
        self.assertIn("the helper's own answer", text)
        self.assertNotIn("asked from this shell", text)

    def test_short_shows_only_what_is_not_fine(self):
        rc, text = self.main("doctor", "--short")
        self.assertEqual(rc, 2)
        self.assertNotIn("[ok  ]", text)
        self.assertIn("[FAIL] unit file", text)

    def test_a_unit_that_differs_is_a_warning(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        self.flag("active")
        c = self.checks()
        self.assertEqual(c["unit file"][0], ctl.WARN)
        self.assertEqual(c["enabled"][0], ctl.OK)

    def test_disabled_and_inactive(self):
        self.install_unit(enabled=False)
        c = self.checks()
        self.assertEqual((c["enabled"][0], c["active"][0]), (ctl.WARN, ctl.WARN))
        self.install_unit(enabled=True)
        self.assertEqual(self.checks()["active"][0], ctl.FAIL)       # enabled but not running

    def test_linger_off_and_unknown(self):
        (self.state / "linger").write_text("no\n")
        self.assertEqual(self.checks()["linger"][0], ctl.WARN)
        (self.bin / "loginctl").unlink()
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            self.assertEqual(self.checks()["linger"], (ctl.WARN, "cannot tell"))

    def test_gobject_missing_is_a_failure_that_names_it(self):
        with mock.patch.object(ctl.mad_remote_logind, "gi_error", lambda: "python-gobject (module gi) is missing"):
            self.assertEqual(self.checks()["python-gobject"], (ctl.FAIL, "python-gobject (module gi) is missing"))

    def test_mem_sleep(self):
        self.assertEqual(self.checks()["mem_sleep"][0], ctl.OK)
        self.mem.write_text("[s2idle] deep\n")
        self.assertEqual(self.checks()["mem_sleep"][0], ctl.WARN)
        self.mem.unlink()
        self.assertEqual(self.checks()["mem_sleep"][0], ctl.WARN)

    def test_key_folder_modes_and_place(self):
        self.install_identity()
        self.assertEqual(self.checks()["key folder"][0], ctl.OK)
        (self.config / mr.KEY_FILE).chmod(0o644)
        c = self.checks()["key folder"]
        self.assertEqual(c[0], ctl.WARN)
        self.assertIn(mr.KEY_FILE, c[1])
        (self.config / mr.KEY_FILE).chmod(0o600)
        self.config.chmod(0o755)
        self.assertEqual(self.checks()["key folder"][0], ctl.WARN)
        (self.config / mr.CERT_FILE).unlink()
        self.assertEqual(self.checks()["key folder"][0], ctl.FAIL)       # a half-made identity
        with mock.patch.dict(os.environ, {"MAD_REMOTE_DIR": str(ROOT / "keys")}):
            self.assertEqual(self.checks()["key folder"][0], ctl.FAIL)    # inside a backed-up folder

    def test_a_missing_key_folder_is_fine_before_enable_and_a_failure_after(self):
        self.assertEqual(self.checks()["key folder"][0], ctl.OK)
        self.install_unit()
        self.assertEqual(self.checks()["key folder"][0], ctl.FAIL)

    def test_the_port_taken_by_another_program_is_named(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        self.addCleanup(busy.close)
        with mock.patch.object(mr, "PORT", busy.getsockname()[1]):
            level, text = self.checks()["port %d" % busy.getsockname()[1]]
        self.assertEqual(level, ctl.WARN)
        self.assertIn("pid %d" % os.getpid(), text)

    def test_the_helper_that_cannot_listen_is_a_failure_with_the_reason(self):
        busy = socket.socket()
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        self.addCleanup(busy.close)
        port = busy.getsockname()[1]
        self.start_helper(port=port)
        with mock.patch.object(mr, "PORT", port):
            level, text = self.checks()["port %d" % port]
        self.assertEqual(level, ctl.FAIL)
        self.assertIn("EADDRINUSE", text)

    def test_certificate_and_paired_and_damaged(self):
        self.start_helper(paired=False)
        c = self.checks()
        self.assertIn("pair", c["paired"][1])
        self.assertEqual(c["certificate"][0], ctl.OK)
        self.h.do(self.h.b.local_call, "pair_open")
        # the stored record says another certificate: the Remote can never connect again
        mr.write_secret_file(self.config / mr.PAIRED_FILE, json.dumps(
            {"version": 1, "token_sha256": mr.token_hash(mr.new_token()), "cert_fp": "A" * 43}).encode() + b"\n")
        c = self.checks()
        self.assertEqual(c["certificate"][0], ctl.FAIL)
        (self.config / mr.PAIRED_FILE).write_text("{not json")
        (self.config / mr.PAIRED_FILE).chmod(0o600)
        self.assertEqual(self.checks()["paired"][0], ctl.FAIL)

    def test_an_address_that_moved_since_the_pairing_is_a_warning(self):
        self.start_helper()
        mr.write_secret_file(self.config / mr.PAIRED_FILE, json.dumps(
            {"version": 1, "token_sha256": mr.token_hash(mr.new_token()), "deck_addr": "192.168.2.99"}).encode() + b"\n")
        c = self.checks()
        self.assertEqual(c["address"][0], ctl.WARN)
        self.assertIn("192.168.2.99", c["address"][1])

    def test_stale_code_is_a_warning(self):
        self.start_helper()
        with mock.patch.object(mr, "code_hash", return_value="f" * 16):
            self.assertEqual(self.checks()["code"][0], ctl.WARN)

    def test_a_login_manager_that_does_not_answer(self):
        self.start_helper()
        c = self.checks()
        self.assertEqual((c["mode"][0], c["CanSuspend"][0]), (ctl.WARN, ctl.WARN))

    def test_nothing_the_doctor_runs_changes_anything(self):
        self.install_unit()
        self.install_identity()
        self.main("doctor")
        self.assertTrue(all(c.split()[1] in ("is-enabled", "is-active") or c.startswith(("show-user", "--system"))
                            for c in self.calls()), self.calls())


# ---- restart ---------------------------------------------------------------------------------------------------

class Restart(Base):
    def test_restart(self):
        self.install_unit()
        rc, _t = self.main("restart")
        self.assertEqual(rc, 0)
        self.assertEqual(self.systemctl_calls(), ["--user restart " + mr.UNIT_NAME])

    def test_not_installed(self):
        rc, _t = self.main("restart")
        self.assertEqual(rc, 1)
        self.assertEqual(self.calls(), [])


# ---- ensure ----------------------------------------------------------------------------------------------------

@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class Ensure(WithHelper):
    def ensure(self):
        return self.main("ensure")

    def quits(self):
        """Make the helper's `restart` observable and instant."""
        done = threading.Event()
        self.h.b.quit = done.set
        return done

    def test_no_unit_file_does_nothing_at_all(self):
        rc, text = self.ensure()
        self.assertEqual((rc, self.calls(), self.units.exists(), self.config.exists()), (0, [], False, False))
        self.assertIn("nothing to do", text)

    def test_an_unit_that_is_not_enabled_is_left_alone(self):
        self.install_unit(enabled=False, text="[Unit]\nDescription=old\n")
        selfchecks = []
        with mock.patch.object(ctl, "run_selfcheck", lambda timeout=60: selfchecks.append(1) or (True, "")):
            rc, text = self.ensure()
        self.assertEqual(rc, 0)
        self.assertEqual(self.unit.read_text(), "[Unit]\nDescription=old\n")
        self.assertEqual(self.systemctl_calls(), ["--user is-enabled " + mr.UNIT_NAME])
        self.assertEqual((selfchecks, self.config.exists(), self.trash_dirs()), ([], False, []))
        self.assertIn("not enabled", text)

    def test_it_never_makes_keys_and_never_enables(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        self.ensure()
        self.assertFalse(self.config.exists())
        self.assertFalse([c for c in self.systemctl_calls() if " enable" in c or "disable" in c])

    def test_everything_current_changes_nothing(self):
        self.install_unit()
        self.start_helper()
        done = self.quits()
        _rc, text = self.ensure()
        self.assertIn("up to date", text)
        self.assertFalse(done.wait(0.4))
        self.assertEqual(self.systemctl_calls(), ["--user is-enabled " + mr.UNIT_NAME])

    def test_new_code_restarts_the_helper_when_nobody_is_pairing(self):
        self.install_unit()
        self.start_helper()
        done = self.quits()
        with mock.patch.object(mr, "code_hash", return_value="0" * 16):
            rc, text = self.ensure()
        self.assertEqual(rc, 0)
        self.assertTrue(done.wait(T), "the helper was not asked to restart: " + text)
        self.assertEqual(self.unit.read_text(), mr.unit_text(ctl.LAUNCHERS))      # unchanged: nothing to write

    def test_never_during_an_unused_pairing_window(self):
        self.install_unit()
        self.start_helper(paired=False)
        self.h.do(self.h.b.local_call, "pair_open")
        done = self.quits()
        with mock.patch.object(mr, "code_hash", return_value="0" * 16):
            rc, text = self.ensure()
        self.assertEqual(rc, 0)
        self.assertIn("busy", text)
        self.assertFalse(done.wait(0.5), "restarted in the middle of a pairing")

    def test_a_used_window_does_not_block_it(self):
        self.install_unit()
        self.start_helper(paired=False)
        info = self.h.do(self.h.b.local_call, "pair_open")
        c = Lan(self.h.port)
        r = c.call("pair", code=info["code"], token_sha256=mr.token_hash(mr.new_token()))
        c.close()
        self.assertTrue(r["ok"])
        done = self.quits()
        with mock.patch.object(mr, "code_hash", return_value="0" * 16):
            self.ensure()
        self.assertTrue(done.wait(T))

    def test_wrong_codes_from_a_stranger_do_not_change_the_busy_rule(self):
        self.install_unit()
        self.start_helper(paired=False)
        info = self.h.do(self.h.b.local_call, "pair_open")
        for _ in range(mr.PAIR_MAX_WRONG):
            c = Lan(self.h.port)
            c.call("pair", code=mr.new_code(), token_sha256=mr.token_hash(mr.new_token()))
            c.close()
        self.assertTrue(self.h.b.pairing_busy())
        done = self.quits()
        with mock.patch.object(mr, "code_hash", return_value="0" * 16):
            _rc, text = self.ensure()
        self.assertIn("busy", text)
        self.assertFalse(done.wait(0.4))
        self.assertTrue(info["code"])

    def test_a_failing_selfcheck_touches_nothing(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        self.start_helper()
        done = self.quits()
        with mock.patch.object(ctl, "run_selfcheck", lambda timeout=60: (False, "selfcheck FAILED: tick works once")), \
                mock.patch.object(mr, "code_hash", return_value="0" * 16):
            rc, text = self.ensure()
        self.assertEqual(rc, 1)
        self.assertIn("selfcheck", text)
        self.assertEqual(self.unit.read_text(), "[Unit]\nDescription=old\n")
        self.assertFalse(done.wait(0.4))
        self.assertEqual(self.trash_dirs(), [])
        self.assertEqual(self.systemctl_calls(), ["--user is-enabled " + mr.UNIT_NAME])     # no reload, no restart

    def test_the_real_selfcheck_of_a_broken_pull_blocks_the_replacement(self):
        fake = self.tmp / "launchers"
        fake.mkdir()
        (fake / "mad-remote-bridge.py").write_text("import sys\nprint('selfcheck FAILED: broken')\nsys.exit(1)\n")
        self.install_unit(text="[Unit]\nDescription=old\n")
        with mock.patch.object(ctl, "LAUNCHERS", fake), mock.patch.object(ctl, "PYTHON", sys.executable), \
                mock.patch.object(ctl, "run_selfcheck", _real_selfcheck):
            rc, text = self.ensure()
        self.assertEqual(rc, 1)
        self.assertIn("selfcheck FAILED: broken", text)
        self.assertEqual(self.unit.read_text(), "[Unit]\nDescription=old\n")

    def test_the_real_selfcheck_of_this_code_passes_and_its_environment_is_cleaned(self):
        seen = {}
        real_run = subprocess.run

        def spy(cmd, **kw):
            seen["env"] = kw["env"]
            return real_run(cmd, **kw)

        with mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/steam/runtime", "LD_PRELOAD": "x.so"}), \
                mock.patch.object(ctl, "PYTHON", sys.executable), mock.patch.object(ctl.subprocess, "run", spy):
            ok, why = _real_selfcheck()
        self.assertTrue(ok, why)
        self.assertIn("selfcheck OK", why)
        self.assertNotIn("LD_LIBRARY_PATH", seen["env"])
        self.assertNotIn("LD_PRELOAD", seen["env"])

    def test_an_outdated_unit_is_rewritten_reloaded_and_the_helper_restarted(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        self.start_helper()
        done = self.quits()
        rc, _t = self.ensure()
        self.assertEqual(rc, 0)
        self.assertEqual(self.unit.read_text(), mr.unit_text(ctl.LAUNCHERS))
        self.assertEqual(self.systemctl_calls(), ["--user is-enabled " + mr.UNIT_NAME, "--user daemon-reload"])
        self.assertTrue(done.wait(T))
        (d,) = self.trash_dirs()
        self.assertEqual((d / mr.UNIT_NAME).read_text(), "[Unit]\nDescription=old\n")

    def test_a_unit_written_while_the_helper_was_busy_is_picked_up_next_time(self):
        self.install_unit()
        self.start_helper()
        later = int(time.time()) + 100
        os.utime(self.unit, (later, later))                    # newer than the helper's start
        done = self.quits()
        rc, text = self.ensure()
        self.assertEqual(rc, 0)
        self.assertTrue(done.wait(T), text)

    def test_with_the_helper_down_a_changed_unit_gets_try_restart_never_restart(self):
        self.install_unit(text="[Unit]\nDescription=old\n")
        rc, _t = self.ensure()
        self.assertEqual(rc, 0)
        sc = self.systemctl_calls()
        self.assertIn("--user try-restart " + mr.UNIT_NAME, sc)
        self.assertNotIn("--user restart " + mr.UNIT_NAME, sc)
        self.assertNotIn("--user start " + mr.UNIT_NAME, sc)

    def test_the_selfcheck_runs_before_the_unit_is_written(self):
        order = []
        self.install_unit(text="[Unit]\nDescription=old\n")
        real_write = ctl.write_unit
        with mock.patch.object(ctl, "run_selfcheck", lambda timeout=60: order.append("selfcheck") or (True, "")), \
                mock.patch.object(ctl, "write_unit", lambda t: order.append("write") or real_write(t)):
            self.ensure()
        self.assertEqual(order, ["selfcheck", "write"])


def _real_selfcheck(timeout=60):
    """ctl.run_selfcheck itself (the setUp of Base replaces it with a stub)."""
    return _REAL_SELFCHECK(timeout)




# ---- the unit and the drift check --------------------------------------------------------------------------------

class UnitFile(unittest.TestCase):
    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd-analyze missing")
    def test_the_generated_unit_passes_systemd_analyze_verify(self):
        v = subprocess.run(["systemd-analyze", "--version"], capture_output=True, text=True, timeout=30)
        m = re.search(r"systemd (\d+)", v.stdout)
        if not m or int(m.group(1)) < 254:      # RestartSteps and RestartMaxDelaySec came with systemd 254;
            self.skipTest("systemd older than 254")   # the Deck has 261, GitHub's ubuntu-22.04 runner 249
        d = Path(tempfile.mkdtemp(prefix="mad-remote-test-verify-"))
        self.addCleanup(shutil.rmtree, d, True)
        unit = d / mr.UNIT_NAME
        unit.write_text(mr.unit_text(ROOT))
        r = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True,
                           timeout=60, stdin=subprocess.DEVNULL)
        problems = [ln for ln in (r.stdout + r.stderr).splitlines() if "mad-remote" in ln or "Unknown" in ln]
        self.assertEqual((r.returncode, problems), (0, []), r.stdout + r.stderr)


class DriftCheck(unittest.TestCase):
    """The line in mad-drift-check.sh that starts `ensure` away from ES-DE."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-drift-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / "Emulation" / "tools" / "launchers").mkdir(parents=True)
        (self.home / "Emulation" / "tools" / "launchers" / "mad-remote-ctl.py").write_text("# stub\n")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "systemd-run").write_text('#!/bin/sh\necho "$*" >> "%s"\n' % (self.tmp / "runs.log"))
        (self.bin / "systemd-run").chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("MAD_", "XDG_CONFIG"))}
        self.env.update(HOME=str(self.home), PATH="%s:%s" % (self.bin, os.environ["PATH"]),
                        MAD_EMUDECK_TEMPLATES=str(self.tmp / "none"))

    def run_script(self):
        return subprocess.run(["bash", str(ROOT / "mad-drift-check.sh")], env=self.env, capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)

    def runs(self):
        p = self.tmp / "runs.log"
        return p.read_text().splitlines() if p.exists() else []

    def test_without_a_unit_file_nothing_is_started(self):
        r = self.run_script()
        self.assertEqual((r.returncode, self.runs()), (0, []))

    def test_with_a_unit_file_ensure_is_started_as_a_detached_user_unit(self):
        unit = self.home / ".config" / "systemd" / "user"
        unit.mkdir(parents=True)
        (unit / mr.UNIT_NAME).write_text("x")
        r = self.run_script()
        self.assertEqual(r.returncode, 0)
        (line,) = self.runs()
        for part in ("--user", "--collect", "--no-block", "--unit=mad-remote-ensure", "mad-remote-ctl.py ensure"):
            self.assertIn(part, line)

    def test_a_failing_systemd_run_never_fails_the_script(self):
        unit = self.home / ".config" / "systemd" / "user"
        unit.mkdir(parents=True)
        (unit / mr.UNIT_NAME).write_text("x")
        (self.bin / "systemd-run").write_text("#!/bin/sh\nexit 1\n")
        self.assertEqual(self.run_script().returncode, 0)


class NewFiles(unittest.TestCase):
    FILES = (ROOT / "mad-remote-ctl.py", Path(__file__))

    def test_no_dashes_or_arrows(self):
        for p in self.FILES + (ROOT / "mad-drift-check.sh", ROOT / "deck-docs" / "mad-remote-protocol.md"):
            text = p.read_text(encoding="utf-8")
            for ch in map(chr, (0x2014, 0x2013, 0x2192, 0x2190, 0x21D2)):
                self.assertNotIn(ch, text, "%s has U+%04X" % (p.name, ord(ch)))

    def test_standard_library_only(self):
        import ast
        for n in ast.walk(ast.parse((ROOT / "mad-remote-ctl.py").read_text(), feature_version=(3, 11))):
            if isinstance(n, ast.Import):
                for a in n.names:
                    self.assertIn(a.name.split(".")[0], sys.stdlib_module_names, a.name)
            elif isinstance(n, ast.ImportFrom) and not n.level:
                self.assertIn(n.module.split(".")[0], sys.stdlib_module_names | {"lib"}, n.module)

    def test_the_test_runner_cannot_run_a_real_system_tool(self):
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            if shutil.which("true"):
                with self.assertRaises(RuntimeError):
                    ctl.run("true")

    def test_the_code_hash_follows_the_files(self):
        d = Path(tempfile.mkdtemp(prefix="mad-remote-test-hash-"))
        self.addCleanup(shutil.rmtree, d, True)
        (d / "lib").mkdir()
        h0 = mr.code_hash(d)
        (d / "mad-remote-bridge.py").write_text("a")
        h1 = mr.code_hash(d)
        (d / "mad-remote-bridge.py").write_text("b")
        self.assertEqual(len({h0, h1, mr.code_hash(d)}), 3)
        self.assertRegex(h0, r"^[0-9a-f]{16}$")
        self.assertEqual(mr.code_hash(d), mr.code_hash(str(d)))


@unittest.skipUnless(HAVE_OPENSSL, "openssl command line missing")
class LocalMethods(WithHelper):
    """`refresh` and `restart` on the helper itself, with no ctl in between."""

    def test_a_remote_on_the_lan_cannot_use_them(self):
        self.start_helper()
        done = self.quits()
        c = self.login()
        for m in ("pair_open", "pair_close", "refresh", "restart"):
            self.assertEqual(c.call(m)["error"]["code"], "unknown_method", m)
        self.assertEqual(c.call("status")["error"]["code"], "unsupported")
        self.assertFalse(done.wait(0.3))

    def test_restart_with_nothing_to_end_the_helper_with_is_refused_not_ignored(self):
        self.start_helper()
        with Helper_() as h:
            self.assertEqual(h.call("restart")["error"]["code"], "unsupported")

    def test_restart_answers_first_and_ends_the_helper_after(self):
        self.start_helper()
        done = self.quits()
        with Helper_() as h:
            r = h.call("restart")
        self.assertTrue(r["ok"])
        self.assertTrue(done.wait(T))

    def quits(self):
        done = threading.Event()
        self.h.b.quit = done.set
        return done

    def test_refresh_closes_a_listener_whose_pairing_was_removed_by_hand(self):
        self.start_helper()
        self.assertIsNotNone(self.h.b._lan)
        (self.config / mr.PAIRED_FILE).rename(self.tmp / "gone")
        with Helper_() as h:
            self.assertTrue(h.call("refresh")["ok"])
        self.assertIsNone(self.h.b._lan)


if __name__ == "__main__":
    unittest.main()
