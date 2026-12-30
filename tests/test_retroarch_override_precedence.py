"""The router's per-game block must BEAT whatever else is in the same override file.

RetroArch keeps the FIRST occurrence of a key within one config file (libretro-common
file/config_file.c, v1.22.2: "Only add entry to the map if an entry with the specified
value does not already exist"). An override the user saved from RetroArch's own menu puts
that session's pads in the file as plain lines, so a router block written BELOW them is
ignored: Spawn (SNES) kept P1/P2 reserved for two absent 8BitDo pads and the DualSense
the router had picked was seated as player 4.

Run:  python3 -m unittest tests.test_retroarch_override_precedence -v
"""
from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from pathlib import Path

from lib import retroarch_cfg as rcfg

SYS = "testsys"
ROM = "Test Game (USA)"
DS = "054c:0ce6 DualSense Wireless Controller"

# Shape of a real RetroArch "Save Game Overrides" file. The device name in the
# reservation_type line is what RetroArch 1.22.2 really writes there.
LEFTOVER = (
    'aspect_ratio_index = "0"\n'
    'input_enable_hotkey_btn = "7"\n'
    'input_overlay = "/path/to/overlay.cfg"\n'
    'input_player1_device_reservation_type = "2dc8:2810 8Bitdo FC30 GamePad"\n'
    'input_player1_joypad_index = "3"\n'
    'input_player1_reserved_device = "2dc8:2810 8Bitdo FC30 GamePad"\n'
    'input_player1_start_btn = "11"\n'
    'input_player1_up_btn = "nul"\n'
    'video_smooth = "true"\n')


def retroarch_reads(text: str) -> dict[str, str]:
    """Parse one cfg the way RetroArch does: the first occurrence of a key wins."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = re.match(r'\s*(\w+)\s*=\s*"?([^"\n]*)"?\s*$', line)
        if m:
            out.setdefault(m.group(1), m.group(2))
    return out


class RouterBlockWins(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ra-prec-test-"))
        self.core = self.tmp / "FakeCore"
        self.core.mkdir()
        self.cfg = self.core / f"{ROM}.cfg"
        self._saved = (rcfg.RA_CONFIG_BASE, rcfg.SYSTEM_CORE_MAP)
        rcfg.RA_CONFIG_BASE = self.tmp
        rcfg.SYSTEM_CORE_MAP = {SYS: ["FakeCore"]}

    def tearDown(self):
        rcfg.RA_CONFIG_BASE, rcfg.SYSTEM_CORE_MAP = self._saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _route(self):
        rcfg.write_override(SYS, ROM, {1: DS}, None, None, {
            "input_enable_hotkey_btn": "11",
            "input_player1_start_btn": "9",
            "input_player1_up_btn": "h0up"})

    def test_router_values_beat_a_saved_game_override(self):
        self.cfg.write_text(LEFTOVER, encoding="utf-8")
        self._route()
        got = retroarch_reads(self.cfg.read_text())
        self.assertEqual(got["input_player1_device_reservation_type"], rcfg._RESERVATION_TYPE)
        self.assertEqual(got["input_player1_reserved_device"], DS)
        self.assertEqual(got["input_player1_start_btn"], "9")
        self.assertEqual(got["input_player1_up_btn"], "h0up")
        self.assertEqual(got["input_enable_hotkey_btn"], "11")

    def test_the_users_other_settings_still_apply(self):
        self.cfg.write_text(LEFTOVER, encoding="utf-8")
        self._route()
        got = retroarch_reads(self.cfg.read_text())
        self.assertEqual(got["aspect_ratio_index"], "0")
        self.assertEqual(got["input_overlay"], "/path/to/overlay.cfg")
        self.assertEqual(got["video_smooth"], "true")

    def test_game_end_restores_the_file_byte_for_byte(self):
        self.cfg.write_text(LEFTOVER, encoding="utf-8")
        for _ in range(3):                       # repeated launches must not grow the file
            self._route()
            self._route()                        # and a relaunch without a cleanup
            self.assertEqual(self.cfg.read_text().count(rcfg.BEGIN), 1)
            rcfg.clear_override(SYS, ROM)
            self.assertEqual(self.cfg.read_text(), LEFTOVER)

    def test_a_block_left_at_the_bottom_by_the_old_writer_is_moved(self):
        self.cfg.write_text(
            f'{LEFTOVER}\n{rcfg.BEGIN}\ninput_player1_reserved_device = "stale"\n{rcfg.END}\n',
            encoding="utf-8")
        self._route()
        txt = self.cfg.read_text()
        self.assertEqual(txt.count(rcfg.BEGIN), 1)
        self.assertNotIn("stale", txt)
        self.assertEqual(retroarch_reads(txt)["input_player1_reserved_device"], DS)

    def test_a_per_game_option_saved_mid_session_does_not_displace_the_block(self):
        self.cfg.write_text(LEFTOVER, encoding="utf-8")
        self._route()
        rcfg.set_game_option(SYS, ROM, "menu_driver", "ozone")
        got = retroarch_reads(self.cfg.read_text())
        self.assertEqual(got["input_player1_reserved_device"], DS)
        self.assertEqual(got["menu_driver"], "ozone")


if __name__ == "__main__":
    unittest.main()
