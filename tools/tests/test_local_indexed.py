"""OP_LDL_INDEXED / OP_STL_INDEXED: run the ASSEMBLED Bank-18 body
(src/vm/conv_local_indexed.s, linked into bmptext_rom.bin's ROMH page) on a
6502 emulator against a hand-built VM state.  Plan_loom_ega_v3.md M2.9b.

Needs a built src/bmptext_rom.bin + src/bmptext_map.txt (`make GAME=...
bmptext_rom.bin`); SCUMM64_SRC overrides the directory.  Skips if absent.
"""

import os
import re
from pathlib import Path

import pytest

py65 = pytest.importorskip('py65.devices.mpu6502')

SRC = Path(os.environ.get('SCUMM64_SRC', os.environ.get('MI64_SRC',
                          Path(__file__).resolve().parents[2] / 'src')))

OP_LDL, OP_STL, OP_LDTAB = 0xA4, 0xA5, 0xA6
CACHED_OP, ACTIVE_SLOT, STACK_PTR = 0xCFE9, 0xCF4D, 0xCF30
EVAL = 0x40AC
PC_LO, BASE_LO = 0xCF4E, 0xCF72
GLOBALS = 0xCC20
SCRIPT = 0x1C00                     # global-script window, as at runtime

# Native local storage, PARSED from the single source the Bank-17/MAIN
# modules expand (vm_local_tables.inc).  The Bank-18 body computes these
# addresses by formula, so this is what keeps the two in lockstep.
def _parse_tables():
    txt = (Path(__file__).resolve().parents[2] / 'src' / 'vm'
           / 'vm_local_tables.inc').read_text()
    tabs = []
    for macro in ('VM_LOCAL_LO_TABLES', 'VM_LOCAL_HI_TABLES'):
        body = txt.split('.macro ' + macro, 1)[1].split('.endmacro', 1)[0]
        vals = [int(v, 16) for v in re.findall(r'\$([0-9A-Fa-f]{2})', body)]
        assert len(vals) == 32, macro
        tabs.append([vals[i] | vals[16 + i] << 8 for i in range(16)])
    return tabs


LOW, HIGH = _parse_tables()


def _load():
    rom = SRC / 'bmptext_rom.bin'
    mp = SRC / 'bmptext_map.txt'
    if not rom.exists() or not mp.exists():
        pytest.skip(f'no built bmptext_rom.bin in {SRC}')
    m = re.search(r'_conv_vm_local_indexed_impl\s+([0-9A-F]{6})',
                  mp.read_text())
    if not m:
        pytest.skip('bmptext_rom.bin predates OP_LDL/STL_INDEXED')
    return rom.read_bytes(), int(m.group(1), 16)


class VM:
    def __init__(self, slot):
        data, self.entry = _load()
        self.cpu = py65.MPU()
        mem = self.cpu.memory
        for i, b in enumerate(data[:0x2000]):          # ROML -> $8000
            mem[0x8000 + i] = b
        for i, b in enumerate(data[0x2000:0x2C00]):   # ROMH page -> $A000
            mem[0xA000 + i] = b
        mem[0xFFF0] = 0x00                              # BRK = return trap
        self.mem = mem
        self.w(ACTIVE_SLOT, slot)
        self.w(STACK_PTR, 0)
        self.slot = slot

    def w(self, a, v):
        self.mem[a] = v & 0xFF

    def w16(self, a, v):
        self.mem[a] = v & 0xFF
        self.mem[a + 1] = (v >> 8) & 0xFF

    def r16(self, a):
        return self.mem[a] | self.mem[a + 1] << 8

    def push(self, v):
        sp = self.mem[STACK_PTR]
        self.w16(EVAL + 2 * sp, v)
        self.w(STACK_PTR, sp + 1)

    def local_addr(self, i):
        return LOW[self.slot] + 2 * i if i < 4 else HIGH[self.slot] + 2 * (i - 4)

    def run_table(self, table, pc=0x0010):
        """OP_LDTAB n word*n — the inline-table form."""
        self.w(0xCF07, 0x5F)
        self.w(CACHED_OP, OP_LDTAB)
        self.w16(BASE_LO, SCRIPT - pc)
        self.w16(PC_LO, pc)
        code = [OP_LDTAB, len(table)]
        for v in table:
            code += [v & 0xFF, v >> 8]
        for k, b in enumerate(code):
            self.w(SCRIPT + k, b)
        self.w16(SCRIPT + len(code), 0xDEAD)    # the next op's bytes
        self._call(0x8000)

    def _call(self, entry):
        self.mem[0x0400:0x0404] = [0x20, entry & 0xFF, entry >> 8, 0x00]
        self.cpu.pc = 0x0400
        self.cpu.sp = 0xFF
        for _ in range(2000):
            if self.cpu.pc == 0x0403:
                return
            self.cpu.step()
        raise AssertionError('did not return')

    def run(self, op, base, ext, cnt, pc=0x0010, via_dispatcher=True):
        # Default: enter exactly as the cart does — Bank 17 stores FUNC_ID $5F
        # at $CF07 and the $1D00 trampoline JSRs the Bank-18 dispatcher.
        entry = 0x8000 if via_dispatcher else self.entry
        self.w(0xCF07, 0x5F)
        self.w(CACHED_OP, op)
        self.w16(BASE_LO, SCRIPT - pc)
        self.w16(PC_LO, pc)
        for k, b in enumerate((op, base, ext & 0xFF, ext >> 8, cnt)):
            self.w(SCRIPT + k, b)
        # JSR entry from a stub at $0400: 20 lo hi 00(BRK)
        self.mem[0x0400:0x0404] = [0x20, entry & 0xFF, entry >> 8, 0x00]
        self.cpu.pc = 0x0400
        self.cpu.sp = 0xFF
        for _ in range(2000):
            if self.mem[self.cpu.pc] == 0x00 and self.cpu.pc == 0x0403:
                return
            self.cpu.step()
        raise AssertionError('did not return')


