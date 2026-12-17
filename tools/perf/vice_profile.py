#!/usr/bin/env python3
"""Cycle-exact profile of a SCUMM64 pass, via VICE's own CPU profiler.

    vice_profile.py --seconds 15            # flat profile, symbol-annotated
    vice_profile.py --seconds 15 --graph    # + the call graph (disambiguates)
    vice_profile.py --off                   # stop profiling

WHY NOT A SAMPLING PROFILER
---------------------------
The obvious approach — open the monitor repeatedly and histogram the PC from
`r` — DOES NOT WORK on VICE, and fails in a way that looks fine.  VICE only
services the monitor socket at the top of a frame: every sample comes back at
raster line 0, cycle 0-4 (checked: 60/60 samples, one distinct LIN value).  The
SCUMM64 main loop is itself raster-gated, so the sampler is phase-locked to the
thing it is measuring.  It produced a confident profile with 9% of samples on
two adjacent instructions of straight-line code that executes once per pass —
an aliasing artifact, not a hot spot.

VICE's built-in profiler counts cycles per call context instead, so it is exact
and needs no statistics.  `prof on` / `prof flat` / `prof graph`.

READING THE OUTPUT
------------------
VICE prints bare addresses, and $8000-$BFFF is ambiguous: MAIN's own code
(RAM) and Bank 17's VM ROM (cart) both live there, so game.lbl and vm_rom.lbl
each offer a candidate.  This annotates both and picks by two rules:

  * an address that is a function ENTRY (offset 0) in one file and a random
    interior offset in the other is almost certainly the entry - VICE keys
    contexts on JSR targets;
  * the call GRAPH settles the rest, because the CALLER's address is usually
    unambiguous.  $0218 -> $8000 is the ROM-call trampoline entering
    vm_rom_dispatch, so everything under it is Bank 17 whatever the labels say.

Use --graph when a flat row matters; do not publish an attribution that only
the flat view supports.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, os, re, time, argparse
sys.path.insert(0, str(TOOLS))
from perf_fps_sampler import mon_session

REPO = str(ROOT)


def load(path):
    syms = []
    with open(path) as f:
        for line in f:
            t = line.split()
            # Skip cc65 linker CONSTANTS (__STACKSIZE__, __BSS_SIZE__, ...):
            # a size of $01D8 looks exactly like an address and will happily
            # claim every sample or context near it.
            if len(t) == 3 and t[0] == 'al' and not t[2].lstrip('.').startswith('__'):
                syms.append((int(t[1], 16), t[2].lstrip('.')))
    return sorted(syms)


def look(syms, a):
    c = [s for s in syms if s[0] <= a]
    if not c:
        return None, None
    base, name = c[-1]
    return name, a - base


def annotate(a, mn, vm):
    """Best-guess symbol for an address, preferring exact function entries."""
    m, mo = look(mn, a)
    v, vo = look(vm, a) if a >= 0x8000 else (None, None)
    if a < 0x8000:
        return f'{m}+{mo}' if mo else str(m)
    cands = []
    if m is not None:
        cands.append((mo, f'{m}+{mo}' if mo else m, 'MAIN'))
    if v is not None:
        cands.append((vo, f'{v}+{vo}' if vo else v, 'VM'))
    if not cands:
        return f'${a:04x}'
    cands.sort(key=lambda c: c[0])          # smallest offset = likeliest entry
    best = cands[0]
    other = f'  (or {cands[1][2]} {cands[1][1]})' if len(cands) > 1 else ''
    return f'[{best[2]}] {best[1]}{other}'


FLAT_RE = re.compile(r'^\s*([\d,]+)\s+([\d.]+)%\s+([\d,]+)\s+([\d.]+)%\s+([0-9a-f]{4})',
                     re.M)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=12,
                    help='wall seconds to let the emulator run while profiling')
    ap.add_argument('--top', type=int, default=20)
    ap.add_argument('--graph', action='store_true')
    ap.add_argument('--depth', type=int, default=3)
    ap.add_argument('--off', action='store_true', help='just stop profiling')
    args = ap.parse_args()

    mn, vm = load(os.path.join(REPO, 'src', 'game.lbl')), \
        load(os.path.join(REPO, 'src', 'vm_rom.lbl'))

    if args.off:
        print(mon_session(['prof off'], settle=0.05, drain_s=0.4).strip())
        return

    mon_session(['prof on'], settle=0.05, drain_s=0.4)
    time.sleep(args.seconds)
    out = mon_session([f'prof flat {args.top}'], settle=0.2, drain_s=2.5)
    rows = FLAT_RE.findall(out)
    if not rows:
        sys.exit('no profile rows — is this VICE built with profiling?\n' + out[:400])
    print(f'{"self%":>6} {"total%":>7}  addr   where')
    for total, tpc, self_, spc, addr in rows:
        print(f'{spc:>6} {tpc:>7}  ${addr}  {annotate(int(addr, 16), mn, vm)}')
    if args.graph:
        g = mon_session([f'prof graph {args.depth}'], settle=0.3, drain_s=3.0)
        print('\ncall graph (caller -> callee; the caller disambiguates the bank)')
        for line in g.splitlines():
            m = re.match(r'^(\s*)\[(\d+)\]\s+(\S+)\s*->\s*([0-9a-f]{4})\s+'
                         r'([\d,]+)\s+([\d.]+)%\s+([\d,]+)\s+([\d.]+)%', line)
            if not m:
                continue
            ind, _, caller, callee, _t, tpc, _s, spc = m.groups()
            if float(tpc) < 0.5:
                continue
            print(f'{ind}{tpc:>6}% total {spc:>5}% self  '
                  f'${caller} -> {annotate(int(callee, 16), mn, vm)}')
    mon_session(['prof off'], settle=0.05, drain_s=0.3)
    print('\n(profiling stopped)')


if __name__ == '__main__':
    main()
