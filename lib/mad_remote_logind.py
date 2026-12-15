"""MAD Remote: the login manager (systemd-logind) for the helper, over Gio in ONE GLib thread.

Spec: deck-docs/mad-remote-protocol.md. This is slice 4: the mode and the two "can" answers only. Sleep,
the sleep signal, delay locks and the `leaving` state come with slice 5.

What it does
  * one thread owns a GLib main context and the D-Bus connection; the asyncio side never calls D-Bus, it only
    reads what this thread last found (mode(), can()) under a lock, so a stuck logind cannot freeze the helper;
  * `mode`: the seat0 active session's desktop name. gamescope = "game", KDE or plasma = "desktop", any other
    answer = "none", logind not answering = "unknown". Measured on this Deck in Game Mode: the session's
    Desktop is "gamescope" (step0/A1-gamemode.txt). The "KDE" spelling is not measured, so it is matched
    loosely;
  * `can("Suspend")`, `can("PowerOff")`: logind's own answer to the helper (yes, challenge, na, no) or None.
    Over SSH the same question answers "challenge", so the helper's answer is the one that counts;
  * alive(): the thread's own beat. The service feeds systemd's watchdog only while this is true.

Gio's exit-on-close is kept on: if the system bus goes away the whole helper ends, and systemd starts it again.

`gi` (python-gobject) is imported only when start() runs, so this file imports everywhere. Without it start()
raises MadRemoteError with one plain sentence; the helper logs it and exits.

The real class refuses to start under the test runner unless a connection is given, so no test can reach
the real login manager.
"""
from __future__ import annotations

import logging
import threading
import time

from . import _running_the_test_suite
from .mad_remote import MadRemoteError

__all__ = ["Logind", "mode_from", "gi_error", "LOGIND_NAME"]

LOGIND_NAME = "org.freedesktop.login1"
_MANAGER = "/org/freedesktop/login1"
_SEAT0 = "/org/freedesktop/login1/seat/seat0"
CALLS = ("Suspend", "PowerOff")
BEAT_MS = 500          # the thread notes "I am here" this often
ALIVE_S = 10.0         # alive() is false when the last beat is older than this

log = logging.getLogger("mad-remote-bridge")


def mode_from(session_path, desktop) -> str:
    """game, desktop or none, from the seat's active session path and that session's Desktop name."""
    if not isinstance(session_path, str) or session_path in ("", "/"):
        return "none"
    d = (desktop or "").lower() if isinstance(desktop, str) else ""
    if d == "gamescope":
        return "game"
    if "kde" in d or "plasma" in d:
        return "desktop"
    return "none"


