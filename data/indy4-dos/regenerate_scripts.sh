#!/bin/bash
# Regenerate Indy4 scripts.json for the slice rooms (docs/plans/plan_indy4_dos_v5.md).
#   bash data/indy4-dos/regenerate_scripts.sh [NNN]
#
# All auto-detected by convert_scripts.py through game_paths (SCUMM64_GAME=indy4-dos):
#   data/indy4-dos/rooms/                 room assets (regenerate_rooms.sh)
#   data/indy4-dos/global_scripts/index.json   startScript(N) -> OP_START_GLOBAL
#                                        (built by this recipe, first)
#   data/indy4-dos/object_defs.json       SCUMM -> compact id map
#   data/indy4-dos/class_bit_map.json     runtime class bits (built below)

set -e
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root
export SCUMM64_GAME=indy4-dos

G=data/indy4-dos
OBJ_DEFS="$G/object_defs.json"
CONVERT="python3 tools/convert/convert_scripts.py --class-bit-map-file $G/class_bit_map.json"
ONE_ROOM="${1:-}"

[ -d "$G/rooms" ] || { echo "FATAL: $G/rooms missing — run: GAME=indy4-dos bash tools/build/regenerate_rooms.sh" >&2; exit 1; }

# The committed whole-game global map must match the scripts and its config.
python3 tools/convert/gen_global_map.py --check >/dev/null

# Whole-game pre-passes every conversion below consumes (same order as MI1).
python3 tools/unpack/extract_pseudorooms.py $G/unpacked/DISK* -o $G/pseudorooms.json
python3 tools/unpack/extract_fl_objects.py >/dev/null   # FL objects belong to their host room
python3 tools/convert/gen_object_defs_wholegame.py --game indy4-dos -o "$OBJ_DEFS" >/dev/null
# Objects whose runtime position a script reads (build_room.py refuses them a
# short scenery row).  No IR for this game: scans with the dialect reader.
python3 tools/unpack/extract_position_targets.py -o $G/position_targets.json
# Rooms whose scripts rebuild the box matrix (feeds GAME_BOXMATRIX_ROOMS).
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
echo "regenerate_scripts (indy4-dos): $done_n ok, $fail failed"
[ "$fail" -eq 0 ] || { tail -40 "$LOGDIR/rooms.log"; exit 1; }

# NPCs with a Give handler need the person flag; regenerated defs lose it (Make gate).
python3 tools/checks/audit_person_classes.py --write >/dev/null

# M2.13 census gate: every converter diagnostic must be allowlisted with a
# reason (data/indy4-dos/warning_census.json).  Only meaningful for a FULL
# sweep — a single-room run would see the other rooms' sites as gone.
# The census file is written at M3; until then this gate is off.
if [ -z "$ONE_ROOM" ] && [ -f "$G/warning_census.json" ]; then
    python3 tools/checks/check_warning_census.py --game indy4-dos \
        "$LOGDIR/global.log" "$LOGDIR/rooms.log"
fi
