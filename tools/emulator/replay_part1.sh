#!/bin/bash
# Replay MI1 part one end to end: the five recordings in scenarios/ chained
# (one anchor, a state checkpoint at every hand-over), from the first click
# at the lookout to the dock, on a fresh VICE.
#
#   tools/emulator/replay_part1.sh                # ~20 min under warp; verdict on stdout
#   tools/emulator/replay_part1.sh --keep         # leave VICE + proxy up at the end
#   tools/emulator/replay_part1.sh --watch "Var[232],Byte[\$1DFB]"   # extra replay_play args
#
# Needs the debug cart: `cd src && make GAME=mi1-ega DEBUG_RNG=1 DEBUG_STEP=1`.
# The recipe (docs/debugging.md "Replaying a scenario"):
#   --frame-indexed      events fire at the recorded pass deltas -- the grog
#                        puzzle is a pass-counted timer; settle pacing is 2x
#                        slower on that stretch and loses the mug every time
#   --drop-events        the coda's failed first grog attempt (its failure
#                        was luck the replay cannot reproduce), in the coda's
#                        own numbering; plus everything from the first walk
#                        to the crossing (183-250): the Meathook visit is
#                        part_1_coda_v2 (re-recorded 2026-10-14 once the
#                        global class-24 store made the old two-attempt
#                        visit -- an engine bug -- unreproducible) and the
#                        rest is part_1_coda_tail (cut from the old coda with
#                        --split-at 196 on the pre-store engine)
# The log goes to $SCUMM64_REPLAY_LOG (default replay_part1.<date>.log in the
# scratch dir $TMPDIR or /tmp) and is tailed here.
set -u
cd "$(dirname "$0")/../.." || exit 2

GAME="${SCUMM64_GAME:-${MI64_GAME:-mi1-ega}}"
CRT="build/$GAME/cart1.crt"
if [ ! -f "$CRT" ]; then
    echo "replay_part1: $CRT missing -- build it: cd src && make GAME=$GAME DEBUG_RNG=1 DEBUG_STEP=1" >&2
    exit 2
fi
if [ ! -f src/.debug_step_on ] || [ ! -f src/.debug_rng_on ]; then
    echo "replay_part1: the cart was not built with DEBUG_RNG=1 DEBUG_STEP=1 (src/.debug_*_on markers missing)" >&2
    exit 2
fi
# At most 8 concurrent emulators (nine showed the CPU's
# limit; free_launch_ports searches 8 port pairs).  Pacing is in game
# frames, but a few waits are wall clock (60 s park timeout): run 38 died of one with four instances up, so if a run
# fails that way under load, suspect the load first.  Stagger launches by
# ~30 s -- free_launch_ports races when two start at once.

CHAIN=(scenarios/part_1_prep_work.jsonl
       scenarios/part_1_1st_trial_idol.jsonl
       scenarios/part_1_2nd_trial_v2.jsonl
       scenarios/part_1_3rd_trial.jsonl
       scenarios/part_1_coda.jsonl
       scenarios/part_1_coda_v2.jsonl
       scenarios/part_1_coda_tail.jsonl)
for f in "${CHAIN[@]}"; do
    [ -f "$f" ] && [ -f "${f%.jsonl}.state.json" ] || { echo "replay_part1: $f or its .state.json is missing" >&2; exit 2; }
done

LOG="${SCUMM64_REPLAY_LOG:-${MI64_REPLAY_LOG:-${TMPDIR:-/tmp}/replay_part1.$(date +%Y%m%d-%H%M%S).log}}"
echo "replay_part1: log -> $LOG"
python3 tools/emulator/replay_play.py "${CHAIN[@]}" \
    --launch --warp --step-gate --step-grace 30 --frame-indexed \
    --drop-events part_1_coda.jsonl:17-39,part_1_coda.jsonl:183-250 \
    "$@" > "$LOG" 2>&1 &
pid=$!
# Progress: one line per checkpoint / divergence / verdict as they appear.
tail -n +1 -f "$LOG" 2>/dev/null | grep --line-buffered -aE 'WARNING|chain:|checkpoint|DIVERGED|RESULT|click [0-9]+ lost|--keep' &
tailpid=$!
wait "$pid"
rc=$?
sleep 1
kill "$tailpid" 2>/dev/null
if grep -aq 'RESULT: PASS' "$LOG"; then
    echo "replay_part1: PASS ($LOG)"
    exit 0
fi
echo "replay_part1: FAIL (exit $rc) -- last events:"
grep -aE '^\[replay\] +[0-9]+/[0-9]+ ' "$LOG" | tail -3
grep -aE 'DIVERGED|RESULT' "$LOG" | tail -2
exit 1
