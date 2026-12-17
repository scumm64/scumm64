"""Slot-0 text position.

Two halves:
  * the converter's part folding (scumm2mi64/text_slot.fold_parts), pure;
  * the ASSEMBLED Bank-17 OP_TEXT_SLOT handler and vm_text_slot_resolve,
    run on a 6502 emulator against a Python model of ScummVM's
    loadDefault/saveDefault rule.  Needs a built src/vm_rom.bin + vm_rom.lbl
    from a game with "text".position enabled (Loom); skips otherwise.
"""

import os
import random
import re
from pathlib import Path

import pytest

from scumm2mi64.text_slot import (
    fold_parts, TS_SET_CENTER, TS_SET_OVERHEAD, TS_CLR_CENTER,
    TS_CLR_OVERHEAD, TS_SAVE_XY, TS_NO_PENDING, TS_SAVE_DEFAULT)

SRC = Path(os.environ.get('SCUMM64_SRC', os.environ.get('MI64_SRC',
                          Path(__file__).resolve().parents[2] / 'src')))

XY = {'sub': 'xy', 'x': {'type': 'literal', 'value': 160},
      'y': {'type': 'literal', 'value': 8}}
TEXT = {'sub': 'text', 'text': 'hi'}


def test_pos_then_overhead_sets_overhead():
    flags, xy, has = fold_parts([XY, {'sub': 'overhead'}, TEXT])
    assert has and xy is not None
    assert flags == TS_SET_OVERHEAD


def test_overhead_then_pos_clears_overhead():
    flags, _, _ = fold_parts([{'sub': 'overhead'}, XY, TEXT])
    assert flags == TS_CLR_OVERHEAD


def test_center_then_left():
    flags, xy, _ = fold_parts([{'sub': 'center'}, {'sub': 'left'}, TEXT])
    assert xy is None
    assert flags == TS_CLR_CENTER | TS_CLR_OVERHEAD


def test_textless_saves_default():
    flags, _, _ = fold_parts([{'sub': 'center'}, XY])
    assert flags == TS_SET_CENTER | TS_CLR_OVERHEAD | TS_SAVE_DEFAULT


def test_blank_text_is_not_textless():
    flags, _, _ = fold_parts([XY, {'sub': 'text', 'text': ' '}])
    assert not flags & TS_SAVE_DEFAULT


def test_v3_text_print_saves_xy_not_flags():
    flags, _, _ = fold_parts([{'sub': 'center'}, XY, TEXT], version=3)
    assert flags == TS_SET_CENTER | TS_CLR_OVERHEAD | TS_SAVE_XY
    flags, _, _ = fold_parts([{'sub': 'center'}, XY, TEXT], version=4)
    assert not flags & TS_SAVE_XY


def test_colour_only_has_no_position_parts():
    _, _, has = fold_parts([{'sub': 'color', 'val': {}}, TEXT])
    assert not has


# ---------------------------------------------------------------------------
# Assembled VM routines
# ---------------------------------------------------------------------------

TEXT_SLOT_DEF = 0x1BF9      # rom/romcall.h
TS_CUR = 0x03C0             # OBJ_NAME_BUFFER scratch


def _vm_symbols():
    lbl = SRC / 'vm_rom.lbl'
    if not (lbl.exists() and (SRC / 'vm_rom.bin').exists()):
        return None
    syms = {}
    for line in lbl.read_text().splitlines():
        m = re.match(r'al ([0-9A-F]+) \.(\w+)', line)
        if m:
            syms[m.group(2)] = int(m.group(1), 16)
    if '_vm_op_text_slot' not in syms:
        return None
    return syms


class _Model:
    """ScummVM _string[0]: loadDefault, parts, saveDefault when text-less;
    then the engine's anchor/row mapping ("pos" mode)."""

    def __init__(self):
        self.d = [0, 0, 0]
        self.c = [0, 0, 0]
        self.valid = False

    def op(self, flags, x, y):
        c = list(self.d)
        if flags & 1:
            c[0], c[1] = x, y
        fl = c[2]
        if flags & TS_CLR_CENTER:
            fl &= ~1
        if flags & TS_CLR_OVERHEAD:
            fl &= ~2
        if flags & TS_SET_CENTER:
            fl |= 1
        if flags & TS_SET_OVERHEAD:
            fl |= 2
        c[2] = fl
        self.c = c
        if flags & TS_SAVE_DEFAULT:
            self.d, self.valid = list(c), False
            return
        if flags & TS_SAVE_XY:
            self.d[0], self.d[1] = c[0], c[1]
        self.valid = not flags & TS_NO_PENDING

    def resolve(self, mode=1, actor=0xFF, actor_x=0, scroll_x=0,
                talk_y=0, actor_y=0, elev=0):
        x, y, fl = self.c if self.valid else self.d
        self.valid = False
        if fl & 2 and mode >= 3 and 0 < actor < 16:
            # overhead: VAR_V5_TALK_STRING_Y (ScummVM displayDialog, v4)
            y = talk_y if talk_y < 32768 else (talk_y + actor_y + elev) & 0xFFFF
        xs = x - 65536 if x >= 32768 else x
        ys = y - 65536 if y >= 32768 else y
        col = 0 if xs < 0 else min(39, xs >> 3)
        row = 0 if ys < 0 else min(24, ys >> 3)
        if fl & 2 and mode >= 2 and 0 < actor < 16:
            # overhead_x: speaker x - camera, engine units, clamped 40..120
            sx = actor_x - scroll_x
            if sx & 0x8000 or (sx >= 0 and sx >> 8 == 0 and sx < 40) or sx < 0:
                sx = 40
            elif sx > 120:
                sx = 120
            return (sx >> 2) * 2, row
        if fl & 2 and mode < 2:
            return 40, row
        anchor = col * 2 + (0 if fl & 1 else 1)
        return anchor, row


