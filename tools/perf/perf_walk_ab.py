#!/usr/bin/env python3
"""fps while the ego is WALKING — the workload a parked-ego benchmark misses.

    tools/perf/perf_walk_ab.py --port 6541 --seconds 120 --label BASELINE

WHY THIS EXISTS
---------------
`perf_fps_sampler.py bench` samples whatever the game is doing, and with the
ego standing still that is a `getRandomNr` poll loop: LDI/YIELD/JMP/STG/LDG/
JZ/RAND/MOD/GT and NOT ONE actor, walk or animation opcode.  A VM change that
moves the actor opcodes therefore measures as exactly zero, which is how the
2026-09-21 dispatch-reorder A/B concluded "no change" about a build that felt
much faster in play.  See docs/plans/plan_perf_backlog.md §2.1.

`perf_scroll_pan.py` does not fill the gap: it TELEPORTS the ego to force a
camera pan, so the walk code never runs.

This drives a real walk, repeatedly, through the engine's own debug hook
(game.c: PETSCII '*' at $0277 with $C6 set, target in $0278-$027A -> the
click path's rom_walk_start), and accumulates ONLY the intervals in which the
ego was walking at both ends, in one room, with one script population.

Quote the result with its room. Compare two builds only at the same room and
population, exactly as with bench.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, sys, time
from collections import defaultdict

REPO = str(ROOT)
sys.path.insert(0, os.path.join(REPO, 'tools'))
from perf_fps_sampler import mon_session, parse, PAL_HZ, SLOT_BASES, \
    SLOT_IDS, SLOT_STATE_OFF, SLOT_RUNNING                        # noqa: E402

KB_COUNT, KB_BUF = 0x00C6, 0x0277
ARG_XLO, ARG_XHI, ARG_Y = 0x0278, 0x0279, 0x027A


def syms():
    out = {}
    with open(os.path.join(REPO, 'src', 'game.lbl')) as f:
        for line in f:
            t = line.split()
            if len(t) == 3 and t[0] == 'al':
                out[t[2].lstrip('.')] = int(t[1], 16)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, required=True)
    ap.add_argument('--seconds', type=float, default=120)
    ap.add_argument('--interval', type=float, default=1.5,
                    help='seconds to let the emulator RUN between samples; '
                         'every monitor connection halts it')
    ap.add_argument('--left', type=int, default=20)
    ap.add_argument('--right', type=int, default=300)
    ap.add_argument('--label', default='')
    a = ap.parse_args()

    s = syms()
    ax, ay = s['_actor_x'], s['_actor_y']
    wlk, room, plc = s['_walking'], s['_current_room'], s['_perf_loop_count']

    import perf_fps_sampler as P
    orig = P.mon_session
    ses = lambda cmds, **kw: orig(cmds, port=a.port, **kw)              # noqa

    read = ['bank ram', 'r',
            f'm {plc:04x} {plc+1:04x}', f'm {ax:04x} {ax+1:04x}',
            f'm {ay:04x} {ay:04x}', f'm {wlk:04x} {wlk:04x}',
            f'm {room:04x} {room:04x}',
            'm {:04x} {:04x}'.format(SLOT_IDS, SLOT_IDS + 15)]
    read += ['m cf31 cf4c', 'm 4060 407c', 'm 1540 1578']

    def snap():
        sw, mem = parse(ses(read, settle=0.012, drain_s=0.06))
        if sw is None or any(k not in mem for k in (plc, ax, wlk, room)):
            return None
        ids = tuple(sorted(mem.get(SLOT_IDS + n, 0)
                           for n, b in enumerate(SLOT_BASES)
                           if mem.get(b + SLOT_STATE_OFF) == SLOT_RUNNING))
        return (sw, mem[plc] | (mem[plc + 1] << 8), mem[wlk],
                mem[ax] | (mem[ax + 1] << 8), mem[room], ids)

    def walk_to(x, y):
        ses(['bank ram',
             f'> {ARG_XLO:04x} {x & 0xff:02x}', f'> {ARG_XHI:04x} {x >> 8:02x}',
             f'> {ARG_Y:04x} {y & 0xff:02x}',
             f'> {KB_BUF:04x} 2a', f'> {KB_COUNT:04x} 01'])

    groups = defaultdict(lambda: [0, 0, 0])   # (room, pop) -> loops, cyc, n
    prev, target, idle, dropped = None, a.right, 0, 0
    end = time.time() + a.seconds
    cur = snap()
    y = 0
    if cur:
        _sw, _l, _w, _x, _r, _i = cur
        sw2, mem = parse(ses(['bank ram', f'm {ay:04x} {ay:04x}']))
        y = mem.get(ay, 90)
    while time.time() < end:
        cur = snap()
        if cur is None:
            prev = None
            continue
        if not cur[2]:                       # not walking -> kick another walk
            target = a.left if abs(cur[3] - a.right) < 40 else a.right
            walk_to(target, y)
            idle += 1
            prev = None
            time.sleep(a.interval)
            continue
        if prev and cur[0] > prev[0]:
            if cur[4] == prev[4] and cur[5] == prev[5]:
                g = groups[(cur[4], cur[5])]
                g[0] += (cur[1] - prev[1]) & 0xFFFF
                g[1] += cur[0] - prev[0]
                g[2] += 1
            else:
                dropped += 1
        prev = cur
        time.sleep(a.interval)

    if not groups:
        sys.exit('no WALKING intervals captured — did the ego ever move? '
                 f'(kicked {idle} walks; try --left/--right inside the room)')
    print(f'{a.label or "build"} on port {a.port} — WALKING only')
    print('room  running scripts                 n   passes   sec   fps')
    for (rm, ids), g in sorted(groups.items(), key=lambda kv: -kv[1][1]):
        secs = g[1] / PAL_HZ
        print(f'  {rm:3}  {str(list(ids)):30} {g[2]:3}  {g[0]:6}  '
              f'{secs:5.1f}  {g[0]/secs if secs else 0:5.2f}')
    (rm, ids), g = max(groups.items(), key=lambda kv: kv[1][1])
    secs = g[1] / PAL_HZ
    print(f'\nDOMINANT room {rm} population {list(ids)}: '
          f'{g[0]/secs if secs else 0:.2f} fps WHILE WALKING '
          f'({g[0]} passes over {secs:.1f} emulated s, {g[2]} intervals; '
          f'{dropped} dropped, {idle} walk kicks)')


if __name__ == '__main__':
    main()
