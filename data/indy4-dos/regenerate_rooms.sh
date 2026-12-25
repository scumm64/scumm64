#!/bin/bash
# Regenerate Indy4 per-room SOURCE assets from data/indy4-dos/unpacked/ via
# convert_room.py (docs/plans/plan_indy4_dos_v5.md M1).
#
# Produces, for each room: room.json, walkboxes.json, objects.json,
# view.png, zplane.png  (NOT scripts.json: regenerate_scripts.sh; NOT the
# .bundle: build_room.py / `make`).
#
# Usage:
#   bash data/indy4-dos/regenerate_rooms.sh                 # slice rooms -> data/indy4-dos/rooms
#   bash data/indy4-dos/regenerate_rooms.sh --out DIR       # slice rooms -> DIR
#   bash data/indy4-dos/regenerate_rooms.sh [--out DIR] NNN # single room NNN
#
# The work list is BOOT_SLICE_ROOMS, not the whole tree (plan M1: the opening's
# full-screen rooms and New York's first room).  Dir names come from
# unpacked/roomnames.xml.

set -u
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root
ROOT="$PWD"
export SCUMM64_GAME=indy4-dos

# retropixels (the EGA->C64 view quantizer) is a LOCAL npm install.
export PATH="$ROOT/tools/node_modules/.bin:$PATH"
if ! command -v retropixels >/dev/null 2>&1; then
    echo "FATAL: retropixels not found on PATH (expected tools/node_modules/.bin)" >&2
    exit 1
fi

UNPACKED="data/indy4-dos/unpacked"

# Plan M1: logo 68, the opening 4 5 6 7 1 2 3 + close-ups 8 9 74 (all full
# screen, 320x200; room 2 is 552 wide), New York 10 (640x144, the first room
# with the verb panel).
BOOT_SLICE_ROOMS="068 004 005 006 007 001 002 003 008 009 074 010"

# Resource-only rooms (8 px wide, no view): none in the slice.
RESOURCE_ONLY_ROOMS=""

# Rooms quantized in retropixels' 'yuv' colour space instead of the default
# perceptual 'xyz' (same knob as MI1's / Loom's COLORSPACE_YUV_ROOMS).  None
# yet: the M1 rooms get a visual check and a pick per room.  A
# room's OBJECT IMAGES must use the same space (objimg_one below).
COLORSPACE_YUV_ROOMS=""
OUT_DIR="data/indy4-dos/rooms"
ONE_ROOM=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT_DIR="$2"; shift 2 ;;
        --out=*) OUT_DIR="${1#--out=}"; shift ;;
        [0-9]*) ONE_ROOM="$1"; shift ;;
        *) echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

[ -d "$UNPACKED" ] || { echo "FATAL: $UNPACKED missing — run: make -C src GAME=indy4-dos unpack" >&2; exit 1; }
mkdir -p "$OUT_DIR"
# FL objects (loadFlObject): which library images each room borrows and where
# it draws them; convert_room.py and gen_object_patches.py add them to the host.
# The pseudo-room map first: extract_fl_objects finds the pseudo-rooms'
# sceneries through it (the jungle views below), and on a fresh tree only the
# scripts step would write it, too late for this one.
python3 tools/unpack/extract_pseudorooms.py "$UNPACKED"/DISK* -o data/indy4-dos/pseudorooms.json || exit 1
python3 tools/unpack/extract_fl_objects.py || exit 1
case "$OUT_DIR" in
    /*) OUT_ABS="$OUT_DIR" ;;
    *)  OUT_ABS="$ROOT/$OUT_DIR" ;;
esac

# (no mapfile: macOS /bin/bash is 3.2)
ROOM_IDS=()
while IFS= read -r _line; do ROOM_IDS+=("$_line"); done < <(printf '%s\n' $BOOT_SLICE_ROOMS)
[ "${#ROOM_IDS[@]}" -gt 0 ] || { echo "FATAL: no LF_NNN rooms under $UNPACKED" >&2; exit 1; }

fail=0
done_n=0
# Rooms run in parallel (REGEN_JOBS, default half the CPU cores): each room's
# conversion writes only that room's files.  Output is printed, and the shared
# log written, in room order, so a run reads as a serial one would.
REGEN_JOBS="${REGEN_JOBS:-$(( $(getconf _NPROCESSORS_ONLN) / 2 ))}"; [ "$REGEN_JOBS" -ge 1 ] 2>/dev/null || REGEN_JOBS=1
REGEN_ST=$(mktemp -d); export REGEN_ST
regen_one_room() {
    local nnn="$1"
    [ -n "$ONE_ROOM" ] && [ "$((10#$nnn))" -ne "$((10#$ONE_ROOM))" ] && return 0
    case " $RESOURCE_ONLY_ROOMS " in *" $nnn "*)
        w=$(grep -oE '<width>[0-9]+' "$UNPACKED"/DISK*/LE/LF_$nnn/RO/HD.xml | grep -oE '[0-9]+$')
        [ "$w" = "8" ] || { echo "  !! room $nnn listed resource-only but is ${w} px wide" >&2; echo F >> "$REGEN_ST/$(basename "$nnn").st"; }
        echo "=== Room $nnn: resource-only, skipped ==="
        return 0 ;;
    esac
    colorspace=""
    case " $COLORSPACE_YUV_ROOMS " in *" $nnn "*) colorspace="yuv";; esac
    echo "=== Room $nnn${colorspace:+ [-c $colorspace]} ==="
    ROOM_ID="$nnn" ROOM_OUT="$OUT_ABS" ROOM_COLORSPACE="$colorspace" python3 - <<'PY'
