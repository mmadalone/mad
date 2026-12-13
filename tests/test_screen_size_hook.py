"""hooks/game-end/00-a-screen-size-restore.sh: after a Steam game ES-DE gets its own screen size back.

Runs the real hook with fake xprop and xwininfo commands and a temporary HOME; no display is touched.
Run: python3 -m unittest tests.test_screen_size_hook -v
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "hooks" / "game-end" / "00-a-screen-size-restore.sh"

XPROP = r'''#!/usr/bin/env bash
disp="$2"
case "$*" in
  *-set*) echo "$*" >> "$FAKE/set" ;;
  *GAMESCOPE_XWAYLAND_SERVER_ID*)
    f="$FAKE/id$disp"; if [ -f "$f" ]; then echo "GAMESCOPE_XWAYLAND_SERVER_ID(CARDINAL) = $(cat "$f")"
    else echo "GAMESCOPE_XWAYLAND_SERVER_ID:  not found."; fi ;;
esac
'''
XWININFO = '''#!/usr/bin/env bash
[ -f "$FAKE/size" ] || exit 1
read -r w h < "$FAKE/size"
printf '\\nxwininfo: Window id: 0x345 (the root window)\\n\\n  Width: %s\\n  Height: %s\\n  Depth: 24\\n' "$w" "$h"
'''


class ScreenSizeHook(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp(prefix="mad-screen-size-"))
        self.addCleanup(shutil.rmtree, self.t, True)
        for name, text in (("xprop", XPROP), ("xwininfo", XWININFO)):
            p = self.t / "bin" / name
            p.parent.mkdir(exist_ok=True)
            p.write_text(text)
            p.chmod(0o755)
        (self.t / "ES-DE" / "logs").mkdir(parents=True)

    def run_hook(self, size="1280 720", log="Application resolution: 1920x1080", ids=((":0", 0), (":1", 1)),
                 display=":1"):
        for name, text in (("size", size),) + tuple(("id" + d, str(i)) for d, i in ids):
            if text is not None:
                (self.t / name).write_text(text + "\n")
        if log is not None:
            (self.t / "ES-DE" / "logs" / "es_log.txt").write_text(
                "Dec 13 22:23:28 Info:   Display resolution: 1280x800\nDec 13 22:23:28 Info:   " + log + "\n")
        env = {"HOME": str(self.t), "PATH": "%s/bin:%s" % (self.t, os.environ["PATH"]), "FAKE": str(self.t)}
        if display:
            env["DISPLAY"] = display
        r = subprocess.run(["bash", str(HOOK), "rom", "name", "steam", "Valve Steam"], env=env,
                           capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        f = self.t / "set"
        return f.read_text().splitlines() if f.exists() else []

    def test_a_different_size_is_set_back_once_on_steams_screen(self):
        self.assertEqual(self.run_hook(), [
            "-display :0 -root -f GAMESCOPE_XWAYLAND_MODE_CONTROL 32c "
            "-set GAMESCOPE_XWAYLAND_MODE_CONTROL 1,1920,1080,0"])
        log = (self.t / "Emulation" / "storage" / "controller-router" / "router.log").read_text()
        self.assertIn("1280x720, back to ES-DE's 1920x1080", log)

    def test_handheld_size_and_another_screen_number(self):
        got = self.run_hook(size="1920 1200", log="Application resolution: 1280x800", display=":2",
                            ids=((":0", 0), (":2", 2)))
        self.assertTrue(got[0].endswith(" 2,1280,800,0"), got)

    def test_nothing_happens_when_the_size_is_right(self):
        self.assertEqual(self.run_hook(size="1920 1080"), [])
        self.assertFalse((self.t / "Emulation").exists())

    def test_nothing_happens_outside_game_mode_or_without_facts(self):
        for kw in (dict(ids=()),                                   # Desktop Mode: no gamescope
                   dict(ids=((":0", 0),), display=":0"),           # ES-DE on Steam's own screen
                   dict(ids=((":1", 1),)),                         # :0 is not gamescope's first screen
                   dict(display=None), dict(log=None), dict(log="nothing useful"),
                   dict(log="Application resolution: 0x0"), dict(size=None)):
            with self.subTest(kw):
                for f in self.t.glob("id*"):
                    f.unlink()
                for f in (self.t / "size", self.t / "ES-DE" / "logs" / "es_log.txt"):
                    f.unlink(missing_ok=True)
                self.assertEqual(self.run_hook(**kw), [])

    def test_it_runs_before_every_other_game_end_hook(self):
        self.assertEqual(sorted(p.name for p in HOOK.parent.iterdir())[0], HOOK.name)
        self.assertTrue(os.access(HOOK, os.X_OK))


if __name__ == "__main__":
    unittest.main()
