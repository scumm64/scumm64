#!/usr/bin/env python3
"""Watch for a VM wedge/JAM (PC frozen across samples) and dump forensics.

Detection: 3 consecutive samples with identical PC (a healthy game never
holds one PC across 3x0.4s). On trigger, dumps registers, $1D00 stub bytes
vs template (stub relocated $1A00→$1D00 on 2026-07-10), cc65 sp ($02/03),
full 6502 stack, EF shadows, cached op,
active slot, slot ids, SETSTATE comm bytes.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, time, os
sys.path.insert(0, str(TOOLS))
from perf_fps_sampler import mon_session, parse

STUB_TEMPLATE = [0xA9, 0x12, 0x8D, 0x00, 0xDE, 0x20, 0x00, 0x80,
                 0xA9, 0x11, 0x8D, 0x00, 0xDE, 0x60, 0x5A, 0x5A]

def get_pc():
    out = mon_session(['r'])
    for line in out.splitlines():
        if line.startswith('.;'):
            return int(line.split()[0][2:], 16), line
    return None, None

def main():
    deadline = time.time() + float(sys.argv[1]) if len(sys.argv) > 1 else time.time() + 600
    prev_pc, streak = None, 0
    while time.time() < deadline:
        pc, rline = get_pc()
        if pc is not None and pc == prev_pc:
            streak += 1
        else:
            streak = 0
        prev_pc = pc
        if streak >= 2:
            print(f'WEDGE at pc={pc:04x}')
            print(rline)
            out = mon_session(['bank io', 'm df00 df01', 'bank ram',
                               'm 1d00 1d0f', 'm 0002 0003',
                               'm 0100 01ff', 'm cfe9 cfe9', 'm cf4d cf4d',
                               'm 1688 1697', 'm 02f1 02f3', 'm 00f0 00ff'])
            _, mem = parse(out)
            stub = [mem.get(0x1d00 + i) for i in range(16)]
            print('shadows:', hex(mem.get(0xdf00, -1)), hex(mem.get(0xdf01, -1)))
            print('stub   :', ' '.join(f'{b:02x}' if b is not None else '??' for b in stub))
            print('template:', ' '.join(f'{b:02x}' for b in STUB_TEMPLATE))
            print('STUB', 'INTACT' if stub == STUB_TEMPLATE else '*** CORRUPTED ***')
            print('cc65 sp:', hex(mem.get(2, 0) | (mem.get(3, 0) << 8)))
            print('cached_op:', hex(mem.get(0xcfe9, -1)), ' active_slot:', mem.get(0xcf4d))
            print('slots:', [mem.get(0x1688 + i, 0) for i in range(16)])
            print('setstate obj/val:', hex(mem.get(0x2f1, 0) | (mem.get(0x2f2, 0) << 8)),
                  mem.get(0x2f3))
            print('zp f0-ff:', ' '.join(f'{mem.get(a, 0):02x}' for a in range(0xf0, 0x100)))
            stk = ' '.join(f'{mem.get(0x100 + i, 0):02x}' for i in range(256))
            print('stack:', stk)
            return
        time.sleep(0.4)
    print('no wedge within window')

if __name__ == '__main__':
    main()