EXT = GLOBALS + 2 * 239             # Loom SC_113's Local[7] slot


@pytest.mark.parametrize('slot', range(16))
@pytest.mark.parametrize('idx', range(7))
def test_load_native(slot, idx):
    vm = VM(slot)
    vm.w16(vm.local_addr(idx), 0x1234 + idx * 0x101 + slot)
    base = 2 if idx >= 2 else 0
    vm.push(idx - base)
    vm.run(OP_LDL, base, EXT, 8)
    assert vm.mem[STACK_PTR] == 1
    assert vm.r16(EVAL) == 0x1234 + idx * 0x101 + slot


def test_load_pool_and_bound():
    vm = VM(9)
    for k in range(8):
        vm.w16(EXT + 2 * k, 1000 + k)
    for i in range(7, 15):
        vm.w(STACK_PTR, 0)
        vm.push(i - 5)
        vm.run(OP_LDL, 5, EXT, 8)
        assert vm.r16(EVAL) == 1000 + i - 7
    # idx 15 = past ext_cnt 8: reads 0, never the neighbouring global
    vm.w16(EXT + 16, 0xBEEF)
    vm.w(STACK_PTR, 0)
    vm.push(10)
    vm.run(OP_LDL, 5, EXT, 8)
    assert vm.r16(EVAL) == 0
    # no storage at all
    vm.w(STACK_PTR, 0)
    vm.push(2)
    vm.run(OP_LDL, 5, 0, 0)
    assert vm.r16(EVAL) == 0


def test_store_paths():
    vm = VM(12)
    sentinel = EXT + 16
    vm.w16(sentinel, 0x5A5A)
    for idx, val in ((1, 0x1111), (5, 0x2222), (7, 0x3333), (14, 0x4444),
                     (15, 0x6666)):
        vm.w(STACK_PTR, 0)
        vm.push(val)                 # [.., VALUE, INDEX]
        vm.push(idx - 1)
        vm.run(OP_STL, 1, EXT, 8)
        assert vm.mem[STACK_PTR] == 0
    assert vm.r16(vm.local_addr(1)) == 0x1111
    assert vm.r16(vm.local_addr(5)) == 0x2222
    assert vm.r16(EXT) == 0x3333
    assert vm.r16(EXT + 14) == 0x4444
    assert vm.r16(sentinel) == 0x5A5A          # idx 15 dropped


def test_index_word_and_wrap():
    """Only the index's low byte counts (base + index, 8-bit, as SCUMM
    bytes): a large index lands out of range and reads 0."""
    vm = VM(1)
    vm.push(0x0102)
    vm.run(OP_LDL, 5, EXT, 8)
    assert vm.r16(EVAL) == 0


def test_direct_entry_matches():
    vm = VM(4)
    vm.w16(vm.local_addr(6), 0x0606)
    vm.push(1)
    vm.run(OP_LDL, 5, 0, 0, via_dispatcher=False)
    assert vm.r16(EVAL) == 0x0606


def test_underflow_and_pc_carry():
    vm = VM(2)
    vm.w16(vm.local_addr(3), 0x7777)
    vm.run(OP_LDL, 3, 0, 0, pc=0x00FD)          # empty stack -> index 0
    assert vm.r16(EVAL) == 0x7777
    assert vm.mem[STACK_PTR] == 1
    assert vm.r16(PC_LO) == 0x0102


