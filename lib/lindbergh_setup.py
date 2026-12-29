#!/usr/bin/env python3
"""Is a Sega Lindbergh game set up for the controller in your hands? (ES-DE's pre-launch dialog)

The loader binds controls to a device by NAME, so a game mapped for one pad ignores every other one
and starts anyway, dead (Initial D 5 with a DualSense, 2026-12-29). ES-DE asks this module before it
launches a Lindbergh game and, on a clear "no", offers to fix it on the spot (fork: MadLaunchSetup).

    python3 -m lib.lindbergh_setup check <gamedir>
        one JSON line: {"ready": true} or
        {"ready": false, "titleid", "who", "pads": [{tag,label}], "layout": {from,label,only_for}?}
    python3 -m lib.lindbergh_setup copy <gamedir> <from-tag>
        give that layout to every connected pad it fits; exit 0 only when it was saved

`check` judges the very text the launch would hand the loader (lindbergh_pads.render_launch), so the
two cannot disagree. Anything unknown or broken answers "ready": this may never be the reason a game
does not start. `copy` writes the game's lindbergh-pads.json only, never lindbergh.ini.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from lib import lindbergh_pads as lp
from lib.lindbergh_capture import loader_tags
from lib.madsrv import cfgutil

# PlayStation pads all report the same evdev button and axis names (one kernel driver), so a layout
# made on one works as is on another. Class ids for the pad in hand; a stored layout only has a name,
# which also differs between Bluetooth and cable ("Sony Interactive Entertainment ..." by cable).
_PS_PADS = {"054c:0ce6", "054c:0df2", "054c:09cc", "054c:05c4", "054c:0ba0"}
_PS_TAG = re.compile(r"^(?:SONY_INTERACTIVE_ENTERTAINMENT_)?(DUALSENSE_(?:EDGE_)?)?"
                     r"WIRELESS_CONTROLLER(?:_\d+)?$")
_TOKEN = re.compile(r"^(.+)_((?:BTN|KEY|ABS|REL)_[A-Z0-9_]+)$")


def _has_codes(path: str, codes) -> bool:
    """Whether the pad really has every button/axis in `codes` (_MIN/_MAX = one end of an axis)."""
    from evdev import InputDevice, ecodes
    try:
        dev = InputDevice(path)
        try:
            caps = dev.capabilities(absinfo=False)
        finally:
            dev.close()
    except OSError:
        return False
    keys, axes = set(caps.get(ecodes.EV_KEY, [])), set(caps.get(ecodes.EV_ABS, []))
    return all(getattr(ecodes, re.sub(r"_(?:MIN|MAX)$", "", c), None)
               in (axes if c.startswith("ABS_") else keys) for c in codes)


def _is_play(key: str) -> bool:
    """A control you play with, for ini keys and sidecar keys alike. Coin, Service and Test do not
    count: a mouse bound to Service must not make a game look ready (Virtua Fighter 5)."""
    if key.startswith("ANALOG_"):
        return True
    if re.match(r"ANALOGUE_\d+$", key):
        return True
    ctrl = re.sub(r"^PLAYER_\d_", "", key)
    return ctrl.startswith("BUTTON_") and ctrl != "BUTTON_SERVICE"


def _binds(text: str, dead_too: bool = False) -> dict:
    """{ini key: (device tag, code)} from [EVDEV], as the loader reads it: a quoted value with anything
    after it, such as a `# Gun Trigger` note, never matches a device (its cleanValue() then keeps the
    quotes). `dead_too` reads those as well: what they were meant to be is still a layout."""
    span = cfgutil._ini_span(text, "EVDEV")
    out = {}
    for line in (text[span[0]:span[1]].splitlines() if span else []):
        m = re.match(r'\s*([A-Z0-9_]+)\s*=\s*(?:"([^"]*)"|([^"#\s]+))\s*(.*)$', line)
        tok = _TOKEN.match(m[2] or m[3] or "") if m and (dead_too or not m[4]) else None
        if tok:
            out[m[1]] = (tok[1], tok[2])
    return out


def _layout_of(tag: str, data: dict, base: str, profile: dict) -> dict:
    """`tag`'s layout for this game in (healed) sidecar form, {control: code}. {} = none to play with.
    One human: the launch lays the saved map over the game's own bindings, so the layout is both.
    Two: a saved map stands alone."""
    two = lp.two_human(profile)
    saved = {k: c for k, c in ((data.get("pads") or {}).get(tag) or {}).items() if c}
    own = {}
    if not (two and saved):
        channel = {f["p1"]: f["fn"] for f in lp.analog_functions(profile)}
        for key, (dev, code) in _binds(base, dead_too=True).items():
            analog = re.match(r"ANALOGUE_(\d+)$", key)
            if dev != tag:
                continue
            if analog:
                key = channel.get(int(analog[1]))
            elif re.sub(r"^PLAYER_[12]_", "", key) not in lp.CONTROLS or (two and key.startswith("PLAYER_2_")):
                continue
            elif two:
                key = key.removeprefix("PLAYER_1_")
            if key:
                own[key] = code
    out = {**own, **saved}
    return out if any(_is_play(k) for k in out) else {}


def _fits(pad: dict, tag: str, layout: dict) -> bool:
    """Whether connected `pad` could use `tag`'s layout as is: it is that pad (its lines are there but
    the loader cannot read them), or both are PlayStation pads and this one has every button."""
    return pad["tag"] == tag or (lp.vidpid(pad["path"]) in _PS_PADS and bool(_PS_TAG.match(tag))
                                 and _has_codes(pad["path"], layout.values()))


def _model(tag: str) -> str:
    """'DualSense' / 'DualShock 4' for a PlayStation loader tag, '' for anything else."""
    from lib.pad_labels import pad_name
    m = _PS_TAG.match(tag)
    return pad_name("054c:0ce6" if m[1] else "054c:09cc") if m else ""


def _donor(pads: list, data: dict, base: str, profile: dict) -> tuple:
    """(tag, layout, [pads it fits]) of the best layout to offer `pads`, or (None, {}, []): their own
    first, then the same model under another name, then another PlayStation pad's."""
    known = lp._priority_order(data, data.get("pads") or {})
    known = dict.fromkeys(known + [dev for dev, _ in _binds(base, dead_too=True).values()])
    tags, models = {p["tag"] for p in pads}, {_model(p["tag"]) for p in pads}
    for tag in sorted(known, key=lambda t: (t not in tags, _model(t) not in models)):
        layout = _layout_of(tag, data, base, profile)
        fits = [p for p in pads if _fits(p, tag, layout)] if layout else []
        if fits:
            return tag, layout, fits
    return None, {}, []


