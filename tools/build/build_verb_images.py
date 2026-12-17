#!/usr/bin/env python3
"""Build the verb-image catalog: object images a game shows as IMAGE VERBS.

SCUMM image verbs (VerbOps SO_VERB_IMAGE, ScummVM setVerbObject) copy a room
object's image into a verb slot; Loom's whole distaff UI is built this way
(plan_loom_ega_v3.md M5.1-5.3).  SCUMM64 draws those images into the UI strip
(rows 18-24 of the multicolor bitmap) from ROM, so every image a script can
bind is converted here, once, into raw C64 cells.

Which objects (all derived from the game's own bytecode, no game knowledge
here):
  - every LITERAL object operand of an Image() sub-op anywhere in the game
    (Loom: room 1 LS_211's objects 100-151 = the distaff, plus SC_18/SC_27's
    re-issues of the same ids);
  - for every GLOBAL used as an Image(var) operand, every literal object
    assigned to that global anywhere (Loom: Var[104], the selected-object
    icon, written by OC verb 57 of 98 objects in 40-odd rooms), and to any
    global copied into it, transitively (Loom: Var[104] = Var[213], the clam).
Image(local) operands are not followed (Loom SC_31's Local[5] reads back the
LS_211 ids, which the literal pass already covers).

Each image is converted against a BLACK $D021 (bitpair 00 = colour 0): the UI
strip has no room art behind it, and the UI text clears its cells to bitpair
00 too.  Images are packed onto 320x200 canvases with one blank cell between
neighbours, so retropixels' dithering cannot bleed across images, and each
canvas is quantized once with the colourspace of the images' rooms (same knob
as the room recipe: COLORSPACE_YUV_ROOMS).

Output (binary, little-endian):
    b'VI' u8 version(1) u16 count
    count x { obj u16, room u8, w u8, h u8, len u16 }     # w/h in cells
    then each image's bytes, in entry order:
        bitmap  h*w*8   row-major: row r = cells 0..w-1, 8 bytes each
        screen  h*w     row-major
        color   h*w     row-major (low nibble)
build_crt.py places the images into ROM banks and writes the runtime index.

Usage:
    python3 tools/build/build_verb_images.py --game loom-ega [--yuv-rooms "001 039"]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import os
import struct
import sys
import tempfile
from pathlib import Path

REPO = ROOT
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "tools" / "convert/re"))

from game_paths import GamePaths, add_game_arg  # noqa: E402

CANVAS_COLS, CANVAS_ROWS = 40, 25          # 320x200 = one png2prg image


def find_image_objects(game):
    """{obj: count} of objects some script can bind as a verb image."""
    os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = game
    from scumm_reader import iter_all_scripts
    literal, image_globals, assigns, copies = set(), set(), {}, {}
    for _kind, _key, insts in iter_all_scripts():
        for i in insts:
            t = i.get('type')
            if t == 'verb_ops':
                for op in i.get('ops', []):
                    ref = op.get('image')
                    if not ref:
                        continue
                    if ref.get('type') == 'literal':
                        literal.add(ref['value'])
                    elif ref.get('type') == 'global':
                        image_globals.add(ref['id'])
            elif t == 'move':
                r, v = i.get('result', {}), i.get('value', {})
                if r.get('type') == 'global' and v.get('type') == 'literal':
                    assigns.setdefault(r['id'], set()).add(v['value'])
                elif r.get('type') == 'global' and v.get('type') == 'global':
                    copies.setdefault(r['id'], set()).add(v['id'])
    # Globals copied into an image global feed it too, transitively (Loom's
    # clam: OC verb 57 does Var[104] = Var[213], and room 10's scripts set
    # Var[213] to the open/closed clam icons 307..309).
    feeding, todo = set(image_globals), list(image_globals)
    while todo:
        for src in copies.get(todo.pop(), ()):
            if src not in feeding:
                feeding.add(src)
                todo.append(src)
    objs = set(literal)
    for g in feeding:
        objs |= assigns.get(g, set())
    objs.discard(0)                          # Image(0) / "no icon"
    # game.json verb_slots.image_rooms: every object of these rooms, because
    # scripts reach them through locals the scan above cannot follow (MI2 SC_9:
    # SetToObject(Local[4], 94), from each item's verb 91).  image_exclude:
    # objects not worth baking (MI2's 955 is the button grid behind the verbs,
    # which bmptext's black cells would paint over).
    vs = GamePaths(game).manifest().get('verb_slots', {})
    for room in vs.get('image_rooms', []):
        for d in (GamePaths(game).unpacked).glob(f'DISK*/LE/LF_{room:03d}/RO/objects/*_*'):
            if (d / 'OI.ppm').exists():
                objs.add(int(d.name[:4]))
    objs -= set(vs.get('image_exclude', []))
    return sorted(objs), sorted(image_globals)


def object_dirs(unpacked):
    """obj id -> (room, object dir) from the unpacked tree."""
    out = {}
    for d in sorted(unpacked.glob('DISK*/LE/LF_*/RO/objects/*_*')):
        obj = int(d.name[:4])
        room = int(d.parent.parent.parent.name[3:])
        out.setdefault(obj, (room, d))
    return out


def pack_canvases(items):
    """Shelf-pack (key, w, h) cell rects into 40x25 canvases with 1-cell gaps.
    Returns [[(key, col, row), ...], ...]."""
    canvases, cur, x, y, shelf = [], [], 0, 0, 0
    for key, w, h in sorted(items, key=lambda t: (-t[2], -t[1], t[0])):
        if w > CANVAS_COLS or h > CANVAS_ROWS:
            sys.exit(f"build_verb_images: image {key} is {w}x{h} cells, "
                     "larger than one 40x25 canvas")
        if x + w > CANVAS_COLS:
            x, y, shelf = 0, y + shelf + 1, 0
        if y + h > CANVAS_ROWS:
            canvases.append(cur)
            cur, x, y, shelf = [], 0, 0, 0
        cur.append((key, x, y))
        x += w + 1
        shelf = max(shelf, h)
    if cur:
        canvases.append(cur)
    return canvases


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    add_game_arg(ap)
    ap.add_argument('--yuv-rooms', default=os.environ.get(
        'COLORSPACE_YUV_ROOMS', ''),
        help="rooms converted with retropixels -c yuv (default: "
             "$COLORSPACE_YUV_ROOMS, as the room recipe exports it)")
    ap.add_argument('-o', '--output', default=None,
                    help='default: data/<game>/verb_images/verb_images.bin')
    args = ap.parse_args()

    gp = GamePaths(args.game)
    from gen_object_patches import (ega_indices_from_ppm, quantize_and_encode,
                                    cell_bytes)
    yuv_rooms = {int(r) for r in args.yuv_rooms.split()}
    objs, image_globals = find_image_objects(args.game)
    owners = object_dirs(gp.unpacked)

    # game.json verb_slots.image_black_pixel: a pixel value (16 + 0xRRGGBB) shown black.  MI2's
    # icon backing is a blue so subtle it reads as black on the original's
    # palette; on the C64's 16 colours it would be a loud block.
    black_idx = GamePaths(args.game).manifest().get('verb_slots', {}).get('image_black_pixel')
    images = {}                                   # obj -> (room, w, h, indices)
    for obj in objs:
        if obj not in owners:
            print(f"  warning: verb image obj {obj}: no such object, skipped")
            continue
        room, d = owners[obj]
        ppm = d / 'OI.ppm'
        if not ppm.exists():
            print(f"  warning: verb image obj {obj} (room {room}) has no "
                  "image, skipped")
            continue
        px, w, h = ega_indices_from_ppm(ppm)
        if black_idx is not None:
            px = [[0 if v == black_idx else v for v in row] for row in px]
        if w % 8:
            sys.exit(f"build_verb_images: obj {obj} is {w} px wide, not a "
                     "whole number of 8-px cells")
        images[obj] = (room, w // 8, (h + 7) // 8, px, w, h)
    print(f"verb images: {len(images)} objects ({len(objs)} candidates; "
          f"Image(var) globals {image_globals})")

    cells = {}                                    # obj -> (bitmap, screen, color)
    with tempfile.TemporaryDirectory(prefix='verbimg_') as td:
        tmp = Path(td)
        for space in ('yuv', None):
            group = [(o, v[1], v[2]) for o, v in images.items()
                     if (v[0] in yuv_rooms) == (space == 'yuv')]
            for ci, canvas in enumerate(pack_canvases(group)):
                ega = [[0] * 320 for _ in range(200)]
                for obj, col, row in canvas:
                    _room, _w, _h, px, pw, ph = images[obj]
                    for j in range(ph):
                        ega[row * 8 + j][col * 8:col * 8 + pw] = px[j]
                chunks, _ = quantize_and_encode(
                    ega, 320, 200, 320, tmp, f"vi_{space or 'xyz'}_{ci}",
                    forced_bg=0, colorspace=space)
                for obj, col, row in canvas:
                    _room, w, h, *_ = images[obj]
                    bm, sc, co = bytearray(), bytearray(), bytearray()
                    for r in range(h):
                        for c in range(w):
                            b, s, k = cell_bytes(chunks, col + c, row + r)
                            bm += bytes(b)
                    for r in range(h):
                        for c in range(w):
                            b, s, k = cell_bytes(chunks, col + c, row + r)
                            sc.append(s)
                            co.append(k & 0x0F)
                    cells[obj] = (bytes(bm), bytes(sc), bytes(co))

    out = bytearray(b'VI' + bytes([1]) + struct.pack('<H', len(images)))
    blob = bytearray()
    for obj in sorted(images):
        room, w, h, *_ = images[obj]
        bm, sc, co = cells[obj]
        data = bm + sc + co
        assert len(data) == w * h * 10
        out += struct.pack('<HBBBH', obj, room, w, h, len(data))
        blob += data
    out += blob
    dest = Path(args.output) if args.output else \
        gp.manifest_path.parent / 'verb_images' / 'verb_images.bin'
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(bytes(out))
    print(f"wrote {dest}: {len(images)} images, {len(blob)} B of cells")


if __name__ == '__main__':
    main()
