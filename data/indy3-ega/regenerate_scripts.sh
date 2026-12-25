#!/bin/bash
# Regenerate Indy3 scripts.json for every converted room (plan
# docs/plans/plan_indy3_ega_v3.md S4 (M4)).  Run via the dispatcher:
#   GAME=indy3-ega bash tools/build/regenerate_scripts.sh [NNN]
#
# Full build context, all auto-detected by convert_scripts.py through
# game_paths (SCUMM64_GAME=indy3-ega):
#   data/indy3-ega/rooms/                 room assets (regenerate_rooms.sh) —
#                                        walk points for putActorAtObject /
#                                        loadRoomWithEgo, room-id guardrails
#   data/indy3-ega/global_scripts/index.json   startScript(N) -> OP_START_GLOBAL
#                                        (built by this recipe, first)
#   data/indy3-ega/object_defs.json       SCUMM -> compact id map
#   data/indy3-ega/class_bit_map.json     runtime class bits (built below)
#
# Unlike MI1's recipe there are no per-room functions yet: every room dir is
# converted the same way.  When a room needs curation, add it here as data
# (a case on $nnn), never in the converter.

set -e
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root
export SCUMM64_GAME=indy3-ega

G=data/indy3-ega
OBJ_DEFS="$G/object_defs.json"
CONVERT="python3 tools/convert/convert_scripts.py --class-bit-map-file $G/class_bit_map.json"
ONE_ROOM="${1:-}"

[ -d "$G/rooms" ] || { echo "FATAL: $G/rooms missing — run: GAME=indy3-ega bash tools/build/regenerate_rooms.sh" >&2; exit 1; }

# Whole-game pre-passes every conversion below consumes (same order as MI1).
python3 tools/convert/gen_object_defs_wholegame.py --game indy3-ega -o "$OBJ_DEFS" >/dev/null
python3 tools/unpack/extract_pseudorooms.py $G/unpacked/DISK* -o $G/pseudorooms.json
# Objects whose runtime position a script reads (build_room.py refuses them a
# short scenery row).  Indy3 has no IR, so this scans with the dialect reader.
python3 tools/unpack/extract_position_targets.py -o $G/position_targets.json
# Rooms whose scripts rebuild the box matrix (feeds GAME_BOXMATRIX_ROOMS).
# Empty for v3 by construction: setBoxFlags never rebuilds it in ScummVM.
python3 tools/unpack/extract_box_matrix_rooms.py -o $G/box_matrix_rooms.json
(cd tools/convert && python3 -m scumm2mi64.class_alloc | head -1)

# Global scripts BEFORE the rooms: room conversion maps startScript(N) to
# OP_START_GLOBAL through global_scripts/index.json.  (Needs the room dirs
# for its room-id guardrails — regenerate_rooms.sh first.)
LOGDIR=$(mktemp -d)
trap 'rm -rf "$LOGDIR"' EXIT
python3 tools/build/build_global_scripts.py $G/unpacked/DISK* -o $G/global_scripts \
    > "$LOGDIR/global.log" 2>&1 \
    || { cat "$LOGDIR/global.log"; echo "FATAL: global scripts failed" >&2; exit 1; }
grep -E "^  (Converted|Total)" "$LOGDIR/global.log" || true

fail=0
done_n=0
# Rooms run in parallel (REGEN_JOBS, default half the CPU cores): each room's
# conversion writes only that room's files.  Output is printed, and the shared
# log written, in room order, so a run reads as a serial one would.
REGEN_JOBS="${REGEN_JOBS:-$(( $(getconf _NPROCESSORS_ONLN) / 2 ))}"; [ "$REGEN_JOBS" -ge 1 ] 2>/dev/null || REGEN_JOBS=1
REGEN_ST=$(mktemp -d); export REGEN_ST
regen_one_scripts() {
    local d="$1"
    base="$(basename "$d")"
    nnn="$(echo "$base" | grep -oE '[0-9]{3}' | head -1)"
    [ -n "$ONE_ROOM" ] && [ "$((10#$nnn))" -ne "$((10#$ONE_ROOM))" ] && return 0
    src=$(ls -d $G/unpacked/DISK*/LE/LF_$nnn | head -1)
    echo "=== Room $nnn ===" | tee -a "$REGEN_ST/$(basename "$d").log"
    if $CONVERT "$src" --entry EN --x-scale 0.5 \
            --auto-objects --obj-defs "$OBJ_DEFS" \
            --output "$d/scripts.json" >> "$REGEN_ST/$(basename "$d").log" 2>&1; then
        echo D >> "$REGEN_ST/$(basename "$d").st"
    else
        echo "  !! room $nnn FAILED" >&2
        echo F >> "$REGEN_ST/$(basename "$d").st"
    fi
}
export -f regen_one_scripts
export CONVERT G OBJ_DEFS ONE_ROOM
printf '%s\n' $(ls -d $G/rooms/room_* | sort) | xargs -P "$REGEN_JOBS" -I{} bash -c 'regen_one_scripts "$1" > "$REGEN_ST/$(basename "$1").out" 2>&1' _ {} || true
for d in $(ls -d $G/rooms/room_* | sort); do
    cat "$REGEN_ST/$(basename "$d").out" 2>/dev/null
    cat "$REGEN_ST/$(basename "$d").log" 2>/dev/null >> "$LOGDIR/rooms.log"
done
done_n=$((done_n + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c D || true)))
fail=$((fail + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c F || true)))
rm -f "$REGEN_ST"/*.st "$REGEN_ST"/*.out "$REGEN_ST"/*.log

echo
echo "regenerate_scripts (indy3-ega): $done_n ok, $fail failed"
[ "$fail" -eq 0 ] || { tail -40 "$LOGDIR/rooms.log"; exit 1; }

# M2.13 census gate: every converter diagnostic must be allowlisted with a
# reason (data/indy3-ega/warning_census.json).  Only meaningful for a FULL
# sweep — a single-room run would see the other rooms' sites as gone.
if [ -z "$ONE_ROOM" ]; then
    python3 tools/checks/check_warning_census.py --game indy3-ega \
        "$LOGDIR/global.log" "$LOGDIR/rooms.log"
fi
