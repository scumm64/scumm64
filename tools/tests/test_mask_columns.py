"""Column-format wide masks (tools/build/mask_columns.py): every window the camera
can reach decodes to the bytes today's row copier produces, for every wide
mask of every game with extracted data, plus synthetic edge cases."""
import glob
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import mask_columns as mc  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..', '..')


def _masks():
    out = []
    for path in sorted(glob.glob(os.path.join(ROOT, 'data', '*', 'rooms', '*', '*.mask.bin'))):
        mask = open(path, 'rb').read()
        try:
            if mc.is_wide(mask):
                out.append(path)
        except ValueError:
            pass
    return out


@pytest.mark.parametrize('path', _masks(), ids=lambda p: '/'.join(p.split(os.sep)[-4:-1]))
def test_every_window_matches_raw(path):
    mask = open(path, 'rb').read()
    enc = mc.check(mask)
    assert len(enc) < len(mask)
    # the clamped header is what the runtime masks against
    y_start, y_end, rows, bpr, fill = mc.header(enc)
    assert rows <= mc.MAX_ROWS and bpr == mc.parse_raw(mask)[3]


def _raw(y_start, rows, bpr, fill):
    data = bytearray(rows * bpr)
    for r in range(rows):
        for c in range(bpr):
            data[r * bpr + c] = fill(r, c)
    return bytes((y_start, y_start + rows - 1)) + bytes(data)


def test_uniform_and_shared_edge_values():
    # column 0 uniform, column 1 top==bottom value with a one-byte middle,
    # column 2 all-different, column 3 a bottom run that reaches the top run
    def fill(r, c):
        if c == 0:
            return 0xFF
        if c == 1:
            return 0x80 if r == 5 else 0x01
        if c == 2:
            return r & 0xFF
        return 0x00 if r == 0 else 0xAA
    mask = _raw(10, 40, 24, fill)
    enc = mc.check(mask)
    assert mc.decode_column(enc, 0) == bytes((0xFF,)) * 40
    assert mc.decode_column(enc, 3) == b'\x00' + b'\xAA' * 39
    assert len(mc.decode_column(enc, 99)) == 40 and not any(mc.decode_column(enc, 99))


def test_tall_mask_is_clamped_to_144_rows():
    mask = _raw(10, 180, 40, lambda r, c: 1 if r > 150 else 0)
    enc = mc.check(mask)
    assert mc.header(enc)[1] == 10 + 143
    assert len(mc.decode_window(enc, 0)) == 2 + 144 * 20


def test_mid_len_never_exceeds_a_byte():
    # a column that alternates all the way down is a 144-byte middle
    mask = _raw(0, 144, 22, lambda r, c: r & 1)
    enc = mc.check(mask)
    assert len(enc) == mc.HEADER + 2 * 22 + 22 * (4 + 142)


def test_fill_is_the_majority_run_value():
    # top runs of $FF (10 rows) + bottom runs of 0 (30 rows): 0 wins
    mask = _raw(0, 41, 24, lambda r, c: 0xFF if r < 10 else (0x5A if r == 10 else 0))
    enc = mc.check(mask)
    assert mc.header(enc)[4] == 0
