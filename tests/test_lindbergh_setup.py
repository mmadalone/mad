"""ES-DE's pre-launch question for Lindbergh games (lib/lindbergh_setup.py): is this game set up for
a connected controller, and if not, which layout could it borrow?

No real hardware: devices, their ids and their buttons are all faked, and every game is a temp dir.
Run: python3 -m unittest tests.test_lindbergh_setup -v
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import re
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from lib import lindbergh_pads as lp, lindbergh_setup as ls

DS, DS4, DECK = "DUALSENSE_WIRELESS_CONTROLLER", "WIRELESS_CONTROLLER", "MICROSOFT_X_BOX_360_PAD_0"
DS_CABLE = "SONY_INTERACTIVE_ENTERTAINMENT_DUALSENSE_WIRELESS_CONTROLLER"
XARC, XARC2, MOUSE = "XBOX_360_WIRELESS_RECEIVER", "XBOX_360_WIRELESS_RECEIVER_2", "HID_1241:1111"
DS2 = DS + "_2"
IDS = {DS: "054c:0ce6", DS2: "054c:0ce6", DS_CABLE: "054c:0ce6", DS4: "054c:09cc", DECK: "28de:11ff",
       XARC: "045e:02a1", XARC2: "045e:02a1", MOUSE: "1241:1111"}
LABELS = {DS: "DualSense", DS2: "DualSense", DS_CABLE: "DualSense", DS4: "DualShock 4", DECK: "Steam Deck",
          XARC: "X-Arcade P1", XARC2: "X-Arcade P2"}


def _rows(*keys):
    return [{"key": k, "label": k} for k in keys]


# One driver using both player slots (gears on PLAYER_2), like Initial D.
DRIVE = {"rows": _rows("PLAYER_1_BUTTON_1", "PLAYER_1_BUTTON_START", "PLAYER_1_COIN",
                       "PLAYER_2_BUTTON_UP", "PLAYER_2_BUTTON_DOWN")
         + [{"key": "ANALOGUE_1", "label": "Wheel"}, {"key": "ANALOGUE_3", "label": "Brake"}]}
DRIVE_INI = f"""[Display]
WIDTH = 1280

