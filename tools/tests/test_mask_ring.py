#!/usr/bin/env python3
"""Exact check + cycle count of the rolling wide-mask window on py65.

Runs, straight from a cart image:

  * the Bank 18 loader (gfx/mask_wide_rom.s) through its RAM helper, mapping
    EF banks by watching $DE00 as the cart does, for every wide room of the
    cart: a rebuild at offset 0, every one-column step right, every step
    back, and jumps.  After each call the $C000 buffer must equal the Python
    decode of the raw .mask.bin rotated by offset mod 20 (tools/build/mask_columns.py);
  * the Bank 4 reader (gfx/mask_sprite.s) on an all-set sprite over a grid of
    scroll positions, sprite x (including the edges) and y, against a Python
    model of the masking.

With --old (a cart built before M2) and --old-log (that build's log, for its
raw mask placements) the pre-M2 Bank 8 loader and Bank 4 reader run on the
same inputs: the loader against the raw window, the reader against the old
model (no half-byte correction), and the two readers' outputs are compared
wherever scroll_x is a multiple of 8, where they must agree byte for byte.
Cycle counts are printed per room.

    python3 tools/tests/test_mask_ring.py --new build/mi1-ega/cart1.crt \\
        --new-table src/game/room_table_gen.inc \\
        [--old OLD.crt --old-log OLD_BUILD.log] [--game mi1-ega] [--quick]
"""
import argparse
import glob
import os
import random
import re
import struct
import sys

from py65.devices.mpu6502 import MPU
from py65.memory import ObservableMemory

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import mask_columns as mc  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
BANK_SCROLL, BANK_ACTOR, BANK_BMPTEXT = 8, 4, 18
FUNC_OLD_LOAD, FUNC_NEW_LOAD, FUNC_SPRITE = 14, 0x44, 13
PARAM_X, PARAM_Y, PARAM_A, PARAM_B, PARAM_C, PARAM_D = 0xCF00, 0xCF02, 0xCF04, 0xCF05, 0xCF06, 0xCF07
MASK_ACTIVE, MASK_BPR, MASK_OFFSET_HI, MASK_BASE_HI = 0xCF0C, 0xCFE0, 0xCFE1, 0xCFE9
SCROLL_X = 0xCFEA
BUF, BUF_END = 0xC000, 0xCB42
SPRITE = 0x0340
STUB = 0x0200                      # jsr $8000 / jmp *  (the dispatcher's rts lands on the jmp)


def load_crt(path):
    data = open(path, 'rb').read()
    assert data[:16] == b'C64 CARTRIDGE   '
    off = struct.unpack('>I', data[16:20])[0]
    banks = {}
    while off < len(data) and data[off:off + 4] == b'CHIP':
        plen = struct.unpack('>I', data[off + 4:off + 8])[0]
        bank, load, size = struct.unpack('>HHH', data[off + 10:off + 16])
        img = banks.setdefault(bank, bytearray(b'\xFF' * 0x4000))
        if load == 0xE000:
            load = 0xA000
        img[load - 0x8000:load - 0x8000 + size] = data[off + 16:off + 16 + size]
        off += plen
    return banks


def placements_from_table(path):
    """{room: (bank, offset_hi, in_romh, bpr)} from room_table_gen.inc."""
    out = {}
    for line in open(path):
        m = re.match(r'\s*\{\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*([^,]+),\s*(\d+)\s*\}', line)
        if not m:
            continue
        room, flags = int(m.group(1)), m.group(7)
        if 'ROOM_FLAG_WIDE' not in flags or 'ROOM_FLAG_HAS_MASK' not in flags:
            continue
        out[room] = (int(m.group(5)), int(m.group(8)), 'ROOM_FLAG_MASK_IN_ROMH' in flags, int(m.group(6)))
    return out


