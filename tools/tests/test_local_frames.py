"""Local[7+] frames (docs/archive/plan_vm_high_locals.md): run the ASSEMBLED Bank-17
OP_LOCALS body, the local accessors and the chain save/restore pair on a
6502 emulator against a hand-built VM state.

Needs a built src/vm_rom.bin + vm_rom.lbl (and the game_limits.inc it was
built with); SCUMM64_SRC overrides the directory.  Skips if absent.
"""

import os
import re
from pathlib import Path

import pytest

py65 = pytest.importorskip('py65.devices.mpu6502')

SRC = Path(os.environ.get('SCUMM64_SRC', os.environ.get('MI64_SRC',
                          Path(__file__).resolve().parents[2] / 'src')))

LF_BASE, LF_MAP = 0x1D46, 0x1FD0          # vm/vm_local_frames.inc
ACTIVE_SLOT, VM_PC_LO, YIELD = 0xCF4D, 0xCF4E, 0xCF58
IDX, VAL = 0xCF5A, 0xCF5B
LAST_INIT_SLOT = 0xCFDC


def _limits():
    txt = (SRC / 'game' / 'game_limits.inc').read_text()
    get = lambda k: int(re.search(rf'^{k}\s*=\s*(\d+)', txt, re.M).group(1))
    return get('MAX_LOCAL'), get('LOCAL_FRAMES'), get('LOCAL_FRAME_BYTES')


def _syms():
    lbl, rom = SRC / 'vm_rom.lbl', SRC / 'vm_rom.bin'
    if not (lbl.exists() and rom.exists()):
        pytest.skip(f'no built vm_rom.bin in {SRC}')
    syms = {}
    for line in lbl.read_text().splitlines():
        m = re.match(r'al ([0-9A-F]+) \.(\w+)', line)
        if m:
            syms[m.group(2)] = int(m.group(1), 16)
    if '_vm_op_locals' not in syms:
        pytest.skip('vm_rom.bin predates OP_LOCALS')
    return syms, rom.read_bytes()


def _tables():
    """Native local addresses and slot bases, parsed from the sources the
    Bank-17 tables expand."""
    inc = (SRC / 'vm' / 'vm_local_tables.inc').read_text()
    tabs = []
    for macro in ('VM_LOCAL_LO_TABLES', 'VM_LOCAL_HI_TABLES'):
        body = inc.split('.macro ' + macro, 1)[1].split('.endmacro', 1)[0]
        v = [int(x, 16) for x in re.findall(r'\$([0-9A-Fa-f]{2})', body)]
        tabs.append([v[i] | v[16 + i] << 8 for i in range(16)])
    sh = (SRC / 'vm' / 'vm_slot_helpers.s').read_text()
    body = sh.split('slot_base_lo:', 1)[1].split('slot_base_hi:', 2)
    lo = [int(x, 16) for x in re.findall(r'\$([0-9A-Fa-f]{2})', body[0])][:16]
    hi = [int(x, 16) for x in re.findall(r'\$([0-9A-Fa-f]{2})', body[1])][:16]
    return tabs[0], tabs[1], [l | h << 8 for l, h in zip(lo, hi)]


LOW, HIGH, SLOT_BASE = _tables()
MAX_LOCAL, FRAMES, FB = _limits()


class VM:
    def __init__(self):
        self.syms, data = _syms()
        self.cpu = py65.MPU()
        m = self.cpu.memory
        for i, b in enumerate(data[:0x4000]):
            m[0x8000 + i] = b
        self.m = m
        for s in range(16):
            self.state(s, 0)
            m[LF_MAP + s] = 0

    def state(self, slot, v):
        self.m[SLOT_BASE[slot] + 2] = v

    def w16(self, a, v):
        self.m[a], self.m[a + 1] = v & 0xFF, (v >> 8) & 0xFF

    def r16(self, a):
        return self.m[a] | self.m[a + 1] << 8

    def call(self, name, slot):
        self.m[ACTIVE_SLOT] = slot
        entry = self.syms[name]
        self.m[0x0400:0x0403] = [0x20, entry & 0xFF, entry >> 8]
        self.cpu.pc, self.cpu.sp = 0x0400, 0xFF
        for _ in range(20000):
            if self.cpu.pc == 0x0403:
                return
            self.cpu.step()
        raise AssertionError(f'{name} did not return')

    def op_locals(self, slot):
        self.state(slot, 1)
        self.w16(VM_PC_LO, 0x0100)
        self.m[YIELD] = 0
        self.call('_vm_op_locals', slot)
        return self.r16(VM_PC_LO) == 0x0101, self.m[YIELD]

    def write(self, slot, idx, v):
        self.m[IDX] = idx
        self.w16(VAL, v)
        self.call('_vm_write_local', slot)

    def read(self, slot, idx):
        self.m[IDX] = idx
        self.w16(VAL, 0xFFFF)
        self.call('_vm_read_local', slot)
        return self.r16(VAL)