[EVDEV]
TEST_BUTTON = "{DS4}_BTN_THUMBL"
PLAYER_1_COIN = "{DS4}_BTN_SELECT"    # Coin
PLAYER_1_BUTTON_START = "{DS4}_BTN_START"
PLAYER_1_BUTTON_1 = "{DS4}_BTN_NORTH"
PLAYER_2_BUTTON_UP = "{DS4}_BTN_TR"
PLAYER_2_BUTTON_DOWN = "{DS4}_BTN_TL"
ANALOGUE_1 = "{DS4}_ABS_X"
ANALOGUE_DEADZONE_1 = 0 0 0
ANALOGUE_3 = "{DS4}_ABS_Z"
ANALOGUE_DEADZONE_3 = 0 0 0
"""
DRIVE_LAYOUT = {"PLAYER_1_COIN": "BTN_SELECT", "PLAYER_1_BUTTON_START": "BTN_START",
                "PLAYER_1_BUTTON_1": "BTN_NORTH", "PLAYER_2_BUTTON_UP": "BTN_TR",
                "PLAYER_2_BUTTON_DOWN": "BTN_TL", "ANALOG_1": "ABS_X", "ANALOG_2": "ABS_Z"}
# Two players with the same controls each, X-Arcade only plus a mouse on Service, like VF5.
VERSUS = {"rows": _rows(*(f"PLAYER_{n}_{c}" for n in (1, 2)
                          for c in ("BUTTON_1", "BUTTON_UP", "BUTTON_START", "COIN")))}


def _versus_ini(p1, p2):
    return (f'[EVDEV]\nTEST_BUTTON = "{MOUSE}_BTN_RIGHT"\nPLAYER_1_BUTTON_SERVICE = "{MOUSE}_BTN_LEFT"\n'
            + "".join(f'PLAYER_{n}_BUTTON_1 = "{t}_BTN_SOUTH"\nPLAYER_{n}_BUTTON_UP = "{t}_ABS_HAT0Y_MIN"\n'
                      f'PLAYER_{n}_COIN = "{t}_BTN_SELECT"\n' for n, t in ((1, p1), (2, p2))))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gd = Path(tmp.name) / "id4.lindbergh"
        self.gd.mkdir()
        (self.gd / "id4.lindbergh.commands").write_text("game.elf\n")
        (self.gd / "game.elf").write_text("x")
        self.connected, self.profile, self.handheld, self.missing = [DS, DECK], DRIVE, False, set()
        self.ini(DRIVE_INI)

        def tags():
            return [{"path": f"/dev/input/{t}", "name": t, "tag": t} for t in self.connected]

        def pads():
            return [{**t, "label": LABELS[t["tag"]]} for t in tags() if t["tag"] in LABELS]

        for target, name, fake in (
            (ls, "loader_tags", tags), (lp, "loader_tags", tags), (lp, "connected_pads", lambda t=None: pads()),
            (lp, "_profile_of", lambda gd: self.profile), (lp, "_handheld", lambda: self.handheld),
            (lp, "_deck_pad_tag", lambda: DECK if DECK in self.connected else None),
            (lp, "vidpid", lambda path: IDS[Path(path).name]),
            (ls, "_has_codes", lambda path, codes: not self.missing & set(codes)),
        ):
            p = mock.patch.object(target, name, side_effect=fake)
            p.start()
            self.addCleanup(p.stop)

    def ini(self, text):
        lp.ini_of(self.gd).write_text(text)

    def ready(self, *connected):
        self.connected = list(connected)
        return ls.check(self.gd)["ready"]


class Check(Base):
    def test_unmapped_dualsense_is_asked_about_and_offered_the_dualshock_layout(self):
        self.assertEqual(ls.check(self.gd), {
            "ready": False, "titleid": "id4", "who": "your DualSense",
            "pads": [{"tag": DS, "label": "DualSense"}],
            "layout": {"from": DS4, "label": "DualShock 4", "only_for": ""}})

    def test_the_mapped_pad_plays(self):
        self.assertTrue(self.ready(DS4, DECK))
        self.assertTrue(self.ready(DS, DS4))             # one of the two works: not a dead game

    def test_xarcade_is_asked_about_without_a_layout(self):
        self.connected = [XARC, XARC2, DECK]             # one cabinet, two devices
        res = ls.check(self.gd)
        self.assertEqual((res["ready"], res["who"]), (False, "your X-Arcade"))
        self.assertEqual([p["tag"] for p in res["pads"]], [XARC, XARC2])
        self.assertNotIn("layout", res)

    def test_several_pads(self):
        self.connected = [XARC, DS, DECK]
        res = ls.check(self.gd)
        self.assertEqual(res["who"], "any connected controller")
        self.assertEqual([p["tag"] for p in res["pads"]], [XARC, DS])
        self.assertEqual(res["layout"]["only_for"], "your DualSense")    # no surprise for the X-Arcade

    def test_two_of_the_same_controller(self):
        self.connected = [DS, DS2]
        res = ls.check(self.gd)
        self.assertEqual((res["who"], res["layout"]["only_for"]), ("your DualSense", ""))

    def test_versus_game_mapped_for_the_xarcade(self):
        self.profile = VERSUS
        self.ini(_versus_ini(XARC, XARC2))
        self.assertTrue(self.ready(XARC, XARC2, MOUSE))
        self.connected = [DS, MOUSE, DECK]               # a mouse on Service/Test is not a player
        res = ls.check(self.gd)
        self.assertFalse(res["ready"])
        self.assertNotIn("layout", res)

    def test_saved_layout_counts_only_with_a_real_control(self):
        lp.save(self.gd, {"pads": {DS: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}}, "priority": [DS],
                          "single_player": True})
        self.assertTrue(self.ready(DS, DECK))
        lp.save(self.gd, {"pads": {DS: {"PLAYER_1_COIN": "BTN_SELECT"}}, "priority": [DS],
                          "single_player": True})
        self.assertFalse(self.ready(DS, DECK))

    def test_same_pad_by_cable_can_borrow_its_bluetooth_layout(self):
        self.profile = DRIVE
        self.ini("[EVDEV]\n")
        lp.save(self.gd, {"pads": {DS: DRIVE_LAYOUT}, "priority": [DS]})
        self.connected = [DS_CABLE]
        res = ls.check(self.gd)
        self.assertEqual(res["who"], "your DualSense by cable")
        self.assertEqual(res["layout"], {"from": DS, "label": "Bluetooth", "only_for": ""})
        # and the same model goes before another PlayStation pad's layout, whichever is listed first
        lp.save(self.gd, {"pads": {DS4: DRIVE_LAYOUT, DS: DRIVE_LAYOUT}, "priority": [DS4, DS]})
        self.assertEqual(ls.check(self.gd)["layout"]["from"], DS)

    def test_layout_needs_every_button_on_the_pad(self):
        self.missing = {"BTN_TR"}
        self.assertNotIn("layout", ls.check(self.gd))

    def test_docked_deck_pad_does_not_answer_for_another_controller(self):
        lp.save(self.gd, {"pads": {DECK: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}}, "priority": [DECK],
                          "single_player": True})
        self.assertFalse(self.ready(DS, DECK))
        self.assertTrue(self.ready(DECK))                # nothing else in hand: it does
        lp.save(self.gd, {"pads": {}})
        self.connected = [DECK]
        self.assertEqual(ls.check(self.gd)["who"], "the Steam Deck's own buttons")

    def test_deck_pad_listed_first_does_not_take_a_docked_game(self):
        # Harley: Deck first, all mapped. The answer and the launch must agree on who drives.
        maps = {DECK: {"PLAYER_1_BUTTON_1": "BTN_EAST"}, DS: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}}
        lp.save(self.gd, {"pads": maps, "priority": [DECK, DS], "single_player": True})
        self.assertTrue(self.ready(DS, DECK))
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DS})
        lp.restore(self.gd)
        self.handheld = True                             # in your hands the Deck stays first
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DECK})
        lp.restore(self.gd)
        self.handheld, self.connected = False, [DECK]    # nothing else connected: it plays
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DECK})

    def test_deck_pad_is_last_in_a_two_player_game_too(self):
        self.profile = VERSUS
        maps = {t: {"BUTTON_1": "BTN_SOUTH"} for t in (DECK, DS, DS4)}
        lp.save(self.gd, {"pads": maps, "priority": [DECK, DS, DS4], "single_player": False})
        self.connected = [DECK, DS, DS4]
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DS, "2": DS4})

    def test_a_saved_deck_map_that_shuts_out_the_xarcade_is_not_ready(self):
        self.profile = VERSUS
        self.ini(_versus_ini(XARC, XARC2))
        lp.save(self.gd, {"pads": {DECK: {"BUTTON_1": "BTN_SOUTH"}}, "priority": [DECK],
                          "single_player": False})
        self.assertFalse(self.ready(XARC, XARC2, DECK))  # at launch the Deck is P1 and P2 is blanked

    def test_lines_the_loader_cannot_read_do_not_count(self):
        # KEY = "X"  # note: the loader never matches it (After Burner Climax, Hummer, OutRun 2)
        self.ini(re.sub(r'(?m)"$', '"   # note', DRIVE_INI))
        self.connected = [DS4, DECK]
        res = ls.check(self.gd)
        self.assertFalse(res["ready"])
        self.assertEqual(res["layout"], {"from": DS4, "label": "saved", "only_for": ""})
        self.assertTrue(ls.copy(self.gd, DS4))
        self.assertTrue(self.ready(DS4, DECK))
        self.assertEqual(ls.check(self.gd), {"ready": True})
        self.assertEqual(lp.load(self.gd)["pads"], {DS4: DRIVE_LAYOUT})

    def test_unreadable_lines_can_be_saved_for_any_kind_of_controller(self):
        self.ini(re.sub(r'(?m)"$', '"   # note', DRIVE_INI.replace(DS4, XARC)))
        self.connected = [XARC, DECK]
        self.assertEqual(ls.check(self.gd)["layout"]["label"], "saved")
        self.assertTrue(ls.copy(self.gd, XARC))
        self.assertTrue(self.ready(XARC, DECK))

    def test_a_layout_needs_something_to_play_with(self):
        self.ini(f'[EVDEV]\nPLAYER_1_COIN = "{DS4}_BTN_SELECT"\n')
        self.assertNotIn("layout", ls.check(self.gd))    # a layout with nothing to play with
        self.ini(f'[EVDEV]\nANALOGUE_1 = "{DS4}_ABS_X"\n')
        self.assertIn("layout", ls.check(self.gd))

    def test_handheld_with_its_own_map_ignores_an_unmapped_controller(self):
        self.handheld = True
        lp.save(self.gd, {"pads": {DECK: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}}, "priority": [DECK],
                          "single_player": True})
        self.assertTrue(self.ready(DS, DECK))

    def test_every_kind_of_play_control_counts(self):
        for line in ('PLAYER_1_BUTTON_START = "%s_BTN_START"', 'ANALOGUE_1 = "%s_ABS_X"',
                     'PLAYER_2_BUTTON_UP = "%s_BTN_TR"', "PLAYER_1_BUTTON_1 = %s_BTN_SOUTH"):
            with self.subTest(line=line):
                self.ini("[EVDEV]\n" + line % DS + "\n")
                self.assertTrue(self.ready(DS, DECK))
        for line in ('PLAYER_1_COIN = "%s_BTN_SELECT"', 'TEST_BUTTON = "%s_BTN_MODE"',
                     'PLAYER_1_BUTTON_SERVICE = "%s_BTN_MODE"'):
            with self.subTest(line=line):
                self.ini("[EVDEV]\n" + line % DS + "\n")
                self.assertFalse(self.ready(DS, DECK))

    def test_a_name_that_contains_a_button_word(self):
        self.assertEqual(ls._binds('[EVDEV]\nPLAYER_1_BUTTON_1 = "FOO_KEY_PAD_BTN_SOUTH"\n'),
                         {"PLAYER_1_BUTTON_1": ("FOO_KEY_PAD", "BTN_SOUTH")})

    def test_handheld_uses_the_automatic_deck_controls(self):
        self.handheld = True
        self.assertTrue(self.ready(DS, DECK))
        self.assertTrue(self.ready(DECK))
        self.assertFalse(self.ready(DS))                 # no Deck pad: nothing automatic to fall on

    def test_never_asks_about_other_tiles(self):
        for profile in (None, {}, {"rows": []}, {**DRIVE, "gun": True}):
            with self.subTest(profile=profile):
                self.profile = profile
                self.assertEqual(ls.check(self.gd), {"ready": True})

    def test_no_controller_at_all(self):
        self.assertTrue(self.ready())

    def test_missing_or_damaged_settings_launch_as_usual(self):
        self.ini("not an ini")
        self.assertEqual(ls.check(self.gd), {"ready": True})
        lp.ini_of(self.gd).unlink()
        self.assertEqual(ls.check(self.gd), {"ready": True})
        self.ini(DRIVE_INI)
        lp.sidecar_path(self.gd).write_text("{broken")
        self.assertEqual(ls.check(self.gd), {"ready": True})

    def test_reads_the_resting_bindings_after_a_crash(self):
        # The live file still holds the last launch (DualSense); .mad-restore is the real one.
        ini = lp.ini_of(self.gd)
        ini.with_name(ini.name + lp.RESTORE_SUFFIX).write_text(DRIVE_INI)
        self.ini(DRIVE_INI.replace(DS4, DS))
        self.assertFalse(self.ready(DS, DECK))


class Copy(Base):
    def _copy(self, src=DS4):
        before = lp.ini_of(self.gd).read_text()
        ok = ls.copy(self.gd, src)
        self.assertEqual(lp.ini_of(self.gd).read_text(), before)      # never touches lindbergh.ini
        return ok

    def test_one_driver_game_then_launch(self):
        self.assertTrue(self._copy())
        data = lp.load(self.gd)
        self.assertEqual(data["pads"], {DS: DRIVE_LAYOUT})
        self.assertTrue(data["single_player"])
        self.assertTrue(ls.check(self.gd)["ready"])
        # and the launch hook turns it into the DualShock layout, on the DualSense
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DS})
        want = DRIVE_INI.replace(DS4, DS).replace(f"{DS}_BTN_THUMBL", f"{DS4}_BTN_THUMBL")
        strip = [line.split("#")[0].rstrip() for line in want.splitlines()]
        self.assertEqual([line.split("#")[0].rstrip() for line in
                          lp.ini_of(self.gd).read_text().splitlines()], strip)

    def test_two_player_game_takes_player_1_only(self):
        self.profile = VERSUS
        self.ini(_versus_ini(DS4, DS4))
        self.assertTrue(self._copy())
        data = lp.load(self.gd)
        self.assertEqual(data["pads"][DS], {"BUTTON_1": "BTN_SOUTH", "BUTTON_UP": "ABS_HAT0Y_MIN",
                                            "COIN": "BTN_SELECT"})
        self.assertFalse(data["single_player"])

    def test_every_controller_it_fits_gets_it(self):
        self.profile = VERSUS
        self.ini(_versus_ini(DS4, XARC))
        self.connected = [DS, DS2, XARC2, DECK]
        self.assertTrue(self._copy())
        self.assertEqual(set(lp.load(self.gd)["pads"]), {DS, DS2})
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DS, "2": DS2})

    def test_a_partly_remapped_source_gives_its_whole_layout(self):
        # One button remapped on the DualShock 4: the launch keeps the rest from lindbergh.ini.
        lp.save(self.gd, {"pads": {DS4: {"PLAYER_1_COIN": "BTN_EAST", "PLAYER_1_BUTTON_1": ""}},
                          "priority": [DS4], "single_player": True})
        self.assertTrue(self._copy())
        self.assertEqual(lp.load(self.gd)["pads"][DS], {**DRIVE_LAYOUT, "PLAYER_1_COIN": "BTN_EAST"})

    def test_old_key_form_is_converted_for_every_controller(self):
        lp.save(self.gd, {"pads": {DS4: {"BUTTON_1": "BTN_EAST"}, XARC: {"BUTTON_1": "BTN_WEST"},
                                   DS: {"COIN": "BTN_MODE"}}, "priority": [DS4, XARC]})
        self.assertTrue(self._copy())
        pads = lp.load(self.gd)["pads"]
        self.assertEqual(pads[DS4], {"PLAYER_1_BUTTON_1": "BTN_EAST"})
        self.assertEqual(pads[XARC], {"PLAYER_1_BUTTON_1": "BTN_WEST"})
        self.assertEqual(pads[DS], {**DRIVE_LAYOUT, "PLAYER_1_BUTTON_1": "BTN_EAST",
                                    "PLAYER_1_COIN": "BTN_MODE"})
        self.connected = [XARC]                          # the X-Arcade still drives
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": XARC})
        self.assertIn(f'PLAYER_1_BUTTON_1 = "{XARC}_BTN_WEST"', lp.ini_of(self.gd).read_text())

    def test_keeps_everything_else(self):
        lp.save(self.gd, {"pads": {XARC: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}, DECK: {"PLAYER_1_BUTTON_1": "BTN_EAST"},
                                   DS: {"PLAYER_1_COIN": "BTN_MODE"}},
                          "priority": [XARC, DECK], "handheld_settings": {"res": "720"}})
        self.assertTrue(self._copy())
        data = lp.load(self.gd)
        self.assertEqual(data["priority"], [XARC, DECK, DS])
        self.assertEqual(lp.materialize(self.gd)["slots"], {"1": DS})    # docked: before the Deck
        lp.restore(self.gd)
        self.assertEqual(data["handheld_settings"], {"res": "720"})
        self.assertEqual(data["pads"][XARC], {"PLAYER_1_BUTTON_1": "BTN_SOUTH"})
        self.assertEqual(data["pads"][DS], {**DRIVE_LAYOUT, "PLAYER_1_COIN": "BTN_MODE"})   # yours wins

    def test_refusals_write_nothing(self):
        side = lp.sidecar_path(self.gd)
        self.assertFalse(self._copy(src=XARC))                       # no such layout
        self.connected = [XARC, DECK]                                # switched off meanwhile
        self.assertFalse(self._copy())
        self.connected = [DS, DECK]
        self.missing = {"BTN_TL"}
        self.assertFalse(self._copy())
        self.missing, self.profile = set(), None
        self.assertFalse(self._copy())
        self.assertFalse(side.exists())
        self.profile = DRIVE
        side.write_text("{broken")
        self.assertFalse(self._copy())
        self.assertEqual(side.read_text(), "{broken")


class Hardware(unittest.TestCase):
    """The two functions every other test here fakes."""

    def test_vidpid_reads_sysfs(self):
        with tempfile.TemporaryDirectory() as tmp:
            ids = Path(tmp) / "event7" / "device" / "id"
            ids.mkdir(parents=True)
            (ids / "vendor").write_text("054C\n")
            (ids / "product").write_text("0ce6\n")
            with mock.patch.object(lp, "Path", side_effect=lambda p: Path(
                    tmp if p == "/sys/class/input" else p)):
                self.assertEqual(lp.vidpid("/dev/input/event7"), "054c:0ce6")
                self.assertEqual(lp.vidpid("/dev/input/event8"), "")

    @unittest.skipUnless(importlib.util.find_spec("evdev"), "python-evdev not installed")
    def test_has_codes_checks_buttons_and_axes_separately(self):
        from evdev import ecodes as e
        dev = mock.Mock()
        dev.capabilities.return_value = {e.EV_KEY: [e.BTN_SOUTH, e.BTN_TL, e.ABS_Z],
                                         e.EV_ABS: [e.ABS_X, e.ABS_HAT0Y]}
        with mock.patch("evdev.InputDevice", return_value=dev):
            self.assertTrue(ls._has_codes("/x", ["BTN_SOUTH", "BTN_TL", "ABS_X", "ABS_HAT0Y_MIN"]))
            for missing in ("BTN_NORTH", "ABS_Z", "ABS_RX_MAX", "BTN_NO_SUCH"):
                self.assertFalse(ls._has_codes("/x", ["BTN_SOUTH", missing]), missing)
        with mock.patch("evdev.InputDevice", side_effect=OSError):
            self.assertFalse(ls._has_codes("/x", ["BTN_SOUTH"]))

    def test_playstation_names_and_ids(self):
        for tag in (DS, DS2, DS_CABLE, DS4, "DUALSENSE_EDGE_WIRELESS_CONTROLLER",
                    "SONY_INTERACTIVE_ENTERTAINMENT_WIRELESS_CONTROLLER"):
            self.assertTrue(ls._PS_TAG.match(tag), tag)
        for tag in (XARC, DECK, MOUSE, "WIRELESS_CONTROLLER_TOUCHPAD", "XBOX_WIRELESS_CONTROLLER"):
            self.assertFalse(ls._PS_TAG.match(tag), tag)
        self.assertTrue({"054c:0ce6", "054c:09cc", "054c:05c4", "054c:0df2"} <= ls._PS_PADS)


class MappingPage(Base):
    def test_both_pages_can_open_at_once(self):
        # "Set up controls" opens the controllers page and the button page together; both used to save
        # the same file in the same instant, and one of them failed.
        from lib.madsrv import lindbergh_cmds as lc
        with mock.patch.object(lc, "_gamedir", return_value=self.gd), \
                mock.patch.object(lc, "_profile_of", return_value=DRIVE), \
                ThreadPoolExecutor(2) as pool:
            for _ in range(60):
                lp.save(self.gd, {"pads": {}, "priority": []})       # no shape yet: opening heals it
                jobs = [pool.submit(lc._pads_get, {"titleid": "id4"}),
                        pool.submit(lc._pad_load, {"titleid": "id4", "tag": DS})]
                for job in jobs:
                    job.result()
        self.assertTrue(lp.load(self.gd)["single_player"])

    def test_controllers_page_ranks_the_deck_like_a_launch(self):
        from lib.madsrv import lindbergh_cmds as lc
        lp.save(self.gd, {"pads": {DECK: {"PLAYER_1_BUTTON_1": "BTN_EAST"},
                                   DS: {"PLAYER_1_BUTTON_1": "BTN_SOUTH"}}, "priority": [DECK, DS]})
        with mock.patch.object(lc, "_gamedir", return_value=self.gd), \
                mock.patch.object(lc, "_profile_of", return_value=DRIVE):
            res = lc._pads_get({"titleid": "id4"})
            self.assertEqual([p["tag"] for p in res["pads"]], [DS, DECK])
            self.assertIn("While docked", res["caption"])
            self.handheld = True
            self.assertEqual([p["tag"] for p in lc._pads_get({"titleid": "id4"})["pads"]], [DECK, DS])


class Cli(Base):
    def _main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            return ls.main(["x", *args]), out.getvalue()

    def test_check_prints_one_json_line(self):
        rc, out = self._main("check", str(self.gd))
        self.assertEqual((rc, out.count("\n"), json.loads(out)["ready"]), (0, 1, False))

    def test_a_crash_answers_ready(self):
        with mock.patch.object(ls, "check", side_effect=RuntimeError("boom")):
            rc, out = self._main("check", str(self.gd))
        self.assertEqual((rc, json.loads(out)["ready"]), (0, True))

    def test_copy_exit_code(self):
        self.assertEqual(self._main("copy", str(self.gd), DS4)[0], 0)
        self.assertEqual(self._main("copy", str(self.gd), XARC)[0], 1)
        with mock.patch.object(ls, "copy", side_effect=RuntimeError("boom")):
            self.assertEqual(self._main("copy", str(self.gd), DS4)[0], 1)
        self.assertEqual(self._main("nonsense")[0], 2)


if __name__ == "__main__":
    unittest.main()
