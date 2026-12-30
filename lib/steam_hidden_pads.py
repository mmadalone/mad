"""Warn when Steam Input is hiding a connected controller from the game being launched.

ES-DE must run with Steam Input OFF so emulators see the real pads. When Steam wraps them anyway it
swaps each one for a virtual 28de:11ff pad and tells SDL to skip the real one. MAD ignores 28de:11ff
on purpose, so docked the launch binder finds no pad and assigns nothing, without a word (Eden and
RPCS3 with a DualSense, 2026-12-28). What the game does next depends on the emulator's own resting
config: Eden's named an absent pad, so nothing worked, while RPCS3's native DualSense handler reads
the pad directly and still connected to it. Hence "may" in the message.

THE SIGNAL is $SDL_GAMECONTROLLER_IGNORE_DEVICES, the skip list Steam puts in ES-DE's environment.
Measured on this rig the same night, for the pads in KNOWN_PADS: broken = every external one is
listed; fixed = none is. The Deck's own 28de:* ids are listed either way, so they never count, and
neither do the few 8BitDo ids Steam always lists (tests/test_steam_hidden_pads.py fails if one of
those is ever added to KNOWN_PADS, because it would then warn on every launch). Two sources that look better
gave the WRONG answer that night, so do not switch to them: localconfig.vdf's
UseSteamControllerConfig said 0 (Off) while Steam was wrapping, and virtualgamepadinfo.txt still
listed the DualSense after it stopped.

evdev is not affected by the skip list, which is why the pad can be named here and why it can still
press the dialog's buttons.
"""
from __future__ import annotations

import os
import re

from . import devices
from .pad_labels import KNOWN_PADS, device_label

ENV = "SDL_GAMECONTROLLER_IGNORE_DEVICES"
_PAIR = re.compile(r"0x([0-9a-f]{4})/0x([0-9a-f]{4})(?![0-9a-f])", re.IGNORECASE)
_EXTERNAL = {vp for vp in KNOWN_PADS if not vp.startswith("28de:")}


def hidden_classes(env=None) -> set[str]:
    """Known external pad classes ('054c:0ce6') on SDL's skip list. Pure string work, no device
    access: this is all a healthy launch ever pays for."""
    raw = (os.environ if env is None else env).get(ENV) or ""
    return {f"{v}:{p}".lower() for v, p in _PAIR.findall(raw)} & _EXTERNAL


def hidden_pads(env=None) -> list[devices.Device]:
    """Connected external pads this launch's SDL cannot see. Walks evdev (~0.4 s) only when the
    skip list names a known external pad."""
    hidden = hidden_classes(env)
    if not hidden:
        return []
    return [d for d in devices.joypads(devices.enumerate_devices()) if devices.vidpid(d) in hidden]


def message(pads: list[devices.Device], xport: str) -> tuple[str, str]:
    """(title, body) for the warning dialog."""
    # One X-Arcade is two devices ("X-Arcade P1" / "P2"); name the cabinet once.
    names = list(dict.fromkeys(re.sub(r"^X-Arcade P\d$", "X-Arcade", device_label(d, xport))
                               for d in pads))
    if len(names) == 1:
        title = f"Steam is hiding your {names[0]}"
        lead = "Steam Input is on for ES-DE, so MAD can't set it up."
    else:
        title = "Steam is hiding your controllers"
        lead = f"Steam Input is on for ES-DE, so MAD can't set up:\n{', '.join(names)}"
    return title, (f"{lead}\n"
                   "The game may start without a working controller.\n\n"
                   "To fix it: quit ES-DE. In Steam, open ES-DE's\n"
                   "Properties > Controller and turn Steam Input off.\n"
                   "If it already says off, turn it on and off again.\n"
                   "Then start ES-DE again.")


def ok_to_launch(emu: str, log) -> bool:
    """False only when the user pressed Cancel on the warning. `log` takes one string.

    Never raises: any failure in here means "launch as usual". Skipped for a hands-off emulator,
    whose controls are the user's own setup and may use the Steam pad on purpose."""
    try:
        pads = hidden_pads()
        if not pads:
            return True
        from .madsrv import pads_cmds
        seen = [devices.vidpid(d) for d in pads]
        if pads_cmds._hands_off(emu):
            log(f"{emu}: Steam Input is hiding {seen}; hands-off is set, not warning")
            return True
        from . import policy, warning_dialog
        from .routing import xarcade_port
        log(f"{emu}: Steam Input is hiding {seen} from this launch; warning")
        title, body = message(pads, xarcade_port(policy.load_merged()))
        if warning_dialog.prompt_blocking(title, body, log) == warning_dialog.CANCEL_EXIT:
            log(f"{emu}: launch cancelled at the Steam Input warning")
            return False
        log(f"{emu}: launching despite the Steam Input warning")
    except Exception as e:
        log(f"{emu}: Steam Input check failed ({e!r}); launching as usual")
    return True