def frame_lo(f):
    return (LF_BASE + f * FB) & 0xFF


def test_claims_and_zeroes_first_frame():
    vm = VM()
    for k in range(FB):
        vm.m[LF_BASE + k] = 0xA5
    advanced, y = vm.op_locals(3)
    assert advanced and y == 0
    assert vm.m[LF_MAP + 3] == frame_lo(0)
    assert all(vm.m[LF_BASE + k] == 0 for k in range(FB))


def test_pool_full_waits_without_advancing():
    vm = VM()
    for s in range(FRAMES):
        assert vm.op_locals(s) == (True, 0)
    assert sorted(vm.m[LF_MAP + s] for s in range(FRAMES)) == \
        sorted(frame_lo(f) for f in range(FRAMES))
    advanced, y = vm.op_locals(15)
    assert not advanced and y == 1          # YIELD_YIELD, retried next tick
    assert vm.m[LF_MAP + 15] == 0


def test_stopped_owner_frees_its_frame_lazily():
    vm = VM()
    for s in range(FRAMES):
        vm.op_locals(s)
    victim = FRAMES // 2
    vm.state(victim, 0)                      # stopped: no hook ran
    held = vm.m[LF_MAP + victim]
    assert vm.op_locals(15) == (True, 0)
    assert vm.m[LF_MAP + 15] == held


def test_existing_frame_is_kept_with_values():
    """chainScript moved a frame here: OP_LOCALS keeps it and its values."""
    vm = VM()
    vm.op_locals(2)
    vm.write(2, 7, 0x1234)
    assert vm.op_locals(2) == (True, 0)
    assert vm.read(2, 7) == 0x1234


@pytest.mark.parametrize('slot', range(16))
def test_native_locals_unchanged(slot):
    vm = VM()
    for i in range(7):
        vm.write(slot, i, 0x1000 + 0x111 * i + slot)
        a = LOW[slot] + 2 * i if i < 4 else HIGH[slot] + 2 * (i - 4)
        assert vm.r16(a) == 0x1000 + 0x111 * i + slot
        assert vm.read(slot, i) == 0x1000 + 0x111 * i + slot


def test_two_instances_hold_distinct_high_locals():
    """The plan's positive control: one script in two slots, each writing
    Local[MAX_LOCAL], reads back its own value (the global pool's bug)."""
    vm = VM()
    vm.op_locals(4)
    vm.op_locals(11)
    vm.write(4, MAX_LOCAL, 0xAAAA)
    vm.write(11, MAX_LOCAL, 0xBBBB)
    assert vm.read(4, MAX_LOCAL) == 0xAAAA
    assert vm.read(11, MAX_LOCAL) == 0xBBBB


def test_no_frame_and_past_top_never_touch_storage():
    vm = VM()
    for k in range(FRAMES * FB):
        vm.m[LF_BASE + k] = 0x5A
    vm.write(6, 7, 0x9999)                   # no frame: dropped
    assert vm.read(6, 7) == 0
    vm.op_locals(6)
    f = vm.m[LF_MAP + 6] | 0x1D00
    nxt = f + FB
    before = [vm.m[nxt + k] for k in range(2)]
    vm.write(6, MAX_LOCAL + 1, 0x7777)       # past the frame: dropped
    vm.write(6, 255, 0x7777)
    assert [vm.m[nxt + k] for k in range(2)] == before
    assert vm.read(6, MAX_LOCAL + 1) == 0


def test_chain_moves_the_frame():
    vm = VM()
    vm.op_locals(1)
    vm.write(1, 7, 0x4321)
    vm.call('_vm_chain_save_locals', 1)
    vm.m[LAST_INIT_SLOT] = 9
    vm.state(9, 1)
    vm.m[LF_MAP + 9] = 0                     # vm_find_and_init_slot cleared it
    vm.call('_vm_chain_restore_locals', 1)
    vm.state(1, 0)                           # the caller's vm_slot_stop
    assert vm.read(9, 7) == 0x4321
