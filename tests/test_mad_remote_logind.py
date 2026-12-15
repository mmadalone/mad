"""MAD Remote, slice 4: lib/mad_remote_logind.py (the login manager over Gio) and what the helper does with it.

The real login manager is never used. The class under test gets a private peer-to-peer D-Bus connection to a
fake logind that lives in this process (Gio.DBusServer on a socket in a temporary folder), so these tests need
python-gobject and are skipped without it (GitHub's runner has none). The tests that do not need `gi` (mode
names, the refusal under the test runner, the missing-gi exit) always run.

Run:  python3 -m unittest tests.test_mad_remote_logind -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import os
import shutil
import socket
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
from lib import mad_remote_logind as ml  # noqa: E402

_spec = importlib.util.spec_from_file_location("mad_remote_bridge_under_test_logind", ROOT / "mad-remote-bridge.py")
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

HAVE_GI = ml.gi_error() is None
T = 5

if HAVE_GI:
    import gi
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

SESSION1 = "/org/freedesktop/login1/session/_1"
SESSION2 = "/org/freedesktop/login1/session/_2"
_XML = """<node>
<interface name="org.freedesktop.login1.Seat"><property name="ActiveSession" type="(so)" access="read"/></interface>
<interface name="org.freedesktop.login1.Session"><property name="Desktop" type="s" access="read"/></interface>
<interface name="org.freedesktop.login1.Manager">
  <method name="CanSuspend"><arg type="s" direction="out"/></method>
  <method name="CanPowerOff"><arg type="s" direction="out"/></method></interface>
</node>"""


class ModeNames(unittest.TestCase):
    def test_what_the_login_manager_says_becomes_a_mode(self):
        for session, desktop, want in (
                (SESSION1, "gamescope", "game"),        # measured on this Deck in Game Mode
                (SESSION1, "GameScope", "game"),
                (SESSION1, "KDE", "desktop"),
                (SESSION1, "plasma", "desktop"),
                (SESSION1, "KDE-Plasma", "desktop"),
                (SESSION1, "gnome", "none"),
                (SESSION1, "", "none"),
                (SESSION1, None, "none"),
                (SESSION1, 5, "none"),
                ("/", "gamescope", "none"),             # no active session on the seat
                ("", "gamescope", "none"),
                (None, "gamescope", "none")):
            self.assertEqual(ml.mode_from(session, desktop), want, (session, desktop))


class Refusals(unittest.TestCase):
    def test_the_real_class_will_not_start_under_the_test_runner(self):
        with self.assertRaises(mr.MadRemoteError) as cm:
            ml.Logind().start()
        self.assertIn("test run", str(cm.exception))

    def test_without_gi_it_is_one_plain_sentence(self):
        with mock.patch.dict(sys.modules, {"gi": None}):
            self.assertEqual(ml.gi_error(), "python-gobject (module gi) is missing")
            with mock.patch.object(ml, "_running_the_test_suite", return_value=False):
                with self.assertRaises(mr.MadRemoteError) as cm:
                    ml.Logind().start()
        self.assertEqual(str(cm.exception), "python-gobject (module gi) is missing")

    def test_the_helper_ends_with_one_clear_log_line_when_gi_is_missing(self):
        class Catch(logging.Handler):
            def __init__(self):
                super().__init__(logging.DEBUG)
                self.lines = []

            def emit(self, record):
                self.lines.append(record.getMessage())

        h = Catch()
        bridge.log.addHandler(h)
        self.addCleanup(bridge.log.removeHandler, h)
        with mock.patch.dict(sys.modules, {"gi": None}), \
                mock.patch.object(ml, "_running_the_test_suite", return_value=False), \
                mock.patch.object(bridge.logging, "basicConfig"):
            self.assertEqual(bridge.main(["--port", "0", "--bind", "127.0.0.1"]), 3)
        self.assertEqual(len(h.lines), 1, h.lines)
        self.assertIn("python-gobject (module gi) is missing", h.lines[0])

    def test_a_missing_bus_ends_the_helper_too(self):
        with mock.patch.object(ml.Logind, "start", side_effect=mr.MadRemoteError("the system bus cannot be reached")), \
                mock.patch.object(bridge.logging, "basicConfig"):
            self.assertEqual(bridge.main(["--port", "0", "--bind", "127.0.0.1"]), 3)

    def test_no_logind_option_never_builds_one(self):
        seen = []

        async def no_serve(b):
            seen.append(b)
            return 0

        with mock.patch.object(bridge, "serve", no_serve), mock.patch.object(bridge.logging, "basicConfig"), \
                mock.patch.object(ml.Logind, "start", side_effect=AssertionError("must not start")):
            self.assertEqual(bridge.main(["--no-logind"]), 0)
        self.assertIsNone(seen[0].logind)
        self.assertEqual(seen[0].local_call("status")["status"]["mode"], "unknown")


class _FakeLg:
    """What the Bridge needs from a login manager."""

    def __init__(self, alive=True):
        self.up = alive

    def alive(self, max_age=10.0):
        return self.up

    def mode(self):
        return "game"

    def can(self, what):
        return "yes"


class Watchdog(unittest.IsolatedAsyncioTestCase):
    """systemd's watchdog is fed only while the login manager thread answers."""

    async def test_no_food_while_the_thread_is_stuck(self):
        tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-wd-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        ns = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(ns.close)
        ns.bind(str(tmp / "n"))
        ns.setblocking(False)
        lg = _FakeLg(alive=False)

        class Fake:
            logind = lg

            async def start(self):
                pass

            async def stop(self):
                pass

        got = []
        loop = asyncio.get_running_loop()

        async def collect(seconds, until=None):
            end = loop.time() + seconds
            while loop.time() < end and (until is None or until not in got):
                try:
                    got.append(await asyncio.wait_for(loop.sock_recv(ns, 100), 0.05))
                except TimeoutError:
                    pass

        env = {"NOTIFY_SOCKET": str(tmp / "n"), "WATCHDOG_USEC": "100000"}
        with mock.patch.dict(os.environ, env):
            os.environ.pop("WATCHDOG_PID", None)
            task = asyncio.ensure_future(bridge.serve(Fake()))
            self.addCleanup(task.cancel)
            await collect(T, until=b"READY=1")      # however slow the machine is
            self.assertIn(b"READY=1", got)
            await collect(0.4)                      # four watchdog periods
            self.assertNotIn(b"WATCHDOG=1", got, "fed while the thread was stuck")
            lg.up = True
            await collect(T, until=b"WATCHDOG=1")
            self.assertIn(b"WATCHDOG=1", got, "not fed after the thread answered again")
            import signal
            signal.raise_signal(signal.SIGTERM)
            self.assertEqual(await asyncio.wait_for(task, T), 0)


