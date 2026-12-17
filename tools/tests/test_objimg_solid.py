#!/usr/bin/env python3
"""Exact A/B check of the object-image blitter.

Runs gfx/objimg_draw.s's `blit_object` on py65 for every object image of a
cart, in every mode it can be drawn in, on two builds:

    A = a reference build (MAIN image + cart + label file)
    B = the build under test

and requires the C64's bitmap ($2000-$3FFF), screen ($0400-$07E7) and colour
($D800-$DBE7) RAM to come out byte-identical.  The two builds may pack the
blobs differently (B: solid-cell sections); both read their own cart through
their own OG index, matched by (room, object id).

Per blob: draw (mode 2) at two scroll positions, erase (mode 2, background
half), every scroll-refill column (mode 1) and a few mode-4 columns,
positioned draws (mode 3) at three targets, and a draw and an erase under a
text guard rectangle.  The harness maps EF banks by watching $DE00 the way
the cart does, so a v3 erase that hops to its room's bg table and back runs
exactly as on hardware.

    python3 tools/tests/test_objimg_solid.py A_DIR B_DIR

Each DIR holds game_cc65.prg, game.lbl and cart1.crt from one build.
"""
import os
import struct
import sys

from py65.devices.mpu6502 import MPU
from py65.memory import ObservableMemory

SRC, DST = 0xFD, 0xFB
OID = 0x22
OID_FLAGS, OID_SCROLL, OID_MODE = OID + 4, OID + 14, OID + 15
OID_ARG_LO, OID_ARG_HI, OID_BLIT_OFF = OID + 16, OID + 17, OID + 18
OID_POS_COL, OID_POS_ROW = OID + 19, OID + 20
MSG_GUARD = (0x09D6, 0x09D7, 0x09EA, 0x09EB)     # LO, HI, CL, CR
OG_OFF = 0x3000                                  # bank 8 ROMH $1000, 16K window
REGIONS = ((0x2000, 0x4000), (0x0400, 0x07E8), (0xD800, 0xDBE8))


def load_crt(path):
    data = open(path, 'rb').read()
    assert data[:16] == b'C64 CARTRIDGE   '
    off = struct.unpack('>I', data[16:20])[0]
    banks = {}
    while off < len(data) and data[off:off + 4] == b'CHIP':
        plen = struct.unpack('>I', data[off + 4:off + 8])[0]
        bank, load, size = struct.unpack('>HHH', data[off + 10:off + 16])
        img = banks.setdefault(bank, bytearray(b'\xFF' * 0x4000))
        img[load - 0x8000:load - 0x8000 + size] = data[off + 16:off + 16 + size]
        off += plen
    return banks


def og_index(banks):
    """{(room, obj_id): (bank, offset)} from the OG index in bank 8."""
    b8 = banks[8]
    p = OG_OFF
    assert b8[p:p + 2] == b'OG', 'no OG index'
    p += 2
    out = {}
    while b8[p]:
        room, n = b8[p], b8[p + 1]
        if n == 0xFF:                    # alias redirect row
            p += 3
            continue
        p += 2
        for _ in range(n):
            oid, fb, o = struct.unpack_from('<HBH', b8, p)
            p += 5
            out[(room, oid)] = (fb & 0x3F, o)
    return out


def labels(path):
    out = {}
    for line in open(path):
        f = line.split()
        if len(f) == 3 and f[0] == 'al':
            out[f[2].lstrip('.')] = int(f[1], 16)
    return out


