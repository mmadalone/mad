"""lib/proc_guard, the process guards, against a fake /proc tree.

Nothing here looks at what really runs on the machine: every test points
proc_guard._PROC at a temp folder holding one directory per fake process.

Run: python3 -m unittest tests.test_proc_guard -v
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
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


DECK_CLOUD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "deck-cloud.sh")


def _excl_rclone() -> list:
    """The EXCL_RCLONE array of deck-cloud.sh, parsed from the file so this test
    follows future changes to the exclude list."""
    with open(DECK_CLOUD) as f:
        lines = f.read().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("EXCL_RCLONE=("))
    out: list = []
    for i in range(start, len(lines)):
        text = lines[i]
        if i == start:
            text = text[len("EXCL_RCLONE=("):]
        tokens = shlex.split(text, comments=True)
        if ")" in tokens:
            out += tokens[:tokens.index(")")]
            return out
        out += tokens
    raise AssertionError("EXCL_RCLONE is not closed")


def _pgrep_says(*lines: str):
    """A fake subprocess.run for `pgrep -af PATTERN`: prints the 'pid cmdline'
    lines whose command line matches the pattern, exit 1 when none do."""
    def fake(cmd, **_kw):
        pattern = cmd[-1]
        hits = [f"{100 + i} {ln}\n" for i, ln in enumerate(lines)
                if re.search(pattern, ln)]
        return subprocess.CompletedProcess(cmd, 0 if hits else 1, "".join(hits), "")
    return mock.patch.object(proc_guard.subprocess, "run", side_effect=fake)


class UploadIsNotAnEmulator(unittest.TestCase):
    def setUp(self):
        self.excl = _excl_rclone()
        self.upload = ["rclone", "copy", "/home/deck/.config", "mega:saves",
                       *self.excl, "-L", "--bwlimit", "2M"]

    def running(self, *cmds, names=("ryujinx", "eden", "citron")):
        with _pgrep_says(*cmds):
            return [proc_guard.emulator_running(n) for n in names]

    def test_the_exclude_list_really_names_the_emulators(self):
        joined = " ".join(self.upload)
        self.assertIn("ryujinx/games/**", joined)

    def test_plain_upload_line(self):
        self.assertEqual(self.running(" ".join(self.upload)), [False] * 3)

    def test_nice_and_ionice_wrappers(self):
        line = " ".join(["nice", "-n", "19", "ionice", "-c", "3", *self.upload])
        self.assertEqual(self.running(line), [False] * 3)
        line = " ".join(["ionice", "-c", "3", "nice", "-n", "19", *self.upload])
        self.assertEqual(self.running(line), [False] * 3)

    def test_shell_running_the_backup_scripts(self):
        for script in ("deck-cloud.sh", "deck-backup.sh"):
            line = f"/bin/bash /home/deck/Emulation/tools/launchers/{script} ryujinx"
            self.assertEqual(self.running(line), [False] * 3, line)
            line = f"bash -x /home/deck/Emulation/tools/launchers/{script} Ryujinx"
            self.assertEqual(self.running(line), [False] * 3, line)

    def test_real_ryujinx_appimage_still_counts(self):
        line = "/home/deck/Applications/Ryujinx.AppImage /roms/switch/game.nsp"
        self.assertEqual(self.running(line), [True, False, False])

    def test_upload_beside_a_real_emulator_still_counts(self):
        real = "/home/deck/Applications/Ryujinx.AppImage /roms/switch/game.nsp"
        self.assertEqual(self.running(" ".join(self.upload), real),
                         [True, False, False])

    def test_game_path_with_rclone_or_tar_still_counts(self):
        for word in ("rclone", "tar", "du", "rsync", "nice"):
            line = f"/home/deck/Applications/Ryujinx.AppImage /roms/{word}/g.nsp"
            self.assertEqual(self.running(line), [True, False, False], word)

    def test_shell_with_a_game_path_naming_a_script_late_still_counts(self):
        line = "bash /x/run.sh --a --b /y/deck-cloud.sh /z/Ryujinx.AppImage"
        self.assertEqual(self.running(line), [True, False, False])


if __name__ == "__main__":
    unittest.main()
