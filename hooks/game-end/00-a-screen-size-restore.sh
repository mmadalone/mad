#!/usr/bin/env bash
# game-end: give ES-DE its own screen size back (Game Mode only; does nothing when it is right).
# Steam sets the size of the game screen when a game starts (1280x720 on a TV unless the game has its own
# resolution setting) and does not set it back when the game ends. ES-DE keeps drawing at the size it
# started with, so only its bottom left part stays visible. Named 00-a so it runs before the slower hooks.
# How gamescope works here: deck-docs/gamescope-focus.md, "Screen size after a game".
# $1=ROM $2=name $3=system $4=fullname
unset LD_LIBRARY_PATH LD_PRELOAD
ESLOG="$HOME/ES-DE/logs/es_log.txt"     # rewritten at every start, so it names the size of the running ES-DE
LOG="$HOME/Emulation/storage/controller-router/router.log"

prop() { timeout 2 xprop -display "$1" -root "$2" 2>/dev/null | sed -nE 's/^[^=]*= ([0-9]+)$/\1/p'; }

# Which of gamescope's screens is ES-DE on? 0 is Steam's own, no answer means Desktop Mode: leave both alone.
id="$(prop "${DISPLAY:-}" GAMESCOPE_XWAYLAND_SERVER_ID)"
[[ "$id" =~ ^[1-9][0-9]*$ ]] || exit 0
want="$(grep -m1 -oE 'Application resolution: [0-9]+x[0-9]+' "$ESLOG" 2>/dev/null)"; want="${want##* }"
[[ "$want" =~ ^([1-9][0-9]{2,4})x([1-9][0-9]{2,4})$ ]] || exit 0
w="${BASH_REMATCH[1]}"; h="${BASH_REMATCH[2]}"
have="$(timeout 2 xwininfo -display "$DISPLAY" -root 2>/dev/null \
        | sed -nE 's/^ *Width: ([0-9]+)$/\1/p; s/^ *Height: ([0-9]+)$/x\1/p' | tr -d '\n')"
[[ "$have" =~ ^[0-9]+x[0-9]+$ && "$have" != "$want" ]] || exit 0

# gamescope listens on its first screen: screen number, width, height, 0 = not larger than the display
[[ "$(prop :0 GAMESCOPE_XWAYLAND_SERVER_ID)" == 0 ]] || exit 0
timeout 2 xprop -display :0 -root -f GAMESCOPE_XWAYLAND_MODE_CONTROL 32c \
    -set GAMESCOPE_XWAYLAND_MODE_CONTROL "$id,$w,$h,0" 2>/dev/null
mkdir -p "${LOG%/*}"
echo "$(date '+%F %T') screen size after the game: $have, back to ES-DE's $want" >> "$LOG"
exit 0