class Machine:
    def __init__(self, d):
        self.banks = load_crt(os.path.join(d, 'cart1.crt'))
        self.og = og_index(self.banks)
        lbl = labels(os.path.join(d, 'game.lbl'))
        self.blit = lbl['blit_object']
        prg = open(os.path.join(d, 'game_cc65.prg'), 'rb').read()
        assert prg[:2] == b'\x00\x40'
        # oid_blob_bank has no label: @do_blit's `and #$3F / sta $DE00 /
        # sta oid_blob_bank` names it
        pat = bytes((0x29, 0x3F, 0x8D, 0x00, 0xDE, 0x8D))
        i = prg.find(pat)
        assert i > 0 and prg.find(pat, i + 1) < 0, 'oid_blob_bank store not found once'
        self.blob_bank = prg[i + 6] | prg[i + 7] << 8
        self.mem = ObservableMemory()
        self.mem._subject[0x4000:0x4000 + 0x8000] = list(prg[2:2 + 0x8000])
        self.mem._subject[0x0200:0x0206] = [0x20, self.blit & 0xFF, self.blit >> 8,
                                            0x4C, 0x03, 0x02]
        self.mapped = None
        self.mem.subscribe_to_write([0xDE00], self._bank)
        self.mpu = MPU(memory=self.mem)

    def _bank(self, addr, value):
        self.map(value & 0x3F)

    def map(self, bank):
        if bank != self.mapped:
            self.mem._subject[0x8000:0xC000] = list(self.banks[bank])
            self.mapped = bank

    def call(self, room, oid, mode, blit_off, scroll, arg=0, pos=None, guard=None):
        bank, off = self.og[(room, oid)]
        m = self.mem._subject
        for lo, hi in REGIONS:
            m[lo:hi] = [0x5A] * (hi - lo)
        lo, hi, cl, cr = MSG_GUARD
        if guard:
            m[lo], m[hi], m[cl], m[cr] = guard
        else:
            m[lo], m[hi], m[cl], m[cr] = 0xFF, 0xFF, 0, 0
        m[OID_MODE], m[OID_BLIT_OFF], m[OID_SCROLL] = mode, blit_off, scroll
        m[OID_ARG_LO], m[OID_ARG_HI] = arg & 0xFF, 0
        if pos:
            m[OID_POS_COL], m[OID_POS_ROW] = pos
        self.map(bank)
        m[self.blob_bank] = bank
        m[SRC], m[SRC + 1] = off & 0xFF, 0x80 + (off >> 8)
        mpu = self.mpu
        mpu.pc, mpu.sp = 0x0200, 0xFF
        c0, n = mpu.processorCycles, 0
        while mpu.pc != 0x0203:
            mpu.step()
            n += 1
            if n > 3_000_000:
                raise RuntimeError(f'runaway: room {room} obj {oid} mode {mode}')
        return bytes(b for lo, hi in REGIONS for b in m[lo:hi]), mpu.processorCycles - c0

    def header(self, room, oid):
        bank, off = self.og[(room, oid)]
        return self.banks[bank][off:off + 4]


def main():
    a, b = Machine(sys.argv[1]), Machine(sys.argv[2])
    keys = sorted(set(a.og) & set(b.og))
    assert set(a.og) == set(b.og), 'the two carts index different objects'
    bad = calls = 0
    cyc_a = cyc_b = 0
    for room, oid in keys:
        col0, row0, cols, rows = a.header(room, oid)
        assert (col0, row0, cols, rows) == tuple(b.header(room, oid))
        mid = max(0, col0 + cols // 2 - 20)
        cases = [(2, 0, 0, 0, None, None), (2, 0, mid, 0, None, None),
                 (2, 10, mid, 0, None, None)]
        for c in range(col0, col0 + cols):
            cases.append((1, 0, max(0, c - 20), c, None, None))
        for c in (col0, col0 + cols // 2, col0 + cols - 1):
            cases.append((4, 0, max(0, c - 20), c, None, None))
        for dc, dr in ((0, 0), (3, 1), (-2, 0)):
            tc = max(0, col0 + dc)
            cases.append((3, 0, max(0, tc + cols // 2 - 20), 0, (tc, row0 + dr), None))
        g = (row0 + rows // 3, row0 + rows // 3 + max(1, rows // 3),
             max(0, col0 - mid) + cols // 4, max(0, col0 - mid) + cols // 2 + 1)
        cases.append((2, 0, mid, 0, None, g))
        cases.append((2, 10, mid, 0, None, g))
        for mode, boff, scroll, arg, pos, guard in cases:
            ra, ca = a.call(room, oid, mode, boff, scroll, arg, pos, guard)
            rb, cb = b.call(room, oid, mode, boff, scroll, arg, pos, guard)
            calls += 1
            cyc_a += ca
            cyc_b += cb
            if ra != rb:
                bad += 1
                if bad <= 10:
                    print(f'  MISMATCH room {room} obj {oid} mode {mode} '
                          f'blit_off {boff} scroll {scroll} arg {arg} pos {pos} guard {guard}')
    print(f'{len(keys)} objects, {calls} calls: {bad} mismatched; cycles A {cyc_a} '
          f'B {cyc_b} ({(cyc_b - cyc_a) * 100 / max(1, cyc_a):+.2f}%)')
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
