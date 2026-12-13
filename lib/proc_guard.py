"""
proc_guard.py — shared "is process X running?" guards for the launcher tools.

Canonicalises the pgrep-based checks that were copy-pasted inline across the
repo (steam-collection-sync.py:83, lib/madsrv/systems_cmds.py:53
``_retroarch_running``, dolphin-wii-mode.sh:32). The point of every one of these
is the same: REFUSE a config/gamelist write while the app that OWNS that file is
live, because it rewrites the file on exit and would silently clobber our edit
(ES-DE rewrites gamelists, RetroArch rewrites its cfgs, the standalone emulators
rewrite their configs).

Pure stdlib; safe to import either from a top-level script
(``from lib.proc_guard import esde_running``) or from a sibling lib module
(``from . import proc_guard``).
"""
from __future__ import annotations

import os
import re
import subprocess
from typing import Iterator

__all__ = ["process_running", "esde_running", "abort_if_esde_running",
           "emulator_running", "retroarch_running", "EMULATOR_PROCS",
           "steam_app_running", "running_steam_appids", "running_emulators"]

# Where the process list is read from. A module constant so tests can point it at
# a fake tree instead of depending on what happens to run on this machine.
_PROC = "/proc"

# The ES-DE process matches BOTH the AppImage process name 'ES-DE' AND the
# legacy 'emulationstation' binary — the alternation is intentional, do NOT
# "simplify" it to just 'ES-DE' (it would stop matching the legacy binary).
ESDE_PATTERN = "ES-DE|emulationstation"

# Command lines that mention an emulator's name but are NOT the emulator. Our own
# controller-router quit machinery names EVERY Switch/standalone emulator in its
# argv — the quit-combo-watcher is launched with
#   --quit-cmd "pkill -TERM -f 'Eden|Yuzu|Suyu|Ryujinx'; sleep 2; pkill -KILL ..."
# so a plain `pgrep -f Ryujinx` (or `Eden`) matches the WATCHER and its pkill
# command and FALSELY reports the emulator as running. That false "running"
# blocks MAD's config/input writes ("close <emu> first" / EBUSY) even though no
# emulator is live — the same false-positive class as the pcsx2-qt loose-pgrep
# bug. These tokens never appear in a real emulator's own command line, so an
# `-f` match consisting only of these is discarded.
# A claude-code daemon/agent process can carry an ES-DE path in its argv (e.g.
# `claude daemon run ... "cwd":"/home/deck/esde-build/ES-DE"`), so `pgrep -f
# 'ES-DE'` matches it and FALSELY reports the emulator as running, blocking
# gamelist writes. A real ES-DE process never has 'claude' in its own argv, so
# dropping any matched line that also names claude is safe (same false-positive
# class as the quit machinery below).
# Steam's launcher wrapper is the same class again: launching ES-DE from Game Mode
# leaves `.../ubuntu12_32/reaper SteamLaunch AppId=... -- .../ES-DE.AppImage` in the
# process table, and that reaper can OUTLIVE ES-DE by hours when it still has another
# child (measured 2026-08-01: a 16h-old reaper holding a deck-cloud.sh push, with no
# ES-DE process anywhere). `pgrep -f 'ES-DE'` matches the reaper's argv and falsely
# reports ES-DE as running, blocking every gamelist write. The reaper is only ever the
# WRAPPER — a live ES-DE always shows its own process too — so dropping reaper /
# SteamLaunch lines can't hide a genuinely running ES-DE.
_FALSE_POSITIVE_RE = re.compile(
    r"quit-combo-watcher|\bpkill\b|\bpgrep\b|\bclaude\b|\breaper\b|\bSteamLaunch\b")


# Programs that only carry an emulator's NAME in their arguments. The save upload
# after a game is `nice ionice rclone copy ... --exclude 'ryujinx/games/**' ...`
# (EXCL_RCLONE in deck-cloud.sh), so a plain `pgrep -f '[Rr]yujinx'` found it and
# MAD believed Ryujinx was running for minutes after every game, refusing settings
# writes. Matching on the program (argv[0]) rather than adding words to
# _FALSE_POSITIVE_RE is deliberate: a game path may contain such words (a ROM
# folder called "tar" or "rclone") and a word filter would hide a running emulator.
_NAME_ONLY_PROGRAMS = frozenset({"rclone", "tar", "du", "rsync", "nice", "ionice"})
_SHELLS = frozenset({"bash", "sh", "dash", "zsh"})
_BACKUP_SCRIPTS = frozenset({"deck-cloud.sh", "deck-backup.sh"})


