#!/usr/bin/env python3
"""Render the object-image (.objimg) sidecars into a contact-sheet PNG grid,
plus a byte/count tally — "what are these 174 KB actually made of?".

Each .objimg blob is per-object sparse C64 multicolor cells (22 B/cell:
col,row | object{bitmap[8],screen,color} | background{bg fields}).  We render
the OBJECT half of each cell into the object's bbox (pattern 00 = room bg,
rendered here as a neutral dark checker so object pixels stand out), scale
into a grid tile, and label with room/obj id.

Usage: python3 tools/graphics/objimg_contact_sheet.py [--limit 100] [--cols 10]
                                             [--out sheet.png] [--offset 0]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, glob, os, struct, sys
from PIL import Image, ImageDraw

C64_PALETTE = [
    (0x00, 0x00, 0x00), (0xff, 0xff, 0xff), (0x88, 0x00, 0x00), (0xaa, 0xff, 0xee),
    (0xcc, 0x44, 0xcc), (0x00, 0xcc, 0x55), (0x00, 0x00, 0xaa), (0xee, 0xee, 0x77),
    (0xdd, 0x88, 0x55), (0x66, 0x44, 0x00), (0xff, 0x77, 0x77), (0x33, 0x33, 0x33),
    (0x77, 0x77, 0x77), (0xaa, 0xff, 0x66), (0x00, 0x88, 0xff), (0xbb, 0xbb, 0xbb),
]
BG_A = (24, 24, 32)      # pattern-00 checker (room bg at runtime)
BG_B = (32, 32, 42)


def parse_sidecar(data):
    """[(obj_id, blob)] — same walk as build_crt.parse_objimg_sidecar."""
    assert data[:2] in (b'OB', b'OL'), 'bad magic'
    fmt, esz = ('<HI', 6) if data[:2] == b'OL' else ('<HH', 4)
    room, count = data[2], data[3]
    idx = 4
    entries = []
    for _ in range(count):
        oid, boff = struct.unpack_from(fmt, data, idx)
        idx += esz
        entries.append((oid, boff))
    base = idx
    out = []
    for i, (oid, boff) in enumerate(entries):
        nxt = entries[i + 1][1] if i + 1 < len(entries) else (len(data) - base)
        out.append((room, oid, data[base + boff:base + nxt]))
    return out


def render_object(blob):
    """PIL Image of the object half of one blob (2x-wide multicolor pixels),
    or None for an empty (bbox-only eraser) blob."""
    col0, row0, cols, rows = blob[0], blob[1], blob[2], blob[3]
    (nchanged,) = struct.unpack_from('<H', blob, 4)
    if nchanged == 0 or cols == 0 or rows == 0:
        return None, (col0, row0, cols, rows, 0)
    img = Image.new('RGB', (cols * 8, rows * 8))
    px = img.load()
    # room-bg checker so "transparent" pattern-00 reads as background
    for y in range(rows * 8):
        for x in range(cols * 8):
            px[x, y] = BG_A if ((x // 4 + y // 4) & 1) == 0 else BG_B
    off = 6
    for _ in range(nchanged):
        ccol, crow = blob[off], blob[off + 1]
        bitmap = blob[off + 2:off + 10]
        screen, color = blob[off + 10], blob[off + 11]
        off += 22                                   # skip the background half
        # cell col/row may be stored global — normalize into the bbox
        rc = ccol - col0 if ccol >= col0 else ccol
        rr = crow - row0 if crow >= row0 else crow
        if rc >= cols or rr >= rows:
            continue
        colors = [None, C64_PALETTE[(screen >> 4) & 0xF],
                  C64_PALETTE[screen & 0xF], C64_PALETTE[color & 0xF]]
        for by in range(8):
            b = bitmap[by]
            for p in range(4):
                v = (b >> (6 - p * 2)) & 3
                if v == 0:
                    continue                        # room background shows through
                x = rc * 8 + p * 2
                y = rr * 8 + by
                px[x, y] = colors[v]
                px[x + 1, y] = colors[v]
    return img, (col0, row0, cols, rows, nchanged)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=100)
    ap.add_argument('--offset', type=int, default=0, help='skip the first N objects')
    ap.add_argument('--cols', type=int, default=10)
    ap.add_argument('--out', default='objimg_sheet.png')
    ap.add_argument('--rooms-dir', default=None,
                    help='default: the active game\'s data/<game>/rooms')
    args = ap.parse_args()
    if args.rooms_dir is None:
        sys.path.insert(0, str(TOOLS))
        from game_paths import GamePaths
        args.rooms_dir = str(GamePaths().rooms)

    objects = []                                   # (room, oid, blob)
    files = sorted(glob.glob(os.path.join(args.rooms_dir, '*', '*.objimg')))
    for f in files:
        data = open(f, 'rb').read()
        if len(data) <= 8:
            continue
        objects.extend(parse_sidecar(data))

    # ---- tally ----
    tot_b = sum(len(b) for _, _, b in objects)
    synth = [(r, o, b) for r, o, b in objects if o >= 1000]
    empty = [(r, o, b) for r, o, b in objects
             if struct.unpack_from('<H', b, 4)[0] == 0]
    cells = sum(struct.unpack_from('<H', b, 4)[0] for _, _, b in objects)
    print(f"sidecars: {len(files)}  objects: {len(objects)}  bytes: {tot_b}"
          f" ({tot_b/1024:.1f} KB)")
    print(f"  real SCUMM objects: {len(objects)-len(synth)}   "
          f"synthetic actor-anim (id>=1000): {len(synth)} "
          f"({sum(len(b) for *_ , b in synth)} B)")
    print(f"  empty bbox-only blobs (v4 twins/erasers): {len(empty)}")
    print(f"  changed cells total: {cells}  (x22 B = {cells*22} B payload)")
    rooms = {}
    for r, o, b in objects:
        rooms.setdefault(r, [0, 0])
        rooms[r][0] += 1
        rooms[r][1] += len(b)
    print("  top rooms by bytes:")
    for r, (n, by) in sorted(rooms.items(), key=lambda kv: -kv[1][1])[:8]:
        print(f"    room {r:>3}: {n:>3} objs {by:>6} B ({by/1024:.1f} KB)")

    # ---- contact sheet ----
    sel = objects[args.offset:args.offset + args.limit]
    TILE_W, TILE_H, LABEL = 128, 96, 12
    ncols = args.cols
    nrows = (len(sel) + ncols - 1) // ncols
    sheet = Image.new('RGB', (ncols * TILE_W, nrows * (TILE_H + LABEL)), (12, 12, 14))
    d = ImageDraw.Draw(sheet)
    for i, (room, oid, blob) in enumerate(sel):
        gx, gy = (i % ncols) * TILE_W, (i // ncols) * (TILE_H + LABEL)
        img, (c0, r0, cw, rh, nch) = render_object(blob)
        tag = f"r{room} o{oid} {cw}x{rh}"
        if img is None:
            d.text((gx + 4, gy + TILE_H // 2 - 4), 'empty', fill=(90, 90, 90))
        else:
            s = min((TILE_W - 4) / img.width, (TILE_H - 4) / img.height, 3.0)
            img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))),
                             Image.NEAREST)
            sheet.paste(img, (gx + (TILE_W - img.width) // 2,
                              gy + (TILE_H - img.height) // 2))
        d.text((gx + 3, gy + TILE_H - 1), tag, fill=(170, 170, 90))
        d.rectangle([gx, gy, gx + TILE_W - 1, gy + TILE_H + LABEL - 1],
                    outline=(40, 40, 48))
    sheet.save(args.out)
    print(f"wrote {args.out}  ({len(sel)} tiles, {ncols}x{nrows})")


if __name__ == '__main__':
    main()