def _gi():
    """(Gio, GLib), or MadRemoteError saying what is missing."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        raise MadRemoteError("python-gobject (module gi) is missing") from None
    return Gio, GLib


def gi_error():
    """None if python-gobject works, else the sentence that says what is wrong (for doctor)."""
    try:
        _gi()
    except MadRemoteError as e:
        return str(e)
    return None


class Logind:
    """The helper's view of the login manager. `connection` and `bus_name` exist for tests (a private
    peer-to-peer connection to a fake logind has no bus name)."""

    def __init__(self, *, connection=None, bus_name=LOGIND_NAME, refresh_s=30, call_timeout_ms=2000,
                 beat_ms=BEAT_MS, clock=time.monotonic):
        self._conn_given = connection
        self._bus_name = bus_name
        self._refresh_s = refresh_s
        self._beat_ms = beat_ms
        self._timeout_ms = call_timeout_ms
        self._clock = clock
        self._lock = threading.Lock()
        self._mode = "unknown"
        self._can = {}
        self._beat_at = None
        self._thread = None
        self._ready = threading.Event()
        self._error = None
        self._ctx = self._loop = self._conn = None
        self._pending = False
        self._Gio = self._GLib = None

    # ---- what the asyncio side reads (never blocks) ----
    def mode(self) -> str:
        with self._lock:
            return self._mode

    def can(self, what: str):
        """logind's answer for "Suspend" or "PowerOff" (a short word), or None if it did not answer."""
        with self._lock:
            return self._can.get(what)

    def alive(self, max_age: float = ALIVE_S) -> bool:
        with self._lock:
            beat = self._beat_at
        return (beat is not None and self._thread is not None and self._thread.is_alive()
                and self._clock() - beat < max_age)

    # ---- life ----
    def start(self, wait_s: float = 4.0) -> None:
        """Start the thread and wait (at most wait_s) for its first look. Raises MadRemoteError if gi is
        missing or the bus cannot be reached."""
        if self._conn_given is None and _running_the_test_suite():
            raise MadRemoteError("test run: the real login manager is not used")
        self._Gio, self._GLib = _gi()
        self._thread = threading.Thread(target=self._run, name="mad-remote-logind", daemon=True)
        self._thread.start()
        self._ready.wait(wait_s)
        if self._error is not None:
            raise MadRemoteError(self._error)

    def stop(self) -> None:
        loop = self._loop
        if loop is not None:
            loop.quit()                     # thread-safe
        if self._thread is not None:
            self._thread.join(3)

    def poke(self) -> None:
        """Ask the thread to look again soon (a new session may have become active)."""
        if self._ctx is not None and not self._pending:
            self._pending = True
            self._attach(self._GLib.timeout_source_new(300), self._poked)

    # ---- the GLib thread ----
    def _attach(self, source, fn):
        source.set_callback(fn)
        source.attach(self._ctx)

    def _run(self):
        Gio, GLib = self._Gio, self._GLib
        pushed = ok = False
        try:
            self._ctx = GLib.MainContext.new()
            self._ctx.push_thread_default()
            pushed = True
            self._loop = GLib.MainLoop.new(self._ctx, False)
            try:
                if self._conn_given is not None:
                    self._conn = self._conn_given
                else:
                    self._conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                    self._conn.set_exit_on_close(True)      # the bus goes: the helper ends, systemd restarts it
            except GLib.Error:
                self._error = "the system bus cannot be reached"
                return
            self._conn.signal_subscribe(
                self._bus_name, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, None,
                Gio.DBusSignalFlags.NONE, lambda *_a: self.poke())
            self._beat_at = self._clock()
            self._attach(GLib.timeout_source_new(self._beat_ms), self._beat)
            self._attach(GLib.timeout_source_new_seconds(self._refresh_s), self._periodic)
            self._look()
            # start() returns only once the loop is really running: a quit() before that would be lost
            idle = GLib.idle_source_new()
            self._attach(idle, lambda *_a: self._ready.set())
            ok = True
        finally:
            if not ok:
                self._ready.set()
        try:
            self._loop.run()
        finally:
            if pushed:
                self._ctx.pop_thread_default()

    def _beat(self, *_a):
        with self._lock:
            self._beat_at = self._clock()
        return True

    def _periodic(self, *_a):
        try:
            self._look()
        except Exception as e:                  # the next round must still come
            log.warning("logind_look_failed cls=%s", type(e).__name__)
        return True

    def _poked(self, *_a):
        self._pending = False
        try:
            self._look()
        except Exception as e:
            log.warning("logind_look_failed cls=%s", type(e).__name__)
        return False

    def _call(self, path, iface, method, params, reply):
        Gio, GLib = self._Gio, self._GLib
        v = self._conn.call_sync(self._bus_name, path, iface, method, params, GLib.VariantType(reply),
                                 Gio.DBusCallFlags.NONE, self._timeout_ms, None)
        return v.unpack()

    def _prop(self, path, iface, name):
        GLib = self._GLib
        return self._call(path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (iface, name)),
                          "(v)")[0]

    def _look(self):
        """One round: the active session's desktop, then the two can-answers. The first failure ends the round
        (every call may wait the full timeout), and everything not read becomes "unknown" or None."""
        mode, can = "unknown", {}
        try:
            _sid, session = self._prop(_SEAT0, "org.freedesktop.login1.Seat", "ActiveSession")
            desktop = ""
            if session not in ("", "/"):
                desktop = self._prop(session, "org.freedesktop.login1.Session", "Desktop")
            mode = mode_from(session, desktop)
            for what in CALLS:
                can[what] = self._call(_MANAGER, "org.freedesktop.login1.Manager", "Can" + what, None,
                                       "(s)")[0]
        except self._GLib.Error:
            pass
        with self._lock:
            self._mode, self._can = mode, can
