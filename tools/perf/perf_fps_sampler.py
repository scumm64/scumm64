#!/usr/bin/env python3
"""SCUMM64 fps / game-state sampler for VICE remote monitor (port 6510).

Method:
  _perf_loop_count (u16, game.c) increments once per main-loop iteration,
  unconditionally.  The monitor `r` dump's STOPWATCH column is emulated
  cycles, frozen while a monitor connection is open — so brief sampling
  connections don't distort the measurement.
  fps = d(loop_count mod 2^16) / (d(cycles)/985248).

  (Var[14] @$CC3C was the old clock; since M2 it is the MUSIC-driven
  timer — frozen while music is off — and must NOT be used for fps.)

Symbol addresses (_perf_loop_count, _current_room, _walking, _actor_x)
are resolved from src/game.lbl AT STARTUP — never hardcode them, they
shift on every rebuild that touches MAIN C code.

Usage:
  perf_fps_sampler.py skip-intro          # poke past cutscenes to room 33
  perf_fps_sampler.py idle --seconds 55   # clean-window fps (skips msg/walk)
  perf_fps_sampler.py watch --seconds 30  # per-sample table (fps, room, ...)
  perf_fps_sampler.py state               # one-shot: room/slots/music/dirty
  perf_fps_sampler.py bench --seconds 90  # fps GROUPED by running-script set
  perf_fps_sampler.py bench --freeze 209  # ...with LS_209 held down (see below)
  perf_fps_sampler.py verify              # slot-table check: is every RUNNING
                                          # slot actually being SERVICED?

`verify` needs a `make SLOTPROF=1` build (vm/slotprof.inc) and is the thing to
run before AND after any change to vm_run_all_slots.  It exists because fps is
the first thing a starvation bug improves: the scan off-by-one fixed on
2026-09-18 starved slot 15 forever, which read as a 1.25x win in room 33 while
it was hanging MI1's intro.  Nothing visible from the monitor separates a
starved slot from a healthy poller - both sit at STATE == RUNNING with a
motionless saved PC - so the engine counts services and verify reads the count.

ALWAYS note the printed slot table + music flag next to any fps figure:
±1 running script ≈ ±1-1.5 fps — only compare matching populations.

`bench` exists because that warning turned out to be a massive understatement
(2026-09-17/18).  The SCUMM bar measured 3.65 passes/s in one session and 8.20
in another, and inside a SINGLE session it swung 2.45 -> 4.89, which is enough
to swamp almost any optimization being evaluated.  Grouping by the running
SCRIPT_ID set localises it: in room 28 one script, LS_209, halves the loop
rate whenever it is live (4.40 -> 2.11), because it is an object-image
animation loop (SETSTATE_VAR + YIELD per frame) that forces an objimg blit on
EVERY pass.  Its controller LS_210 restarts it on a game-randomised schedule,
so whether it is running is luck of the run.

So: never quote a bare fps number from a room with animation.  Either quote it
per-population (bench does this for you), or pin the population with --freeze
and say so.  And for anything comparative, interleave the A/B inside ONE
session — cross-session A/B in a busy room is noise.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import socket, time, re, sys, argparse, os, json

PAL_HZ = 985248.0
REPO = str(ROOT)
LBL = os.path.join(REPO, 'src', 'game.lbl')

# Fixed (engine-pinned) addresses — these do NOT drift with builds.
VAR14 = 0xCC3C            # Var[14] — music timer since M2 (NOT an fps clock)
OVERRIDE = 0xCFA6         # VM_OVERRIDE_ACTIVE
SKIP_REQ = 0xCFA9         # VM_SKIP_REQUESTED
MSG_ACTIVE = 0xCF92       # VM_MSG_ACTIVE mirror
SCROLL_X = 0xCFEA         # u16
SLOT_IDS = 0x1688         # SCRIPT_ID_TABLE, 16 bytes
DIRTY_ANY = 0x1ED0        # ext_state.dirty_any (objimg draw queue)
SND_RUN = 0xDF04          # snd_music_run (EF-RAM — needs `bank io`)


def resolve_symbols():
    syms = {}
    with open(LBL) as f:
        for line in f:
            p = line.split()
            if len(p) == 3 and p[0] == 'al':
                syms[p[2].lstrip('.')] = int(p[1], 16)
    need = ['_current_room', '_walking', '_actor_x', '_perf_loop_count']
    missing = [n for n in need if n not in syms]
    if missing:
        sys.exit(f'symbols missing from {LBL}: {missing}')
    return {n: syms[n] for n in need}


def mon_session(cmds, host='127.0.0.1', port=6510, settle=0.03, drain_s=0.12):
    """Open monitor (halts CPU), run commands, close (CPU resumes).

    drain_s trades read latency for safety: the defaults are generous because a
    truncated reply silently loses bytes.  `bench` runs it tight (it has to
    out-sample a population that changes every ~2 s) and validates every parse
    instead — see snap() there.
    """
    s = socket.create_connection((host, port), timeout=3)
    s.settimeout(0.25)
    out = []
    def drain(tmax):
        end = time.time() + tmax
        while time.time() < end:
            try:
                d = s.recv(65536)
                if not d:
                    break
                out.append(d.decode('latin1'))
            except socket.timeout:
                break
    drain(drain_s + 0.03)
    for c in cmds:
        s.sendall((c + '\n').encode())
        time.sleep(settle)
        drain(drain_s)
    s.close()
    return ''.join(out)


# VM slot record bases (vm/vm_slot_helpers.s slot_base_lo/hi).  Slots 0-3 live
# in page $CF, 4-7 at $4060 (MAIN VMSTATE), 8-15 at $1540; state is at offset +2, 1 = RUNNING.
SLOT_BASES = [0xCF31, 0xCF38, 0xCF3F, 0xCF46, 0x4060, 0x4067, 0x406E, 0x4075,
              0x1540, 0x1547, 0x154E, 0x1555, 0x155C, 0x1563, 0x156A, 0x1571]
SLOT_STATE_OFF = 2
SLOT_RUNNING = 1
SLOT_STATE_NAME = {0: 'inactive', 1: 'RUNNING', 2: 'waiting', 3: 'delayed'}
PIN_STABLE = 3           # identical samples in a row before --pin adopts a set

# Per-slot service counters, `make SLOTPROF=1` only (vm/slotprof.inc).  A
# normal build leaves these 16 bytes as untouched RAM, which `verify` detects
# and reports rather than calling every slot starved.
SLOTPROF_TAB = 0x1CF0  # moved from $1FD0 2026-10-17 (vm/slotprof.inc)
SLOTPROF_OPS = 0x1BE0    # u16: whole-VM opcode counter (main-loop dispatch)
                         # relocated from $1FE0 2026-09-19 — that address became
                         # WS_PATH when page $1C was reclaimed (vm/slotprof.inc)
RR_STATE = 0xCF91        # scheduler: hi nibble = budget, lo nibble = cursor
BASELINE_FILE = os.path.join(REPO, 'tools', 'perf/slot_baselines.json')

MEM_RE = re.compile(r'>C:([0-9a-f]{4})((?:\s+[0-9a-f]{2})+)', re.I)


def parse(out):
    mem = {}
    for m in MEM_RE.finditer(out):
        addr = int(m.group(1), 16)
        for i, b in enumerate(m.group(2).split()):
            mem[addr + i] = int(b, 16)
    sw = None
    for line in out.splitlines():
        if line.startswith('.;'):
            toks = line.split()
            if toks and toks[-1].isdigit():
                sw = int(toks[-1])
    return sw, mem


class Sampler:
    def __init__(self):
        self.sym = resolve_symbols()
        cr, wk, ax = (self.sym[n] for n in ('_current_room', '_walking', '_actor_x'))
        plc = self.sym['_perf_loop_count']
        lo = min(cr, wk, ax)
        hi = max(cr, wk, ax) + 1
        self.cmds = [
            'bank ram',
            'r',
            f'm {plc:04x} {plc+1:04x}',
            f'm {lo:04x} {hi:04x}',
            f'm {MSG_ACTIVE:04x} {SCROLL_X+1:04x}',   # covers msg, override, scroll_x
        ]

    def take(self):
        plc = self.sym['_perf_loop_count']
        sw, mem = parse(mon_session(self.cmds))
        if sw is None or plc not in mem:
            return None
        g = self.sym
        return {
            'sw': sw,
            'loops': mem[plc] | (mem.get(plc + 1, 0) << 8),
            'room': mem.get(g['_current_room']),
            'walking': mem.get(g['_walking']),
            'ax': mem.get(g['_actor_x'], 0) | (mem.get(g['_actor_x'] + 1, 0) << 8),
            'msg': mem.get(MSG_ACTIVE),
            'ovr': mem.get(OVERRIDE),
            'scx': mem.get(SCROLL_X, 0) | (mem.get(SCROLL_X + 1, 0) << 8),
            't': time.time(),
        }


def print_state(smp):
    out = mon_session(['bank ram', f'm {SLOT_IDS:04x} {SLOT_IDS+15:04x}',
                       f'm {DIRTY_ANY:04x} {DIRTY_ANY:04x}',
                       'bank io', f'm {SND_RUN:04x} {SND_RUN:04x}', 'bank ram'])
    _, mem = parse(out)
    s = smp.take()
    print(f"room={s['room'] if s else '?'} "
          f"slots={[mem.get(SLOT_IDS+i, 0) for i in range(16)]} "
          f"music={mem.get(SND_RUN)} dirty_any={mem.get(DIRTY_ANY)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['skip-intro', 'idle', 'watch', 'state',
                                    'bench', 'verify'])
    ap.add_argument('--seconds', type=float, default=55)
    ap.add_argument('--room', type=int, default=33)
    ap.add_argument('--interval', type=float, default=0.0,
                    help='seconds to let the emulator RUN between samples. '
                         'Every monitor connection halts it, so fast sampling '
                         'starves the measurement (80 s wall = ~6 s emulated). '
                         'Leave at 0 to resolve a changing population; with '
                         '--freeze pinning it, use ~2 to bank real emulated '
                         'time per interval.')
    ap.add_argument('--require', metavar='IDS',
                    help='comma-separated script ids: accumulate ONLY intervals '
                         'whose running set matches exactly. The cross-build '
                         'primitive — pinning cannot resurrect a script that is '
                         'not running, so to compare two builds you wait for the '
                         'same population in each.')
    ap.add_argument('--pin', action='store_true',
                    help='adopt the first observed running-script set as the '
                         'target and hold every later arrival INACTIVE. The '
                         'reproducible-benchmark switch; benchmarking only, it '
                         'kills scripts.')
    ap.add_argument('--freeze', type=int, action='append', default=[],
                    help='hold this SCUMM script id INACTIVE (repeatable) to '
                         'pin the running-script population; benchmarking only')
    ap.add_argument('--rounds', type=int, default=6,
                    help='verify: number of zero/run/read rounds')
    ap.add_argument('--expect', metavar='IDS',
                    help='verify: comma-separated script ids that MUST be '
                         'serviced (overrides the checked-in baseline)')
    ap.add_argument('--no-baseline', action='store_true',
                    help='verify: skip the tools/perf/slot_baselines.json check')
    ap.add_argument('--save-baseline', action='store_true',
                    help='verify: record the serviced set for this room as the '
                         'baseline. Only from a build you have PLAYED and '
                         'believe - a baseline taken from a starved build '
                         'blesses the starvation.')
    ap.add_argument('--port', type=int, default=6510,
                    help='VICE remote-monitor port (a second emulator, or a '
                         'session someone else launched, is not on 6510)')
    ap.add_argument('-v', '--verbose', action='store_true',
                    help='verify: print each round')
    args = ap.parse_args()
    if args.port != 6510:                      # rebind the module-level default
        global mon_session
        _orig = mon_session
        mon_session = lambda cmds, host='127.0.0.1', port=None, **kw: _orig(
            cmds, host, args.port, **kw)
    smp = Sampler()

    if args.cmd == 'verify':
        seconds = args.seconds if args.seconds != 55 else 3.0
        verify(smp, seconds, args.rounds,
               args.room if '--room' in sys.argv else None,
               [int(x) for x in args.expect.split(',')] if args.expect else None,
               not args.no_baseline, args.save_baseline, args.verbose)
        return

    if args.cmd == 'bench':
        req = (set(int(x) for x in args.require.split(',')) if args.require
               else None)
        bench(smp, args.seconds, set(args.freeze), args.interval, args.pin, req)
        return

    if args.cmd == 'state':
        print_state(smp)
        return

    if args.cmd == 'skip-intro':
        t0 = time.time()
        while time.time() - t0 < 180:
            s = smp.take()
            if s:
                if s['room'] == args.room and not s['ovr'] and time.time() - t0 > 6:
                    print(f'reached room {args.room} at t={time.time()-t0:.1f}s')
                    print_state(smp)
                    return
                if s['ovr']:
                    mon_session([f'> {SKIP_REQ:04x} 01'])
            time.sleep(1.2)
        sys.exit('timeout — room not reached')

    if args.cmd == 'watch':
        prev = None
        t_end = time.time() + args.seconds
        print('fps    room walk ax    scx  msg  dloop dMcyc')
        while time.time() < t_end:
            s = smp.take()
            if s and prev and s['sw'] > prev['sw']:
                dl = (s['loops'] - prev['loops']) & 0xFFFF
                dc = s['sw'] - prev['sw']
                print(f"{dl/(dc/PAL_HZ):6.2f} {s['room']:4} {s['walking']:4} "
                      f"{s['ax']:5} {s['scx']:4} {s['msg']:3} {dl:5} {dc/1e6:5.2f}")
            prev = s
            time.sleep(0.7)
        return

    # idle: single clean window (drops spans containing messages/walking)
    first = last = None
    t_end = time.time() + args.seconds
    while time.time() < t_end:
        try:
            s = smp.take()
        except Exception:
            time.sleep(1)
            continue
        if s:
            if s['msg'] or s['walking']:
                first = None
            else:
                if first is None:
                    first = s
                last = s
        time.sleep(0.8)
    if first and last and last['sw'] > first['sw']:
        dl = (last['loops'] - first['loops']) & 0xFFFF
        dc = last['sw'] - first['sw']
        print(f'IDLE: {dl} loops / {dc/1e6:.2f} Mcyc = {dl/(dc/PAL_HZ):.2f} fps')
        print_state(smp)
    else:
        sys.exit('no clean idle span captured (messages/walking throughout?)')


# ---------------------------------------------------------------------------
# verify: slot-table validation.  THE guard against starvation regressions.
#
# A scheduler bug that stops
# servicing a slot makes the game FASTER, so every instrument that reads
# passes/s rates it as a win; the round-robin scan off-by-one scored 1.25x in
# room 33 while it was hanging MI1's intro.  fps cannot detect it.  Neither can
# the slot table on its own:
#
#   * a starved slot sits at STATE == RUNNING forever (OP_YIELD ends the
#     timeslice but leaves the slot RUNNING), so "seen RUNNING" proves nothing;
#   * its saved PC never moves - but neither does a healthy poller's, because
#     the PC is stored at the yield point and a poll loop yields at the same
#     instruction every pass.
#
# So this mode reads a count of ACTUAL SERVICES out of the engine
# (vm/slotprof.inc, `make SLOTPROF=1`): zero the table, let the emulator run,
# read it back.  A slot that was RUNNING across the whole window while the
# main loop turned over and got zero services is starved, full stop - no
# baseline, no interpretation, no comparison with a previous build needed.
#
# The population baseline in tools/perf/slot_baselines.json is the SECOND check: it
# catches the other half of the failure, a script that stopped existing rather
# than stopped running.
# ---------------------------------------------------------------------------
def verify(smp, seconds, rounds, room_arg, expect, use_baseline, save_baseline,
           verbose):
    plc = smp.sym['_perf_loop_count']
    cr = smp.sym['_current_room']
    wk = smp.sym['_walking']
    read_cmds = ['bank ram', 'r',
                 f'm {plc:04x} {plc+1:04x}',
                 f'm {cr:04x} {cr:04x}',
                 f'm {wk:04x} {wk:04x}',
                 f'm {SCROLL_X:04x} {SCROLL_X+1:04x}',
                 f'm {SLOT_IDS:04x} {SLOT_IDS+15:04x}',
                 f'm {SLOTPROF_TAB:04x} {SLOTPROF_TAB+15:04x}',
                 f'm {SLOTPROF_OPS:04x} {SLOTPROF_OPS+1:04x}',
                 f'm {RR_STATE:04x} {RR_STATE:04x}',
                 'm cf31 cf4c', 'm 4060 407c', 'm 1540 1578']
    # Zeroing rides in the SAME monitor session as the opening read: the CPU is
    # halted for the whole session, so the counters start from exactly the pass
    # the loop counter was read at.  As a separate session it left a window of
    # services with no passes to attribute them to (~1 pass of skew per round).
    zero_cmd = '> {:04x} '.format(SLOTPROF_TAB) + ' '.join(['00'] * 16)

    def snap(zero=False):
        cmds = read_cmds + [zero_cmd] if zero else read_cmds
        sw, mem = parse(mon_session(cmds, settle=0.012, drain_s=0.05))
        need = [plc, cr, wk, RR_STATE] + [b + SLOT_STATE_OFF for b in SLOT_BASES]
        need += [SLOT_IDS + i for i in range(16)] + [SLOTPROF_TAB + i for i in range(16)]
        if sw is None or any(a not in mem for a in need):
            return None                        # truncated read - drop the round
        return {
            'sw': sw,
            'loops': mem[plc] | (mem.get(plc + 1, 0) << 8),
            'room': mem[cr],
            'walk': mem[wk],
            'scx': mem.get(SCROLL_X, 0) | (mem.get(SCROLL_X + 1, 0) << 8),
            'rr': mem[RR_STATE],
            'ids': [mem[SLOT_IDS + i] for i in range(16)],
            'state': [mem[b + SLOT_STATE_OFF] for b in SLOT_BASES],
            'pc': [mem.get(b, 0) | (mem.get(b + 1, 0) << 8) for b in SLOT_BASES],
            'svc': [mem[SLOTPROF_TAB + i] for i in range(16)],
            'ops': mem.get(SLOTPROF_OPS, 0) | (mem.get(SLOTPROF_OPS + 1, 0) << 8),
        }

    # Per-slot tallies across rounds.  Keyed by (slot, script id): a slot that
    # is reused by a different script mid-run is a different subject, and
    # merging them would hide a starved one behind its successor's services.
    tally = {}
    seen_running = set()
    seen_serviced = set()
    dup_rounds = {}
    rounds_done = truncated = room_changes = busy_rounds = 0
    total_ops = total_cycles = 0
    total_passes = 0
    rr_seen = set()
    room = None

    for _ in range(rounds):
        a = snap(zero=True)
        if a is None:
            truncated += 1
            continue
        time.sleep(seconds)
        b = snap()
        if b is None:
            truncated += 1
            continue
        passes = (b['loops'] - a['loops']) & 0xFFFF
        secs = (b['sw'] - a['sw']) / PAL_HZ
        if secs <= 0 or passes == 0:
            truncated += 1          # emulator not advancing (paused? warp off?)
            continue
        if a['room'] != b['room']:
            # A room change tears down and restarts the local scripts, so a
            # window spanning one cannot attribute services to slots.  Same
            # reasoning as bench discarding a population change mid-interval.
            room_changes += 1
            continue
        rounds_done += 1
        total_passes += passes
        total_ops += (b['ops'] - a['ops']) & 0xFFFF
        total_cycles += b['sw'] - a['sw']
        # The service RATES below are only comparable between windows that were
        # in the same visual state.  A scrolling window costs 3.7x: room 33's
        # arrival walk runs the whole loop at 3.13 fps and it settles to 11.49
        # the pass the camera stops, at an unchanged script population
        # ([23, 156, 202], measured 2026-09-18).  Same trap as bench's, one
        # level down - matching the running set is NOT enough on its own.
        if b['walk'] or b['scx'] != a['scx']:
            busy_rounds += 1
        room = b['room']
        rr_seen.add(b['rr'] & 0x0F)

        live = [i for i in range(16) if b['state'][i] == SLOT_RUNNING]
        ids_live = [b['ids'][i] for i in live]
        for sid in set(ids_live):
            if sid and ids_live.count(sid) > 1:
                dup_rounds[sid] = max(dup_rounds.get(sid, 0), ids_live.count(sid))

        for i in range(16):
            sid = b['ids'][i]
            key = (i, sid)
            t = tally.setdefault(key, {'run': 0, 'svc': 0, 'secs': 0.0,
                                       'stuck': 0, 'pc': set(), 'states': set()})
            t['states'].add(b['state'][i])
            t['svc'] += b['svc'][i]
            t['secs'] += secs
            if b['svc'][i]:
                seen_serviced.add(sid)
            # RUNNING at BOTH ends with the same id: the window is attributable.
            # (A slot that started or stopped mid-window legitimately shows
            # fewer services than the window length would imply.)
            if (a['state'][i] == SLOT_RUNNING and b['state'][i] == SLOT_RUNNING
                    and a['ids'][i] == sid):
                t['run'] += 1
                seen_running.add(sid)
                t['pc'].add(b['pc'][i])
                if b['svc'][i] == 0:
                    t['stuck'] += 1
        if verbose:
            print(f"  round {rounds_done}: room={b['room']} passes={passes} "
                  f"{secs:.2f}s {passes/secs:5.2f}fps "
                  f"ops/pass={((b['ops'] - a['ops']) & 0xFFFF)//max(passes,1):4} "
                  f"rr=${b['rr']:02x} " +
                  ' '.join(f"{b['ids'][i]}/{b['svc'][i]}" for i in live))

    if not rounds_done:
        sys.exit(f'no usable rounds ({truncated} truncated/idle) - is the '
                 f'emulator running and the monitor on port 6510?')

    if room_arg is not None and room != room_arg:
        print(f'NOTE: --room {room_arg} requested but the game is in room {room}; '
              f'reporting on room {room}.')

    # --- report -------------------------------------------------------------
    print(f'room {room}, {rounds_done} rounds x {seconds}s, {total_passes} passes, '
          f'rr_cursor values seen: {sorted(rr_seen)}'
          + (f' ({room_changes} rounds discarded: room changed)' if room_changes
             else ''))
    if total_ops:
        # Interpreter calibration.  cycles/opcode is the number that prices a
        # dispatch jump table: the chain is 112 links over a `volatile` byte at
        # 9 cycles each, so a statically-weighted mean position of ~21 predicts
        # ~190 cycles of pure chain walk per opcode.  See plan §15.
        print(f'interpreter: {total_ops/total_passes:6.0f} opcodes/pass, '
              f'{total_cycles/total_ops:5.0f} cycles/opcode '
              f'({total_ops} opcodes over {total_cycles/PAL_HZ:.1f} emulated s; '
              f'main-loop dispatch only, nested execution is not counted)')
    if busy_rounds:
        print(f'NOTE: {busy_rounds}/{rounds_done} rounds had the ego walking or '
              f'the camera scrolling. Starvation verdicts are unaffected, but '
              f'the svc/s column is not comparable to a settled room - '
              f'scrolling alone costs ~3.7x (see the bench protocol).')
    if len(rr_seen) == 1 and sum(1 for t in tally.values() if t['run']) > 1:
        print('NOTE: the round-robin cursor never moved. Harmless when the '
              'budget is unthrottled ($cf91 hi nibble f), but it is also the '
              'signature of the old scan off-by-one.')
    failures = []
    any_svc = any(t['svc'] for t in tally.values())
    if not any_svc:
        sys.exit('\nNO SERVICE COUNTS AT ALL ($1CF0-$1CFF stayed zero).\n'
                 'That is almost certainly a build without the counters, not a\n'
                 'dead VM - rebuild with `make SLOTPROF=1` (src/Makefile) and\n'
                 're-run.  Starvation cannot be detected without them: STATE\n'
                 'and the saved PC look identical for a starved slot and a\n'
                 'healthy poller.')
    print('slot  id   rounds_running  services  svc/s   verdict')
    for (i, sid), t in sorted(tally.items()):
        if not t['run'] and not t['svc']:
            continue
        rate = t['svc'] / t['secs'] if t['secs'] else 0
        if t['run'] and t['stuck'] == t['run'] and any_svc:
            verdict = 'STARVED'
            failures.append(f'slot {i} (script {sid}) was RUNNING for all '
                            f'{t["run"]} rounds and serviced 0 times')
        elif t['run'] and t['stuck']:
            verdict = f'sporadic ({t["stuck"]}/{t["run"]} rounds unserviced)'
            failures.append(f'slot {i} (script {sid}) went unserviced in '
                            f'{t["stuck"]} of {t["run"]} rounds')
        elif 255 in (t['svc'],):
            verdict = 'saturated (shorten --seconds)'
        else:
            verdict = 'ok'
        print(f'{i:4}  {sid:4}  {t["run"]:14}  {t["svc"]:8}  {rate:5.1f}   {verdict}')

    for sid, n in sorted(dup_rounds.items()):
        failures.append(f'script {sid} had {n} RUNNING instances at once '
                        f'(orphan pile-up - the LS_203 tell)')

    baseline = load_baseline() if use_baseline else {}
    want = set(expect) if expect else set(baseline.get(str(room), []))
    if save_baseline:
        baseline[str(room)] = sorted(seen_serviced)
        with open(BASELINE_FILE, 'w') as f:
            json.dump(baseline, f, indent=2, sort_keys=True)
            f.write('\n')
        print(f'\nwrote baseline for room {room}: {sorted(seen_serviced)} '
              f'-> {BASELINE_FILE}')
    elif want:
        missing = sorted(want - seen_serviced)
        extra = sorted(seen_serviced - want)
        if missing:
            failures.append(f'baseline scripts never serviced in room {room}: '
                            f'{missing} (present in the checked-in baseline)')
        print(f'\nbaseline room {room}: expected {sorted(want)}, '
              f'serviced {sorted(seen_serviced)}'
              + (f', unexpected extras {extra}' if extra else ''))
    else:
        print(f'\nno baseline for room {room} '
              f'(record one with --save-baseline once the build is known good)')

    if failures:
        print('\nFAIL:')
        for f in failures:
            print(f'  - {f}')
        sys.exit(1)
    print('\nPASS: every RUNNING slot was serviced.')


def load_baseline():
    try:
        with open(BASELINE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}

def bench(smp, seconds, freeze, interval, pin, require):
    """fps grouped by the set of RUNNING scripts — see the module docstring."""
    from collections import defaultdict
    cmds = ['bank ram', 'r',
            'm {:04x} {:04x}'.format(smp.sym['_perf_loop_count'],
                                     smp.sym['_perf_loop_count'] + 1),
            'm {:04x} {:04x}'.format(SLOT_IDS, SLOT_IDS + 15)]
    cmds += ['m cf31 cf4c', 'm 4060 407c', 'm 1540 1578']   # slot records
    # The ROOM is part of the workload, not context: the same scripts in two
    # rooms blit different amounts and scroll or not, so averaging across a
    # room change invents a number that describes neither.  A free-running
    # session DOES change room on its own, and without this the change is
    # invisible here - which is exactly how an A/B once compared room 38
    # against room 33 and read the result as a regression.
    cmds += ['m {:04x} {:04x}'.format(smp.sym['_current_room'],
                                      smp.sym['_current_room'])]
    plc = smp.sym['_perf_loop_count']

    # Every address the sample depends on; a short drain can truncate the
    # reply, and a partial slot table would invent a population change.
    cr = smp.sym['_current_room']
    need = [plc, plc + 1, cr] + [b + SLOT_STATE_OFF for b in SLOT_BASES]

    def snap():
        sw, mem = parse(mon_session(cmds, settle=0.012, drain_s=0.045))
        if sw is None or any(a not in mem for a in need):
            return None                      # truncated read — drop it
        ids, kill = [], []
        for n, base in enumerate(SLOT_BASES):
            if mem.get(base + SLOT_STATE_OFF) == SLOT_RUNNING:
                sid = mem.get(SLOT_IDS + n, 0)
                ids.append(sid)
                # --pin adopts the first population seen and holds it: anything
                # the game spawns afterwards is killed on sight.  Without it you
                # have to know the interlopers in advance, and you don't — room
                # 28 spawns 208/209/210 and also 217 on a longer timescale.
                if sid in freeze or (pinned and sid not in pinned[0]):
                    kill.append(base + SLOT_STATE_OFF)
        if kill:
            # Harness-side population pin: drop the slot to INACTIVE.  Nothing
            # in the engine knows about it, so this stays game-agnostic — but
            # it DOES kill the script, so it is for benchmarking, not play.
            mon_session(['bank ram'] + ['> {:04x} 00'.format(a) for a in kill])
        loops = mem.get(plc, 0) | (mem.get(plc + 1, 0) << 8)
        return sw, loops, (mem[cr],) + tuple(sorted(ids))

    # keyed by (room, *scripts) - see the note beside the room read above
    groups = defaultdict(lambda: [0, 0, 0])
    pinned = []              # one-element box: the adopted target population
    settle_prev, settle_n = None, 0
    prev = None
    dropped = truncated = 0
    end = time.time() + seconds
    while time.time() < end:
        cur = snap()
        if cur is None:
            truncated += 1
            prev = None
            continue
        if pin and not pinned:
            # Adopt only a SETTLED population: the room's entry scripts (and
            # an id-0 object script) are still live for the first moments after
            # a room change, and pinning that transient set both misses the
            # steady-state scripts and freezes arrivals that belong.  Require
            # the same set PIN_STABLE times in a row.
            if cur[2] == settle_prev:
                settle_n += 1
            else:
                settle_prev, settle_n = cur[2], 1
            if settle_n < PIN_STABLE or 0 in cur[2][1:]:
                prev = None
                continue
            pinned.append(set(cur[2][1:]) - freeze)
            print(f'pinning population to {sorted(pinned[0])} (stable for '
                  f'{PIN_STABLE} samples); later arrivals held INACTIVE')
            prev = None
            continue
        if prev and cur[0] > prev[0]:
            if require is not None and set(cur[2][1:]) != require:
                dropped += 1
            elif cur[2] == prev[2]:
                # Accumulate loops+cycles and divide the TOTALS per population.
                # Averaging per-interval rates instead would be dominated by
                # quantization: an interval is ~0.5 s, which at 4 fps is 1-2
                # passes, so each rate lands on a multiple of ~3.9.
                g = groups[cur[2]]
                g[0] += (cur[1] - prev[1]) & 0xFFFF
                g[1] += cur[0] - prev[0]
                g[2] += 1
            else:
                dropped += 1     # population changed mid-interval: unusable
        prev = cur
        if interval:
            time.sleep(interval)

    if not groups:
        sys.exit('no samples captured'
                 + (f' with population {sorted(require)} — it never ran in this '
                    f'session; that is the answer, not a failure' if require else ''))
    print('room  running scripts                 n   passes   sec   fps')
    total = sum(g[2] for g in groups.values())
    for key, g in sorted(groups.items(), key=lambda kv: -kv[1][1]):
        secs = g[1] / PAL_HZ
        print(f'  {key[0]:3}  {str(list(key[1:])):30} {g[2]:3}  {g[0]:6}  '
              f'{secs:5.1f}  {g[0]/secs if secs else 0:5.2f}')
    print(f'({dropped} intervals discarded — room or population changed '
          f'mid-interval; {truncated} truncated reads)')
    big, g = max(groups.items(), key=lambda kv: kv[1][1])
    secs = g[1] / PAL_HZ
    print(f'\nDOMINANT room {big[0]} population {list(big[1:])}: '
          f'{g[0]/secs if secs else 0:.2f} fps '
          f'({g[0]} passes over {secs:.1f} emulated s, {g[2]}/{total} intervals).'
          f'\nQuote THIS with its ROOM and population, never a bare average.')
    if freeze:
        print(f'(scripts held INACTIVE for this run: {sorted(freeze)})')


if __name__ == '__main__':
    main()
