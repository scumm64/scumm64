#!/usr/bin/env python3
"""Work per pass, with the frame-boundary wait taken out.

    tools/perf/vm_work_per_pass.py --seconds 30 --port 6540

WHY fps IS THE WRONG INSTRUMENT FOR A SMALL WIN
-----------------------------------------------
The main loop calls `wait_raster(RASTER_BITMAP_START)` once per pass
(game.c, just above `++perf_loop_count`), so a pass cannot finish faster
than a whole PAL frame and any overrun rounds UP to the next one.  Pass rate
is therefore QUANTIZED to 50/N fps:

    N frames   2      3      4      5      6      7      8      9     10
    fps     25.00  16.67  12.50  10.00   8.33   7.14   6.25   5.56   5.00

A change that removes 10% of the work in a pass shows up as 0% or as a whole
quantum (+11% at N=9) depending only on where the pass happened to sit.  Two
builds reading the same fps does NOT mean they do the same work, and one
reading a quantum apart does not mean the win is 11%.

WHAT THIS MEASURES INSTEAD
--------------------------
`_wait_raster` is entered exactly once per pass, so the profiler's "Entered"
count for it IS the pass count - no instrumentation, and no dependence on
wall time, which is not emulated time whenever the monitor is connected.
That gives two continuous figures, both of which move with the change
instead of with the quantum:

  * VM cycles PER PASS - the direct "is a pass cheaper now?" number.  It is
    only comparable between two builds running the SAME scripts in the same
    room; pin the population with `perf_fps_sampler.py --pin` and check the
    pinned sets match, or this number is comparing two different workloads.
  * VM cycles PER OPCODE - robust to a population mismatch, because it
    divides by the work actually done.  Use it when you cannot pin.

It also reports the cycles spent idling at the frame boundary.  A LARGER
wait per pass at equal work means the saving has not yet crossed a frame
boundary: the machine really is doing less, and fps has not moved yet.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, re, sys, time

REPO = str(ROOT)
sys.path.insert(0, os.path.join(REPO, 'tools'))
from gsw_refill_prof import mon_read                              # noqa: E402

PAL_CYCLES_PER_FRAME = 19656
ENTERED = re.compile(r'Entered\s+([\d,]+)\s+time')
TOTCYC = re.compile(r'Total\s+([\d,]+)\s+cycles')
SELFCYC = re.compile(r'Self\s+([\d,]+)\s+cycles')


def sym(name, lbl):
    with open(os.path.join(REPO, 'src', lbl)) as f:
        for line in f:
            t = line.split()
            if len(t) == 3 and t[0] == 'al' and t[2].lstrip('.') == name:
                return int(t[1], 16)
    sys.exit(f'symbol {name} not found in {lbl}')


def ctx(port, addr):
    raw = mon_read(f'prof disass ${addr:04x}', port, quiet=1.5, tmax=60)
    def grab(rx):
        m = rx.search(raw)
        return int(m.group(1).replace(',', '')) if m else None
    return grab(ENTERED), grab(TOTCYC), grab(SELFCYC), raw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=30)
    ap.add_argument('--port', type=int, default=6540)
    ap.add_argument('--label', default='')
    a = ap.parse_args()

    wait = sym('_wait_raster', 'game.lbl')
    step = sym('_vm_step_impl', 'vm_rom.lbl')

    mon_read('prof on', a.port, quiet=0.4, tmax=5)
    time.sleep(a.seconds)
    passes, wait_tot, _wait_self, raw = ctx(a.port, wait)
    ops, vm_tot, vm_self, _ = ctx(a.port, step)
    mon_read('prof off', a.port, quiet=0.4, tmax=5)

    if not passes or wait_tot is None:
        sys.exit('could not read the _wait_raster context - wrong port, or a '
                 'build whose main loop no longer waits there?\n' + raw[:500])

    # Everything below is per PASS or per OPCODE, never per wall second: the
    # monitor halts the CPU whenever it is connected, so wall time is not
    # emulated time and a rate derived from it is meaningless.
    print(f'{a.label or "build"} on port {a.port}')
    print(f'  passes                 {passes:,}')
    print(f'  cycles waiting at the frame boundary   {wait_tot:,}')
    if ops:
        print(f'  VM opcodes             {ops:,}  '
              f'({ops/passes:.1f} per pass)')
    if vm_tot is not None:
        print(f'  VM total cycles        {vm_tot:,}  '
              f'({vm_tot/passes:,.0f} per pass)')
    if vm_self is not None:
        print(f'  VM self cycles         {vm_self:,}')
    print(f'  wait per pass          {wait_tot/passes:,.0f} cyc '
          f'({wait_tot/passes/PAL_CYCLES_PER_FRAME:.2f} frames)')
    if ops:
        print()
        print('  PER OPCODE - compare THESE across builds first:')
        if vm_self is not None:
            print(f'    VM self  per opcode  {vm_self/ops:8.1f} cyc')
        if vm_tot is not None:
            print(f'    VM total per opcode  {vm_tot/ops:8.1f} cyc')
    print()
    print('  The per-PASS figures above need the two builds to be running the '
          'SAME\n  scripts in the same room - use perf_fps_sampler.py --pin '
          'and check the\n  pinned sets match, or they are not comparable.  '
          'The per-OPCODE figures\n  are robust to a population mismatch, '
          'because they divide by the work.\n\n  A LARGER wait per pass at '
          'equal work means the saving has not yet\n  crossed a frame '
          'boundary, so fps will not have moved even though the\n  machine '
          'really is doing less.')


if __name__ == '__main__':
    main()
