"""The launch warning for "Steam Input is hiding your controller" (lib/steam_hidden_pads).

BROKEN / FIXED are taken from ES-DE's real $SDL_GAMECONTROLLER_IGNORE_DEVICES on 2026-12-28, before
and after Steam Input was turned off again. BROKEN is an excerpt (the pads this rig owns plus noise);
FIXED is every non-Deck id on the healthy list, which must never count as hidden, plus a few of the
Deck's own.

Run: python3 -m unittest tests.test_steam_hidden_pads -v
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import lib
from lib import devices, steam_hidden_pads as shp, switch_bind, warning_dialog
from lib.madsrv import pads_cmds

ROOT = Path(__file__).resolve().parent.parent

BROKEN = ("0x2808/0x1015,0x28de/0x1002,0x28de/0x1205,0x28DE/0x11E0,0x0079/0x181a,0x054c/0x0268,"
          "0x054c/0x05c4,0x054c/0x09cc,0x054c/0x0ba0,0x054c/0x0ce6,0x045e/0x028e,0x045e/0x02a1,"
          "0x057e/0x2009,0x057e/0x0330,0x2dc8/0x3820,0x2dc8/0x2810")
FIXED = ("0x2808/0x1015,0x28de/0x1002,0x28de/0x1205,0x28de/0x12f0,0x28DE/0x11E0,"
         "0x0000/0x11fb,0x0f0d/0x0196,0x0f0d/0x01ab,0x2dc8/0x6000,0x2dc8/0x6001,0x2dc8/0x6003,"
         "0x2dc8/0x6006,0x2dc8/0x6009,0x2dc8/0x6012,0x2dc8/0x6100,0x2dc8/0x6101")


def _dev(vid, pid, name="pad", joypad=True):
    return devices.Device(name=name, path="/dev/input/event99", is_joypad=joypad, is_mouse=False,
                          is_keyboard=False, js_index=0, mouse_index=None, vid=vid, pid=pid)


DS = _dev(0x054C, 0x0CE6, "DualSense Wireless Controller")
DS4 = _dev(0x054C, 0x09CC, "Wireless Controller")
DECK = _dev(0x28DE, 0x1205, "Valve Software Steam Deck Controller")
VIRTUAL = _dev(0x28DE, 0x11FF, "Microsoft X-Box 360 pad 0")
MOTION = _dev(0x054C, 0x0CE6, "DualSense Wireless Controller Motion Sensors", joypad=False)


def _env(value):
    return {} if value is None else {shp.ENV: value}


class Detection(unittest.TestCase):
    def _pads(self, value, connected):
        with mock.patch.object(devices, "enumerate_devices", return_value=connected) as walk:
            return shp.hidden_pads(_env(value)), walk

    def test_broken_list_finds_the_dualsense_once(self):
        pads, _ = self._pads(BROKEN, [DECK, DS, MOTION, VIRTUAL])
        self.assertEqual(pads, [DS])

    def test_fixed_list_finds_nothing_and_never_walks_devices(self):
        pads, walk = self._pads(FIXED, [DECK, DS])
        self.assertEqual(pads, [])
        walk.assert_not_called()

    def test_ids_steam_always_lists_are_not_known_pads(self):
        # Adding one of these to KNOWN_PADS (a display table) would warn on EVERY healthy launch.
        self.assertEqual(shp.hidden_classes(_env(FIXED)), set())

    def test_only_the_deck_or_nothing_connected(self):
        self.assertEqual(self._pads(BROKEN, [DECK, VIRTUAL])[0], [])
        self.assertEqual(self._pads(BROKEN, [])[0], [])

    def test_connected_pad_that_is_not_the_hidden_one(self):
        self.assertEqual(self._pads("0x054c/0x09cc", [DS])[0], [])

    def test_case_insensitive(self):
        self.assertEqual(shp.hidden_classes(_env("0X054C/0X0CE6")), {"054c:0ce6"})

    def test_missing_empty_and_malformed(self):
        for value in (None, "", ",,,", "garbage", "0x054c", "0x054c/", "0x054c/0x0ce61", "@/some/file"):
            with self.subTest(value=value):
                self.assertEqual(shp.hidden_classes(_env(value)), set())

    def test_reads_the_real_environment_by_default(self):
        with mock.patch.dict(os.environ, {shp.ENV: "0x054c/0x0ce6"}):
            self.assertEqual(shp.hidden_classes(), {"054c:0ce6"})


class Message(unittest.TestCase):
    def test_one_pad_is_named_in_the_title(self):
        title, body = shp.message([DS], "")
        self.assertEqual(title, "Steam is hiding your DualSense")
        self.assertIn("turn Steam Input off", body)

    def test_two_of_the_same_model_read_as_one(self):
        self.assertEqual(shp.message([DS, DS], "")[0], "Steam is hiding your DualSense")

    def test_both_halves_of_an_x_arcade_read_as_one(self):
        with mock.patch.object(shp, "device_label", side_effect=["X-Arcade P1", "X-Arcade P2"]):
            self.assertEqual(shp.message([DS, DS4], "1-1")[0], "Steam is hiding your X-Arcade")

    def test_several_models_are_listed_in_the_body(self):
        title, body = shp.message([DS, DS4], "")
        self.assertEqual(title, "Steam is hiding your controllers")
        self.assertIn("DualSense, DualShock 4", body)


class Launch(unittest.TestCase):
    """Through the real launch script: main() up to the exec."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("msl", ROOT / "mad-standalone-launch.py")
        self.msl = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.msl)
        self.log = []
        self.order = []
        self.hands_off = set()
        self.answer = warning_dialog.PROCEED_EXIT
        self.connected = [DS]

        def prompt(title, body, log):
            self.order.append("warn")
            return self.answer

        for p in (
            mock.patch.object(devices, "enumerate_devices", side_effect=lambda: self.connected),
            mock.patch.object(pads_cmds, "_hands_off", side_effect=lambda emu: emu in self.hands_off),
            mock.patch.object(warning_dialog, "prompt_blocking", side_effect=prompt),
            mock.patch.object(switch_bind, "_log", side_effect=self.log.append),
            mock.patch.object(switch_bind, "bind",
                              side_effect=lambda *a: self.order.append("bind") or []),
            mock.patch.object(self.msl.os, "execvp", side_effect=lambda *a: self.order.append("exec")),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _run(self, value, emu="eden"):
        argv = ["mad-standalone-launch.py", emu, "/roms/g.nsp", "--", "/bin/emu", "-g", "/roms/g.nsp"]
        with mock.patch.object(self.msl.sys, "argv", argv), mock.patch.dict(os.environ):
            os.environ.pop(shp.ENV, None)
            os.environ.update(_env(value))
            return self.msl.main()

    def test_healthy_launch_never_warns(self):
        self._run(FIXED)
        self.assertEqual(self.order, ["bind", "exec"])
        self.assertFalse([line for line in self.log if "Steam Input" in line])

    def test_proceed_launches_after_the_warning(self):
        self._run(BROKEN)
        self.assertEqual(self.order, ["warn", "bind", "exec"])

    def test_cancel_stops_before_any_config_is_touched(self):
        self.answer = warning_dialog.CANCEL_EXIT
        self.assertEqual(self._run(BROKEN), 1)
        self.assertEqual(self.order, ["warn"])
        self.assertTrue([line for line in self.log if "cancelled" in line])

    def test_hands_off_is_left_alone(self):
        self.hands_off = {"eden"}
        self._run(BROKEN, emu="eden")
        self.assertEqual(self.order, ["bind", "exec"])
        self.order.clear()
        self._run(BROKEN, emu="pcsx2")               # hands-off is per emulator
        self.assertEqual(self.order, ["warn", "bind", "exec"])

    def test_a_missing_or_broken_module_still_launches(self):
        with mock.patch.dict("sys.modules", {"lib.steam_hidden_pads": None}), \
                mock.patch.object(lib, "steam_hidden_pads", create=True):
            del lib.steam_hidden_pads
            self._run(BROKEN)
        self.assertEqual(self.order, ["bind", "exec"])
        self.assertTrue([line for line in self.log if "check unavailable" in line])

    def test_only_the_deck_connected(self):
        self.connected = [DECK, VIRTUAL]
        self._run(BROKEN)
        self.assertEqual(self.order, ["bind", "exec"])

    def test_a_crash_in_the_check_still_launches(self):
        for target, name in ((devices, "enumerate_devices"), (pads_cmds, "_hands_off"),
                             (warning_dialog, "prompt_blocking")):
            with self.subTest(name=name), mock.patch.object(target, name, side_effect=RuntimeError("x")):
                self.order.clear()
                self._run(BROKEN)
                self.assertEqual(self.order, ["bind", "exec"])


class PromptExitCodes(unittest.TestCase):
    """warning_dialog.prompt_blocking: ONLY a real Cancel stops a launch."""

    def _prompt(self, **run):
        log = []
        with mock.patch.object(warning_dialog.subprocess, "run", **run) as spawned:
            return warning_dialog.prompt_blocking("T", "B", log.append), log, spawned

    def test_exit_codes(self):
        for code, want, logged in ((0, 0, False), (1, 1, False), (2, 0, True), (3, 0, True), (-9, 0, True)):
            with self.subTest(code=code):
                rc, log, _ = self._prompt(return_value=subprocess.CompletedProcess([], code))
                self.assertEqual((rc, bool(log)), (want, logged))

    def test_spawn_failure_proceeds(self):
        rc, log, _ = self._prompt(side_effect=OSError("no python"))
        self.assertEqual((rc, len(log)), (0, 1))

    def test_a_hung_dialog_proceeds_after_its_own_countdown(self):
        rc, log, spawned = self._prompt(side_effect=subprocess.TimeoutExpired("x", 45))
        self.assertEqual((rc, len(log)), (0, 1))
        self.assertGreater(spawned.call_args.kwargs["timeout"], warning_dialog.AUTO_PROCEED_SECONDS)

    def test_the_router_passes_the_answer_through(self):
        spec = importlib.util.spec_from_file_location("cr", ROOT / "controller-router.py")
        cr = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cr)
        for answer in (warning_dialog.PROCEED_EXIT, warning_dialog.CANCEL_EXIT):
            with mock.patch.object(warning_dialog, "prompt_blocking", return_value=answer):
                self.assertEqual(cr._show_warning_blocking("T", "B", mock.MagicMock()), answer)

    def test_runs_the_dialog_module_from_the_repo_root(self):
        _, _, spawned = self._prompt(return_value=subprocess.CompletedProcess([], 0))
        self.assertEqual(spawned.call_args.args[0][1:], ["-m", "lib.warning_dialog", "T", "B"])
        self.assertEqual(spawned.call_args.kwargs["cwd"], str(ROOT))


if __name__ == "__main__":
    unittest.main()