class FakeLogind:
    """A logind on a private peer-to-peer connection, served from its own GLib thread."""

    def __init__(self, tmp: Path):
        self.addr = "unix:path=%s" % (tmp / "bus")
        self.active = SESSION1
        self.desktops = {SESSION1: "gamescope", SESSION2: "KDE"}
        self.can = {"CanSuspend": "yes", "CanPowerOff": "yes"}
        self.hang = threading.Event()        # set: calls are not answered
        self.calls = []
        self.conns, self.held = [], []
        self._info = Gio.DBusNodeInfo.new_for_xml(_XML)
        self._ready = threading.Event()
        self._loop = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(T)

    def _run(self):
        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        self._loop = GLib.MainLoop.new(ctx, False)
        self.server = Gio.DBusServer.new_sync(self.addr, Gio.DBusServerFlags.NONE, Gio.dbus_generate_guid(), None, None)
        self.server.connect("new-connection", self._new)
        self.server.start()
        self._ready.set()
        self._loop.run()

    def _method(self, _c, _sender, path, _iface, name, _params, inv):
        self.calls.append(name)
        if self.hang.is_set():
            self.held.append(inv)            # never answered
            return
        inv.return_value(GLib.Variant("(s)", (self.can[name],)))

    def _prop(self, _c, _sender, path, _iface, name):
        if self.hang.is_set():
            time.sleep(1.0)                  # property reads cannot be left open: make them slow instead
        if name == "ActiveSession":
            return GLib.Variant("(so)", ("1", self.active))
        return GLib.Variant("s", self.desktops.get(path, ""))

    def _new(self, _srv, conn):
        self.conns.append(conn)
        for path, name in (("/org/freedesktop/login1/seat/seat0", "Seat"), (SESSION1, "Session"),
                           (SESSION2, "Session"), ("/org/freedesktop/login1", "Manager")):
            conn.register_object(path, self._info.lookup_interface("org.freedesktop.login1." + name),
                                 self._method, self._prop, None)
        return True

    def changed(self):
        """Tell the client something changed (a session became the active one)."""
        for c in self.conns:
            c.emit_signal(None, "/org/freedesktop/login1/seat/seat0", "org.freedesktop.DBus.Properties",
                          "PropertiesChanged", GLib.Variant("(sa{sv}as)", ("org.freedesktop.login1.Seat", {}, [])))

    def stop(self):
        if self._loop:
            self._loop.quit()


