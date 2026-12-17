"""vm_verb_slot_index: run the ASSEMBLED routine (src/vm_rom.bin, Bank 17)
on a 6502 emulator for every verb id 0..255 and compare with the active
game's game.json "verb_slots" map.  Plan_loom_ega_v3.md M3.2.

Needs a built src/vm_rom.bin + src/vm_rom.lbl (SCUMM64_SRC overrides the
directory; SCUMM64_GAME picks the game, default mi1-ega).  Skips if absent.
"""

import json
import os
import re
from pathlib import Path

import pytest

py65 = pytest.importorskip('py65.devices.mpu6502')

ROOT = Path(__file__).resolve().parents[2]
SRC = Path(os.environ.get('SCUMM64_SRC', os.environ.get('MI64_SRC', ROOT / 'src')))
GAME = os.environ.get('SCUMM64_GAME', os.environ.get('MI64_GAME', 'mi1-ega'))


def _manifest_map(game):
    ranges = json.loads((ROOT / 'data' / game / 'game.json').read_text())[
        'verb_slots']['ranges']
    m, slot = {}, 0
    for lo, hi in ranges:
        for vid in range(lo, hi + 1):
            m[vid] = slot
            slot += 1
    return lambda vid: m.get(vid, 0xFF)


def _load():
    rom, lbl = SRC / 'vm_rom.bin', SRC / 'vm_rom.lbl'
    if not rom.exists() or not lbl.exists():
        pytest.skip(f'no built vm_rom.bin in {SRC}')
    m = re.search(r'al 00([0-9A-F]{4}) \._vm_verb_slot_index\b',
                  lbl.read_text())
    if not m:
        pytest.skip('vm_rom.lbl has no _vm_verb_slot_index')
    return rom.read_bytes(), int(m.group(1), 16)


def _run(data, entry, vid):
    cpu = py65.MPU()
    cpu.memory[0x8000:0x8000 + len(data)] = data
    stub = 0x0400                       # jsr entry ; brk
    cpu.memory[stub:stub + 4] = [0x20, entry & 0xFF, entry >> 8, 0x00]
    cpu.pc, cpu.a, cpu.x, cpu.sp = stub, vid, 0x5A, 0xFF
    for _ in range(2000):
        if cpu.memory[cpu.pc] == 0x00 and cpu.pc == stub + 3:
            return cpu.a, cpu.x
        cpu.step()
    raise AssertionError(f'verb id {vid}: routine did not return')


def test_assembled_routine_matches_manifest():
    data, entry = _load()
    expect = _manifest_map(GAME)
    got = [_run(data, entry, v) for v in range(256)]
    bad = [(v, a, expect(v)) for v, (a, x) in enumerate(got)
           if a != expect(v) or x != 0]
    assert not bad, f'{GAME}: (id, got, want) {bad[:10]}'
