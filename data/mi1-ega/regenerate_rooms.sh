#!/bin/bash
# Regenerate per-room SOURCE assets from data/mi1-ega/unpacked/ via convert_room.py.
# This is the room-asset analog of regenerate_scripts.sh.
#
# Produces, for each room: room.json, walkboxes.json, objects.json,
# view.png, zplane.png  (NOT scripts.json — that is regenerate_scripts.sh's job,
# and NOT the .bundle — that is build_room.py / `make`'s job).
#
# Usage:
#   bash tools/build/regenerate_rooms.sh                 # ALL rooms -> data/mi1-ega/rooms (IN PLACE)
#   bash tools/build/regenerate_rooms.sh --out DIR       # ALL rooms -> DIR (non-destructive)
#   bash tools/build/regenerate_rooms.sh [--out DIR] NNN # single room NNN
#
# The room directory NAME (room_NNN_<suffix>) is what build_crt.py hardcodes,
# so we pin --name to each existing dir's suffix to reproduce the exact path.
# The display name stored in room.json may then differ from the committed value
# (historic hand-edits divorced dir-name from display-name) — that is an
# EXPECTED cosmetic diff, not a reproduction failure.
#
# Rooms 059/063/088 have hand-authored scripts.json with NO converter source.
# Their *assets* are extractable here, but their scripts.json must be preserved
# separately (this script never touches scripts.json).

set -u
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root
ROOT="$PWD"

# retropixels (the EGA->C64 view quantizer) is a LOCAL npm install.
export PATH="$ROOT/tools/node_modules/.bin:$PATH"
if ! command -v retropixels >/dev/null 2>&1; then
    echo "FATAL: retropixels not found on PATH (expected tools/node_modules/.bin)" >&2
    exit 1
fi

# Derive the per-layout walkbox unlock sets for rooms whose scripts re-lock
# their boxes (room 39, the hell maze) BEFORE converting any room:
# convert_room.py reads data/mi1-ega/walkbox_layouts.json to prune adjacency
# down to pairs that are ever unlocked together -- which is the graph SCUMM
# actually paths over, since those scripts end with createBoxMatrix() and
# areBoxesNeighbors() drops any pair with a kBoxInvisible box.  Room 39's raw
# BOXM degree is 10 and the engine box record holds 8, so without this it
# cannot be converted at all.  Which scripts dispatch layouts is declared in
# patches.json "walkbox_layout_scripts".
python3 tools/unpack/extract_walkbox_layouts.py \
    -o data/mi1-ega/walkbox_layouts.json

OBJ_DEFS="data/mi1-ega/object_defs.json"
OUT_DIR="data/mi1-ega/rooms"
ONE_ROOM=""

# Rooms that are INTENTIONALLY MASKLESS even though the original game ships a
# real (non-empty) z-plane for them. The committed build deliberately drops the
# mask (e.g. room 035 is `mask_bpr: 0` in build_crt.py). Regenerating the
# zplane.png here would rebuild that mask and pack it into a cart bank, which
# exhausts the 16KB-bundle bank pool and FAILS the build ("No free banks for
# 16KB bundle of room 30"). Pass these to
# convert_room.py with --no-zplane so no mask is emitted.
# (Derive/refresh with: for each room, unpacked has a zplane but data/mi1-ega/rooms does
#  not — currently exactly 035 + 036.)
MASKLESS_ROOMS="035 036"

# Background conversion knobs — retropixels palette (-p), colour space (-c),
# dither, source adjustments, EGA colour pins, and the per-room $D021 policy —
# live in data/mi1-ega/bg_curation.json (format and history: tools/graphics/bg_curation.py,
# each room's "_why").  convert_room.py reads it directly, and so does every
# image baker (gen_object_patches.room_quant_settings), so the view and the
# objects baked onto it are always quantized the same way.  Edit it with the
# curation GUI's Backgrounds tab (tools/curation/curate.py), which also regenerates the
# room's view.png / room.json and re-bakes its images; then just `make`.
# (The COLORSPACE_YUV_ROOMS / PALETTE_ROOMS / BGCOLOR_FORCED_ROOMS lists that
# used to sit here moved into that file.)

# Metaroom aliases (e.g. forest pseudo-rooms 201..220 -> room 58) are NOT a
# room-asset concern: they are derived from the original game's pseudoRoom
# opcodes by tools/unpack/extract_pseudorooms.py (-> data/mi1-ega/pseudorooms.json) and
# consumed by build_crt.py / the script converter. Nothing to do here.

while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT_DIR="$2"; shift 2 ;;
        --out=*) OUT_DIR="${1#--out=}"; shift ;;
        [0-9]*) ONE_ROOM="$1"; shift ;;
        *) echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