def _only_names_an_emulator(argv: list[str]) -> bool:
    """True iff this process merely NAMES an emulator in its arguments: a copy,
    archive or size tool (or the nice/ionice wrapper of one), or a shell running
    our own backup scripts, which carry the emulator folders in their excludes."""
    if not argv:
        return False
    prog = os.path.basename(argv[0])
    if prog in _NAME_ONLY_PROGRAMS:
        return True
    if prog in _SHELLS:
        return any(os.path.basename(a) in _BACKUP_SCRIPTS for a in argv[1:3])
    return False


def process_running(pattern: str, *, exact: bool = False) -> bool:
    """True iff pgrep finds a live process matching ``pattern``.

    ``exact=False`` (default) → ``pgrep -f pattern``: matches against the full
    command line, and ``pattern`` may be an extended regex (e.g.
    ``'ES-DE|emulationstation'``). Matches that are only our own quit machinery
    (quit-combo-watcher / pkill / pgrep — see ``_FALSE_POSITIVE_RE``) are
    ignored, so naming an emulator in a kill command can't masquerade as the
    emulator running. So are copy and archive tools and our backup scripts
    (``_only_names_an_emulator``): never use this search to ask whether one of
    THOSE, or Steam's reaper, is running, the answer would always be no.
    ``exact=True`` → ``pgrep -x pattern``: the process NAME must equal ``pattern``
    exactly (mirrors ``systems_cmds._retroarch_running``'s ``pgrep -x retroarch``);
    argv can't false-positive, so no filtering needed.

    Never raises — any failure to even spawn pgrep is treated as "not running"
    (same try/except as ``_retroarch_running``), so a guard can never itself
    crash the caller it is meant to protect.
    """
    try:
        if exact:
            return subprocess.run(["pgrep", "-x", pattern],
                                  capture_output=True).returncode == 0
        # -f: inspect each matching command line (`-a`) and keep only matches
        # that are NOT our own quit machinery.
        out = subprocess.run(["pgrep", "-af", pattern],
                             capture_output=True, text=True)
        if out.returncode != 0:
            return False
        for line in out.stdout.splitlines():
            cmd = line.split(" ", 1)[1] if " " in line else line
            # pgrep -af joins the arguments with spaces, so this split is only
            # approximate: a program path with a space is cut short. A tool then
            # counts as running, the safe side. The other way round needs an
            # emulator inside a folder that begins with one of the tool words and
            # a space ("nice games/..."), which no emulator of ours lives in.
            if (not _FALSE_POSITIVE_RE.search(cmd)
                    and not _only_names_an_emulator(cmd.split(" "))):
                return True
        return False
    except Exception:
        return False


def esde_running() -> bool:
    """True iff ES-DE (AppImage 'ES-DE' or legacy 'emulationstation') is up."""
    return process_running(ESDE_PATTERN)


def _processes() -> Iterator[tuple[int, str, list[str]]]:
    """Yield (pid, comm, argv) for every process, from ONE listing of ``_PROC``.
    argv is /proc/<pid>/cmdline split at NUL (no empty trailing item), comm is
    /proc/<pid>/comm without its newline. A process that vanishes or cannot be
    read while we look is skipped. OSError when ``_PROC`` itself cannot be
    listed, so a caller can tell "nothing running" from "cannot tell"."""
    for name in os.listdir(_PROC):
        if not (name.isascii() and name.isdigit()):
            continue
        base = os.path.join(_PROC, name)
        try:
            with open(os.path.join(base, "cmdline"), "rb") as f:
                raw = f.read()
            with open(os.path.join(base, "comm"), "rb") as f:
                comm = f.read().decode("utf-8", "replace").rstrip("\n")
        except OSError:
            continue
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0")]
        if argv and argv[-1] == "":
            argv.pop()
        yield int(name), comm, argv


def _steam_launch_appid(argv: list[str]) -> int | None:
    """AppId of one Steam launcher line, or None. Same rule as parseCmdline in
    es-app/src/SteamReaper.h of the ES-DE fork: `reaper SteamLaunch ... AppId=<n>`,
    only arguments before "--" count (after it is the game's own command line)."""
    if len(argv) < 3:
        return None
    if os.path.basename(argv[0]) != "reaper" or argv[1] != "SteamLaunch":
        return None
    for arg in argv[2:]:
        if arg == "--":
            break
        if not arg.startswith("AppId="):
            continue
        digits = arg[6:]
        if not (1 <= len(digits) <= 10 and all(c in "0123456789" for c in digits)):
            return None
        value = int(digits)
        return value if 1 <= value <= 0xFFFFFFFF else None
    return None