def placements_from_log(path, bprs):
    """Same, from a build log's 'Room N mask: ... -> bank B ROMH offset $XXXX' lines."""
    out = {}
    for line in open(path, errors='replace'):
        m = re.match(r'Room (\d+) mask: \d+B .* bank (\d+) (ROMH|ROML)[^$]*\$([0-9A-Fa-f]{4})', line)
        if m:
            room = int(m.group(1))
            out[room] = (int(m.group(2)), int(m.group(4), 16) >> 8, m.group(3) == 'ROMH', bprs[room])
    return out


def raw_masks(game):
    out = {}
    for path in glob.glob(os.path.join(ROOT, 'data', game, 'rooms', 'room_*', '*.mask.bin')):
        room = int(os.path.basename(os.path.dirname(path)).split('_')[1])
        mask = open(path, 'rb').read()
        try:
            if mc.is_wide(mask):
                out[room] = mask
        except ValueError:
            pass
    return out


class Machine:
    def __init__(self, crt):
        self.banks = load_crt(crt)
        self.mem = ObservableMemory()
        self.mapped = None
        self.mem.subscribe_to_write([0xDE00], lambda a, v: self.map(v & 0x3F))
        self.mpu = MPU(memory=self.mem)
        m = self.mem._subject
        m[STUB:STUB + 6] = [0x20, 0x00, 0x80, 0x4C, 0x03, 0x02]

    def map(self, bank):
        if bank != self.mapped:
            self.mem._subject[0x8000:0xC000] = list(self.banks[bank])
            self.mapped = bank

    def call(self, bank, func):
        m = self.mem._subject
        m[PARAM_D] = func
        self.map(bank)
        mpu = self.mpu
        mpu.pc, mpu.sp, mpu.p = STUB, 0xFF, 0x24
        c0, n = mpu.processorCycles, 0
        while mpu.pc != STUB + 3:
            mpu.step()
            n += 1
            if n > 5_000_000:
                raise RuntimeError('runaway')
        assert self.mapped == bank, f'returned with bank {self.mapped} mapped'
        return mpu.processorCycles - c0

    # --- loader ---
    def load(self, func, lbank, pl, off, old, enable=1):
        bank, offset_hi, in_romh, bpr = pl
        m = self.mem._subject
        m[PARAM_A], m[PARAM_B], m[PARAM_C], m[PARAM_X] = off, enable, bank, old
        m[MASK_BPR], m[MASK_OFFSET_HI], m[MASK_BASE_HI] = bpr, offset_hi, 0xA0 if in_romh else 0x80
        return self.call(lbank, func)

    def buffer(self, rows):
        return bytes(self.mem._subject[BUF:BUF + 2 + rows * 20])

    def set_buffer(self, img):
        m = self.mem._subject
        m[BUF:BUF_END] = [0xEE] * (BUF_END - BUF)
        m[BUF:BUF + len(img)] = list(img)
        m[MASK_ACTIVE] = 1

    # --- reader ---
    def mask_sprite(self, scroll_x, x, y, sprite):
        m = self.mem._subject
        m[SPRITE:SPRITE + 63] = list(sprite)
        m[SCROLL_X], m[SCROLL_X + 1] = scroll_x & 0xFF, scroll_x >> 8
        m[PARAM_X], m[PARAM_X + 1] = x & 0xFF, (x >> 8) & 0xFF
        m[PARAM_Y], m[PARAM_Y + 1] = y & 0xFF, (y >> 8) & 0xFF
        m[PARAM_A], m[PARAM_B] = SPRITE & 0xFF, SPRITE >> 8
        cyc = self.call(BANK_ACTOR, FUNC_SPRITE)
        return bytes(m[SPRITE:SPRITE + 63]), cyc


def ring_image(mask, off):
    """What the new loader leaves in $C000 for window offset off."""
    win = mc.raw_window(mask, off)
    rows = (len(win) - 2) // 20
    out = bytearray(win)
    for r in range(rows):
        for j in range(20):
            out[2 + r * 20 + (off + j) % 20] = win[2 + r * 20 + j]
    return bytes(out)


