"""Detect pure background-animation loops and throttle their `break_here`.

WHY
---
SCUMM background animations are written as `drawObject(frame); breakHere;`
loops with no delay, because the original engine sleeps to hold ~10 Hz, so one
breakHere IS one animation frame at 10 fps.  SCUMM64 does not sleep - it runs the
main loop as fast as it can - so such a loop redraws its object EVERY PASS, and
the pass rate is what everything else in the game (cursor, walking, dialogue,
script response) runs at.

Measured in the SCUMM bar (room 28), settled, pooled over 60-80 emulated
seconds each:

    3.68 fps   as shipped
    3.96 fps   with this rule           (+8%)
    4.46 fps   shipped, LS_210 frozen   (the room's animation CONTROLLER)
    6.08 fps   this rule + LS_210 frozen (+36% over the same arm)
   11.12 fps   every background animation frozen — the ceiling

11 fps is what the original engine ran at (MI1's boot script sets
VAR_TIMER_NEXT = 6, i.e. 10 Hz), so the bar's whole deficit is background
animation.  Half of that cost is the VM executing the loop and half is the
object-image redraw (objimg_draw_dirty profiles at 25.7% with the animations
live and 3.0% without), and only throttling the SCRIPT removes both.

**The +36%/+8% gap is the thing to understand before extending this.**  The
rule works; in normal play its gain is largely eaten because LS_210 keeps
spawning FINITE animations (207/208/209/211) that fill the time it frees.
Getting the rest of the 3x means reducing the NUMBER of concurrent
animations, not their frame rate — which is a curation decision about which
background animations the game can do without, not a converter rule.

WHAT IT DOES
------------
Rewrites `break_here` to `delay(N)` inside loops that do nothing but draw.
The delay is in the original engine's 1/60 s ticks and the VM decrements it by
`min(frames_elapsed, VAR_TIMER_NEXT)` per pass, so N = 12 is ~0.2 s between
frames, which is 2-3 passes at the rates SCUMM64 actually achieves.  The animation
gets slower; everything else gets faster.

ONLY ENDLESS LOOPS - THIS IS NOT A STYLE CHOICE, IT WAS MEASURED
----------------------------------------------------------------
The first version throttled every draw-only loop and made the bar SLOWER
(5.14 -> 4.2 fps).  A finite animation - one that cycles N frames and stops,
started on a schedule by a controller script - does the same N drawObjects
either way; delaying it only makes each instance live three times longer, so
three times as many overlap.  The slot table showed it outright: 208 and 209
each present TWICE, plus 207/210/211, where before there had been one or two.
Arrival rate unchanged, service time tripled, queue three times as deep.

Only a loop the script never leaves is pure decoration running forever, and
only there does dividing the rate divide the work.  So a break_here qualifies
only if one of its enclosing loops closes with an UNCONDITIONAL backward jump
- SCUMM's idiom for a permanent background animation.  In the bar that is
LS_206 (the pirates at the table) and nothing else.

DENY BY DEFAULT
---------------
A false positive here would delay a loop that carries game logic, so a loop
qualifies only if EVERY instruction in it is on the allow-list below, every
variable it writes is a LOCAL, and it contains at least one draw_object.  A
break_here is only rewritten when EVERY loop enclosing it qualifies - an
animation loop nested inside a logic loop is left alone.

Reads of globals are not allowed either, even though they would usually be
harmless: `while Var[x] { draw; breakHere }` would just notice the flag up to
0.2 s late.  They are excluded to keep the first version's rule one sentence
long.  Relax it with evidence, not with reasoning.

Per-script overrides live in the game's patches.json under
"anim_throttle" - see throttle_for().
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

# Instruction types allowed inside a pure animation loop.  Everything else
# disqualifies the loop.  Deliberately short: this list is the safety argument.
SAFE_TYPES = {
    'draw_object',      # the whole point
    'break_here',       # what we rewrite
    'move',             # Local[n] = <expr>
    'expression',       # Local[n] = arithmetic
    'increment', 'decrement',
    'jump',
    'cond_lt', 'cond_gt', 'cond_le', 'cond_ge',
    'cond_eq', 'cond_ne', 'cond_zero', 'cond_not_zero',
    'stop',             # a loop can contain the script's own tail
}

# Types that write a variable, and the key holding the destination.
WRITE_KEYS = {'move': 'result', 'expression': 'result',
              'increment': 'var', 'decrement': 'var'}


def _is_local(ref):
    return isinstance(ref, dict) and ref.get('type') == 'local'


def _operands_are_local_or_literal(inst):
    """Every value the instruction reads must be a local or a literal.

    Catches the case that matters: a loop whose condition or arithmetic pulls
    in a global, an actor query (get_actor_x &c. arrive as expression ops) or
    an object state.  Those are logic, not decoration.
    """
    def ok(ref):
        if not isinstance(ref, dict):
            return True
        t = ref.get('type')
        if t in ('literal', 'local'):
            return True
        return False

    for key in ('value', 'var', 'obj', 'x', 'y', 'result'):
        if key in inst and not ok(inst[key]):
            return False
    for op in inst.get('ops') or ():
        if isinstance(op, dict):
            if not ok(op.get('val')):
                return False
            # A nested call/query inside an expression is not arithmetic.
            if op.get('op') not in (None, 'load', 'add', 'sub', 'mul', 'div',
                                    'push', 'pop'):
                return False
    return True


def _loop_is_pure(body):
    saw_draw = saw_yield = False
    for inst in body:
        t = inst.get('type')
        if t not in SAFE_TYPES:
            return False
        if t in WRITE_KEYS and not _is_local(inst.get(WRITE_KEYS[t])):
            return False
        if not _operands_are_local_or_literal(inst):
            return False
        if t == 'draw_object':
            saw_draw = True
        elif t == 'break_here':
            saw_yield = True
    return saw_draw and saw_yield


def find_animation_yields(insts):
    """Offsets of every `break_here` that sits in a pure animation loop.

    Also returns the qualifying loops, for the build report: callers print them
    so that what got throttled is visible at build time rather than discovered
    by playing.
    """
    by_offset = {inst['offset']: i for i, inst in enumerate(insts)}
    loops = []                     # (start_idx, end_idx, pure)
    for i, inst in enumerate(insts):
        tgt = inst.get('target')
        if not isinstance(tgt, int) or tgt not in by_offset:
            continue
        start = by_offset[tgt]
        if start > i:
            continue               # forward branch: not a loop
        loops.append((start, i, _loop_is_pure(insts[start:i + 1]),
                      inst.get('type') == 'jump'))

    marked, kept_loops = {}, []
    for i, inst in enumerate(insts):
        if inst.get('type') != 'break_here':
            continue
        enclosing = [lp for lp in loops if lp[0] <= i <= lp[1]]
        # Every enclosing loop must be draw-only, and at least one of them must
        # be ENDLESS (closed by an unconditional backward jump).  See the
        # module docstring: throttling a finite animation is measurably a loss.
        if enclosing and all(lp[2] for lp in enclosing) \
                and any(lp[3] for lp in enclosing):
            marked[inst['offset']] = enclosing
            for lp in enclosing:
                if lp not in kept_loops:
                    kept_loops.append(lp)
    return marked, kept_loops


def config():
    """The active game's `anim_throttle` section (required, may be empty)."""
    from scumm2mi64 import game_config as _gc
    return _gc.section('anim_throttle')


