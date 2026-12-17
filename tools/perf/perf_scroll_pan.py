#!/usr/bin/env python3
"""Measure scroll-column throughput (col/s) during a forced camera pan.

Method:
poke _actor_x (resolved from src/game.lbl) to a far X.  In the bar the
camera is NOT actor-follow: LS_201 polls GETACTX(1) every tick and issues
PANCAMERA 80 (ego_x < 160) or PANCAMERA 240 (ego_x >= 160) — so moving
ego across x=160 makes the room's own camera script drive a full pan.
Sample SCROLL_X ($CFEA/EB u16) against the monitor's STOPWATCH cycle
counter; col/s = (d_scroll_x/4) / (d_cycles/PAL).

Poking the panCameraTo state ($025A/B + $025C) directly does NOT work in
the bar: LS_201 rewrites the target to the ego-side position within a
tick (that's why this tool's first version reported
"no pan happened").  The old worry that an _actor_x poke wedges OP_DIV
was the $1A00 stub-in-stack-span bug, fixed 2026-07-10.

Usage: perf_scroll_pan.py <ego_x>   # e.g. 280 (pan right), 40 (pan left)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, time, os
sys.path.insert(0, str(TOOLS))
from perf_fps_sampler import mon_session, parse, PAL_HZ, SCROLL_X, resolve_symbols

def read_sw_scx():
    out = mon_session(['bank ram', 'r', f'm {SCROLL_X:04x} {SCROLL_X+1:04x}'])
    sw, mem = parse(out)
    if sw is None or SCROLL_X not in mem:
        return None, None
    return sw, mem[SCROLL_X] | (mem.get(SCROLL_X + 1, 0) << 8)

def main():
    # --port <n> may follow the target; every other harness in this directory
    # grew one, and without it an A/B silently measures whichever emulator the
    # default happens to hit.
    argv = [a for a in sys.argv[1:]]
    port = None
    if '--port' in argv:
        i = argv.index('--port')
        port = int(argv[i + 1])
        del argv[i:i + 2]
    if port is not None:
        import perf_fps_sampler as _P
        _orig = _P.mon_session
        globals()['mon_session'] = lambda c, **k: _orig(c, port=port, **k)
    target = int(argv[0])
    actor_x = resolve_symbols()['_actor_x']
    sw0, scx0 = read_sw_scx()
    print(f'start: scroll_x={scx0}')
    # Teleport ego; the room camera script picks it up within a tick.
    out = mon_session(['bank ram', 'r',
                       f'> {actor_x:04x} {target & 0xff:02x} {(target >> 8) & 0xff:02x}',
                       f'm {SCROLL_X:04x} {SCROLL_X+1:04x}'])
    sw0, mem = parse(out)
    scx0 = mem[SCROLL_X] | (mem.get(SCROLL_X + 1, 0) << 8)
    samples = [(sw0, scx0)]
    stable = 0
    while stable < 8:
        time.sleep(0.25)         # fast sampling: more interior points for the fit
        sw, scx = read_sw_scx()
        if sw is None:
            continue
        if scx == samples[-1][1]:
            stable += 1
        else:
            stable = 0
        samples.append((sw, scx))
        print(f'  scx={scx:4d}  cyc={sw}')
    # Trim trailing stable samples: find last sample where scx changed
    last = max(i for i in range(len(samples)) if samples[i][1] != samples[-1][1]) + 1 \
        if samples[0][1] != samples[-1][1] else 0
    if last == 0:
        print('no pan happened'); return
    sw_a, scx_a = samples[0]
    sw_b, scx_b = samples[last]
    dcols = abs(scx_b - scx_a) / 4.0
    dt = (sw_b - sw_a) / PAL_HZ
    print(f'pan: {abs(scx_b-scx_a)} px = {dcols:.0f} cols in {dt:.2f}s '
          f'(cycle-clock) -> {dcols/dt:.2f} col/s  (endpoint; quantized '
          f'~+-1 sample interval, use the fit below for A/B)')
    # Least-squares fit of scx vs cycles over strictly-interior samples:
    # the endpoint estimate is quantized by the ~1s sampling interval
    # (+-10% on a 11s pan — swallowed every fix-level delta on 2026-07-11
    # until the fit was added).  Interior samples lie on the true
    # trajectory, so the slope gives col/s at ~1% (rms is printed as the
    # linearity check; a churn-perturbed pan shows rms > ~2 px).
    lo = min(s[1] for s in samples); hi = max(s[1] for s in samples)
    inner = [s for s in samples if lo < s[1] < hi]
    if len(inner) >= 6:
        n = len(inner)
        mx = sum(s[0] for s in inner) / n
        my = sum(s[1] for s in inner) / n
        num = sum((s[0] - mx) * (s[1] - my) for s in inner)
        den = sum((s[0] - mx) ** 2 for s in inner)
        slope = num / den
        rms = (sum((s[1] - (my + slope * (s[0] - mx))) ** 2
                   for s in inner) / n) ** 0.5
        print(f'fit: {abs(slope) * PAL_HZ / 4.0:.3f} col/s over {n} interior '
              f'samples (rms {rms:.2f} px)')
    else:
        print(f'fit: skipped ({len(inner)} interior samples < 6 — pan too '
              f'short or sampling too coarse)')

if __name__ == '__main__':
    main()
