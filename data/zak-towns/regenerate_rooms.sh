#!/bin/bash
# Regenerate Zak FM-Towns per-room SOURCE assets from data/zak-towns/unpacked/
# via convert_room.py (docs/plans/plan_zak_fmtowns_v3.md M1).  Started as a copy of
# data/indy3-ega/regenerate_rooms.sh.
#
# Produces, for each room: room.json, walkboxes.json, objects.json,
# view.png, zplane.png  (NOT scripts.json: regenerate_scripts.sh; NOT the
# .bundle: build_room.py / `make`), then the .objimg per room through
# gen_object_patches.py -- which needs the M2 global placement (game.json
# global_space), so until M2 that step fails and is reported, not fatal to
# the views.
#
# Usage:
#   bash data/zak-towns/regenerate_rooms.sh                 # ALL rooms -> data/zak-towns/rooms
#   bash data/zak-towns/regenerate_rooms.sh --out DIR       # ALL rooms -> DIR
#   bash data/zak-towns/regenerate_rooms.sh [--out DIR] NNN # single room NNN
#
# The work list is every LF_NNN with an RO dir (47.LFL has none).  Dir names
# come from unpacked/roomnames.xml (roomNNN, or a data/zak-towns/roomnames.json
# overlay once authored).  No per-room curation yet.

set -u
cd "$(dirname "$0")/../.."  # data/<game-id>/ -> repo root
ROOT="$PWD"
export SCUMM64_GAME=zak-towns

# retropixels (the EGA->C64 view quantizer) is a LOCAL npm install.
export PATH="$ROOT/tools/node_modules/.bin:$PATH"
if ! command -v retropixels >/dev/null 2>&1; then
    echo "FATAL: retropixels not found on PATH (expected tools/node_modules/.bin)" >&2
    exit 1
fi

UNPACKED="data/zak-towns/unpacked"

# Resource-only rooms (8 px wide, no view): Indy3 has none (HD.xml
# scan: 88 rooms, the narrowest is 320 px).  Kept as a knob for parity with
# Loom's recipe.
RESOURCE_ONLY_ROOMS=""

# Rooms quantized in retropixels' 'yuv' colour space instead of the default
# perceptual 'xyz' (same knob as MI1's / Loom's COLORSPACE_YUV_ROOMS).  None
# yet: the act-1 rooms get a visual check (plan S4) and a pick per room.  A
# room's OBJECT IMAGES must use the same space (objimg_one below).
COLORSPACE_YUV_ROOMS=""
OUT_DIR="data/zak-towns/rooms"
ONE_ROOM=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out) OUT_DIR="$2"; shift 2 ;;
        --out=*) OUT_DIR="${1#--out=}"; shift ;;
        [0-9]*) ONE_ROOM="$1"; shift ;;
        *) echo "Unknown arg: $1" >&2; exit 2 ;;
    esac
done

[ -d "$UNPACKED" ] || { echo "FATAL: $UNPACKED missing — run: make -C src GAME=zak-towns unpack" >&2; exit 1; }
mkdir -p "$OUT_DIR"
case "$OUT_DIR" in
    /*) OUT_ABS="$OUT_DIR" ;;
    *)  OUT_ABS="$ROOT/$OUT_DIR" ;;
esac

# Only LF dirs that hold a room: Zak's 47.LFL carries global scripts and
# sounds but no RO block (unpack_v3towns.py "files_without_room").
# (no mapfile: macOS /bin/bash is 3.2)
ROOM_IDS=()
while IFS= read -r _line; do ROOM_IDS+=("$_line"); done < <(ls -d "$UNPACKED"/DISK*/LE/LF_*/RO | grep -oE 'LF_[0-9]{3}/RO$' | cut -c4-6 | sort -u)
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
# Every Indy3 object starts hidden (dobj genuine state 0 for all 832); scripts
# reveal them, exactly as in MI1.  ~15 s for the heaviest room; parallel.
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

# (No verb-image step: Indy3's verbs are text.)

echo
echo "regenerate_rooms: $done_n ok, $fail failed -> $OUT_ABS"
exit $([ "$fail" -eq 0 ] && echo 0 || echo 1)