def ticks_for(room, script_stem):
    """Delay ticks to use for this script, or 0 to leave it alone.

    Ticks are the original engine's `decreaseScriptDelay` units, which the VM
    subtracts `min(frames_elapsed, VAR_TIMER_NEXT)` (= 6 in MI1) of per pass.
    So 18 ticks is ~0.3 s, i.e. the loop draws every 3rd pass at the rates
    SCUMM64 reaches, and self-corrects if the frame rate changes - the animation
    is pinned to wall-clock time rather than to the loop rate, which is the
    whole point.
    """
    cfg = config()
    if not cfg.get('enabled', True):
        return 0
    key = f'{int(room):03d}/{script_stem}'
    if key in (cfg.get('exclude') or []):
        return 0
    return int((cfg.get('ticks') or {}).get(key, cfg.get('default_ticks', 0)))


def spawn_scale_for(room, script_stem):
    """Multiplier for this script's own `delay` — the ANIMATION CONTROLLER dial.

    Separate from the breakHere throttle and aimed at a different cost.  A
    controller like room 28's LS_210 loops `pick an object; startScript(208/209
    recursive); delay(rand()+24)`, i.e. it spawns a FINITE animation every 4-7
    passes and never waits for one to finish.  Pacing the animations it spawns
    therefore buys nothing - each one just lives longer and more of them
    overlap (see the module docstring).  The only quantity that changes the
    work per pass is how OFTEN one is started, which is this delay.

    Returns 1 (unscaled) unless the game's patches.json lists the script under
    `anim_throttle.spawn_delay_scale`, keyed "<3-digit room>/<stem>".
    """
    cfg = config()
    if not cfg.get('enabled', True):
        return 1
    key = f'{int(room):03d}/{script_stem}'
    n = int((cfg.get('spawn_delay_scale') or {}).get(key, 1))
    if n < 1 or n > 32:
        raise SystemExit(f'anim_throttle: spawn_delay_scale for {key} must be '
                         f'1..32 (got {n}) — see emit_scale_on_stack()')
    return n


def _factor_le4(n):
    """n as a product of factors in 2..4, largest first. 1 -> []."""
    out = []
    while n > 1:
        for f in (4, 3, 2):
            if n % f == 0:
                out.append(f)
                n //= f
                break
        else:
            # n is a prime > 4 (5, 7, 11...): peel a 2 and carry the remainder
            # as +1 at the end via an extra doubling round.  Callers only ever
            # pass small tuning values, so refuse rather than approximate.
            raise SystemExit(f'anim_throttle: spawn_delay_scale {n} has a '
                             f'prime factor > 4; use a product of 2s/3s/4s '
                             f'(2,3,4,6,8,9,12,16,18,24,27,32)')
    return out


def emit_scale_on_stack(conv, n, op_dup, op_add):
    """Multiply the top of the eval stack by n, in 16 bits.

    Written when OP_MUL was an 8-bit multiply with the high byte forced to 0
    (a delay of 150 x 2 came out as 44).  OP_MUL is int16 since 2026-10-02;
    DUP/ADD stays because it is exact and avoids the 16-step multiply loop.

    f-1 DUPs cost f entries of EVAL-STACK DEPTH, and a slot's eval stack is 8
    entries (16 B of the 128-byte save area, vm_slot_helpers.s) — which is why
    this used to cap n at 4.  Factoring lifts that: x8 is emitted as x4 then
    x2, never 8 copies at once, so depth never exceeds 4 whatever n is.  The
    cost is bytes, not stack: sum(f-1) DUP+ADD pairs, e.g. 6 for x8, 9 for
    x16.
    """
    for f in _factor_le4(n):
        for _ in range(f - 1):
            conv.emit(op_dup)
        for _ in range(f - 1):
            conv.emit(op_add)
