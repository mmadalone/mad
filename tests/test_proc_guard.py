"""lib/proc_guard, the process guards, against a fake /proc tree.

Nothing here looks at what really runs on the machine: every test points
proc_guard._PROC at a temp folder holding one directory per fake process.

Run: python3 -m unittest tests.test_proc_guard -v
"""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from lib import proc_guard

REAPER = "/home/deck/.local/share/Steam/ubuntu12_32/reaper"


def fake_proc(root: str, procs: dict) -> None:
    """Write {pid: (comm, argv)} under ``root`` the way /proc lays it out."""
    for pid, (comm, argv) in procs.items():
        d = os.path.join(root, str(pid))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "comm"), "w") as f:
            f.write(comm + "\n")
        with open(os.path.join(d, "cmdline"), "wb") as f:
            f.write(b"".join(a.encode() + b"\0" for a in argv))


class ProcTree(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        patch = mock.patch.object(proc_guard, "_PROC", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, **by_pid):
        fake_proc(self.root, {int(k[1:]): v for k, v in by_pid.items()})


class ProcessListing(ProcTree):
    def test_comm_and_argv_are_split_cleanly(self):
        self.put(p7=("sleep", ["/usr/bin/sleep", "5"]))
        self.assertEqual(list(proc_guard._processes()),
                         [(7, "sleep", ["/usr/bin/sleep", "5"])])

    def test_non_numeric_entries_are_ignored(self):
        self.put(p7=("sleep", ["sleep"]))
        os.makedirs(os.path.join(self.root, "self"))
        self.assertEqual([p[0] for p in proc_guard._processes()], [7])

    def test_a_process_that_vanished_is_skipped(self):
        self.put(p7=("sleep", ["sleep"]))
        os.makedirs(os.path.join(self.root, "8"))     # no cmdline, no comm
        self.assertEqual([p[0] for p in proc_guard._processes()], [7])

    def test_unlistable_proc_raises(self):
        with mock.patch.object(proc_guard, "_PROC",
                               os.path.join(self.root, "missing")):
            with self.assertRaises(OSError):
                list(proc_guard._processes())


class RunningSteamAppids(ProcTree):
    def ids(self):
        return proc_guard.running_steam_appids()

    def test_shortcut_launcher_line(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=4108777888",
                                "--", "/x/game.sh"]))
        self.assertEqual(self.ids(), {4108777888})

    def test_steam_game_line(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=220", "--",
                                "/home/deck/.steam/steam/ubuntu12_32/"
                                "steam-launch-wrapper", "--", "/x/hl2.sh"]))
        self.assertEqual(self.ids(), {220})

    def test_esde_own_line_counts(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=3250635768", "--",
                                "/home/deck/Applications/ES-DE.AppImage"]))
        self.assertEqual(self.ids(), {3250635768})

    def test_words_only_after_the_separator_do_not_count(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "--", "AppId=99"]))
        self.assertEqual(self.ids(), set())

    def test_shell_with_the_whole_text_in_one_argument(self):
        self.put(p1=("bash", ["bash", "-c",
                              f"{REAPER} SteamLaunch AppId=4108 -- /x/g.sh"]))
        self.assertEqual(self.ids(), set())

    def test_other_program_naming_the_words(self):
        self.put(p1=("grep", ["grep", "SteamLaunch", "AppId=4108"]))
        self.assertEqual(self.ids(), set())

    def test_appid_zero_is_refused(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=0", "--", "x"]))
        self.assertEqual(self.ids(), set())

    def test_eleven_digits_are_refused(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=00000000001",
                                "--", "x"]))
        self.assertEqual(self.ids(), set())

    def test_above_32_bits_is_refused(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=4294967296",
                                "--", "x"]))
        self.assertEqual(self.ids(), set())

    def test_non_ascii_digits_are_refused(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=٤١",
                                "--", "x"]))
        self.assertEqual(self.ids(), set())

    def test_too_few_arguments(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch"]))
        self.assertEqual(self.ids(), set())

    def test_a_vanished_process_does_not_hide_the_others(self):
        os.makedirs(os.path.join(self.root, "5"))
        self.put(p6=("reaper", [REAPER, "SteamLaunch", "AppId=220", "--", "x"]))
        self.assertEqual(self.ids(), {220})

    def test_unlistable_proc_raises(self):
        with mock.patch.object(proc_guard, "_PROC",
                               os.path.join(self.root, "missing")):
            with self.assertRaises(OSError):
                proc_guard.running_steam_appids()


class SteamAppRunning(ProcTree):
    def test_running_and_not(self):
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=4108", "--", "x"]))
        self.assertTrue(proc_guard.steam_app_running(4108))
        self.assertFalse(proc_guard.steam_app_running(4109))

    def test_signed_id_is_accepted(self):
        unsigned = 0xF4E30020
        self.put(p1=("reaper", [REAPER, "SteamLaunch", f"AppId={unsigned}",
                                "--", "x"]))
        self.assertTrue(proc_guard.steam_app_running(unsigned))
        self.assertTrue(proc_guard.steam_app_running(unsigned - (1 << 32)))

    def test_unlistable_proc_is_false(self):
        with mock.patch.object(proc_guard, "_PROC",
                               os.path.join(self.root, "missing")):
            self.assertFalse(proc_guard.steam_app_running(4108))

    def test_junk_id_is_false(self):
        self.assertFalse(proc_guard.steam_app_running("junk"))
        self.assertFalse(proc_guard.steam_app_running(None))


if __name__ == "__main__":
    unittest.main()