mkdir -p "$OUT_DIR"
# Absolute so convert_room.ROOMS_DIR override is unambiguous regardless of cwd.
case "$OUT_DIR" in
    /*) OUT_ABS="$OUT_DIR" ;;
    *)  OUT_ABS="$ROOT/$OUT_DIR" ;;
esac

# The (room_id, dir_suffix) work list: every room dir the build needs
# (game.json carts + extra_room_dirs, plus any existing dir; tools/lib/room_dirs.py),
# so a fresh tree without room dirs converts every room too.
# (no mapfile: macOS /bin/bash is 3.2)
ROOM_DIRS=()
while IFS= read -r _line; do ROOM_DIRS+=("$_line"); done < <(SCUMM64_GAME=mi1-ega python3 tools/lib/room_dirs.py)

fail=0
done_n=0
# Rooms run in parallel (REGEN_JOBS, default half the CPU cores): each room's
# conversion writes only that room's files.  Output is printed, and the shared
# log written, in room order, so a run reads as a serial one would.
REGEN_JOBS="${REGEN_JOBS:-$(( $(getconf _NPROCESSORS_ONLN) / 2 ))}"; [ "$REGEN_JOBS" -ge 1 ] 2>/dev/null || REGEN_JOBS=1
REGEN_ST=$(mktemp -d); export REGEN_ST
regen_one_room() {
    local d="$1"
    base="$(basename "$d")"                 # room_033_archway
    nnn="$(echo "$base" | grep -oE '[0-9]{3}' | head -1)"
    suffix="${base#room_${nnn}_}"           # archway   /   cu_bar_1
    [ -n "$ONE_ROOM" ] && [ "$((10#$nnn))" -ne "$((10#$ONE_ROOM))" ] && return 0

    # Intentionally-maskless rooms get --no-zplane (see MASKLESS_ROOMS above).
    no_zplane=""
    case " $MASKLESS_ROOMS " in *" $nnn "*) no_zplane="1";; esac

    echo "=== Room $nnn ($suffix)${no_zplane:+ [maskless]} ==="
    ROOM_ID="$nnn" ROOM_NAME="$suffix" ROOM_OUT="$OUT_ABS" OBJ_DEFS="$OBJ_DEFS" ROOM_NO_ZPLANE="$no_zplane" \
    python3 - <<'PY'
import os, sys
from pathlib import Path
import importlib.util

# convert_room.py imports its siblings (game_paths) by bare name, so tools/
# must be on sys.path before it is exec'd.  Loading it through importlib does
# NOT add its directory the way a normal `import` would.
sys.path.insert(0, "tools"); import toolpath

spec = importlib.util.spec_from_file_location("convert_room", "tools/convert/convert_room.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)               # defines main(); does not auto-run it

# Sandbox all output into the chosen dir (in-place data/mi1-ega/rooms by default,
# or a scratch dir for the non-destructive diff).
cr.ROOMS_DIR = Path(os.environ["ROOM_OUT"])

sys.argv = [
    "convert_room.py", os.environ["ROOM_ID"],
    "--name", os.environ["ROOM_NAME"],
]
# Display name (room.json "name", cosmetic): data/mi1-ega/room_names.json.
import json
from game_paths import GamePaths as _GPn   # a recipe file (plan M6)
_names = _GPn("mi1-ega").room_names
_dn = json.loads(_names.read_text()).get(str(int(os.environ["ROOM_ID"]))) if _names.exists() else None
if _dn:
    sys.argv += ["--display-name", _dn]
sys.argv += [
    "--x-scale", "0.5",
    # NO --obj-defs: objects.json is the SCUMM-id form; build_room.py applies
    # the SCUMM->SCUMM64 remap from object_defs.json itself at bundle time.
    # Passing --obj-defs here would pre-remap and double-remap downstream.
    "--skip-build",
    "--force",
]
if os.environ.get("ROOM_NO_ZPLANE"):
    sys.argv.append("--no-zplane")
try:
    cr.main()
except SystemExit as e:
    sys.exit(e.code if isinstance(e.code, int) else 1)
PY
    rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "  !! room $nnn FAILED (rc=$rc)" >&2
        echo F >> "$REGEN_ST/$(basename "$d").st"
    else
        echo D >> "$REGEN_ST/$(basename "$d").st"
    fi
}
export -f regen_one_room
export MASKLESS_ROOMS ONE_ROOM OUT_ABS
printf '%s\n' "${ROOM_DIRS[@]}" | xargs -P "$REGEN_JOBS" -I{} bash -c 'regen_one_room "$1" > "$REGEN_ST/$(basename "$1").out" 2>&1' _ {} || true
for d in "${ROOM_DIRS[@]}"; do
    cat "$REGEN_ST/$(basename "$d").out" 2>/dev/null
done
done_n=$((done_n + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c D || true)))
fail=$((fail + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c F || true)))
rm -f "$REGEN_ST"/*.st "$REGEN_ST"/*.out "$REGEN_ST"/*.log

# (Room 030's safe-group walk-to band-aid -- walk_x 173 -> 150 on objects
# 403-407, a full-size sprite covered the dial before sprite scaling -- was
# dropped 2026-11-16: the shipped carts had used the original 173
# since September, and sprite scaling has landed.)

echo
echo "regenerate_rooms: $done_n ok, $fail failed -> $OUT_ABS"
exit $([ "$fail" -eq 0 ] && echo 0 || echo 1)