def running_steam_appids() -> set[int]:
    """AppIds of every game Steam is running right now. Steam starts every game
    through its reaper wrapper (`.../reaper SteamLaunch AppId=<id> -- <command>`),
    so non-Steam shortcuts, ES-DE itself included, are in the result too. Mirrors
    the rule of parseCmdline in es-app/src/SteamReaper.h of the ES-DE fork.
    Raises OSError when the process list cannot be read: that means "cannot
    tell", not "nothing is running"."""
    found = set()
    for _pid, _comm, argv in _processes():
        appid = _steam_launch_appid(argv)
        if appid is not None:
            found.add(appid)
    return found


def steam_app_running(appid: int) -> bool:
    """True iff Steam is currently running the given app (Steam-proper AND
    non-Steam shortcuts), so a non-Steam game's prefix/saves restore can be
    refused without ever requiring Steam itself to be closed (ES-DE runs UNDER
    Steam in Game Mode, so a coarse "close Steam" gate would brick the feature).
    The id may be in signed or unsigned 32-bit form (Steam's vdf stores shortcut
    ids signed). Never raises: False when it cannot tell, like every guard here."""
    try:
        wanted = int(appid) & 0xFFFFFFFF
        return wanted in running_steam_appids()
    except (TypeError, ValueError, OSError):
        return False


# Logical emulator name → (pgrep pattern, exact?). The MAD config pages use this
# to refuse a settings write while the emulator is live: every standalone emulator
# (and RetroArch) rewrites its own config on exit and would silently clobber the
# edit. Names not listed fall back to an exact match on the name itself. Extend
# this map as Standalones tiles are added (each entry verified in its own phase).
EMULATOR_PROCS: dict[str, tuple[str, bool]] = {
    "retroarch": ("retroarch", True),
    "dolphin": ("dolphin-emu", True),
    # eden is a sharun AppImage — match its path OR the inner binary (pgrep -f).
    "eden": ("[Ee]den", False),
    "cemu": ("Cemu", True),
    "rpcs3": ("rpcs3", True),
    "pcsx2": ("pcsx2-qt", True),
    # pcsx2x6 (Namco 246/256 fork) shares the inner binary name `pcsx2-qt` with
    # regular PCSX2, so match its AppImage/mount path instead (pgrep -f sees the
    # `.mount_pcsx2x6…/…/pcsx2-qt` cmdline). Caveat: regular PCSX2's exact
    # `pcsx2-qt` guard above can't tell the two apart, so it may false-positive
    # while pcsx2x6 runs — harmless (just a spurious "running" warning); in
    # practice you can't have a game and the MAD panel open at once.
    "pcsx2x6": ("pcsx2x6", False),
    # xemu (Original Xbox) is a flatpak. `flatpak run app.xemu.xemu` replaces itself
    # with `bwrap --args N -- xemu ...` within a tenth of a second, so the app id is
    # gone while the game runs: match the program as its own word as well.
    "xemu": ("app\\.xemu\\.xemu|(^|[/ ])xemu( |$)", False),
    "supermodel": ("supermodel", True),
    # Ryujinx (canary) AppImage — match its path/inner name (pgrep -f), like eden.
    "ryujinx": ("[Rr]yujinx", False),
    # Citron (Switch, Yuzu fork) — a sharun AppImage like eden; match its path/inner
    # name via pgrep -f (the nightly runs as `.mount_citron…/…/citron`).
    "citron": ("[Cc]itron", False),
    # MUGEN games all run on Ikemen GO (native SDL2): the 21 shared-engine games as
    # `Ikemen_GO_Linux`, the self-contained TMNT build as `TMNTXJLT_Linux`. Match
    # either in the command line (pgrep -f) so the per-game config-tree write guard
    # refuses while a game is live (Ikemen rewrites save/config.ini on exit).
    "mugen": ("Ikemen_GO_Linux|TMNTXJLT_Linux", False),
    # ElSemi's Model 2 Emulator runs as the Windows EMULATOR.EXE under umu/Proton
    # (model-2-emulator.sh: `exec ... ./EMULATOR.EXE <game>`). Match the exe name in the
    # command line (pgrep -f): the Wine thread name is truncated to 15 chars so an
    # exact process-name match (pgrep -x) is unreliable, whereas both the umu
    # launcher and the Wine process carry EMULATOR.EXE in their argv.
    "model2": ("EMULATOR\\.EXE", False),
    # Emulators for the P7 emulator-config restore guard. PPSSPP and Flycast are
    # flatpaks: like xemu above, the app id shows only for the first instant, then
    # the line is `bwrap ... -- PPSSPPSDL ...`. "flycast" must be a whole word, or
    # RetroArch with flycast_libretro.so would count. DuckStation is an AppImage on
    # this rig and a flatpak elsewhere, so both forms are listed. An AppImage emulator
    # with no entry here falls back to an exact process-name match.
    "ppsspp": ("org\\.ppsspp\\.PPSSPP|PPSSPPSDL", False),
    "flycast": ("org\\.flycast\\.Flycast|(^|[/ ])flycast( |$)", False),
    "duckstation": ("org\\.duckstation\\.DuckStation|DuckStation[^/ ]*\\.AppImage|duckstation-qt", False),
    # shadPS4 (PS4) runs from Shadps4-qt.AppImage (mount path/inner name `shadps4`); Hypseus (LaserDisc) runs
    # as hypseus.bin. Match the name in the command line (pgrep -f) - the AppImage/mount comm is unreliable
    # for an exact match.
    "shadps4": ("[Ss]hadps4", False),
    "hypseus": ("hypseus", False),
}


