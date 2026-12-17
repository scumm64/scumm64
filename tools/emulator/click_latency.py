#!/usr/bin/env python3
"""Click-to-effect latency for the SCUMM64 VM scheduler (VICE monitor, port 6510).

WHY THIS EXISTS
---------------
`vm_run_all_slots` can service at most N slots per tick (VM_RR_STATE, $CF91).
Throttling N buys frame rate and the frame rate is easy to measure, so the
first version of the budget shipped on an fps argument and had to be reverted
the same day: what a player feels is not passes/s, it is how long a CLICK takes
to do something, and a click is a CHAIN (SC_004 -> sentence dispatch ->
verb/walk -> message) where every link waits its turn for a slot service.
The rule is "measure click-to-effect latency directly - do not infer it from
fps".  This is that measurement.

METHOD
------
Fire a scene-click through game.c's '@' debug hook (poke Var[107]/Var[108],
then $0277 = $40 and $C6 = 1) and time until VM_MSG_ACTIVE ($CF92) goes
non-zero, i.e. until the game says something back.

Latency is reported in BOTH units, and both are needed:

  * PASSES - main-loop iterations.  This is the scheduling quantity: it counts
    how many ticks the chain waited, independent of how fast the loop happens
    to be running.
  * EMULATED SECONDS - what the player actually waits.  = passes / fps.

A throttle that halves the passes-to-respond while doubling the frame rate is
a wash for the player and the seconds column is the one that says so.

Time is taken from the monitor's STOPWATCH (emulated cycles), never wall
clock: every monitor connection HALTS the emulator, so wall time and emulated
time diverge by 10x or more during polling.

CAVEATS - read before quoting a number
--------------------------------------
* This drives `ui_debug_scene_commit`, which enters at SC_004 with the
  sentence vars pre-poked.  It therefore measures the VM-side chain only.  It
  does NOT include input sampling latency (once per pass; a separate concern)
  and it is not a test that clicking works.  A previous click test that used this same hook, additionally reset
  Var[110] before every trial and waited for the VM to settle first, reported
  100% success while, in actual play, clicks did not register at all.
* Latency depends on the running-script population as much as fps does, so
  every trial records it and `--interleave` (the default) rotates the budgets
  within one session rather than measuring them back to back.
* Trials that land while the ego is walking or the camera is scrolling are
  flagged: scrolling alone costs ~3.7x the loop rate.

Usage:
  click_latency.py --trials 6 --budgets 15,3,1      # sweep, interleaved
  click_latency.py --trials 8 --budgets 15          # baseline only
  click_latency.py --goto 28 --spawn 40,130         # jump to the bar first
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, time, argparse, os
sys.path.insert(0, str(TOOLS))
from perf_fps_sampler import (mon_session, parse, Sampler, PAL_HZ, SLOT_IDS,
                              SLOT_BASES, SLOT_STATE_OFF, SLOT_RUNNING,
                              MSG_ACTIVE, RR_STATE, SCROLL_X)

VAR107 = 0xCCF6          # sentence verb   (lo, hi at +1)
VAR108 = 0xCCF8          # sentence obj1
KEYBUF = 0x0277          # C64 keyboard buffer head
KEYCNT = 0x00C6          # ...and its count; '@' = $40 fires the debug hook
# Live room jump (all addresses pinned; see the inventory/room poke recipe).
LDROOM_PRESERVE = 0xCEFA
PENDING_WALK = 0xCF65
SPAWN_X = 0xCF61
PENDING_ROOM = 0xCF60


def goto_room(room, x, y):
    mon_session(['bank ram',
                 f'> {LDROOM_PRESERVE:04x} 00',
                 f'> {PENDING_WALK:04x} 00',
                 f'> {SPAWN_X:04x} {x & 0xFF:02x} {x >> 8:02x} '
                 f'{y & 0xFF:02x} {y >> 8:02x}',
                 f'> {PENDING_ROOM:04x} {room:02x}'])


class Probe:
    def __init__(self, smp):
        self.smp = smp
        plc = smp.sym['_perf_loop_count']
        self.plc = plc
        self.wk = smp.sym['_walking']
        self.cr = smp.sym['_current_room']
        self.cmds = ['bank ram', 'r',
                     f'm {plc:04x} {plc+1:04x}',
                     f'm {self.wk:04x} {self.wk:04x}',
                     f'm {self.cr:04x} {self.cr:04x}',
                     f'm {MSG_ACTIVE:04x} {MSG_ACTIVE:04x}',
                     f'm {SCROLL_X:04x} {SCROLL_X+1:04x}',
                     f'm {SLOT_IDS:04x} {SLOT_IDS+15:04x}',
                     'm cf31 cf4c', 'm 4060 407c', 'm 1540 1578']

    def read(self, extra=()):
        sw, mem = parse(mon_session(list(self.cmds) + list(extra),
                                    settle=0.012, drain_s=0.045))
        need = [self.plc, self.wk, self.cr, MSG_ACTIVE]
        need += [b + SLOT_STATE_OFF for b in SLOT_BASES]
        if sw is None or any(a not in mem for a in need):
            return None
        pop = tuple(sorted(mem[SLOT_IDS + n] for n, b in enumerate(SLOT_BASES)
                           if mem[b + SLOT_STATE_OFF] == SLOT_RUNNING))
        return {'sw': sw, 'loops': mem[self.plc] | (mem.get(self.plc + 1, 0) << 8),
                'walk': mem[self.wk], 'room': mem[self.cr],
                'msg': mem[MSG_ACTIVE],
                'scx': mem.get(SCROLL_X, 0) | (mem.get(SCROLL_X + 1, 0) << 8),
                'pop': pop}


def wait_quiet(probe, timeout=25):
    """Wait for the previous message to clear and the ego to stop moving."""
    end = time.time() + timeout
    while time.time() < end:
        s = probe.read()
        if s and not s['msg'] and not s['walk']:
            return s
        time.sleep(0.4)
    return None


def trial(probe, budget, verb, obj, timeout_s=12.0):
    base = wait_quiet(probe)
    if base is None:
        return None
    fire = [f'> {RR_STATE:04x} {(budget << 4) & 0xF0:02x}',
            f'> {VAR107:04x} {verb & 0xFF:02x} 00',
            f'> {VAR108:04x} {obj & 0xFF:02x} {obj >> 8:02x}',
            f'> {KEYBUF:04x} 40',
            f'> {KEYCNT:04x} 01']
    # The fire pokes ride in the SAME session as the opening read: the CPU is
    # halted throughout, so t=0 is exactly the pass the click was injected on.
    a = probe.read(extra=fire)
    if a is None:
        return None
    while True:
        s = probe.read()
        if s is None:
            continue
        secs = (s['sw'] - a['sw']) / PAL_HZ
        if s['msg']:
            return {'passes': (s['loops'] - a['loops']) & 0xFFFF, 'secs': secs,
                    'pop': a['pop'], 'walked': s['walk'] or base['walk'],
                    'scrolled': s['scx'] != a['scx'], 'room': s['room']}
        if secs > timeout_s:
            return {'passes': (s['loops'] - a['loops']) & 0xFFFF, 'secs': secs,
                    'pop': a['pop'], 'walked': s['walk'] or base['walk'],
                    'scrolled': s['scx'] != a['scx'], 'room': s['room'],
                    'timeout': True}
        time.sleep(0.05)


def trace(probe, budget, verb, obj, timeout_s=12.0):
    """One click, sampled as fast as the monitor allows: who runs, in what
    order, and where the waiting actually happens.

    The point is to find out what a player's click is BLOCKED on.  "Service
    slots that just became runnable first" is only worth building if the
    chain's links are slots that transition (freshly started, or woken from a
    wait) - if the links are long-running POLLERS that never leave RUNNING,
    they are indistinguishable from the animation loops and no priority rule
    can pick them out.  Needs a `make SLOTPROF=1` build for the service
    counts; without it the id/PC columns still show the sequence.
    """
    from perf_fps_sampler import SLOTPROF_TAB
    base = wait_quiet(probe)
    if base is None:
        return
    zero = f'> {SLOTPROF_TAB:04x} ' + ' '.join(['00'] * 16)
    extra_read = [f'm {SLOTPROF_TAB:04x} {SLOTPROF_TAB+15:04x}']
    fire = [f'> {RR_STATE:04x} {(budget << 4) & 0xF0:02x}',
            f'> {VAR107:04x} {verb & 0xFF:02x} 00',
            f'> {VAR108:04x} {obj & 0xFF:02x} {obj >> 8:02x}',
            f'> {KEYBUF:04x} 40', f'> {KEYCNT:04x} 01', zero]

    def full():
        sw, mem = parse(mon_session(list(probe.cmds) + extra_read,
                                    settle=0.012, drain_s=0.05))
        if sw is None or probe.plc not in mem:
            return None
        slots = []
        for n, b in enumerate(SLOT_BASES):
            if mem.get(b + SLOT_STATE_OFF) == SLOT_RUNNING:
                slots.append((n, mem.get(SLOT_IDS + n, 0),
                              mem.get(SLOTPROF_TAB + n, 0),
                              mem.get(b, 0) | (mem.get(b + 1, 0) << 8)))
        return sw, mem[probe.plc] | (mem.get(probe.plc + 1, 0) << 8), slots, \
            mem.get(MSG_ACTIVE, 0)

    mon_session(list(probe.cmds) + fire, settle=0.012, drain_s=0.05)
    a = full()
    if a is None:
        return
    print(f'click fired (budget {budget}); pass 0 population '
          f'{[i for _, i, _, _ in a[2]]}')
    print('pass  msg  slot/id/services (PC)')
    prev_passes = -1
    while True:
        cur = full()
        if cur is None:
            continue
        sw, loops, slots, msg = cur
        secs = (sw - a[0]) / PAL_HZ
        passes = (loops - a[1]) & 0xFFFF
        if passes != prev_passes:
            prev_passes = passes
            print(f'{passes:4}  {msg:3}  ' + '  '.join(
                f'{n}/{i}/{c} (${pc:04x})' for n, i, c, pc in slots))
        if msg:
            print(f'-> message up after {passes} passes, {secs:.2f} emulated s')
            return
        if secs > timeout_s:
            print(f'-> TIMEOUT after {passes} passes, {secs:.2f} s')
            return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--budgets', default='15',
                    help='comma-separated VM_RR_STATE budgets to compare '
                         '(15 = unthrottled = the shipping default)')
    ap.add_argument('--trials', type=int, default=6, help='trials PER budget')
    ap.add_argument('--verb', type=int, default=9, help='Var[107] (9 = look at)')
    ap.add_argument('--obj', type=int, default=113, help='Var[108] object id')
    ap.add_argument('--goto', type=int, help='jump to this room first')
    ap.add_argument('--spawn', default='40,130', help='x,y for --goto')
    ap.add_argument('--trace', action='store_true',
                    help='one click, sampled per pass: which slots run and in '
                         'what order (needs `make SLOTPROF=1`)')
    args = ap.parse_args()

    smp = Sampler()
    probe = Probe(smp)
    if args.goto:
        x, y = (int(v) for v in args.spawn.split(','))
        goto_room(args.goto, x, y)
        time.sleep(4)

    budgets = [int(b) for b in args.budgets.split(',')]
    if args.trace:
        for b in budgets:
            trace(probe, b, args.verb, args.obj)
        mon_session(['bank ram', f'> {RR_STATE:04x} f0'])
        return
    results = {b: [] for b in budgets}
    print('budget  passes   secs   walk scroll  population')
    for i in range(args.trials):
        for b in budgets:                      # interleaved, never back to back
            r = trial(probe, b, args.verb, args.obj)
            if r is None:
                print(f'{b:6}   (no quiet window)')
                continue
            results[b].append(r)
            print(f'{b:6}  {r["passes"]:6}  {r["secs"]:5.2f}  '
                  f'{"W" if r["walked"] else " ":4} '
                  f'{"S" if r["scrolled"] else " ":6}  {list(r["pop"])}'
                  + ('  TIMEOUT' if r.get('timeout') else ''))
    # Restore the shipping default before anyone plays this session.
    mon_session(['bank ram', f'> {RR_STATE:04x} f0'])

    print('\nbudget   n  passes(med)  secs(med)   fps implied')
    for b in budgets:
        rs = [r for r in results[b] if not r.get('timeout')]
        if not rs:
            print(f'{b:6}   0   - all trials timed out -')
            continue
        p = sorted(r['passes'] for r in rs)[len(rs) // 2]
        s = sorted(r['secs'] for r in rs)[len(rs) // 2]
        print(f'{b:6}  {len(rs):3}  {p:11}  {s:9.2f}  {p / s if s else 0:11.2f}')
    print('\nThe SECONDS column is what a player waits. A budget that lowers '
          'passes\nbut not seconds has bought nothing.')


if __name__ == '__main__':
    main()