def expand(n):
    return sum((((n >> b) & 1) * 3) << (2 * b) for b in range(4))


def model(mask, scroll_x, x, y, sprite, half_byte_fix):
    """The masked sprite (21 rows x 3 bytes) as gfx/mask_sprite.s computes it."""
    ys, ye, rows, bpr, data = mc.parse_raw(mask)
    out = bytearray(sprite)
    if x < 0:
        return bytes(out)
    if (y + 20) & 0xFF < ys or (y & 0xFF) > ye:
        return bytes(out)
    wx = x + (scroll_x & 7 if half_byte_fix else 0)
    byte_x, shift = wx >> 3, wx & 7
    if byte_x >= 20:
        return bytes(out)
    off = scroll_x >> 3
    for row in range(21):
        my = y + row
        if my < ys or my > ye:
            continue
        rb = data[(my - ys) * bpr:(my - ys + 1) * bpr]
        logical = [rb[off + j] if off + j < bpr else 0 for j in range(20)]
        mb = [logical[byte_x + k] if byte_x + k < 20 else 0 for k in range(4)]
        v = ((mb[0] << 24) | (mb[1] << 16) | (mb[2] << 8) | mb[3]) << shift
        m0, m1 = (v >> 24) & 0xFF, (v >> 16) & 0xFF
        for k, e in enumerate((expand(m0 >> 4), expand(m0 & 15), expand(m1 >> 4))):
            out[row * 3 + k] &= ~e & 0xFF
    return bytes(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--new', required=True, help='cart built from M2 on')
    ap.add_argument('--new-table', required=True, help='its src/game/room_table_gen.inc')
    ap.add_argument('--old', help='cart built before M2 (raw masks, Bank 8 loader)')
    ap.add_argument('--old-log', help="that build's log (mask placements)")
    ap.add_argument('--game', default='mi1-ega')
    ap.add_argument('--quick', action='store_true', help='fewer reader cases')
    ap.add_argument('--seed', type=int, default=1)
    args = ap.parse_args()
    random.seed(args.seed)

    masks = raw_masks(args.game)
    new = Machine(args.new)
    pl_new = placements_from_table(args.new_table)
    old = pl_old = None
    if args.old:
        old = Machine(args.old)
        pl_old = placements_from_log(args.old_log, {r: p[3] for r, p in pl_new.items()})
    rooms = sorted(r for r in pl_new if r in masks)
    print(f'{len(rooms)} wide rooms on the cart: {rooms}')
    fails = 0

    # ---------------- loader ----------------
    print('\nLOADER  (cycles)                 new step       new rebuild   old load')
    print('room  bpr rows      min   avg   max        full        avg')
    tot_step = tot_full = tot_old = 0
    n_step = n_full = n_old = 0
    for room in rooms:
        mask = masks[room]
        ys, ye, rows, bpr, _ = mc.parse_raw(mask)
        maxoff = max(bpr - 20, 0)
        steps, fulls, olds = [], [], []
        seq = [(0, 0xFF)]
        seq += [(o, o - 1) for o in range(1, maxoff + 1)]
        seq += [(o, o + 1) for o in range(maxoff - 1, -1, -1)]
        for _ in range(4):
            o = random.randint(0, maxoff)
            seq.append((o, 0xFF))
            seq.append((min(maxoff, o + 5), o))      # non-adjacent -> rebuild
        for off, prev in seq:
            cyc = new.load(FUNC_NEW_LOAD, BANK_BMPTEXT, pl_new[room], off, prev)
            got = new.buffer(rows)
            exp = ring_image(mask, off)
            if got != exp:
                fails += 1
                i = next(i for i in range(len(exp)) if got[i] != exp[i])
                print(f'  LOADER MISMATCH room {room} off {off} prev {prev}: byte {i} '
                      f'(row {(i - 2) // 20} col {(i - 2) % 20}) got {got[i]:02X} exp {exp[i]:02X}')
            (steps if prev != 0xFF and abs(prev - off) == 1 else fulls).append(cyc)
        if old is not None and room in pl_old:
            for off in list(range(0, maxoff + 1, max(1, maxoff // 6))) + [maxoff]:
                cyc = old.load(FUNC_OLD_LOAD, BANK_SCROLL, pl_old[room], off, 0xFF)
                got = old.buffer(rows)
                exp = mc.raw_window(mask, off)
                if got[2:] != exp[2:]:
                    fails += 1
                    print(f'  OLD LOADER MISMATCH room {room} off {off} (harness/placement?)')
                olds.append(cyc)
        print(f'{room:4} {bpr:4} {rows:4}   {min(steps):7} {sum(steps) // len(steps):5} {max(steps):5}'
              f'   {sum(fulls) // len(fulls):9}'
              + (f'   {sum(olds) // len(olds):8}' if olds else ''))
        tot_step += sum(steps); n_step += len(steps)
        tot_full += sum(fulls); n_full += len(fulls)
        tot_old += sum(olds); n_old += len(olds)
    print(f'all   step avg {tot_step // max(1, n_step)}  rebuild avg {tot_full // max(1, n_full)}'
          + (f'  old load avg {tot_old // max(1, n_old)}' if n_old else ''))

    # ---------------- reader ----------------
    print('\nREADER')
    sprite = bytes([0xFF] * 63)
    patt = bytes(random.randrange(256) for _ in range(63))
    cases = agree = cyc_new = cyc_old = 0
    xs = list(range(-6, 164, 9 if args.quick else 5)) + [155, 156, 157, 158, 159, 160]
    for room in rooms:
        mask = masks[room]
        ys, ye, rows, bpr, _ = mc.parse_raw(mask)
        maxsx = max(bpr - 20, 0) * 8
        sxs = sorted({0, 4, 8, 12, 36, 100, maxsx, max(0, maxsx - 4), random.randrange(0, maxsx + 1) & ~3})
        ysl = sorted({max(0, ys - 25), max(0, ys - 19), max(0, ys - 10), ys, ys + 5,
                      max(0, ye - 20), max(0, ye - 5), ye, min(199, ye + 1)})
        if args.quick:
            sxs, ysl = sxs[::2], ysl[::2]
        for sx in sxs:
            new.set_buffer(ring_image(mask, sx >> 3))
            if old is not None:
                old.set_buffer(mc.raw_window(mask, sx >> 3))
            for x in xs:
                for y in ysl:
                    spr = patt if (x + y) % 7 == 0 else sprite
                    got, c = new.mask_sprite(sx, x, y, spr)
                    cyc_new += c
                    cases += 1
                    exp = model(mask, sx, x, y, spr, True)
                    if got != exp:
                        fails += 1
                        if fails < 12:
                            print(f'  READER MISMATCH room {room} scroll {sx} x {x} y {y}: '
                                  f'got {got.hex()[:24]}.. exp {exp.hex()[:24]}..')
                    if old is not None:
                        ogot, oc = old.mask_sprite(sx, x, y, spr)
                        cyc_old += oc
                        oexp = model(mask, sx, x, y, spr, False)
                        if ogot != oexp:
                            fails += 1
                            if fails < 12:
                                print(f'  OLD READER MISMATCH room {room} scroll {sx} x {x} y {y}')
                        if sx % 8 == 0:
                            agree += 1
                            if ogot != got:
                                fails += 1
                                if fails < 12:
                                    print(f'  OLD/NEW DISAGREE room {room} scroll {sx} x {x} y {y}')
    print(f'{cases} sprite cases, {agree} old/new agreement checks; cycles per call: new '
          f'{cyc_new // max(1, cases)}' + (f', old {cyc_old // max(1, cases)}' if old is not None else ''))
    print('RESULT', 'PASS' if not fails else f'FAIL ({fails} mismatches)')
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
