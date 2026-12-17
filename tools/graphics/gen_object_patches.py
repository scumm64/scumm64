#!/usr/bin/env python3
"""
Object-image patch generator (drawObject Phase 1).

For one room: decode the bare BM background and each object's OI image,
composite the object onto the background, quantize BOTH through the exact
room-view pipeline (retropixels -> png2prg), and diff at C64-cell granularity.
The cells that change become that object's "PRESENT" patch.

This is intentionally a standalone, throwaway-output build step: it touches
no bundle or cart format yet (that's Phase 2). Its job is to prove the
extract -> composite -> quantize -> encode -> diff pipeline end-to-end and
emit per-object patch sizes so we can lock a storage format with real numbers.

Usage:
  python3 tools/graphics/gen_object_patches.py --room 41 --out /tmp/patch41 -v
  python3 tools/graphics/gen_object_patches.py --room 41 --demo   # + "all objects drawn" PNG
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import contextlib
import json
import math
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

REPO = ROOT
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS / "convert/re"))
sys.path.insert(0, str(TOOLS))

from decode_object_image import (  # noqa: E402
    read_object_header, decode_object_image, EGA_PALETTE,
)
# Reuse the exact room-view quantizer and C64 encoder.
from convert_room import convert_view_image  # noqa: E402
from build_room import (  # noqa: E402
    parse_c64_view, repair_global_background, PNG2PRG_TOOL, ZX0_TOOL,
    WIDE_ROOM_C64_BG)

from game_paths import GamePaths  # noqa: E402

_GP = GamePaths()
UNPACKED = _GP.unpacked
ROOMS_DIR = _GP.rooms

# Reverse EGA palette: exact RGB -> index (BM.ppm / OI use the EGA palette).
_EGA_RGB2IDX = {rgb: i for i, rgb in enumerate(EGA_PALETTE)}

# A 256-colour source (game.json "graphics" other than ega, MI2): BM.ppm and
# OI*.ppm hold true colours, and OI.dmp holds raw v5 blocks (tools/unpack/unpack_v5.py).
# Pixels stay plain ints so composite/diff/quantize are untouched: an exact EGA
# colour keeps its index, anything else is _TRUECOLOR_BASE + 0xRRGGBB.
TRUECOLOR = _GP.manifest().get("graphics", "ega") != "ega"
_TRUECOLOR_BASE = len(EGA_PALETTE)


def room_quant_settings(room, w):
    """(colorspace, forced_bg, palette) the room's VIEW was converted with, so every
    image baked onto it (objects, actor poses, planted frames) is quantized the
    same way — otherwise its cells are matched against another palette, or
    another background, than the bitmap they are blitted into.

      colorspace  the room's bg_curation.json colour space (tools/graphics/bg_curation.py;
                  legacy recipe COLORSPACE_YUV_ROOMS underneath), None for xyz
                  (retropixels' default)
      palette     its bg_curation.json palette (legacy PALETTE_ROOMS), None for
                  pepto (see convert_room.convert_view_image)
      forced_bg   the room.json integer "bgcolor" (build_room encodes the view
                  against it); else WIDE_ROOM_C64_BG for a wide room (`w`, the
                  BM.ppm width, > 320: the loader pins $D021); else None

    The remaining knobs (dither, adjustments, pins) come from
    room_quant_extra(); room_quant() carries both.
    """
    import bg_curation
    q = bg_curation.room_settings(room)
    colorspace = None if q["colorspace"] == "xyz" else q["colorspace"]
    palette = None if q["palette"] == "pepto" else q["palette"]
    forced_bg = None
    for rj in sorted(ROOMS_DIR.glob(f"room_{int(room):03d}_*/room.json")):
        bgc = json.loads(rj.read_text()).get("bgcolor")
        if isinstance(bgc, int) and not isinstance(bgc, bool):
            forced_bg = bgc
        elif bgc is None:
            # No "bgcolor": build_room.py stores $D021 = 0 for the view
            # whatever png2prg picked ("legacy blanket black"), so the cells
            # baked here must use 0 for bitpair 00 too.  Left free, png2prg
            # chose per composite: Loom room 53's hood objects went to blue
            # (the art's solid blue surround), which rendered black on the
            # cart.  "auto" stays free: the view keeps png2prg's own choice.
            forced_bg = 0
        break
    if forced_bg is None and w > 320:
        forced_bg = WIDE_ROOM_C64_BG
    return colorspace, forced_bg, palette


def room_quant_extra(room):
    """The room's full bg_curation settings dict (dither, adjustments, pins) —
    convert_view_image's `extra`."""
    import bg_curation
    return bg_curation.room_settings(room)


_ROOM = object()              # quantize_and_encode: "the room being baked"
_ROOM_QUANT = [(None, None, None, None)]  # stack of room_quant() settings


@contextlib.contextmanager
def room_quant(room, w):
    """Bake one room inside this: every quantize_and_encode call in it that
    does not pass forced_bg / colorspace uses room_quant_settings(room, w)."""
    _ROOM_QUANT.append(room_quant_settings(room, w) + (room_quant_extra(room),))
    try:
        yield _ROOM_QUANT[-1]
    finally:
        _ROOM_QUANT.pop()


def find_room_dir(room):
    for d in UNPACKED.glob(f"DISK*/LE/LF_{room:03d}/RO"):
        return d
    return None


def ega_indices_from_ppm(path):
    """Load an EGA PPM/PNG as a 2D list of EGA color indices."""
    im = Image.open(path).convert("RGB")
    w, h = im.size
    px = im.load()
    out = [[0] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            rgb = px[x, y]
            if rgb in _EGA_RGB2IDX:
                out[y][x] = _EGA_RGB2IDX[rgb]
            elif TRUECOLOR:
                out[y][x] = (_TRUECOLOR_BASE
                             + ((rgb[0] << 16) | (rgb[1] << 8) | rgb[2]))
            else:
                out[y][x] = 0                     # nearest-exact; bg->0
    return out, w, h


def object_pixels(oi, w_strips, height, state=1):
    """An object's image for a state as pixel rows, or None.  States above 1
    only with limits.objimg_state_images (see extra_image_states)."""
    if TRUECOLOR:
        ppm = oi.parent / ("OI.ppm" if state == 1 else f"OI_{state}.ppm")
        return ega_indices_from_ppm(ppm)[0] if ppm.exists() else None
    return decode_object_image(oi.read_bytes(), w_strips, height)


def ega_to_png(indices, w, h, path):
    im = Image.new("RGB", (w, h))
    flat = []
    for y in range(h):
        row = indices[y]
        for x in range(w):
            v = row[x]
            if v < _TRUECOLOR_BASE:
                flat.append(EGA_PALETTE[v])
            else:
                v -= _TRUECOLOR_BASE
                flat.append((v >> 16, (v >> 8) & 0xFF, v & 0xFF))
    im.putdata(flat)
    im.save(path)


def bake_x(ox, w_px, room_w):
    """Pixel x to bake an object at.  An image that runs past the room's right
    edge (MI1 room 58's forest tile 643 sits at x=312 in a 320-px room) would
    be clipped to the cells inside the room, so it is baked at the last x where
    it fits.  Only positioned draws (drawObject(obj, x, y)) can show such an
    object whole, and the runtime places those from the baked col0 (mode 3
    delta, gfx/objimg_draw.s), so the bake position does not matter to them."""
    if ox + w_px > room_w and w_px <= room_w:
        return room_w - w_px
    return ox


def composite(bg, obj_px, ox, oy):
    """Paste obj_px (EGA indices) onto a COPY of bg at pixel (ox, oy)."""
    out = [row[:] for row in bg]
    H = len(bg)
    W = len(bg[0]) if H else 0
    for j, orow in enumerate(obj_px):
        y = oy + j
        if y < 0 or y >= H:
            continue
        for i, c in enumerate(orow):
            x = ox + i
            if 0 <= x < W and c is not None:     # None: transparent (FL objects)
                out[y][x] = c
    return out


def _png2prg_cells(png_320x200, tmpdir, tag, bitpair_bg=None):
    """png2prg one 320x200 koala PNG -> (bitmap:8000, screen:1000, color:1000).

    bitpair_bg pins bitpair 00 to a C64 colour instead of letting png2prg pick
    the background that suits this image — see FORCED_BG in quantize_and_encode.
    """
    prg = tmpdir / f"{tag}.prg"
    cmd = [str(PNG2PRG_TOOL), "-m", "koala", "-o", str(prg), str(png_320x200)]
    if bitpair_bg is not None:
        cmd[1:1] = ["-bitpair-colors", f"{bitpair_bg},-1,-1,-1"]
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError(f"png2prg failed for {tag}: {r.stderr.decode()}")
    v = parse_c64_view(prg.read_bytes()[2:], fullscreen=True)  # full 25-row / per-cell
    return v["bitmap"], v["screen"], v["color"], v["bgcolor"]


def quantize_and_encode(indices, w, h, room_width, tmpdir, tag, forced_bg=_ROOM,
                        colorspace=_ROOM, palette=_ROOM, extra=_ROOM):
    """EGA-index image -> per-320-chunk C64 cell arrays via retropixels + png2prg.

    Wide rooms (>320px) are quantized full-width by convert_view_image (which
    splits/stitches internally), then re-split here into 320-wide chunks for
    png2prg (which only accepts 320x200). Cells are addressed by GLOBAL column
    across chunks: chunk = gcol // 40, local = gcol % 40.

    forced_bg pins every chunk's bitpair 00 to one C64 colour.  $D021 is a
    single register the ENGINE owns, and the cells emitted here are blitted
    into a bitmap whose background the room view already fixed — so letting
    png2prg pick the background that suits each object composite silently
    reinterprets every bitpair-00 pixel at runtime.  Room 39 is where that
    showed: its object composites quantize to background 8 (orange), the
    wide-room loader pins $D021 to 0, and the maze pieces came out as a
    blue-on-black dither where the art is a solid magenta cave roof.  When the
    art has no feasible global background, repair_global_background() (the same
    pass build_room.py runs on the room view) drops each offending cell's
    least-used colour first.

    forced_bg / colorspace / palette / extra left out: the settings of the room_quant() block
    the call runs in (none outside one).

    Returns (chunks, quant_png) where chunks = [(bitmap, screen, color), ...].
    """
    if forced_bg is _ROOM:
        forced_bg = _ROOM_QUANT[-1][1]
    if colorspace is _ROOM:
        colorspace = _ROOM_QUANT[-1][0]
    if palette is _ROOM:
        palette = _ROOM_QUANT[-1][2]
    if extra is _ROOM:
        extra = _ROOM_QUANT[-1][3]
    ega_png = tmpdir / f"{tag}_ega.png"
    quant_png = tmpdir / f"{tag}_quant.png"
    ega_to_png(indices, w, h, ega_png)
    convert_view_image(ega_png, quant_png, room_width, verbose=False,
                       colorspace=colorspace, palette=palette, extra=extra)

    if forced_bg is not None:
        fixed, _, _ = repair_global_background(quant_png, tmpdir,
                                               target_c64_bg=forced_bg)
        if fixed is not None:
            quant_png = fixed

    qi = Image.open(quant_png).convert("RGB")
    n_chunks = max(1, (w + 319) // 320)
    chunks = []
    for c in range(n_chunks):
        x0 = c * 320
        sub = qi.crop((x0, 0, min(x0 + 320, qi.width), qi.height))
        canvas = Image.new("RGB", (320, 200), (0, 0, 0))  # png2prg wants 320x200
        canvas.paste(sub, (0, 0))
        chunk_png = tmpdir / f"{tag}_c{c}.png"
        canvas.save(chunk_png)
        bitmap, screen, color, bg = _png2prg_cells(chunk_png, tmpdir,
                                                   f"{tag}_c{c}",
                                                   bitpair_bg=forced_bg)
        if forced_bg is not None and bg != forced_bg:
            raise RuntimeError(
                f"{tag} chunk {c}: asked png2prg for background {forced_bg}, "
                f"got {bg} — every bitpair-00 pixel of this object would "
                f"render as colour {forced_bg} at runtime")
        chunks.append((bitmap, screen, color))
    return chunks, quant_png


def cell_bytes(chunks, col, row):
    """One cell's (8 bitmap, screen, color) by GLOBAL column, or None if off-grid."""
    ch = col // 40
    if ch >= len(chunks) or row >= 25:
        return None
    lc = col % 40
    bitmap, screen, color = chunks[ch]
    bo = row * 320 + lc * 8
    so = row * 40 + lc
    return bitmap[bo:bo + 8], screen[so], color[so]


def extra_image_states(oi):
    """States above 1 that have their own image (game.json
    limits.objimg_state_images).  SCUMM v5 shows image N in state N: MI2's door
    108 closes with setState(108,2), the alley's door slot (358) flashes hand
    signs 2..15.  Each extra image ships as its own index row, keyed
    obj_id | (state-1) << STATE_TAG_SHIFT (ids below 4096); the state is a
    nibble at run time, so states 2..15."""
    from game_paths import GamePaths
    if not GamePaths().manifest().get("limits", {}).get("objimg_state_images"):
        return []
    return [s for s in range(2, 16) if (oi.parent / f"OI_{s}.ppm").exists()]


# A state image's sidecar id: obj_id | (state-1) << 12 (build_crt
# _objimg_state_tag; objimg_draw.s obj_live_on, objimg_dirty.s dispatch_oid).
STATE_TAG_SHIFT = 12


def _full_objects(room):
    """game.json objimg_full_objects[str(room)]: objects baked with every cell
    of their bounding box, unchanged cells included (see the caller)."""
    m = _GP.manifest().get("objimg_full_objects", {})
    return set(m.get(str(room), ()))


def diff_object(clean, comp, col0, row0, col1, row1, force=()):
    """List changed cells within the bbox (global columns). Returns list of dicts.

    Cells are emitted in (col,row) order — the runtime's mode-1 scroll-refill
    scan early-stops at the first cell right of its filter column and is only
    sound on col-sorted cells (Item-1 fix #2b).  build_crt.sort_objimg_cells
    re-sorts at pack time as the enforcement gate (covers sidecars generated
    before 2026-07-11, which were row-major)."""
    changed = []
    for col in range(col0, col1 + 1):
        for row in range(row0, row1 + 1):
            c = cell_bytes(clean, col, row)
            p = cell_bytes(comp, col, row)
            if c is None or p is None:
                continue
            if c != p or (col, row) in force:
                changed.append({
                    "col": col, "row": row,
                    # object (composited) cell — drawn when the object is shown
                    "bitmap": list(p[0]), "screen": p[1], "color": p[2],
                    # bare-background cell — blitted to ERASE the object (restore
                    # the room view at this cell) when it is hidden. Free here:
                    # composite-then-diff already decoded the clean background.
                    "bg_bitmap": list(c[0]), "bg_screen": c[1], "bg_color": c[2],
                })
    return changed


OBJIMG_MAGIC = b"OB"       # per-room object-image sidecar, u16 blob offsets
OBJIMG_MAGIC_LONG = b"OL"  # same, u32 blob offsets (blob area > 64 KB)


def build_sidecar(room, records):
    """Serialize per-room object patches into the .objimg byte format.

    Layout (little-endian), zx0-compressed downstream like .view.zx2:
      Header:  magic "OB" | u8 room | u8 count
      Index (count x): u16 obj_id | u16 blob_offset   (offset from blobs base)

    When the blob area exceeds 64 KB the u16 offset overflows, so the magic
    becomes "OL" and the index entry widens to `u16 obj_id | u32 blob_offset`
    (6 B). Everything else is byte-identical, and the BLOBS are unchanged --
    the runtime never reads this index (build_crt re-packs the blobs into the
    on-cart OG index), so a long sidecar costs no engine change. Only room 39
    (the hell maze, ~72 KB of object images) needs it today; every other
    sidecar stays "OB" and is not rewritten.
      Blobs (count x):
        u8 col0 | u8 row0 | u8 cols | u8 rows | u16 changed_count
        changed_count x { u8 col | u8 row |
                          u8 bitmap[8] | u8 screen | u8 color |        # object
                          u8 bg_bitmap[8] | u8 bg_screen | u8 bg_color }  # erase
    Each cell carries BOTH the object pixels (drawn on show) and the bare
    background pixels (blitted on hide to restore the room view) — 22 B/cell.
    All objects with an image are included, even changed_count==0 (the v4
    "empty" twin): the runtime needs its bbox to erase/restore that region.
    Cells carry absolute (col,row) — overflow-safe for 405-cell objects and
    wide-room global columns (0..ceil(W/8)-1).
    """
    blobs = []
    for r in records:
        b = bytearray()
        b += struct.pack("<BBBB", r["col0"], r["row0"], r["cols"], r["rows"])
        # mode-1 early-stop invariant (see diff_object docstring).  ESTABLISH it
        # rather than assert it: the shipped sidecars are legitimately row-major
        # ("disk sidecars need no regeneration and stay row-major until next
        # regen" — build_crt.sort_objimg_cells re-sorts at pack time),
        # so any tool that ROUND-TRIPS an existing sidecar (rebake_anim_frames,
        # gen_actor_patches) fed legacy records straight into the assert and
        # died on 256 records across 34 rooms.  Sorting here is what pack time
        # does anyway, so the packed cart bytes are unchanged either way.
        cells = sorted(r["cells"], key=lambda c: (c["col"], c["row"]))
        b += struct.pack("<H", len(cells))
        for c in cells:
            b += struct.pack("<BB", c["col"], c["row"])
            b += bytes(c["bitmap"])              # 8 bytes object bitmap
            b += struct.pack("<BB", c["screen"], c["color"])
            b += bytes(c["bg_bitmap"])           # 8 bytes background bitmap
            b += struct.pack("<BB", c["bg_screen"], c["bg_color"])
        blobs.append(bytes(b))

    count = len(records)
    total = sum(len(b) for b in blobs)
    long_index = total > 0xFFFF
    index = bytearray()
    off = 0
    for r, blob in zip(records, blobs):
        if long_index:
            index += struct.pack("<HI", r["obj_id"] & 0xFFFF, off)
        else:
            index += struct.pack("<HH", r["obj_id"] & 0xFFFF, off)
        off += len(blob)

    out = bytearray()
    out += OBJIMG_MAGIC_LONG if long_index else OBJIMG_MAGIC
    out += struct.pack("<BB", room & 0xFF, count)
    out += index
    for blob in blobs:
        out += blob
    return bytes(out)


def parse_sidecar(data):
    """Inverse of build_sidecar — for the round-trip self-check."""
    assert data[0:2] in (OBJIMG_MAGIC, OBJIMG_MAGIC_LONG), "bad magic"
    long_index = data[0:2] == OBJIMG_MAGIC_LONG
    fmt, esz = ("<HI", 6) if long_index else ("<HH", 4)
    room, count = data[2], data[3]
    p = 4
    index = []
    for _ in range(count):
        obj_id, off = struct.unpack_from(fmt, data, p)
        index.append((obj_id, off))
        p += esz
    blobs_base = p
    objs = []
    for obj_id, off in index:
        q = blobs_base + off
        col0, row0, cols, rows = struct.unpack_from("<BBBB", data, q)
        q += 4
        n, = struct.unpack_from("<H", data, q)
        q += 2
        cells = []
        for _ in range(n):
            col, row = data[q], data[q + 1]
            bitmap = list(data[q + 2:q + 10])
            screen, color = data[q + 10], data[q + 11]
            bg_bitmap = list(data[q + 12:q + 20])
            bg_screen, bg_color = data[q + 20], data[q + 21]
            cells.append({"col": col, "row": row, "bitmap": bitmap,
                          "screen": screen, "color": color,
                          "bg_bitmap": bg_bitmap, "bg_screen": bg_screen,
                          "bg_color": bg_color})
            q += 22
        objs.append({"obj_id": obj_id, "col0": col0, "row0": row0,
                     "cols": cols, "rows": rows, "cells": cells})
    return room, objs


def verify_sidecar(room, records, data):
    """Round-trip: parsed sidecar must reproduce the records exactly."""
    rroom, objs = parse_sidecar(data)
    assert rroom == (room & 0xFF), f"room mismatch {rroom} != {room}"
    assert len(objs) == len(records), "object count mismatch"
    for r, o in zip(records, objs):
        assert o["obj_id"] == (r["obj_id"] & 0xFFFF), f"obj_id {o['obj_id']}"
        assert (o["col0"], o["row0"], o["cols"], o["rows"]) == \
               (r["col0"], r["row0"], r["cols"], r["rows"]), f"bbox obj {r['obj_id']}"
        # build_sidecar canonicalises cell order (col,row); compare against the
        # same canonical form so a legacy row-major input still round-trips.
        assert o["cells"] == sorted(r["cells"], key=lambda c: (c["col"], c["row"])), \
            f"cells differ obj {r['obj_id']}"
    return True


def zx0_compress(raw, tmpdir, tag):
    src = tmpdir / f"{tag}.bin"
    dst = tmpdir / f"{tag}.zx2"
    src.write_bytes(raw)
    r = subprocess.run([str(ZX0_TOOL), str(src), str(dst)],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode != 0:
        raise RuntimeError(f"zx02 failed: {r.stderr.decode()}")
    return dst.read_bytes()


def iter_room_objects(ro_dir):
    """Yield (obj_id, name, x, y, w_strips, height, oi_path) for image objects."""
    for od in sorted((ro_dir / "objects").glob("*")):
        if not od.is_dir():
            continue
        obhd, oi = od / "OBHD.xml", od / "OI.dmp"
        if not (obhd.exists() and oi.exists()):
            continue
        if oi.stat().st_size <= 8:
            continue
        x, y, w_strips, height, name = read_object_header(obhd)
        if w_strips <= 0 or height <= 0:
            continue
        m = re.match(r"(\d+)_", od.name)
        oid = int(m.group(1)) if m else None
        yield oid, name.replace("@", "").strip(), x, y, w_strips, height, oi


def iter_fl_objects(room):
    """(obj_id, name, x, y, w_strips, height, oi_path) for the FL objects this
    room borrows (tools/unpack/extract_fl_objects.py), at the cell where its scripts
    draw them, like iter_room_objects."""
    import extract_fl_objects
    for obj, lib, xc, yc in extract_fl_objects.for_host(room):
        lib_ro = find_room_dir(lib)
        dirs = sorted((lib_ro / "objects").glob(f"{obj:04d}_*")) if lib_ro else []
        if not dirs:
            raise SystemExit(f"FL object {obj}: not in library room {lib}")
        _, _, w_strips, height, name = read_object_header(dirs[0] / "OBHD.xml")
        yield obj, name.replace("@", "").strip(), xc, yc, w_strips, height, dirs[0] / "OI.dmp"


def room_transparent(ro):
    """The room's TRNS colour from HD.xml (tools/unpack/unpack_v5.py), or None."""
    m = re.search(r"<transparent>(\d+)", (ro / "HD.xml").read_text())
    return int(m.group(1)) if m else None


def fl_transparency(oi, state, w_px, height, transparent):
    """Rows of booleans, True where the FL object's image is transparent.  The
    unpacker decoded it in its 8-px library room, with nothing under it, so its
    PPM holds colour 0 there; the raw OI.dmp says which pixels they are."""
    import unpack_v5 as U
    d = oi.read_bytes()
    # OI.dmp = blk('OI', obj u16 + the OBIM payload): IMHD, IM01, IM02 ...
    start = 6 + 2
    for tag, o, sz in U.blocks(d, start, len(d)):
        if tag.startswith("IM") and tag != "IMHD" and int(tag[2:], 16) == state:
            sm = U.children(d, o, sz).get("SMAP")
            rows = U.decode_smap(d, sm, w_px, height, transparent, __import__("collections").Counter())
            return [[v == U.TRANSPARENT for v in row] for row in rows]
    return None


def mask_transparent(px, transp):
    """px with None where transp is True (composite() leaves those alone)."""
    return [[None if t else c for c, t in zip(prow, trow)]
            for prow, trow in zip(px, transp)]


def main():
    ap = argparse.ArgumentParser(description="Generate object-image patches (Phase 1)")
    ap.add_argument("--room", type=int, required=True)
    ap.add_argument("--out", default=None, help="output dir for patch JSON + blobs")
    ap.add_argument("--demo", action="store_true",
                    help="also render an 'all objects drawn' PNG for eyeballing")
    ap.add_argument("--colorspace", choices=["xyz", "yuv", "rgb", "rainbow"],
                    default=None,
                    help="retropixels colour-matching space (-c).  Default: "
                         "the room's own (room_quant_settings).  MUST match "
                         "the one the room's VIEW was converted with "
                         "(COLORSPACE_YUV_ROOMS in regenerate_rooms.sh) or the "
                         "object cells are matched against a different palette "
                         "than the background they sit on.  Room 39 needs yuv: "
                         "the default perceptual xyz space renders its EGA "
                         "magenta cave roof as a light-blue dither instead of "
                         "C64 purple, the same collapse as the cyan skies.")
    ap.add_argument("--bg", type=int, default=None,
                    help="pin bitpair 00 to this C64 colour instead of letting "
                         "png2prg choose per composite (default: room.json "
                         "\"bgcolor\", else 0 for wide rooms, else png2prg's "
                         "choice — room_quant_settings)")
    ap.add_argument("--only", type=int, action="append", default=None,
                    metavar="OBJ",
                    help="bake only this object (repeatable); with --merge, "
                         "the rest of the room's sidecar is left as it is")
    ap.add_argument("--merge", default=None, metavar="OBJIMG",
                    help="merge the baked records into this existing .objimg "
                         "(replacing the same ids) instead of writing a fresh "
                         "sidecar.  A full re-bake is not byte-stable (png2prg), "
                         "so fixing one object should not rewrite the others")
    ap.add_argument("--alias", type=int, default=None, metavar="N",
                    help="bake against pseudo-room N's scenery "
                         "(tools/graphics/fl_alias_views.py) instead of the bare room; "
                         "the sidecar's room byte is N, for "
                         "<room dir>.objimg.alias<N>")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    ro = find_room_dir(args.room)
    if ro is None:
        print(f"error: room {args.room} not found under {UNPACKED}", file=sys.stderr)
        return 1
    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix=f"patch{args.room}_"))
    out_dir.mkdir(parents=True, exist_ok=True)

    bm_ppm = ro / "BM.ppm"
    if not bm_ppm.exists():
        # Some special rooms ship only BM.dmp (no decoded PPM). With no
        # background we can't composite; emit an empty sidecar so the room
        # still has one for the packer, and move on.
        empty = build_sidecar(args.room, [])
        (out_dir / f"room{args.room}.objimg").write_bytes(empty)
        with tempfile.TemporaryDirectory() as td:
            (out_dir / f"room{args.room}.objimg.zx2").write_bytes(
                zx0_compress(empty, Path(td), f"objimg{args.room}"))
        print(f"Room {args.room}: no BM.ppm -> empty sidecar (no object images)")
        return 0

    bg, W, H = ega_indices_from_ppm(bm_ppm)
    # game.json room_color_bake: the view was converted from the baked BM, so
    # the clean room and every object are baked the same way
    # (room_color_bake.py).
    from room_color_bake import bake_config, bake_background, remap_pixels
    bake = bake_config(args.room)
    if bake is not None:
        bg = bake_background(bg, ro, bake)
    sid = args.room
    if args.alias is not None:
        import fl_alias_views
        ah = fl_alias_views.alias_host(args.alias)
        if ah is None or ah[0] != args.room:
            print(f"error: {args.alias} is not a pseudo-room of room {args.room} "
                  f"with scenery", file=sys.stderr)
            return 1
        bg, _, W, H = fl_alias_views.compose(args.room, ah[1], with_mask=False)
        sid = args.alias

    # A WIDE room's loader pins $D021 to WIDE_ROOM_C64_BG and build_crt.py
    # strips the view's own background byte, so these cells must be encoded
    # against that one colour or every bitpair-00 pixel changes meaning at
    # runtime (see quantize_and_encode).  A single-screen room is pinned the
    # same way to the byte its view stores: room.json "bgcolor", else 0
    # (room_quant_settings).  Only "auto" rooms stay free — their view keeps
    # png2prg's choice, and a composite is not guaranteed to make the same one.
    # --bg overrides either way.
    cs_room, bg_room, pal_room = room_quant_settings(args.room, W)
    forced_bg = args.bg if args.bg is not None else bg_room
    if args.colorspace is None:
        args.colorspace = cs_room

    objs = list(iter_room_objects(ro))
    # FL objects (loadFlObject): baked where the room draws them, with the
    # room's background under their transparent pixels.
    fl_trns = {}
    for row in iter_fl_objects(args.room):
        lib_ro = row[6].parent.parent.parent
        t = room_transparent(lib_ro)
        if t is None:
            raise SystemExit(f"FL object {row[0]}: {lib_ro / 'HD.xml'} has no "
                             f"<transparent> (unpacked before 2026-11-19): run "
                             f"make GAME=<game> unpack")
        fl_trns[row[0]] = t
        objs.append(row)
    print(f"Room {args.room}: {W}x{H}, {len(objs)} image objects -> {out_dir}"
          + (f"  [bitpair-00 pinned to C64 colour {forced_bg}]"
             if forced_bg is not None else ""))

    # room_quant(): the room's remaining bg_curation knobs (dither,
    # adjustments, pins) reach every quantize_and_encode below; the explicit
    # forced_bg / colorspace / palette arguments still win.
    with tempfile.TemporaryDirectory() as td, room_quant(args.room, W):
        tmp = Path(td)
        # Clean room once.
        clean_chunks, clean_quant = quantize_and_encode(bg, W, H, W, tmp, "clean",
                                                        forced_bg, args.colorspace,
                                                        pal_room)

        records = []
        total_changed = 0
        all_composite = bg  # for --demo: accumulate every object

        for oid, name, x, y, w_strips, height, oi in objs:
            if args.only and oid not in args.only:
                continue
            # OBHD x/y/width are in 8-px cells (height is already pixels), matching
            # convert_room.convert_objects(): x_px=x*8, y_px=y*8. The y*8 was the
            # bug that floated objects to the top of the room.
            ox, oy = x * 8, y * 8
            bx = bake_x(ox, w_strips * 8, W)
            if bx != ox:
                print(f"  obj {oid}: image x {ox}..{ox + w_strips * 8 - 1} runs past "
                      f"the room ({W} px); baked at x {bx}")
                ox = bx
            obj_px = object_pixels(oi, w_strips, height)
            if obj_px is None:
                print(f"  obj {oid}: decode failed, skipping")
                continue
            if oid in fl_trns:
                obj_px = mask_transparent(obj_px, fl_transparency(
                    oi, 1, w_strips * 8, height, fl_trns[oid]))
            if bake is not None:
                obj_px = remap_pixels(obj_px, bake["remap"])

            comp = composite(bg, obj_px, ox, oy)
            comp_chunks, _ = quantize_and_encode(comp, W, H, W, tmp,
                                                 f"obj{oid}", forced_bg,
                                                 args.colorspace, pal_room)

            col0, row0 = ox // 8, oy // 8
            col1 = col0 + w_strips - 1
            row1 = (oy + height - 1) // 8
            # game.json objimg_full_objects {room: [obj]}: objects whose image
            # equals the background and that scripts draw to RESTORE it (Indy4's
            # opening rooms erase their print(254) credit headers with
            # drawObject(Var[308]); diffed, object 73 had 0 cells and the
            # credits overprinted).  Keep every cell of their bbox.
            full = oid in _full_objects(args.room)
            changed = diff_object(clean_chunks, comp_chunks, col0, row0, col1, row1,
                                  {(c, r) for c in range(col0, col1 + 1)
                                   for r in range(row0, row1 + 1)} if full else ())
            # Every image of a multi-image object covers the union of their
            # cells, so a state change always overwrites the previous image and
            # the base record's background half erases any of them.
            extras = []
            for st in extra_image_states(oi):
                assert oid < 1 << STATE_TAG_SHIFT, \
                    f"obj {oid}: a state image needs an id below 4096"
                px = object_pixels(oi, w_strips, height, st)
                if px is None:
                    continue
                if oid in fl_trns:
                    px = mask_transparent(px, fl_transparency(
                        oi, st, w_strips * 8, height, fl_trns[oid]))
                if bake is not None:
                    px = remap_pixels(px, bake["remap"])
                ch, _ = quantize_and_encode(composite(bg, px, ox, oy), W, H, W, tmp,
                                            f"obj{oid}s{st}", forced_bg,
                                            args.colorspace, pal_room)
                extras.append((st, ch, diff_object(clean_chunks, ch, col0, row0, col1, row1)))
            if extras:
                force = {(c["col"], c["row"]) for c in changed}
                for _, _, d in extras:
                    force |= {(c["col"], c["row"]) for c in d}
                changed = diff_object(clean_chunks, comp_chunks, col0, row0, col1, row1, force)
            bbox_cells = (col1 - col0 + 1) * (row1 - row0 + 1)
            patch_bytes = len(changed) * 11  # 8 bitmap + screen + color + cell idx
            total_changed += len(changed)

            records.append({
                "obj_id": oid, "name": name,
                "x_px": ox, "y_px": oy, "w_px": w_strips * 8, "h_px": height,
                "col0": col0, "row0": row0, "cols": w_strips, "rows": row1 - row0 + 1,
                "bbox_cells": bbox_cells,
                "changed_cells": len(changed),
                "patch_bytes": patch_bytes,
                "cells": changed,
            })
            for st, ch, _ in extras:
                cells = diff_object(clean_chunks, ch, col0, row0, col1, row1, force)
                records.append({
                    "obj_id": oid | (st - 1) << STATE_TAG_SHIFT,
                    "name": f"{name} (state {st})",
                    "x_px": ox, "y_px": oy, "w_px": w_strips * 8, "h_px": height,
                    "col0": col0, "row0": row0, "cols": w_strips, "rows": row1 - row0 + 1,
                    "bbox_cells": bbox_cells, "changed_cells": len(cells),
                    "patch_bytes": len(cells) * 11, "cells": cells,
                })
            if args.verbose:
                print(f"  obj {oid:>4} {name[:18]:<18} bbox {w_strips}x{row1-row0+1:<2}"
                      f" ({bbox_cells:>3} cells)  changed {len(changed):>3}"
                      f"  -> {patch_bytes:>4} B")

            if args.demo:
                all_composite = composite(all_composite, obj_px, ox, oy)

        # Write patch manifest (debug/inspection).
        (out_dir / f"patches_room{args.room}.json").write_text(
            json.dumps({"room": args.room, "w": W, "h": H, "objects": records}, indent=2))

        # Build the packable .objimg sidecar + compressed form, with a
        # round-trip self-check so the on-cart bytes are provably correct.
        if args.merge:
            room_b, old = parse_sidecar(Path(args.merge).read_bytes())
            ids = {r["obj_id"] for r in records}
            for r in old:
                if r["obj_id"] in ids:
                    print(f"  merge: obj {r['obj_id']} was {len(r['cells'])} cells "
                          f"at col {r['col0']}")
            merged = [r for r in old if r["obj_id"] not in ids] + records
            blob = build_sidecar(room_b, merged)
            verify_sidecar(room_b, merged, blob)
            Path(args.merge).write_bytes(blob)
            print(f"  merged {sorted(ids)} into {args.merge} ({len(blob)} B)")
        sidecar = build_sidecar(sid, records)
        verify_sidecar(sid, records, sidecar)
        comp = zx0_compress(sidecar, tmp, f"objimg{args.room}")
        (out_dir / f"room{args.room}.objimg").write_bytes(sidecar)
        (out_dir / f"room{args.room}.objimg.zx2").write_bytes(comp)
        sidecar_info = (len(sidecar), len(comp))

        if args.demo:
            demo_ega = out_dir / f"room{args.room}_objects_ega.png"
            ega_to_png(all_composite, W, H, demo_ega)
            _, demo_quant = quantize_and_encode(all_composite, W, H, W, tmp,
                                                "demo_all", forced_bg,
                                                args.colorspace, pal_room)
            dest = out_dir / f"room{args.room}_objects_quant.png"
            Image.open(demo_quant).save(dest)
            # Also a clean reference.
            Image.open(clean_quant).save(out_dir / f"room{args.room}_empty_quant.png")
            print(f"  demo: {dest.name} (objects drawn) vs room{args.room}_empty_quant.png")

    raw = sum(r["bbox_cells"] for r in records) * 10
    diff = sum(r["patch_bytes"] for r in records)
    sc_raw, sc_comp = sidecar_info
    pct = lambda a, b: f"{100*a/b:.0f}%" if b else "n/a"
    print(f"\nObjects: {len(records)}   changed cells: {total_changed}")
    print(f"Bounding-box ceiling : {raw:,} B")
    print(f"Diff (changed only)  : {diff:,} B  ({pct(diff, raw)} of ceiling, "
          "pre-compression)")
    print(f"Sidecar .objimg      : {sc_raw:,} B  -> zx0 {sc_comp:,} B "
          f"({pct(sc_comp, sc_raw)})  [round-trip OK]")
    print(f"Wrote: {out_dir}/room{args.room}.objimg(.zx2), patches_room{args.room}.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