import os, sys
from pathlib import Path
import importlib.util

sys.path.insert(0, "tools"); import toolpath   # convert_room imports game_paths by bare name
spec = importlib.util.spec_from_file_location("convert_room", "tools/convert/convert_room.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)
cr.ROOMS_DIR = Path(os.environ["ROOM_OUT"])
sys.argv = [
    "convert_room.py", str(int(os.environ["ROOM_ID"])),
    "--x-scale", "0.5",
    # NO --obj-defs: objects.json stays SCUMM-id; build_room.py remaps.
    "--skip-build",
    "--force",
]
if os.environ.get("ROOM_COLORSPACE"):
    sys.argv += ["--colorspace", os.environ["ROOM_COLORSPACE"]]
try:
    cr.main()
except SystemExit as e:
    sys.exit(e.code if isinstance(e.code, int) else 1)
PY
    rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "  !! room $nnn FAILED (rc=$rc)" >&2
        echo F >> "$REGEN_ST/$(basename "$nnn").st"
    else
        echo D >> "$REGEN_ST/$(basename "$nnn").st"
    fi
}
export -f regen_one_room
export COLORSPACE_YUV_ROOMS ONE_ROOM OUT_ABS RESOURCE_ONLY_ROOMS UNPACKED
printf '%s\n' "${ROOM_IDS[@]}" | xargs -P "$REGEN_JOBS" -I{} bash -c 'regen_one_room "$1" > "$REGEN_ST/$(basename "$1").out" 2>&1' _ {} || true
for nnn in "${ROOM_IDS[@]}"; do
    cat "$REGEN_ST/$(basename "$nnn").out" 2>/dev/null
done
done_n=$((done_n + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c D || true)))
fail=$((fail + $(cat "$REGEN_ST"/*.st 2>/dev/null | grep -c F || true)))
rm -f "$REGEN_ST"/*.st "$REGEN_ST"/*.out "$REGEN_ST"/*.log

# ---------------------------------------------------------------------------
# Object images (plan M4.3): one .objimg sidecar per room, written as
# <room dir>/<dir basename>.objimg — the file build_crt.py packs into the
# OG index.  gen_object_patches.py composites each object's OI onto the bare
# background and diffs the two quantized views at cell granularity, so it
# must run AFTER the room's view exists (it reuses the room-view pipeline).
# State 1 only: .objimg holds one image per object.  In the slice that loses
# only pillars 809/810's shake frames (room 87); room 103's state 2 images equal
# the room background, i.e. erase.
OBJIMG_JOBS="${OBJIMG_JOBS:-6}"
objimg_one() {
    local dir="$1" nnn tmp cs=()
    nnn=$(basename "$dir" | grep -oE '[0-9]{3}' | head -1)
    case " $COLORSPACE_YUV_ROOMS " in *" $nnn "*) cs=(--colorspace yuv);; esac
    tmp=$(mktemp -d)
    if python3 tools/graphics/gen_object_patches.py --room "$((10#$nnn))" "${cs[@]}" --out "$tmp" \
            > "$tmp/log" 2>&1 \
       && cp "$tmp/room$((10#$nnn)).objimg" "$dir/$(basename "$dir").objimg"; then
        echo "  objimg $nnn: $(grep -oE 'Objects: [0-9]+ +changed cells: [0-9]+' "$tmp/log")"
        rm -rf "$tmp"
    else
        echo "  !! objimg $nnn FAILED:"; tail -5 "$tmp/log"; rm -rf "$tmp"; return 1
    fi
}
export -f objimg_one
export COLORSPACE_YUV_ROOMS
echo "=== Object images ($OBJIMG_JOBS jobs) ==="
for d in $(ls -d "$OUT_ABS"/room_* | sort); do
    nnn=$(basename "$d" | grep -oE '[0-9]{3}' | head -1)
    [ -n "$ONE_ROOM" ] && [ "$((10#$nnn))" -ne "$((10#$ONE_ROOM))" ] && continue
    echo "$d"
done | xargs -P "$OBJIMG_JOBS" -I{} bash -c 'objimg_one "$@"' _ {} \
    || fail=$((fail+1))

# Pseudo-room scenery: none in the M1 room set (plan section 2.5).

# Verb-image catalog (verb_slots.image_rooms [98]: the inventory icons; the
# panel art is image_exclude'd).  Plan M5.
echo "=== Verb images ==="
python3 tools/build/build_verb_images.py --game indy4-dos || fail=$((fail+1))

echo
echo "regenerate_rooms: $done_n ok, $fail failed -> $OUT_ABS"
exit $([ "$fail" -eq 0 ] && echo 0 || echo 1)