def _who(pads: list) -> str:
    # One X-Arcade is two devices ("X-Arcade P1" / "P2"): one thing to a person.
    names = {re.sub(r"^X-Arcade P\d$", "X-Arcade", p["label"]) for p in pads}
    if len(names) > 1:
        return ""
    name = names.pop()
    return "the Steam Deck's own buttons" if name == "Steam Deck" else f"your {name}"


def _state(gamedir: Path):
    """(profile, sidecar, ini text at rest) of a game these controls apply to, else None: a test tile,
    a lightgun or unknown game, or settings that are missing or unreadable."""
    profile = lp._profile_of(gamedir)
    if not (profile and profile.get("rows")) or profile.get("gun"):
        return None
    ini = lp.ini_of(gamedir)
    live = cfgutil.read_text(ini)
    data = lp.load(gamedir)
    if live is None or (not data and lp.sidecar_path(gamedir).exists()):
        return None
    base = lp.canonical_base(ini, live)
    return (profile, data, base) if cfgutil._ini_span(base, "EVDEV") else None


def check(gamedir: Path) -> dict:
    ready = {"ready": True}
    state = _state(gamedir)
    if state is None:
        return ready
    profile, data, base = state
    tags = loader_tags()
    text, slots = lp.render_launch(data, base, tags)
    handheld = lp._handheld()
    if handheld and not slots and lp._deck_pad_tag():
        return ready                             # MAD's automatic handheld controls
    drives = {dev for key, (dev, _) in _binds(text or base).items() if _is_play(key)}
    live = [t for t in tags if t["tag"] in drives]
    if any(lp.vidpid(t["path"]) != lp.DECK_VIRTUAL for t in live) or (live and handheld):
        return ready
    # Docked, the Deck's own pad answers for the game only when nothing else is connected.
    pads = lp.connected_pads(tags)
    external = [p for p in pads if lp.vidpid(p["path"]) != lp.DECK_VIRTUAL]
    if not pads or (live and not external):
        return ready
    pads = external or pads
    who = _who(pads)
    out = {"ready": False, "titleid": gamedir.name.removesuffix(".lindbergh"),
           "who": who or "any connected controller",
           "pads": [{"tag": p["tag"], "label": p["label"]} for p in pads]}
    lp.heal(data, profile)
    src, _, fits = _donor(pads, data, base, profile)
    if src:
        label = _model(src)
        if src in {p["tag"] for p in fits}:
            label = "saved"
        elif who and label == _model(fits[0]["tag"]):      # one pad, two names: cable or Bluetooth
            cable = [t.startswith("SONY_") for t in (fits[0]["tag"], src)]
            if cable[0] != cable[1]:
                out["who"] += " by cable" if cable[0] else " over Bluetooth"
                label = "cable" if cable[1] else "Bluetooth"
        out["layout"] = {"from": src, "label": label, "only_for": "" if len(fits) == len(pads)
                         else _who(fits) or "your PlayStation controllers"}
    return out


def copy(gamedir: Path, src: str) -> bool:
    """Give every connected pad it fits the layout `src` has for this game. False = nothing written."""
    state = _state(gamedir)
    if state is None:
        return False
    profile, data, base = state
    lp.heal(data, profile)                       # every pad's map in the form the launch will read
    layout = _layout_of(src, data, base, profile)
    fits = [t for t in loader_tags() if layout and _fits(t, src, layout)]
    if not fits:
        return False
    pads, order = data.setdefault("pads", {}), data.setdefault("priority", [])
    for t in fits:
        mine = {k: c for k, c in (pads.get(t["tag"]) or {}).items() if c}
        pads[t["tag"]] = {**layout, **mine}      # anything mapped by hand wins
        if t["tag"] not in order:
            order.append(t["tag"])
    # The analog channels, as lindbergh_cmds._pad_bind stores them for the launch.
    data["analog"] = [{"fn": f["fn"], "p1": f["p1"], "p2": f["p2"]}
                      for f in lp.analog_functions(profile)]
    lp.save(gamedir, data)
    return True


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "check":
        try:
            res = check(Path(argv[2]))
        except Exception as e:
            res = {"ready": True, "error": repr(e)}
        print(json.dumps(res))
        return 0
    if len(argv) == 4 and argv[1] == "copy":
        try:
            return 0 if copy(Path(argv[2]), argv[3]) else 1
        except Exception as e:
            print(repr(e), file=sys.stderr)
            return 1
    print("usage: lindbergh_setup check <gamedir> | copy <gamedir> <from>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