@pytest.mark.parametrize('slot', [0, 7, 8, 15])
def test_ldtab(slot):
    table = [250, 274, 266, 262, 281, 292]       # room 47 LS_201's x table
    vm = VM(slot)
    for i in range(7):                           # a wrong clamp reading a
        vm.w16(vm.local_addr(i), 0x5A00 + i)     # native local must show
    for i, want in enumerate(table + [0, 0]):    # 6, 7: out of range -> 0
        vm.w(STACK_PTR, 0)
        vm.push(i)
        vm.run_table(table, pc=0x00F8)
        assert vm.mem[STACK_PTR] == 1
        assert vm.r16(EVAL) == want, i
        assert vm.r16(PC_LO) == 0x00F8 + 2 + 2 * len(table)
    # a huge index (hi byte set, lo in range) still reads table[lo] like
    # LDL's 8-bit index; lo out of range never reaches native locals
    vm.w(STACK_PTR, 0)
    vm.push(0xFF00 | 250)
    vm.run_table(table)
    assert vm.r16(EVAL) == 0


def test_ldtab_max_and_empty():
    table = list(range(100, 114))                # 14 entries = 30 bytes
    vm = VM(3)
    vm.push(13)
    vm.run_table(table)
    assert vm.r16(EVAL) == 113
    vm.w(STACK_PTR, 0)
    vm.push(0)
    vm.run_table([])
    assert vm.r16(EVAL) == 0
    assert vm.r16(PC_LO) == 0x0012


# --- Local[7+] frames (docs/archive/plan_vm_high_locals.md): ext_hi = 0 -------------
# The slot's frame is LF_MAP[slot] (its lo byte) in page >LF_BASE.
LF_BASE, LF_MAP = 0x1D46, 0x1FD0


@pytest.mark.parametrize('slot', range(16))
def test_frame_load_store(slot):
    vm = VM(slot)
    frame = LF_BASE + 18 * (slot % 5)
    vm.w(LF_MAP + slot, frame & 0xFF)
    for k in range(9):
        vm.w16(frame + 2 * k, 0x7000 + k)
    vm.push(10 - 4)                              # Local[4 + 6] = Local[10]
    vm.run(OP_LDL, 4, 0x0000, 9)
    assert vm.r16(EVAL) == 0x7003
    vm.w(STACK_PTR, 0)
    vm.push(0x4242)
    vm.push(15 - 4)                              # Local[15] = top of a 9-frame
    vm.run(OP_STL, 4, 0x0000, 9)
    assert vm.r16(frame + 16) == 0x4242


def test_frame_two_instances_distinct():
    """The positive control the plan asks for: two slots running the same
    script hold DIFFERENT Local[15]s — the bug class of the global pool."""
    a, b = VM(3), None
    a.w(LF_MAP + 3, (LF_BASE) & 0xFF)
    a.w(LF_MAP + 9, (LF_BASE + 18) & 0xFF)
    for slot, val in ((3, 0x1111), (9, 0x2222)):
        a.w(ACTIVE_SLOT, slot)
        a.w(STACK_PTR, 0)
        a.push(val)
        a.push(8)                                # Local[7 + 8]
        a.run(OP_STL, 7, 0x0000, 9)
    for slot, val in ((3, 0x1111), (9, 0x2222)):
        a.w(ACTIVE_SLOT, slot)
        a.w(STACK_PTR, 0)
        a.push(8)
        a.run(OP_LDL, 7, 0x0000, 9)
        assert a.r16(EVAL) == val


def test_frame_missing_and_bound():
    vm = VM(6)
    vm.w(LF_MAP + 6, 0)                          # no frame
    sentinel = LF_BASE
    vm.w16(sentinel, 0x5A5A)
    vm.push(0x9999)
    vm.push(0)
    vm.run(OP_STL, 7, 0x0000, 9)                 # dropped
    assert vm.r16(sentinel) == 0x5A5A
    vm.w(STACK_PTR, 0)
    vm.push(0)
    vm.run(OP_LDL, 7, 0x0000, 9)
    assert vm.r16(EVAL) == 0
    # with a frame, idx past ext_cnt never reaches the next frame
    vm.w(LF_MAP + 6, LF_BASE & 0xFF)
    nxt = LF_BASE + 8
    vm.w16(nxt, 0x6B6B)
    vm.w(STACK_PTR, 0)
    vm.push(0x7777)
    vm.push(4)                                   # Local[11], ext_cnt 4 (L7..10)
    vm.run(OP_STL, 7, 0x0000, 4)
    assert vm.r16(nxt) == 0x6B6B
