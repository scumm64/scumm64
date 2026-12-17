#!/usr/bin/env python3
"""Column-compressed wide-room z-masks.

The raw `.mask.bin` a converter writes is row-major: `y_start, y_end`, then
`rows x bpr` bytes, 1 bit per game pixel, 8 px per byte.  The cart packs wide
rooms' masks per BYTE-COLUMN instead, because the runtime's rolling window
only ever needs one new column per 8-px scroll step and because each column
is a long solid run above and below a short raw middle:

    y_start u8, y_end u8            ; y_end CLAMPED to y_start + 143 (the
                                    ;   $C000 buffer holds 144 rows)
    fill u8                         ; the value most of the solid runs have:
                                    ;   a full rebuild pre-fills the rows with
                                    ;   it and skips those runs
    col_off[bpr] u16 LE             ; offset of each column record from the
                                    ;   mask start
    per column:
        top_len u8, top_val u8      ; solid run at the top
        mid_len u8, bot_val u8      ; raw middle, then a solid run of bot_val
        mid[mid_len]                ;   to the bottom (bot_len = rows - top - mid)
                                    ; a uniform column: top_len = rows, mid_len 0

`decode_window` is the pure-Python mirror of what the runtime builds in the
`$C000` buffer for a window offset (before the ring rotation of §2.4): the
build gate in build_crt.py compares it against the raw mask for every window
offset of every placed mask, and tools/tests/test_mask_columns.py does the same
over every game's data.  The runtime decoder is src/gfx/mask_wide_rom.s.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import struct
from collections import Counter

WINDOW = 20          # bytes per buffer row = 160 game px
MAX_ROWS = 144       # $C002 + 144 * 20 = $CB42, the buffer's cap
HEADER = 3           # y_start, y_end, fill


def parse_raw(mask):
    """(y_start, y_end_clamped, rows, bpr, data) of a raw .mask.bin."""
    y_start, y_end = mask[0], mask[1]
    raw_rows = y_end - y_start + 1
    body = len(mask) - 2
    if raw_rows <= 0 or body % raw_rows:
        raise ValueError(f"mask header {y_start}..{y_end} does not divide "
                         f"{body} data bytes")
    bpr = body // raw_rows
    rows = min(raw_rows, MAX_ROWS)
    return y_start, y_start + rows - 1, rows, mpr_check(bpr), mask[2:]


def mpr_check(bpr):
    if bpr > 236:
        # the runtime's column index is a byte: off + 19 <= 255
        raise ValueError(f"mask is {bpr} byte columns wide; the loader's column index allows 236")
    return bpr


def is_wide(mask):
    """True when the mask is wider than the 20-byte window, i.e. streamed."""
    return parse_raw(mask)[3] > WINDOW


def _runs(mask):
    """Per column (top_len, top_val, mid, bot_val) with bot_len implied."""
    y_start, y_end, rows, bpr, data = parse_raw(mask)
    out = []
    for c in range(bpr):
        col = data[c:rows * bpr:bpr]
        top_val = col[0]
        top = 0
        while top < rows and col[top] == top_val:
            top += 1
        if top == rows:
            out.append((rows, top_val, b'', top_val))
            continue
        bot_val = col[-1]
        bot = 0
        while col[rows - 1 - bot] == bot_val:
            bot += 1
        mid = col[top:rows - bot]
        # mid is empty when the bottom run meets the top run (A,B,B,B)
        assert 0 <= len(mid) <= 255 and rows - top - bot == len(mid)
        out.append((top, top_val, bytes(mid), bot_val))
    return rows, out


def encode(mask):
    """Raw row-major .mask.bin -> column format (bytes)."""
    y_start, y_end, rows, bpr, data = parse_raw(mask)
    rows, runs = _runs(mask)
    weight = Counter()
    for top, top_val, mid, bot_val in runs:
        weight[top_val] += top
        weight[bot_val] += rows - top - len(mid)
    fill = weight.most_common(1)[0][0]
    records = [bytes((top, top_val, len(mid), bot_val)) + mid
               for top, top_val, mid, bot_val in runs]
    out = bytearray((y_start, y_end, fill))
    off = HEADER + 2 * bpr
    for rec in records:
        out += struct.pack('<H', off)
        off += len(rec)
    for rec in records:
        out += rec
    return bytes(out)


def header(enc):
    """(y_start, y_end, rows, bpr, fill) of an encoded mask; bpr from the
    first column offset (the table ends where column 0's record starts)."""
    y_start, y_end, fill = enc[0], enc[1], enc[2]
    first = struct.unpack_from('<H', enc, HEADER)[0]
    bpr = (first - HEADER) // 2
    return y_start, y_end, y_end - y_start + 1, bpr, fill


def decode_column(enc, c):
    """The `rows` bytes of column c (c >= bpr reads as zeros, as the runtime
    reads logical window bytes past the mask)."""
    y_start, y_end, rows, bpr, fill = header(enc)
    if c >= bpr:
        return bytes(rows)
    off = struct.unpack_from('<H', enc, HEADER + 2 * c)[0]
    top, top_val, mid_len, bot_val = enc[off:off + 4]
    mid = enc[off + 4:off + 4 + mid_len]
    bot = rows - top - mid_len
    if bot < 0 or len(mid) != mid_len:
        raise ValueError(f"column {c}: top {top} + mid {mid_len} > rows {rows}")
    return bytes((top_val,)) * top + bytes(mid) + bytes((bot_val,)) * bot


def decode_window(enc, off):
    """The `$C000` buffer image for window byte offset `off`: header + rows x
    20 B, row-major, column j of the buffer = mask column off + j."""
    y_start, y_end, rows, bpr, fill = header(enc)
    cols = [decode_column(enc, off + j) for j in range(WINDOW)]
    out = bytearray((y_start, y_end))
    for r in range(rows):
        out += bytes(cols[j][r] for j in range(WINDOW))
    return bytes(out)


def raw_window(mask, off):
    """The same buffer image as the pre-2026-11 row copier built from the raw
    mask (clamped to 144 rows, bytes past bpr read as zero)."""
    y_start, y_end, rows, bpr, data = parse_raw(mask)
    out = bytearray((y_start, y_end))
    for r in range(rows):
        row = data[r * bpr:(r + 1) * bpr]
        seg = row[off:off + WINDOW]
        out += seg + bytes(WINDOW - len(seg))
    return bytes(out)


def window_offsets(mask):
    """Every window offset the camera can reach: 0 .. bpr - 20 (plus one past,
    which exercises the zero fill)."""
    bpr = parse_raw(mask)[3]
    return range(0, max(bpr - WINDOW, 0) + 2)


def check(mask, enc=None):
    """Encode (or take `enc`) and compare every window with the raw mask.
    Returns the encoded bytes; raises AssertionError naming the first
    mismatch."""
    enc = encode(mask) if enc is None else enc
    for off in window_offsets(mask):
        a, b = raw_window(mask, off), decode_window(enc, off)
        if a != b:
            i = next(i for i in range(len(a)) if a[i] != b[i])
            raise AssertionError(f"window {off}: byte {i} (row {(i - 2) // WINDOW}, "
                                 f"col {(i - 2) % WINDOW}) raw {a[i]:02X} != {b[i]:02X}")
    return enc


if __name__ == '__main__':
    import sys
    tot_raw = tot_enc = 0
    for path in sys.argv[1:]:
        mask = open(path, 'rb').read()
        if not is_wide(mask):
            continue
        enc = check(mask)
        tot_raw += len(mask)
        tot_enc += len(enc)
        print(f"{path}: {len(mask)} -> {len(enc)} B, fill ${enc[2]:02X}")
    print(f"total {tot_raw} -> {tot_enc} B (saves {tot_raw - tot_enc})")