def emulator_running(name: str) -> bool:
    """True iff the emulator known as ``name`` is live (see ``EMULATOR_PROCS``).
    Unknown names fall back to an exact process-name match on ``name``."""
    pattern, exact = EMULATOR_PROCS.get(name, (name, True))
    return process_running(pattern, exact=exact)


def running_emulators() -> set[str]:
    """Every name in ``EMULATOR_PROCS`` that is live, from ONE pass over the
    process list, with the SAME verdict as ``emulator_running(name)``: an exact
    entry compares the process name (comm) fully, any other searches its pattern in
    the arguments joined with spaces (comm when there are none, like pgrep -f),
    then the false-positive filters of ``process_running`` apply.

    For the MAD Remote helper, which polls this to tell what is running: 18
    pgrep calls per poll would cost far more than one walk of /proc. Raises
    OSError when the process list cannot be read ("cannot tell")."""
    compiled = {name: (re.compile(pattern), exact, pattern)
                for name, (pattern, exact) in EMULATOR_PROCS.items()}
    found: set[str] = set()
    for _pid, comm, argv in _processes():
        line = " ".join(argv) if argv else comm
        # Same two tests as process_running's not-exact branch, evaluated once
        # per process instead of once per pgrep call.
        counts = (not _FALSE_POSITIVE_RE.search(line)
                  and not _only_names_an_emulator(line.split(" ")))
        for name, (rx, exact, pattern) in compiled.items():
            if name in found:
                continue
            if exact:
                if comm == pattern:
                    found.add(name)
            elif counts and rx.search(line):
                found.add(name)
    return found


def retroarch_running() -> bool:
    """True iff RetroArch is live (it rewrites its cfgs on exit)."""
    return emulator_running("retroarch")


def abort_if_esde_running(action: str = "write the gamelist") -> bool:
    """One-line guard for the top of a gamelist/config writer's ``main()``.

    Usage::

        if abort_if_esde_running():
            return 1

    If ES-DE is running, print the standard "close it first" message (with
    ``action`` woven in so the reason is specific to this caller) and return
    True so the caller bails. Returns False when ES-DE is closed (the normal
    case), so the caller proceeds.
    """
    if esde_running():
        print(f"ES-DE is running — close it first to {action} "
              "(ES-DE rewrites gamelists on exit). Aborting.")
        return True
    return False


if __name__ == "__main__":  # smoke test: `python3 lib/proc_guard.py`
    import subprocess as _sp
    import sys as _sys
    import time as _t

    assert isinstance(esde_running(), bool), "esde_running must return a bool"
    assert ESDE_PATTERN == "ES-DE|emulationstation", "esde regex changed"
    assert process_running("no_such_proc_zzz_0000") is False
    _m = "proc_guard_selftest_marker_42"
    _p = _sp.Popen([_sys.executable, "-c", "import time;time.sleep(5)", _m])
    _t.sleep(0.4)
    # A fake quit-combo-watcher whose argv NAMES the emulator must NOT count as
    # the emulator running (the Eden/Ryujinx false-positive regression test).
    _w = _sp.Popen([_sys.executable, "-c", "import time;time.sleep(5)",
                    "quit-combo-watcher.py", "--quit-cmd",
                    "pkill -TERM -f 'Eden|Yuzu|Suyu|Ryujinx_marker_zzz'"])
    _t.sleep(0.4)
    try:
        assert process_running(_m) is True, "-f should find the live marker"
        assert process_running("sleep_no_such", exact=True) is False
        assert process_running("Ryujinx_marker_zzz") is False, \
            "a quit-combo-watcher naming the emulator must not read as running"
    finally:
        _p.terminate(); _p.wait()
        _w.terminate(); _w.wait()
    print("proc_guard self-test OK")