@unittest.skipUnless(HAVE_GI, "python-gobject (gi) missing")
class WithAFakeLogind(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="mad-remote-test-logind-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake = FakeLogind(self.tmp)
        self.addCleanup(self.fake.stop)

    def logind(self, **kw):
        conn = Gio.DBusConnection.new_for_address_sync(
            self.fake.addr, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT, None, None)
        self.addCleanup(conn.close_sync, None)
        opts = dict(connection=conn, bus_name=None, refresh_s=30, call_timeout_ms=300, beat_ms=50)
        opts.update(kw)
        lg = ml.Logind(**opts)
        self.addCleanup(lg.stop)
        return lg

    def until(self, cond, what):
        end = time.monotonic() + T
        while not cond():
            if time.monotonic() > end:
                self.fail(what)
            time.sleep(0.01)

    def test_game_mode_and_the_two_answers(self):
        lg = self.logind()
        self.assertEqual(lg.mode(), "unknown")        # before start nothing is known
        self.assertFalse(lg.alive())
        lg.start()
        self.assertEqual((lg.mode(), lg.can("Suspend"), lg.can("PowerOff"), lg.alive()), ("game", "yes", "yes", True))
        self.assertIsNone(lg.can("Reboot"))

    def test_desktop_mode_and_other_answers(self):
        self.fake.active = SESSION2
        self.fake.can = {"CanSuspend": "challenge", "CanPowerOff": "na"}
        lg = self.logind()
        lg.start()
        self.assertEqual((lg.mode(), lg.can("Suspend"), lg.can("PowerOff")), ("desktop", "challenge", "na"))

    def test_no_active_session_is_none(self):
        self.fake.active = "/"
        lg = self.logind()
        lg.start()
        self.assertEqual(lg.mode(), "none")

    def test_a_change_is_noticed_without_waiting_for_the_timer(self):
        lg = self.logind()
        lg.start()
        self.assertEqual(lg.mode(), "game")
        self.fake.active = SESSION2
        self.fake.changed()
        self.until(lambda: lg.mode() == "desktop", "the signal was not followed")

    def test_the_timer_looks_again_by_itself(self):
        lg = self.logind(refresh_s=1)
        lg.start()
        self.fake.can["CanSuspend"] = "no"
        self.until(lambda: lg.can("Suspend") == "no", "no periodic look")

    def test_a_login_manager_that_does_not_answer_is_unknown_and_the_helper_survives(self):
        self.fake.hang.set()
        lg = self.logind()
        lg.start()                                    # returns: the first look gave up after its time limit
        self.assertEqual((lg.mode(), lg.can("Suspend")), ("unknown", None))
        self.fake.hang.clear()
        self.until(lambda: (lg.poke(), lg.mode() == "game")[1], "did not recover")
        self.assertEqual(lg.can("Suspend"), "yes")

    def test_a_stuck_thread_is_not_alive_and_recovers(self):
        lg = self.logind(call_timeout_ms=700)
        lg.start()
        self.assertTrue(lg.alive(0.3))
        self.fake.hang.set()
        lg.poke()
        self.until(lambda: not lg.alive(0.3), "a stuck thread still counts as alive")
        self.fake.hang.clear()
        self.until(lambda: lg.alive(0.3), "never alive again")

    def test_stop_ends_the_thread(self):
        lg = self.logind()
        lg.start()
        lg.stop()
        self.assertFalse(lg.alive())
        self.assertFalse(lg._thread.is_alive())

    def test_exit_on_close_is_kept_on_the_real_bus_connection(self):
        """Only the real connection is set to end the process when the bus goes. Look at the code, not the bus."""
        text = Path(ml.__file__).read_text()
        self.assertIn("set_exit_on_close(True)", text)
        self.assertNotIn("set_exit_on_close(False)", text)

    def test_the_bridge_status_carries_the_answers(self):
        lg = self.logind()
        lg.start()
        b = bridge.Bridge(state_dir=self.tmp / "none", run_dir=self.tmp / "run", logind=lg)
        st = b.local_call("status")["status"]
        self.assertEqual((st["mode"], st["can_suspend"], st["can_poweroff"]), ("game", "yes", "yes"))


class NewFiles(unittest.TestCase):
    def test_no_dashes_or_arrows(self):
        for p in (Path(ml.__file__), Path(__file__)):
            text = p.read_text(encoding="utf-8")
            for ch in map(chr, (0x2014, 0x2013, 0x2192, 0x2190, 0x21D2)):
                self.assertNotIn(ch, text, "%s has U+%04X" % (p.name, ord(ch)))

    def test_gi_is_imported_late_and_only_there(self):
        text = Path(ml.__file__).read_text()
        for line in text.splitlines():
            if line.startswith(("import gi", "from gi")):
                self.fail("gi imported at module level: " + line)
        self.assertNotIn("import gi", Path(ROOT / "mad-remote-bridge.py").read_text())
        self.assertNotIn("import gi", Path(ROOT / "mad-remote-ctl.py").read_text())

    def test_nothing_of_slice_5_is_here(self):
        text = Path(ml.__file__).read_text().lower()
        for word in ("preparefor", "inhibit", "steal_fds"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
