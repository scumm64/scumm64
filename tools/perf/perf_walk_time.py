#!/usr/bin/env python3
"""How many SECONDS does a fixed walk across the room take?

    tools/perf/perf_walk_time.py --port 6541 --reps 6 --label BASELINE

WHY THIS AND NOT fps
--------------------
The ego advances a fixed step per main-loop pass, so the time to cross a room
is (distance / step) * pass_duration — a direct, continuous read on pass rate
with none of fps's problems.  fps here is quantized to 50/N (the loop waits on
a raster line once per pass), and a settled-scene fps figure misses the actor
and walk opcodes entirely.  Crossing time has neither flaw, and it is the
thing a player actually perceives: "the walk takes 40 seconds" .

EMULATED time, not wall time.  Every monitor connection HALTS the CPU, so wall
time over a sampled walk is meaningless; this reads VICE's cycle STOPWATCH and
divides by the PAL rate, which is exact no matter how often it polls.

The walk is driven through the engine's own debug hook (game.c: PETSCII '*'
in $0277 with $C6 set and the target in $0278-$027A), which enters the same
rom_walk_start path a player click does — so this is a real walk, not a
teleport pan.

Compare two builds only in the SAME room with the same running scripts; the
tool prints both so a mismatch is visible rather than silent.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, sys, time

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
    ap.add_argument('--reps', type=int, default=6)
    ap.add_argument('--left', type=int, default=122)
    ap.add_argument('--right', type=int, default=600)
    ap.add_argument('--min-dist', type=int, default=300,
                    help='a walk shorter than this did not cross the room '
                         'and is not counted')
    ap.add_argument('--settle', type=float, default=25,
                    help='seconds to let the room entry scripts finish before '
                         'timing; their exit changes the population mid-walk')
    ap.add_argument('--poll', type=float, default=0.6,
                    help='seconds to let the emulator RUN between polls')
    ap.add_argument('--timeout', type=float, default=180,
                    help='emulated seconds before a walk is called stuck')
    ap.add_argument('--y', type=int, default=131,
                    help='the WALK LINE.  Pin it: the ego drifts in y between '
                         'legs, and a y whose walkbox cannot reach the target '
                         'makes the walk silently not start — which reads as a '
                         'stuck build.  Both sides of an A/B must use the same '
                         'value, and 131 is a known-good line in room 33.')
    ap.add_argument('--label', default='')
    a = ap.parse_args()

    s = syms()
    ax, ay = s['_actor_x'], s['_actor_y']
    wlk, room = s['_walking'], s['_current_room']
    plc = s['_perf_loop_count']

    import perf_fps_sampler as P
    orig = P.mon_session
    ses = lambda cmds, **kw: orig(cmds, port=a.port, **kw)              # noqa

    read = ['bank ram', 'r',
            f'm {ax:04x} {ax+1:04x}', f'm {ay:04x} {ay:04x}',
            f'm {wlk:04x} {wlk:04x}', f'm {room:04x} {room:04x}',
            f'm {plc:04x} {plc+1:04x}',
            'm {:04x} {:04x}'.format(SLOT_IDS, SLOT_IDS + 15)]
    read += ['m cf31 cf4c', 'm 4060 407c', 'm 1540 1578']

    def snap():
        sw, mem = parse(ses(read, settle=0.012, drain_s=0.06))
        if sw is None or any(k not in mem for k in (ax, wlk, room, plc)):
            return None
        ids = tuple(sorted(mem.get(SLOT_IDS + n, 0)
                           for n, b in enumerate(SLOT_BASES)
                           if mem.get(b + SLOT_STATE_OFF) == SLOT_RUNNING))
        return dict(sw=sw, x=mem[ax] | (mem[ax + 1] << 8), y=mem.get(ay, 90),
                    walking=mem[wlk], room=mem[room],
                    loops=mem[plc] | (mem[plc + 1] << 8), ids=ids)

    def walk_to(x, y):
        ses(['bank ram',
             f'> {ARG_XLO:04x} {x & 0xff:02x}', f'> {ARG_XHI:04x} {x >> 8:02x}',
             f'> {ARG_Y:04x} {y & 0xff:02x}',
             f'> {KB_BUF:04x} 2a', f'> {KB_COUNT:04x} 01'])

    if a.settle:
        print(f'settling {a.settle:.0f}s so the entry scripts finish...')
        time.sleep(a.settle)
    st = snap()
    if st is None:
        sys.exit('could not read game state — wrong port?')
    print(f'{a.label or "build"} on port {a.port}: room {st["room"]}, '
          f'scripts {list(st["ids"])}, ego x={st["x"]}')

    def settle_at(x, y, tries=3):
        """Walk (untimed) until the ego is parked near x.  Every timed leg
        must start from the SAME place: a wide room's cost varies along its
        length, so two builds that happen to walk different stretches are not
        comparable — that is how the first attempt at this produced a 22%
        'regression' out of one 316 px leg against two 400+ px ones."""
        for _ in range(tries):
            st = snap()
            if st is None:
                continue
            if abs(st['x'] - x) <= 24:
                return st
            walk_to(x, y)
            t0 = snap()
            while True:
                time.sleep(a.poll)
                cur = snap()
                if cur is None:
                    continue
                if t0 and (cur['sw'] - t0['sw']) / PAL_HZ > a.timeout:
                    break
                if not cur['walking']:
                    break
        st = snap()
        return st

    def timed_leg(dst, y):
        """-> (secs, dist, passes, consistent) for one walk to dst."""
        walk_to(dst, y)
        beg = None
        for _ in range(12):                 # catch the start; a short leg can
            time.sleep(0.25)                # finish inside one long poll
            s = snap()
            if s and s['walking']:
                beg = s
                break
        if beg is None:
            return None
        last = beg
        while True:
            time.sleep(a.poll)
            cur = snap()
            if cur is None:
                continue
            if (cur['sw'] - beg['sw']) / PAL_HZ > a.timeout:
                return None
            last = cur
            if not cur['walking']:
                break
        secs = (last['sw'] - beg['sw']) / PAL_HZ
        return (secs, abs(last['x'] - beg['x']),
                (last['loops'] - beg['loops']) & 0xFFFF,
                last['room'] == beg['room'] and last['ids'] == beg['ids'],
                beg['x'], last['x'])

    results = []
    for rep in range(a.reps):
        src, dst = (a.right, a.left) if rep % 2 else (a.left, a.right)
        st = settle_at(src, a.y)
        if st is None:
            print(f'  rep {rep+1}: could not park the ego at {src} — skipped')
            continue
        r = timed_leg(dst, a.y)
        if r is None:
            print(f'  rep {rep+1}: walk never started or never finished — skipped')
            continue
        secs, dist, passes, same, x0, x1 = r
        results.append((secs, dist, passes, same))
        print(f'  rep {rep+1}: {secs:6.2f} emulated s   x {x0:>4}->{x1:<4} '
              f'(dist {dist:>3})  {passes:>4} passes  '
              f'{passes/secs if secs else 0:5.2f} fps'
              f'{"" if same else "   *** room/scripts CHANGED — discard ***"}')

    good = [r for r in results if r[3] and r[1] >= a.min_dist]
    if not good:
        sys.exit('no clean full-length walks captured')
    print()
    tot_s = sum(r[0] for r in good)
    tot_d = sum(r[1] for r in good)
    tot_p = sum(r[2] for r in good)
    print(f'{len(good)} clean walks: {tot_s:.2f} emulated s over {tot_d} px '
          f'and {tot_p} passes')
    print(f'  seconds per 100 px : {100.0*tot_s/tot_d:6.3f}   <-- compare THIS')
    print(f'  passes  per 100 px : {100.0*tot_p/tot_d:6.1f}')
    print(f'  fps while walking  : {tot_p/tot_s:6.2f}')


if __name__ == '__main__':
    main()
