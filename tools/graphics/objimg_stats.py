#!/usr/bin/env python3
"""Parse a room's .objimg file and print per-object blob stats.

Used to size objimg scroll-refill optimizations: per-object bbox,
cell count, v1/v2 format, and per-column intersection counts.

File format (see src/gfx/objimg_draw.s "On-cart formats" for the
runtime view; this is the pre-pack per-room artifact):
  'OB' | room u8 | count u8 | count x { obj_id u16, blob_off u16 }
  then blobs, blob_off relative to the end of the index:
    col0 row0 cols rows | cc_lo cc_hi   (cc bit15 = v2 no-bg blob)
    cc x cells: v1 = col,row + 10 B object half + 10 B background half
                (22 B); v2 = col,row + 10 B object half (12 B)

Usage: objimg_stats.py data/rooms/room_028_bar/room_028_bar.objimg [col ...]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys

def main():
    path = sys.argv[1]
    probe_cols = [int(c) for c in sys.argv[2:]] or [0, 20, 40, 60, 79]
    data = open(path, 'rb').read()
    assert data[:2] == b'OB', 'not an OB objimg file'
    room, count = data[2], data[3]
    print(f'room={room} objects={count} file={len(data)}B')
    idx = []
    off = 4
    for _ in range(count):
        oid = data[off] | (data[off+1] << 8)
        boff = data[off+2] | (data[off+3] << 8)
        idx.append((oid, boff))
        off += 4
    base = off
    stats = []
    for oid, boff in idx:
        p = base + boff
        col0, row0, cols, rows = data[p:p+4]
        cc = data[p+4] | ((data[p+5] & 0x7F) << 8)
        v2 = bool(data[p+5] & 0x80)
        stride = 12 if v2 else 22
        cell_cols = [data[p + 6 + i * stride] for i in range(cc)]
        stats.append((oid, col0, cols, rows, cc, v2, cell_cols))
        print(f'  obj {oid}: bbox col {col0}..{col0+cols-1} '
              f'({cols}w x {rows}h) cells={cc} {"v2" if v2 else "v1"}'
              f'{"" if cell_cols == sorted(cell_cols) else " [cells NOT col-sorted]"}')
    cells = sum(s[4] for s in stats)
    print(f'total cells: {cells}')
    for col in probe_cols:
        hit = [s for s in stats if s[1] <= col < s[1] + s[2]]
        hit_cells = sum(s[4] for s in hit)
        # fix #2b: with cells col-sorted, the mode-1 scan stops at the first
        # cell whose col exceeds the filter — it visits only cells col<=filter.
        stop = sum(sum(1 for c in sorted(s[6]) if c <= col) for s in hit)
        print(f'col {col:2}: bbox-hit objects={len(hit)}/{len(stats)}, '
              f'cells in hit blobs={hit_cells} '
              f'(vs {cells} without bbox early-out; '
              f'{stop} visited with col-sorted early stop)')

if __name__ == '__main__':
    main()
