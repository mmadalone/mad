"""lib/proc_guard, the process guards, against a fake /proc tree.

Nothing here looks at what really runs on the machine: the tests point
proc_guard._PROC at a temp folder holding one directory per fake process, or fake
pgrep's output.

Run: python3 -m unittest tests.test_proc_guard -v
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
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
        # Complete, as in the real /proc: only its name keeps it out.
        fake_proc(self.root, {"self": ("python3", ["python3"])})
        self.assertEqual([p[0] for p in proc_guard._processes()], [7])

    def test_a_process_that_vanished_is_skipped(self):
        self.put(p7=("sleep", ["sleep"]))
        os.makedirs(os.path.join(self.root, "8"))     # no cmdline, no comm
        self.assertEqual([p[0] for p in proc_guard._processes()], [7])

    def test_a_process_that_cannot_be_read_is_skipped(self):
        self.put(p7=("sleep", ["sleep"]))
        os.makedirs(os.path.join(self.root, "8", "cmdline"))     # a folder: read fails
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

    def test_esde_and_its_game_are_both_reported(self):
        # The normal case in Game Mode: ES-DE is a Steam shortcut itself.
        self.put(p1=("reaper", [REAPER, "SteamLaunch", "AppId=3250635768", "--",
                                "/home/deck/Applications/ES-DE.AppImage"]),
                 p2=("reaper", [REAPER, "SteamLaunch", "AppId=4108777888", "--",
                                "/x/P.sh"]))
        self.assertEqual(self.ids(), {3250635768, 4108777888})

    def test_other_processes_do_not_stop_the_search(self):
        # Kernel threads have no arguments; an argument need not be UTF-8.
        self.put(p2=("kthreadd", []), p3=("x", ["/x/odd"]),
                 p6=("reaper", [REAPER, "SteamLaunch", "AppId=220", "--", "x"]))
        with open(os.path.join(self.root, "3", "cmdline"), "wb") as f:
            f.write(b"/x/\xff\0")
        self.assertEqual(self.ids(), {220})

    def test_the_rule_of_parseCmdline(self):
        for args, want in (
                (["Other", "AppId=41", "--", "x"], set()),
                (["SteamLaunch", "-v", "AppId=41", "--", "x"], {41}),
                (["SteamLaunch", "AppId=41", "AppId=42", "--", "x"], {41}),
                (["SteamLaunch", "AppId=x", "AppId=42", "--", "x"], set()),
                (["SteamLaunch", "AppId=", "--", "x"], set()),
                (["SteamLaunch", "AppId=+41", "--", "x"], set()),
                (["SteamLaunch", "AppId=4294967295", "--", "x"], {4294967295})):
            self.put(p1=("reaper", [REAPER, *args]))
            self.assertEqual(self.ids(), want, args)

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
        assert cmd[:2] == ["pgrep", "-af"], cmd
        pattern = cmd[-1]
        hits = [f"{100 + i} {ln}\n" for i, ln in enumerate(lines)
                if re.search(pattern, ln)]
        return subprocess.CompletedProcess(cmd, 0 if hits else 1, "".join(hits), "")
    return mock.patch.object(proc_guard.subprocess, "run", side_effect=fake)


class UploadIsNotAnEmulator(unittest.TestCase):
    def setUp(self):
        self.excl = _excl_rclone()
        self.upload = self.upload_of("/home/deck/.config/retroarch")

    def upload_of(self, folder):
        # As deck-cloud.sh runs it: $BIN/rclone by its full path, one copy per folder.
        return ["/home/deck/Emulation/tools/bin/rclone", "copy", folder,
                "s4:steamdeck/precious/x", *self.excl, "-L", "--bwlimit", "0"]

    def running(self, *cmds, names=("ryujinx", "eden", "citron")):
        with _pgrep_says(*cmds):
            return [proc_guard.emulator_running(n) for n in names]

    def test_the_exclude_list_really_names_the_emulators(self):
        joined = " ".join(self.upload)
        self.assertIn("ryujinx/games/**", joined)

    def test_plain_upload_line(self):
        self.assertEqual(self.running(" ".join(self.upload)), [False] * 3)

    def test_upload_of_the_emulators_own_folders(self):
        for folder in ("Ryujinx", "eden", "citron"):
            line = " ".join(self.upload_of(f"/home/deck/.local/share/{folder}"))
            self.assertEqual(self.running(line), [False] * 3, folder)

    def test_every_tool_and_shell(self):
        for prog in ("rclone", "tar", "du", "rsync", "nice", "ionice"):
            line = f"/usr/bin/{prog} /x/Ryujinx /x/eden /x/citron"
            self.assertEqual(self.running(line), [False] * 3, prog)
        for shell in ("bash", "sh", "dash", "zsh"):
            line = f"/bin/{shell} /x/deck-backup.sh Ryujinx eden citron"
            self.assertEqual(self.running(line), [False] * 3, shell)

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
            for path in (f"/roms/{word}/g.nsp", f"/roms/Cirque {word} Soleil.nsp"):
                line = f"/home/deck/Applications/Ryujinx.AppImage {path}"
                self.assertEqual(self.running(line), [True, False, False], path)

    def test_shell_with_a_game_path_naming_a_script_late_still_counts(self):
        line = "bash /x/run.sh --a --b /y/deck-cloud.sh /z/Ryujinx.AppImage"
        self.assertEqual(self.running(line), [True, False, False])


# One table of realistic process entries: name -> (comm, argv).
_FLATPAK = ["flatpak", "run"]
_BWRAP = ["bwrap", "--args", "76", "--"]
TABLE = {
    "retroarch": ("retroarch", ["/usr/bin/retroarch", "-L", "core.so", "g.zip"]),
    "dolphin-emu": ("dolphin-emu", ["/usr/bin/dolphin-emu", "-b", "-e", "g.rvz"]),
    "cemu": ("Cemu", ["/usr/bin/Cemu", "-g", "g.wua"]),
    "rpcs3": ("rpcs3", ["/usr/bin/rpcs3", "--no-gui", "g.iso"]),
    "supermodel": ("supermodel", ["/usr/bin/supermodel", "g.zip", "-fullscreen"]),
    "pcsx2-qt": ("pcsx2-qt", ["/usr/bin/pcsx2-qt", "-batch", "g.iso"]),
    "pcsx2x6 mount": ("pcsx2-qt", ["/tmp/.mount_pcsx2x6Ab12/usr/bin/pcsx2-qt",
                                   "g.iso"]),
    # `flatpak run` is there for an instant only, then it has become bwrap with the
    # program (and its own line inside the sandbox). Firefox runs the same way here.
    "xemu launcher": ("flatpak", _FLATPAK + ["app.xemu.xemu", "-dvd_path", "g.iso"]),
    "xemu bwrap": ("bwrap", _BWRAP + ["xemu", "-dvd_path", "/roms/xbox/g.iso"]),
    "xemu app": ("xemu", ["xemu", "-dvd_path", "/roms/xbox/g.iso"]),
    "ppsspp launcher": ("flatpak", _FLATPAK + ["org.ppsspp.PPSSPP", "g.iso"]),
    "ppsspp bwrap": ("bwrap", _BWRAP + ["PPSSPPSDL", "/roms/psp/g.iso"]),
    "ppsspp app": ("PPSSPPSDL", ["/app/bin/PPSSPPSDL", "g.iso"]),
    "flycast launcher": ("flatpak", _FLATPAK + ["org.flycast.Flycast", "g.chd"]),
    "flycast bwrap": ("bwrap", _BWRAP + ["flycast", "/roms/dreamcast/g.chd"]),
    "flycast app": ("flycast", ["/app/bin/flycast", "g.chd"]),
    "duckstation launcher": ("flatpak", _FLATPAK
                             + ["org.duckstation.DuckStation", "g.chd"]),
    "duckstation AppImage": ("DuckStation.App", [
        "/home/deck/Applications/DuckStation.AppImage", "-batch", "g.chd"]),
    "duckstation app": ("duckstation-qt", [
        "/tmp/.mount_DuckStx/usr/bin/duckstation-qt", "g.chd"]),
    "another flatpak": ("bwrap", _BWRAP + ["firefox", "https://example.org/xemu-guide"]),
    "retroarch flatpak, flycast core": ("retroarch", [
        "retroarch", "-L", "/var/config/retroarch/cores/flycast_libretro.so", "g.chd"]),
    "upload of the xemu folder": ("rclone", [
        "/home/deck/Emulation/tools/bin/rclone", "copy", "/home/deck/Emulation/storage/xemu",
        "s4:x"]),
    "model2": ("umu-run", ["python3", "/usr/bin/umu-run", "./EMULATOR.EXE", "vf2"]),
    "model2 wine": ("EMULATOR.EXE", ["Z:\\home\\deck\\m2\\EMULATOR.EXE", "vf2"]),
    "ikemen": ("Ikemen_GO_Linux", ["./Ikemen_GO_Linux", "-p1.ai", "1"]),
    "hypseus": ("hypseus.bin", ["/home/deck/hypseus/hypseus.bin", "lair",
                                "vldp", "-framefile", "lair.txt"]),
    "shadps4": ("Shadps4-qt", ["/tmp/.mount_Shadps4Cd34/usr/bin/Shadps4-qt",
                               "g.pkg"]),
    "eden": ("eden", ["/home/deck/Applications/eden.AppImage", "-f", "-g", "g.nsp"]),
    "citron": ("citron", ["/tmp/.mount_citronEf56/usr/bin/citron", "-f", "g.nsp"]),
    "ryujinx": ("Ryujinx", ["/home/deck/Applications/Ryujinx.AppImage", "g.nsp"]),
    "quit watcher": ("python3", ["python3", "quit-combo-watcher.py", "--quit-cmd",
                                 "pkill -TERM -f 'Eden|Yuzu|Suyu|Ryujinx'; sleep 2"]),
    "claude naming ES-DE": ("claude", ["claude", "daemon", "run", "--cwd",
                                       "/home/deck/esde-build/ES-DE"]),
    "upload": ("rclone", ["nice", "-n", "19", "ionice", "-c", "3", "rclone", "copy",
                          "/home/deck/.config", "mega:s", "--exclude",
                          "ryujinx/games/**", "--exclude", "pcsx2/textures/**"]),
    "upload by script": ("bash", ["/bin/bash", "/x/deck-cloud.sh", "push",
                                  "Ryujinx", "eden", "citron"]),
    "launcher script": ("pcsx2-qt.sh", ["/bin/bash", "/x/launchers/pcsx2-qt.sh", "g"]),
    "filtered word in a game path": ("retroarch", ["/usr/bin/retroarch",
                                                   "/roms/reaper/g.zip"]),
    "eden without arguments": ("eden", []),
    "tool path with a space": ("rclone", ["/x/my tools/rclone", "copy", "ryujinx"]),
    "idle shell": ("bash", ["-bash"]),
    "kernel thread": ("kworker/0:1", []),
}


class StaysInStepWithEmulatorRunning(ProcTree):
    """running_emulators() (one /proc pass) and emulator_running(name) (one pgrep
    each) must give the same verdict for every name. The fake pgrep below works on
    the same table, with pgrep's own semantics: -x compares the process name
    fully, -f searches the arguments joined with spaces."""

    def fake_pgrep(self, entries):
        def fake(cmd, **_kw):
            flag, pattern = cmd[1], cmd[2]
            assert flag in ("-x", "-af"), cmd
            hits = []
            for i, (comm, argv) in enumerate(entries):
                if flag == "-x":
                    ok = re.fullmatch(pattern, comm) is not None
                else:
                    ok = re.search(pattern, " ".join(argv) if argv else comm)
                if ok:
                    hits.append(f"{100 + i} {' '.join(argv) if argv else comm}\n")
            return subprocess.CompletedProcess(cmd, 0 if hits else 1,
                                               "".join(hits), "")
        return mock.patch.object(proc_guard.subprocess, "run", side_effect=fake)

    def both(self, entries):
        for d in os.listdir(self.root):
            shutil.rmtree(os.path.join(self.root, d))
        fake_proc(self.root, {i + 1: e for i, e in enumerate(entries)})
        with self.fake_pgrep(entries):
            by_pgrep = {n for n in proc_guard.EMULATOR_PROCS
                        if proc_guard.emulator_running(n)}
        return proc_guard.running_emulators(), by_pgrep

    def test_every_entry_alone(self):
        for label, entry in TABLE.items():
            mine, theirs = self.both([entry])
            self.assertEqual(mine, theirs, label)

    def test_the_whole_table_at_once(self):
        mine, theirs = self.both(list(TABLE.values()))
        self.assertEqual(mine, theirs)
        # Every emulator has a row, so a new entry needs one too.
        self.assertEqual(mine, set(proc_guard.EMULATOR_PROCS))

    def test_one_walk_over_the_process_list(self):
        with mock.patch.object(proc_guard, "_processes",
                               wraps=proc_guard._processes) as walk:
            proc_guard.running_emulators()
        walk.assert_called_once()

    def test_some_verdicts_are_what_we_expect(self):
        expect = {
            "upload": set(), "upload by script": set(), "quit watcher": set(),
            "claude naming ES-DE": set(), "idle shell": set(),
            "kernel thread": set(), "ryujinx": {"ryujinx"},
            "launcher script": set(), "eden without arguments": {"eden"},
            "filtered word in a game path": {"retroarch"},
            "eden": {"eden"}, "citron": {"citron"}, "xemu launcher": {"xemu"},
            "xemu bwrap": {"xemu"}, "xemu app": {"xemu"},
            "ppsspp bwrap": {"ppsspp"}, "ppsspp app": {"ppsspp"},
            "flycast bwrap": {"flycast"}, "flycast app": {"flycast"},
            "duckstation AppImage": {"duckstation"}, "duckstation app": {"duckstation"},
            "another flatpak": set(), "upload of the xemu folder": set(),
            "retroarch flatpak, flycast core": {"retroarch"},
            "model2": {"model2"}, "ikemen": {"mugen"}, "hypseus": {"hypseus"},
            "shadps4": {"shadps4"}, "retroarch": {"retroarch"},
            "pcsx2x6 mount": {"pcsx2", "pcsx2x6"},
        }
        for label, want in expect.items():
            mine, _ = self.both([TABLE[label]])
            self.assertEqual(mine, want, label)

    def test_unlistable_proc_raises(self):
        with mock.patch.object(proc_guard, "_PROC",
                               os.path.join(self.root, "missing")):
            with self.assertRaises(OSError):
                proc_guard.running_emulators()


if __name__ == "__main__":
    unittest.main()
