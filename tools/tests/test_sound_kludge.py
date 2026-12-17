#!/usr/bin/env python3
"""OP_SOUND_KLUDGE's Bank 18 body on py65, against a built MI2 tree.

Run after `make GAME=mi2-dos CART=part1`, from the repo root.  Loads
src/bmptext_rom.bin at $8000 and calls _conv_vm_sound_kludge_impl directly, so it
also covers the status path no audio:false cart can reach: there, nothing ever
plays and status is always 0.
"""
import pathlib
import re
import sys

from py65.devices.mpu6502 import MPU

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"

STACK_PTR, EVAL = 0xCF30, 0x40AC
RESULT = 0xCC20 + 2 * 56       # MI2's VAR_SOUNDRESULT
MUSIC_LO, MUSIC_HI, MUSIC_RUN = 0xDF02, 0xDF03, 0xDF04
MBOX, MBOX_HEAD, MBOX_TAIL = 0xDFF0, 0xDFFC, 0xDFFD
SND_P1 = 0x03B4
SENTINEL = 0x0300
STALE = 0x1234


def body_addr():
    m = re.search(r"al ([0-9A-F]{6}) \._conv_vm_sound_kludge_impl",
                  (SRC / "bmptext.lbl").read_text())
    if not m:
        sys.exit("no _conv_vm_sound_kludge_impl in src/bmptext.lbl: "
                 "build the mi2-dos part1 cart first")
    return int(m.group(1), 16)


def call(args, depth_below=0, setup=None):
    """Run the body with `args` pushed over `depth_below` other values.
    Returns (result, stack_ptr)."""
    cpu = MPU()
    mem = cpu.memory
    rom = (SRC / "bmptext_rom.bin").read_bytes()
    mem[0x8000:0x8000 + len(rom)] = list(rom)
    mem[RESULT], mem[RESULT + 1] = STALE & 0xFF, STALE >> 8
    sp = depth_below
    for a in args:
        mem[EVAL + 2 * sp] = a & 0xFF
        mem[EVAL + 2 * sp + 1] = (a >> 8) & 0xFF
        sp += 1
    mem[STACK_PTR] = sp
    mem[SND_P1] = len(args)
    if setup:
        setup(mem)
    cpu.sp = 0xFD
    mem[0x01FF], mem[0x01FE] = (SENTINEL - 1) >> 8, (SENTINEL - 1) & 0xFF
    cpu.pc = body_addr()
    for _ in range(2000):
        if cpu.pc == SENTINEL:
            break
        cpu.step()
    else:
        raise AssertionError("body did not return")
    return mem[RESULT] | mem[RESULT + 1] << 8, mem[STACK_PTR]


def playing(song):
    def setup(mem):
        mem[MUSIC_RUN], mem[MUSIC_LO], mem[MUSIC_HI] = 1, song & 0xFF, song >> 8
    return setup


def start_pending(song):
    def setup(mem):
        mem[MBOX], mem[MBOX + 1], mem[MBOX + 2] = 0, song & 0xFF, song >> 8
        mem[MBOX_TAIL], mem[MBOX_HEAD] = 0, 1
    return setup


CASES = [
    # name, args, depth below, setup, result, stack pointer after
    ("status: playing", [13, 101], 0, playing(101), 1, 0),
    ("status: another song playing", [13, 101], 0, playing(103), 0, 0),
    ("status: nothing playing", [13, 101], 0, None, 0, 0),
    ("status: start still in the ring", [13, 152], 0, start_pending(152), 1, 0),
    ("status: id above 255", [13, 0x0165], 0, playing(0x0165), 1, 0),
    ("status keeps what lies below", [13, 101], 2, playing(101), 1, 2),
    ("get_param answers 0", [256, 101, 5], 0, playing(101), 0, 0),
    ("get_param without operands", [256], 0, None, 0, 0),
    ("query_queue answers 0", [279, 0], 0, None, 0, 0),
    ("flush leaves the result alone", [-1], 0, None, STALE, 0),
    ("enqueue leaves the result alone", [271, 268, 101, 0, 1], 0, None, STALE, 0),
    ("start leaves the result alone", [8, 101], 0, None, STALE, 0),
    ("page 0 lookalike of 279", [23, 101], 0, None, STALE, 0),
    ("page 2 lookalike of 256", [512, 101], 0, None, STALE, 0),
]


def main():
    failed = 0
    for name, args, below, setup, want_result, want_sp in CASES:
        result, sp = call(args, below, setup)
        ok = result == want_result and sp == want_sp
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}: result {result:#06x}, sp {sp}")
    # Underflow: more args claimed than the stack holds.
    def claim_more(mem):
        mem[SND_P1] = 5
    _, sp = call([-1], 0, claim_more)
    ok = sp == 0
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'}  underflow stops at 0: sp {sp}")
    print("ALL PASS" if not failed else f"{failed} FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
