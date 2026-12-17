#!/usr/bin/env python3
"""Refill-policy census for the global-script streaming window.

    tools/perf/gsw_refill_prof.py --seconds 18 [--port 6511]

Answers "how many refills are slot switches
versus travel and loops?" — with NO instrumentation in the build.  VICE's
profiler already counts every instruction execution, so the three arms of
_gscript_check_refill's distance test and the entry count of
_gscript_fill_buffer are being recorded; this reads them out.

Why not SLOTPROF counters: Bank 17 has ~13 bytes free (src/vm_rom_map.txt) and
five u16 counters plus their classification branches is ~40 bytes.

TWO TRAPS, both of which silently produce an empty or wrong answer:

  * `prof disass` stalls for seconds between its header and the instruction
    rows.  perf_fps_sampler.mon_session's drain BREAKS on the first 0.25 s
    gap, so it returns the header alone and the parse comes back empty.  Read
    until the output goes QUIET, not until the first gap.
  * VICE decodes the disassembly — and its Branch% column — from memory as
    currently banked.  Bank-17 addresses read back as MAIN RAM, so the
    mnemonics are garbage and Branch% is never printed for VM ROM code.  The
    per-address CYCLE AVERAGE is still exact, and a 6502 branch is 2 cycles
    not taken / 3 taken (4 across a page), which is how VICE computes the
    column it could not print.  So: take the opcodes from src/vm_rom.bin and
    the counts from the profiler.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, re, socket, sys, time

REPO = str(ROOT)
sys.path.insert(0, os.path.join(REPO, 'tools'))

ROM_BASE = 0x8000
# "       24,560   1.7%        12,280 2.0        .C:b6f3   DB B5 AD    DCP ..."
# "       20,266   1.8%         9,959 2.0   3.5% .C:b6de   D0 04       BNE $B6E4"
# The Branch% field is printed only when VICE can decode the instruction from
# memory as currently banked - so it appears or not depending on which bank is
# mapped when the dump is taken, for the SAME code.  Optional, and ignored:
# taken() derives the count from the exact cycle total either way.
ROW = re.compile(r'^\s*([\d,]+)\s+([\d.]+)%\s+([\d,]+)\s+([\d.]+)'
                 r'(?:\s+[\d.]+%)?\s+\*?\s*\.?\w?:?([0-9a-f]{4})\s')
ENTERED = re.compile(r'Entered\s+([\d,]+)\s+time')


def sym(name, lbl='vm_rom.lbl'):
    with open(os.path.join(REPO, 'src', lbl)) as f:
        for line in f:
            t = line.split()
            if len(t) == 3 and t[2].lstrip('.') == name:
                return int(t[1], 16)
    sys.exit(f'symbol {name} not found in {lbl}')


def mon_read(cmd, port, quiet=1.5, tmax=30.0):
    s = socket.create_connection(('127.0.0.1', port), timeout=3)
    s.settimeout(0.25)
    out, end, last = [], time.time() + tmax, time.time()
    s.sendall((cmd + '\n').encode())
    while time.time() < end:
        try:
            d = s.recv(65536)
            if not d:
                break
            out.append(d.decode('latin1'))
            last = time.time()
        except socket.timeout:
            if out and time.time() - last > quiet:
                break
    s.close()
    return ''.join(out)


def dump(port, addr):
    """-> (entered, {addr: (times, avg_cycles)}, raw)"""
    raw = mon_read(f'prof disass ${addr:04x}', port)
    entered, rows = None, {}
    for line in raw.splitlines():
        m = ENTERED.search(line)
        if m and entered is None:
            entered = int(m.group(1).replace(',', ''))
        m = ROW.match(line)
        if m:
            cyc, _pct, times, _avg, a = m.groups()
            rows[int(a, 16)] = (int(times.replace(',', '')),
                                int(cyc.replace(',', '')))
    return entered, rows, raw


def taken(rows, addr, rom, scan_addr=None):
    """Branch-taken count at addr, from the EXACT cycle total.

    VICE's own method, but off the Cycles column rather than the printed
    average: that average is rounded to one decimal, and at a ~5% branch rate
    "2.0" and "2.05" are the difference between 0 and 600 refills.
    """
    times, cyc = rows[addr]
    src = ROM_BASE + ((scan_addr or addr) - ROM_BASE)   # where to read the operand
    dest = addr + 2 + ((rom[src - ROM_BASE + 1] ^ 0x80) - 0x80)   # signed rel
    extra = cyc - 2 * times              # 2 cycles when not taken
    if (dest & 0xFF00) != ((addr + 2) & 0xFF00):
        extra /= 2.0                     # taken costs 4 across a page, not 3
    return round(extra), dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=18)
    ap.add_argument('--port', type=int, default=6511)
    ap.add_argument('--raw', action='store_true')
    ap.add_argument('--check-addr', type=lambda v: int(v, 16), default=None,
                    help='hex address of _gscript_check_refill in the RUNNING '
                         'build, when it is not the one just built (profiling '
                         'an older cart in a long-lived VICE)')
    ap.add_argument('--fill-addr', type=lambda v: int(v, 16), default=None,
                    help='likewise for _gscript_fill_buffer')
    a = ap.parse_args()

    rom = open(os.path.join(REPO, 'src', 'vm_rom.bin'), 'rb').read()
    chk = a.check_addr or sym('_gscript_check_refill')
    fil = a.fill_addr or sym('_gscript_fill_buffer')

    mon_read('prof on', a.port, quiet=0.4, tmax=3)
    time.sleep(a.seconds)
    # One retry: a dump occasionally comes back with the header only (the
    # monitor had not finished walking its page table when the read went
    # quiet), and a half-parsed census reads as "loops never refill".
    for _ in range(3):
        chk_entered, chk_rows, chk_raw = dump(a.port, chk)
        if len(chk_rows) > 8:
            break
    fil_entered, _fil_rows, fil_raw = dump(a.port, fil)
    mon_read('prof off', a.port, quiet=0.4, tmax=3)

    if a.raw:
        print(chk_raw, fil_raw)
    if not chk_rows:
        sys.exit('no rows parsed - profiling unsupported, or wrong port?\n'
                 + chk_raw[:800])

    # Locate the two arms by OPCODE, from the ROM image - never from VICE's
    # disassembly, which is reading RAM at these addresses.
    # Scan the on-disk image at the CURRENT symbol for the branch offsets, then
    # apply them to the running build's address: an override means the routine
    # moved, not that it changed.
    scan = sym('_gscript_check_refill')
    bne = bcc = None
    for off in range(0, 40):
        op = rom[scan - ROM_BASE + off]
        if op == 0xD0 and bne is None:
            bne = chk + off
            bne_scan = scan + off
        elif op == 0x90 and bne is not None and bcc is None:
            bcc = chk + off
    if bne is None or bcc is None or bne not in chk_rows or bcc not in chk_rows:
        sys.exit('could not find the BNE/BCC arms - has the routine changed?')

    checks = chk_rows[chk][0]
    far_or_back, _ = taken(chk_rows, bne, rom, bne_scan)  # d < 0 (loops) or >= 256
    near = chk_rows[bcc][0]
    no_refill, _ = taken(chk_rows, bcc, rom, bcc - chk + scan)  # 0 <= d < 20
    travel = near - no_refill
    refills = far_or_back + travel
    switches = fil_entered or 0
    copies = refills + switches

    def pct(n, d):
        return f'{100.0*n/max(d,1):5.1f}%'

    print(f'\nwindow {a.seconds:.0f}s, port {a.port}\n')
    print(f'  opcodes checked              {checks:>10,}')
    print(f'  refills from the check       {refills:>10,}   {pct(refills,checks)} of checks')
    print(f'    forward travel (d>=20)     {travel:>10,}   {pct(travel,copies)} of copies')
    print(f'    backward / d>=256          {far_or_back:>10,}   {pct(far_or_back,copies)} of copies'
          f'   (loops, far jumps, AND every $FF invalidation)')
    print(f'  fill_buffer (slot switch)    {switches:>10,}   {pct(switches,copies)} of copies')
    print(f'  ---------------------------------------')
    print(f'  copies total                 {copies:>10,}   x 32 B = {copies*32:,} B'
          f'   (~{copies*502:,} cyc in the $031c stub)')
    print('\n  chunk sizing (plan §6): switches dominant -> 16 B;'
          ' loops/travel dominant -> 64 B.')


if __name__ == '__main__':
    main()
