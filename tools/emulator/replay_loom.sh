#!/bin/bash
# Replay Loom EGA end to end, one cart at a time, across the SC_72 seam (the
# hole in the dragon's lair).  Cart 1 plays from the proficiency screen to the
# hole and writes the seam save to a blank d64; cart 2 boots from that save and
# plays to the credits.
#
#   tools/emulator/replay_loom.sh cart1 [SEAM.d64] [replay_play args...]
#   tools/emulator/replay_loom.sh cart2 SEAM.d64   [replay_play args...]
#
#   cart1: ~10 min under warp.  SEAM.d64 (default: a new one in the scratch
#          dir) must not exist yet: it is formatted here and receives the save.
#   cart2: ~9 min under warp, 615 events.  SEAM.d64 holds a cart-1 seam save
#          (scenarios/loom/cart2-seam-sc72.d64 is one, made 2026-12-16; make a
#          new one after any change that moves Loom's object ids, the save's
#          map hash must match).  A per-run copy is attached: the cart deletes
#          the save it boots from.
#   Extra args go to replay_play.py (--keep leaves VICE up at the end, to
#   watch or play on).  VICE is visible; SCUMM64_HEADLESS=1 adds -console
#   (its log then goes to /dev/null).
#
# Needs the cart's debug build: `cd src && make GAME=loom-ega CART=cart1
# DEBUG_STEP=1 DEBUG_RNG=1` (CART=cart2 for cart 2).  The build writes src/
# (labels the replayer reads), so run the replay from the tree that built the
# cart, and do not build another game there while it runs.
#
# The chains and why each event range is dropped: docs/debugging.md "Loom
# chains".  Recordings in scenarios/loom/ not named here (cart2-1, cart2-r36b,
# cart2-r43a, cart2-r41, cart2-r43cage, pre-flight*.pre-*) are superseded or
# merged into the files below.
# The log goes to $SCUMM64_REPLAY_LOG (default replay_loom_<cart>.<date>.log in
# $TMPDIR or /tmp) and is tailed here.
set -u
cd "$(dirname "$0")/../.." || exit 2
export SCUMM64_GAME=loom-ega

CART="${1:-}"; shift || true
case "$CART" in
    cart1|cart2) ;;
    *) sed -n '2,19p' "$0" >&2; exit 2 ;;
esac
SEAM=""
if [ $# -gt 0 ] && [ "${1#-}" = "$1" ]; then SEAM="$1"; shift; fi

CRT="build/loom-ega/$CART.crt"
[ -f "$CRT" ] || { echo "replay_loom: $CRT missing -- cd src && make GAME=loom-ega CART=$CART DEBUG_STEP=1 DEBUG_RNG=1" >&2; exit 2; }
if [ ! -f src/.debug_step_on ] || [ ! -f src/.debug_rng_on ]; then
    echo "replay_loom: the last build was not DEBUG_STEP=1 DEBUG_RNG=1 (src/.debug_*_on missing)" >&2; exit 2
fi
C1541="${C1541:-$(command -v c1541)}"
TMP="${TMPDIR:-/tmp}"
STAMP=$(date +%Y%m%d-%H%M%S)
S=scenarios/loom

if [ "$CART" = cart1 ]; then
    SEAM="${SEAM:-$TMP/loom_seam.$STAMP.d64}"
    [ -e "$SEAM" ] && { echo "replay_loom: $SEAM exists; cart 1 writes a new seam disk" >&2; exit 2; }
    "$C1541" -format "loom seam,ls" d64 "$SEAM" >/dev/null || exit 2
    DISK="$SEAM"
    CHAIN=("$S/pre-flight-dock.jsonl" "$S/pre-flight-2.jsonl" "$S/cart1-flight.jsonl")
    DROP="pre-flight-dock.jsonl:4-5,pre-flight-2.jsonl:148-157"
    EXTRA=()
else
    [ -n "$SEAM" ] && [ -f "$SEAM" ] || { echo "replay_loom: cart2 needs a seam d64 from a cart-1 run" >&2; exit 2; }
    DISK="$TMP/loom_seam_run.$STAMP.d64"
    cp "$SEAM" "$DISK" || exit 2
    CHAIN=("$S/cart2-2_to35.jsonl" "$S/cart2-r36.jsonl" "$S/cart2-r36b_r43.jsonl"
           "$S/cart2-r44.jsonl" "$S/cart2-r44b.jsonl" "$S/cart2-r45.jsonl")
    DROP="cart2-2_to35.jsonl:8-11"
    EXTRA=(--no-state)
fi
for f in "${CHAIN[@]}"; do
    [ -f "$f" ] && [ -f "${f%.jsonl}.state.json" ] || { echo "replay_loom: $f or its .state.json is missing" >&2; exit 2; }
done

LA="-trapdevice8 -drive8type 1541 +drive8truedrive -8 $DISK"
[ "${SCUMM64_HEADLESS:-0}" = 1 ] && LA="-console $LA"
LOG="${SCUMM64_REPLAY_LOG:-$TMP/replay_loom_$CART.$STAMP.log}"
echo "replay_loom: $CART, disk $DISK, log -> $LOG"
python3 tools/emulator/replay_play.py "${CHAIN[@]}" --launch "$CRT" --launch-args="$LA" \
    --warp --step-gate --frame-indexed --event-timeout 900 --drop-events "$DROP" \
    "${EXTRA[@]}" "$@" > "$LOG" 2>&1 &
pid=$!
tail -n +1 -f "$LOG" 2>/dev/null | grep --line-buffered -aE 'chain:|checkpoint|DIVERGED|RESULT|--keep' &
tailpid=$!
wait "$pid"; rc=$?
sleep 1; kill "$tailpid" 2>/dev/null
if grep -aq 'RESULT: PASS' "$LOG"; then
    [ "$CART" = cart1 ] && echo "replay_loom: seam save on $DISK (pass it to: replay_loom.sh cart2 $DISK)"
    echo "replay_loom: PASS ($LOG)"; exit 0
fi
echo "replay_loom: FAIL (exit $rc) -- last events:"
grep -aE '^\[replay\] +[0-9]+/[0-9]+ ' "$LOG" | tail -3
exit 1