def test_vm_text_slot_matches_model():
    py65 = pytest.importorskip('py65.devices.mpu6502')
    syms = _vm_symbols()
    if syms is None:
        pytest.skip('no vm_rom built with text.position enabled')
    rom = (SRC / 'vm_rom.bin').read_bytes()
    m = py65.MPU()
    mem = m.memory
    mem[0x8000:0x8000 + len(rom)] = list(rom)
    stub = 0x0400   # [0] opcode flags byte, [1] pop index, [2..] pop values
    fetch, pop = syms['_vm_fetch_byte'], syms['_vm_eval_pop']
    mem[fetch:fetch + 4] = [0xAD, stub & 255, stub >> 8, 0x60]
    s1, s2, s3 = stub + 1, stub + 2, stub + 3
    code = [0xAE, s1 & 255, s1 >> 8, 0xBD, s2 & 255, s2 >> 8, 0x8D, 0x5B, 0xCF,
            0xBD, s3 & 255, s3 >> 8, 0x8D, 0x5C, 0xCF, 0xE8, 0xE8,
            0x8E, s1 & 255, s1 >> 8, 0x60]
    mem[pop:pop + len(code)] = code
    mem[syms['_vm_pc_advance']] = 0x60
    for a in range(TEXT_SLOT_DEF, TEXT_SLOT_DEF + 5):
        mem[a] = 0

    # MAINCALL stub: svc_getactor answered from Python, per query
    # (1 = x, 2 = y, 8 = elevation); the RTS at the entry returns.
    mc = 0xDFBE
    mem[mc] = 0x60
    answers = {}

    def maincall():
        q, a = mem[0x02F7], mem[0x02F8]
        v = answers.get((q, a))
        if v is None:
            return                              # unanswered: query stays set
        mem[0x02F9], mem[0x02FA], mem[0x02F7] = v & 0xFF, v >> 8, 0

    def call(addr):
        mem[0x01FF], mem[0x01FE] = 0xFF, 0xFE
        m.sp, m.pc = 0xFD, addr
        for _ in range(5000):
            if m.pc == 0xFFFF:
                return
            if m.pc == mc:
                maincall()
            m.step()
        raise AssertionError('routine did not return')

    lim = (SRC / 'game' / 'game_limits.h').read_text()
    mode = int(re.search(r'#define GAME_TEXT_POSITION (\d+)', lim).group(1))
    inc = (SRC / 'game' / 'game_limits.inc').read_text()
    m_ty = re.search(r'TALK_Y_ADDR\s*=\s*\$([0-9A-F]+)', inc)
    talk_y_addr = int(m_ty.group(1), 16) if m_ty else 0
    model = _Model()
    rnd = random.Random(1)
    for _ in range(3000):
        if rnd.random() < 0.6:
            flags = (rnd.choice([0, 1]) | rnd.choice([0, 2, 8])
                     | rnd.choice([0, 4, 16]) | rnd.choice([0, 0x20])
                     | rnd.choice([0, 0x40]) | rnd.choice([0, 0x80]))
            x = rnd.choice([0, 24, 160, 319, 320, 500, 65535, rnd.randrange(65536)])
            y = rnd.choice([0, 8, 48, 152, 199, 256, 65535, rnd.randrange(65536)])
            mem[stub], mem[stub + 1] = flags, 0
            mem[stub + 2:stub + 6] = [y & 255, y >> 8, x & 255, x >> 8]
            call(syms['_vm_op_text_slot'])
            model.op(flags, x, y)
        else:
            if rnd.random() < 0.1:
                call(syms['_vm_text_slot_drop'])     # print held: no post
                model.valid = False
                continue
            actor = rnd.choice([0, 1, 2, 5, 15, 0xFF])
            ax = rnd.choice([0, 30, 60, 100, 200, 400, rnd.randrange(65536)])
            sxv = rnd.choice([0, 20, 80, 300])
            ay = rnd.choice([0, 40, 80, 120, 150, 199, rnd.randrange(65536)])
            el = rnd.choice([0, 0, 0, 10, 30])
            ty = rnd.choice([0, 14, 100, 300, 0x10000 - 80, 0x10000 - 200,
                             rnd.randrange(65536)])
            mem[0x02D5] = actor
            answers.clear()
            answers[(1, actor)] = ax
            answers[(2, actor)] = ay
            answers[(8, actor)] = el
            if talk_y_addr:
                mem[talk_y_addr], mem[talk_y_addr + 1] = ty & 0xFF, ty >> 8
            mem[0xCFEA], mem[0xCFEB] = sxv & 0xFF, sxv >> 8
            call(syms['_vm_text_slot_resolve'])
            assert (mem[0xCFF9], mem[0xCFFA]) == model.resolve(
                mode, actor, ax, sxv, ty, ay, el), (actor, ax, sxv, ty, ay, el)
            # the speaker query channel is left idle
            assert mem[0x02F8] == 0
            # the saved default never carries a stale pending bit
            assert not mem[TEXT_SLOT_DEF + 4] & 0x80
