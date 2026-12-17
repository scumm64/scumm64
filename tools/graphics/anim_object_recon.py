#!/usr/bin/env python3
"""Object-animation recon: which setState/drawObject-driven AMBIENT object
animations exist in the shipped rooms, and what would it cost to run them?

Feeds the animation catalog (its "object setState loops" mining source).
Read-only analysis.

What it finds, per room, by walking the CONVERTED bytecode in
data/rooms/*/scripts.json with scumm2mi64.util.iter_ops (the same corpus
rule as tools/build/objimg_hide_mine.py — the IR tree is incomplete: OC scripts
have no IR):

  * anim LOOPS — a backward branch whose body contains at least one pacing
    op (DELAY, DELAY_VAR or YIELD) and at least one draw event (SETSTATE,
    SETSTATE_VAR or DRAW_OBJECT). Corpus shapes, all decoded back to the
    frame-object set:
      - literal frame walk: setState A,1 / delay / setState B,1 / ... / jmp
      - rand-pick (bar fireplace r28 LS_200):
        RAND n / LDI m / MOD / LDI base / ADD / SETSTATE_VAR s — one random
        frame of objs base..base+m-1 per tick. base may be LDL Local[0]
        (= the start arg staged into G20 at the CALL site — jail LS_207),
        making the script MULTI-INSTANCE: the same LS is started with
        several bases (jail 424/427/430). NOTE the converter emits
        STOP_SCRIPT n before every CALL/CALL_BG, so concurrent instances
        collapse to the LAST start — flagged in the report.
      - counter walk: LDI base / STL Lx; LDL Lx / SETSTATE_VAR / inc /
        cmp LDI limit / JZ back — frames base..limit (kitchen 898-900,
        underwater 587-591). Arg-based variant: limit = arg + k
        (hellcliff LS_203, 4 instances x 3 frames). Decoded heuristically:
        two id-like LDI constants a<b (both present in the room's objimg
        sidecar, b-a <= 64) + an increment in the body -> range a..b.
  * one-shot SEQUENCES — >= 2 draw events + >= 1 DELAY in a span, outside
    any backward-branch body (cutscene-style state sequences).
  * plain switches (setStates with no pacing — doors, pickups) are counted
    but not listed; they are state plumbing, not animation.

For every frame object it cross-references the room's .objimg sidecar
(SCUMM ids, translated through the converter's id map like
build_crt.objimg_runtime_id_map): does an image blob exist, how many changed
cells, how many bytes. An EMPTY diff (changed_count 0) usually means the
pose is baked into the room view — 1/3 of the bar fire's draws are no-ops
for exactly this reason (see the plan doc's curation bookmark). A MISSING
blob is a bake gap Phase 2 must fill.

It also answers "does this animation actually run?": the start graph
(OP_CALL / OP_CALL_BG / OP_CHAIN_LOCAL edges between spans) is walked from
EN; global scripts are mined too (IR call_script with a literal id >= 200
targets the current room's LS table — LS numbers are per-room, so a global
starter names a *number*, not a specific room's script). A loop that is
neither entry-reachable nor globally started needs its starter wired (or
is verb/cutscene-triggered by design — OC spans are reported as such).

Usage:  python3 tools/graphics/anim_object_recon.py [--verbose] [--json]
Import: mine_rooms() -> {room_dir_name: RoomRecon}
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import glob
import json
import os
import re
import struct
import sys

_TOOLS = str(TOOLS)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
from scumm2mi64.util import iter_ops                       # noqa: E402
from scumm2mi64.opcodes import (                            # noqa: E402
    OP_SETSTATE, OP_SETSTATE_VAR, OP_DRAW_OBJECT, OP_DELAY, OP_DELAY_VAR,
    OP_JMP, OP_JZ, OP_JNZ, OP_CALL, OP_CALL_BG, OP_CALL_REC, OP_CALL_BG_REC,
    OP_CHAIN_LOCAL, OP_START_SCRIPT_V, OP_RAND, OP_RAND_V, OP_YIELD, OP_LDI,
    OP_MOD, OP_ADD, OP_STG)

_ROOT = os.path.dirname(_TOOLS)


# ---------------------------------------------------------------- sidecar --
def _parse_objimg_sidecar(data):
    """Minimal copy of build_crt.parse_objimg_sidecar (canonical; format in
    docs/room_bundles.md): 'OB' room u8 count u8 | count x (obj u16 off u16)
    -- or 'OL' with a u32 off (6 B entries) when the blob area > 64 KB --
    | blobs. Blob = col0,row0,cols,rows | changed_count u16 | cc x cell(22B).
    Sidecars on disk always carry full 22 B cells (the v2 strip is pack-time
    only)."""
    assert data[:2] in (b'OB', b'OL'), "bad .objimg magic"
    fmt, esz = ('<HI', 6) if data[:2] == b'OL' else ('<HH', 4)
    count = data[3]
    idx = 4
    entries = []
    for _ in range(count):
        oid, boff = struct.unpack_from(fmt, data, idx)
        idx += esz
        entries.append((oid, boff))
    base = idx
    blobs = []
    for i, (oid, boff) in enumerate(entries):
        nxt = entries[i + 1][1] if i + 1 < len(entries) else (len(data) - base)
        blobs.append((oid, data[base + boff:base + nxt]))
    return blobs


def _load_id_map():
    from objimg_hide_mine import _load_id_map as load
    from game_paths import GamePaths
    return load(str(GamePaths().object_defs))


# ------------------------------------------------------------------ spans --
def _spans(sj, bc_len):
    """[(start, end, name)] for every script span of a scripts.json blob."""
    starts = [(sj.get('entry_script', 0), 'EN')]
    if sj.get('exit_script') is not None:
        starts.append((sj['exit_script'], 'EX'))
    for e in sj.get('local_scripts', []):
        starts.append((e['offset'], f"LS_{e['script_num']}"))
    for e in sj.get('object_scripts', []):
        starts.append((e['offset'], f"OC_{e['obj_id']}v{e['verb']}"))
    starts.sort()
    out = []
    for i, (off, name) in enumerate(starts):
        end = starts[i + 1][0] if i + 1 < len(starts) else bc_len
        out.append((off, end, name))
    return out


class Anim:
    """One detected animation (loop or one-shot sequence) in one span."""
    def __init__(self, span, kind):
        self.span = span              # script span name (LS_xxx / EN / OC_..)
        self.kind = kind              # 'loop' | 'oneshot'
        self.body = None              # (start_off, end_off)
        self.objs = {}                # obj_id -> set of states set on it
        self.inferred_objs = {}       # rand-idiom objs: obj_id -> set(states)
        self.draw_objs = {}           # obj_id -> count of DRAW_OBJECT events
        self.delays = []              # literal DELAY tick values, in order
        self.var_delays = 0           # OP_DELAY_VAR count (runtime-computed)
        self.yields = 0               # YIELD count (per-tick pacing)
        self.randomized = False       # RAND inside the body
        self.setstate_var = 0         # dynamic setStates in the body
        self.undecoded_var = 0        # ... no decoder recovered their objs
        self.started_from = []        # parent spans that start this span
        self.global_starters = []     # SC_xxx that call_script this LS number
        self.entry_reachable = False  # reachable from EN via the start graph
        self.instance_args = []       # start args staged at CALL sites (G20);
                                      # >1 distinct non-zero = multi-instance
        self.recursive_starts = False  # started via OP_CALL_REC/_BG_REC —
                                       # instances COEXIST (SCUMM recursive
                                       # bit honored); plain CALL starts are
                                       # STOP_SCRIPT-prefixed (last wins)

    def visible_objs(self):
        return sorted(set(self.objs) | set(self.inferred_objs)
                      | set(self.draw_objs))

    def states_of(self, obj):
        return sorted(set(self.objs.get(obj, ()))
                      | set(self.inferred_objs.get(obj, ())))


class RoomRecon:
    def __init__(self, room_dir, room_id):
        self.room_dir = room_dir
        self.room_id = room_id        # scumm room id from the dir name
        self.anims = []               # [Anim]
        self.switch_setstates = 0     # setStates outside any animation
        self.images = {}              # runtime obj_id -> (cells, blob_bytes)

    def img_status(self, obj_id):
        """('ok'|'empty'|'missing', cells, bytes) for a frame object."""
        if obj_id not in self.images:
            return ('missing', 0, 0)
        cells, size = self.images[obj_id]
        return ('empty', cells, size) if cells == 0 else ('ok', cells, size)


# --------------------------------------------------------- global starters --
def mine_global_starters(ir_global=None):
    """LS number -> [SC_xxx names] for every literal startScript /
    chainScript(id >= 200) in the global scripts. LS ids are per-room, so a
    hit names a number valid in whatever room is current.

    Read through the dialect reader for every game (plan_vanilla_and_recipes
    M2).  MI1's frozen descumm IR is read only when `ir_global`
    is passed or SCUMM64_ANIM_RECON_IR=1 (for comparison): it dropped the
    script operand of 71 of its 372 call_script ops."""
    if ir_global is None and os.environ.get('SCUMM64_ANIM_RECON_IR', os.environ.get('MI64_ANIM_RECON_IR')) != '1':
        return _mine_global_starters_reader()
    from game_paths import GamePaths
    ir_global = ir_global or str(GamePaths().ir_dir / 'global')
    starters = {}

    def walk(o, tag):
        if isinstance(o, dict):
            if o.get('op') == 'call_script':
                s = o.get('script')
                if (isinstance(s, dict) and s.get('type') == 'literal'
                        and isinstance(s.get('value'), int)
                        and s['value'] >= 200):
                    starters.setdefault(s['value'], set()).add(tag)
            for v in o.values():
                walk(v, tag)
        elif isinstance(o, list):
            for v in o:
                walk(v, tag)

    for f in sorted(glob.glob(os.path.join(ir_global, '*.json'))):
        try:
            walk(json.load(open(f)), os.path.basename(f)[:-5])
        except Exception:
            continue
    return {k: sorted(v) for k, v in starters.items()}


def _mine_global_starters_reader():
    """mine_global_starters on the decoded SC_*.dmp bytecode."""
    from scumm_reader import iter_all_scripts
    starters = {}
    for kind, key, insts in iter_all_scripts():
        if kind != 'SC':
            break                       # iter_all_scripts yields SC first
        tag = f'SC_{key[0]:03d}'
        for ins in insts:
            if ins.get('type') not in ('start_script', 'chain_script'):
                continue
            s = ins.get('script')
            if (isinstance(s, dict) and s.get('type') == 'literal'
                    and isinstance(s.get('value'), int) and s['value'] >= 200):
                starters.setdefault(s['value'], set()).add(tag)
    return {k: sorted(v) for k, v in starters.items()}


# ------------------------------------------------------------------ miner --
def _decode_rand_pick(ev, k):
    """Decode the rand-pick idiom ending at the SETSTATE_VAR at index k of
    the span event list: ... rand / ldi m / mod / [ldi base] / add ... setvar.
    Returns (base, count) with base an int (literal form) or the string
    'args' (base is Local[0] = the start arg — jail LS_207), else None.
    STL/LDL round-trips between add and setvar are tolerated (they produce
    no events)."""
    win = ev[max(0, k - 8):k]
    seq = [t for _, t, _ in win]
    vals = [p for _, t, p in win]

    def mod_m_before(j):
        """LDI m immediately before the nearest MOD at index < j (the
        rand%m half of the idiom; a dedup NE/JZ between MOD and the base
        ADD — meathook LS_206 — leaves extra events in between)."""
        for i in range(j - 1, 0, -1):
            if seq[i] == 'mod' and seq[i - 1] == 'ldi':
                return vals[i - 1]
        return None

    for j in range(len(seq) - 1, -1, -1):
        if seq[j] != 'add':
            continue
        m = mod_m_before(j)
        if isinstance(m, int) and 0 < m <= 64:
            # base must be an ext object id (>= 58): small LDIs before an
            # ADD are usually loop-counter/delay math, not a frame base
            # (circus_gr LS_200's `rand%3 * Var19` delay produced a
            # phantom base=1 without this floor)
            if (seq[j - 1] == 'ldi' and isinstance(vals[j - 1], int)
                    and vals[j - 1] >= 58):
                return vals[j - 1], m               # literal base
            if seq[j - 1] == 'mod':
                return 'args', m                    # base = start arg
        break
    return None


def _fallback_decode(a, ev, span_args, images):
    """Recover frame objects for an anim whose SETSTATE_VARs the rand-pick
    decoder missed, from the loop body's LDI constants (+ a short preamble
    window — counter inits like cu_brush's `LDI 607/STL` sit just before
    the back-edge target). Heuristics, in order:
      1. counter walk: >= 2 id-like LDIs (present in the room's objimg
         sidecar), max-min <= 20, an ADD in the window -> range min..max.
         (Cap tuned on the corpus: stans LS_205's sign windows span 17;
         bar LS_206's 2-D grid consts 335/370 span 35 and must NOT expand
         — the grid is hand-decoded in the recon doc.)
      2. arg-based walk (hellcliff LS_203): known start args + a small
         `LDI k/ADD` bound in the window -> union of arg..arg+k.
    Returns the states set on the anim's dyn setStates via a.inferred_objs;
    leaves a.undecoded_var alone on failure."""
    lo, hi = a.body
    idxs = [k for k, (off, _, _) in enumerate(ev) if lo <= off <= hi]
    if not idxs:
        return False
    k0 = max(0, min(idxs) - 8)
    window = ev[k0:max(idxs) + 1]
    states = {p & 0x0F for off, t, p in window
              if t == 'setvar' and lo <= off <= hi}
    ldis = [p for _, t, p in window if t == 'ldi']
    has_add = any(t == 'add' for _, t, _ in window)
    idlike = sorted({v for v in ldis if v in images and v >= 58})
    if has_add and len(idlike) >= 2 and idlike[-1] - idlike[0] <= 20:
        for o in range(idlike[0], idlike[-1] + 1):
            a.inferred_objs.setdefault(o, set()).update(states)
        return True
    args = [v for v in span_args if v]
    if has_add and args:
        # bound k: LDI k IMMEDIATELY before an ADD (loop-limit `arg + k`
        # setup) — a lone small LDI may be delay math (circus_gr's rand%3)
        small = [window[i][2] for i in range(len(window) - 1)
                 if window[i][1] == 'ldi' and window[i + 1][1] == 'add'
                 and isinstance(window[i][2], int) and 0 < window[i][2] <= 16]
        k = max(small) if small else 0
        for base in args:
            for o in range(base, base + k + 1):
                a.inferred_objs.setdefault(o, set()).update(states)
        return True
    return False


def _mine_room(scripts_path, id_map, global_starters):
    room_dir = os.path.basename(os.path.dirname(scripts_path))
    rm = re.search(r'room_(\d+)', room_dir)
    rr = RoomRecon(room_dir, int(rm.group(1)) if rm else -1)

    # objimg cross-reference first — image presence doubles as the
    # "id-like constant" filter in _fallback_decode
    objimg = glob.glob(os.path.join(os.path.dirname(scripts_path), '*.objimg'))
    if objimg:
        data = open(objimg[0], 'rb').read()
        if len(data) > 4:
            for oid, blob in _parse_objimg_sidecar(data):
                rid = id_map.get(oid, oid)
                (cc,) = struct.unpack_from('<H', blob, 4)
                rr.images[rid] = (cc & 0x7FFF, len(blob))

    sj = json.load(open(scripts_path))
    bc = sj.get('bytecode')
    if not bc:
        return rr
    coll = {int(k): v for k, v in (sj.get('_collision_sizes') or {}).items()}
    spans = _spans(sj, len(bc))

    def span_of(off):
        for s, e, name in spans:
            if s <= off < e:
                return name
        return '?'

    # one linear walk, events bucketed per span
    events = {name: [] for _, _, name in spans}   # (off, tag, payload)
    recursive_call_offs = set()   # offsets of OP_CALL_REC/OP_CALL_BG_REC
    for i, op in iter_ops(bc, coll):
        ev = events.setdefault(span_of(i), [])
        if op == OP_SETSTATE and i + 3 < len(bc):
            ev.append((i, 'set', (bc[i + 1] | (bc[i + 2] << 8), bc[i + 3])))
        elif op == OP_SETSTATE_VAR and i + 1 < len(bc):
            ev.append((i, 'setvar', bc[i + 1]))
        elif op == OP_DRAW_OBJECT and i + 5 < len(bc):
            ev.append((i, 'draw', (bc[i + 1] | (bc[i + 2] << 8),
                                   bc[i + 3] | (bc[i + 4] << 8), bc[i + 5])))
        elif op == OP_DELAY and i + 2 < len(bc):
            ev.append((i, 'delay', bc[i + 1] | (bc[i + 2] << 8)))
        elif op == OP_DELAY_VAR:
            ev.append((i, 'delayvar', None))
        elif op == OP_YIELD:
            ev.append((i, 'yield', None))
        elif op in (OP_JMP, OP_JZ, OP_JNZ) and i + 2 < len(bc):
            ev.append((i, 'br', (bc[i + 1] | (bc[i + 2] << 8),
                                 op != OP_JMP)))    # (target, conditional)
        elif (op in (OP_CALL, OP_CALL_BG, OP_CALL_REC, OP_CALL_BG_REC,
                     OP_CHAIN_LOCAL) and i + 2 < len(bc)):
            ev.append((i, 'call', bc[i + 1] | (bc[i + 2] << 8)))
            if op in (OP_CALL_REC, OP_CALL_BG_REC):
                recursive_call_offs.add(i)
        elif op == OP_START_SCRIPT_V:
            ev.append((i, 'callvar', None))
        elif op in (OP_RAND, OP_RAND_V):
            ev.append((i, 'rand', None))
        elif op == OP_LDI and i + 2 < len(bc):
            ev.append((i, 'ldi', bc[i + 1] | (bc[i + 2] << 8)))
        elif op == OP_MOD:
            ev.append((i, 'mod', None))
        elif op == OP_ADD:
            ev.append((i, 'add', None))
        elif op == OP_STG and i + 1 < len(bc) and bc[i + 1] == 20:
            ev.append((i, 'stg20', None))

    # start args: `LDI v / STG G20 / [STOP_SCRIPT] / CALL span` — the
    # converter's startScript(n, arg) staging (STOP_SCRIPT emits no event,
    # so the three events are adjacent)
    span_args = {}                                  # child span -> [args]
    span_recursive = {}                             # child span -> any REC start
    for name, ev in events.items():
        for k, (off, tag, payload) in enumerate(ev):
            if tag != 'call':
                continue
            child = span_of(payload)
            if child == '?':
                continue
            if off in recursive_call_offs:
                span_recursive[child] = True
            if (k >= 2 and ev[k - 1][1] == 'stg20'
                    and ev[k - 2][1] == 'ldi'):
                span_args.setdefault(child, []).append(ev[k - 2][2])

    # start graph: span -> spans it starts (call/chain target offset -> span)
    starts = {}                                     # parent -> set(child)
    for name, ev in events.items():
        for _, tag, payload in ev:
            if tag == 'call':
                child = span_of(payload)
                if child != '?':
                    starts.setdefault(name, set()).add(child)
    reachable = set()
    frontier = ['EN']
    while frontier:
        n = frontier.pop()
        if n in reachable:
            continue
        reachable.add(n)
        frontier.extend(starts.get(n, ()))

    def finish(a, name):
        a.started_from = sorted(p for p, cs in starts.items() if name in cs)
        m = re.match(r'LS_(\d+)$', name)
        if m:
            a.global_starters = global_starters.get(int(m.group(1)), [])
        a.entry_reachable = name in reachable
        a.instance_args = span_args.get(name, [])
        a.recursive_starts = span_recursive.get(name, False)
        rr.anims.append(a)

    # detect anims per span
    consumed_sets = set()                           # offsets inside an anim
    for _, _, name in spans:
        ev = events.get(name, [])
        # loop bodies: backward branches within the span, merged if overlapping
        bodies = []
        for off, tag, payload in ev:
            if tag == 'br' and payload[0] < off:
                bodies.append([payload[0], off, not payload[1]])
        bodies.sort()
        merged = []                   # [lo, hi, has_unconditional_backedge]
        for b in bodies:
            if merged and b[0] <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b[1])
                merged[-1][2] = merged[-1][2] or b[2]
            else:
                merged.append(b)

        def collect(a, picked):
            for k, (off, tag, payload) in enumerate(ev):
                if (off, tag) not in picked:
                    continue
                if tag == 'set':
                    obj, state = payload
                    a.objs.setdefault(obj, set()).add(state & 0x0F)
                    consumed_sets.add(off)
                elif tag == 'setvar':
                    a.setstate_var += 1
                    consumed_sets.add(off)
                    dec = _decode_rand_pick(ev, k)
                    if dec:
                        base, m = dec
                        bases = ([base] if isinstance(base, int) else
                                 [v for v in span_args.get(name, []) if v])
                        if not bases:
                            a.undecoded_var += 1
                        for b in bases:
                            for o in range(b, b + m):
                                a.inferred_objs.setdefault(o, set()).add(
                                    payload & 0x0F)
                    else:
                        a.undecoded_var += 1
                elif tag == 'draw':
                    a.draw_objs[payload[0]] = a.draw_objs.get(payload[0], 0) + 1
                elif tag == 'delay':
                    a.delays.append(payload)
                elif tag == 'delayvar':
                    a.var_delays += 1
                elif tag == 'yield':
                    a.yields += 1
                elif tag == 'rand':
                    a.randomized = True

        for lo, hi, uncond in merged:
            a = Anim(name, 'loop')
            a.body = (lo, hi)
            collect(a, {(off, tag) for off, tag, _ in ev if lo <= off <= hi})
            ndraw = (sum(len(s) for s in a.objs.values())
                     + sum(a.draw_objs.values()) + a.setstate_var)
            if ndraw >= 1 and (a.delays or a.var_delays or a.yields):
                if a.undecoded_var and _fallback_decode(
                        a, ev, span_args.get(name, []), rr.images):
                    a.undecoded_var = 0
                # yield-paced literal-setState body held only by CONDITIONAL
                # back-edges = a wait/poll loop interleaved with scene-state
                # setStates (fortune LS_200's walkbox poll), not an animation
                if (not uncond and not a.delays and not a.var_delays
                        and not a.randomized and not a.setstate_var):
                    a.kind = 'poll'
                finish(a, name)

        # one-shot sequence: draw events + delays outside any loop body
        rest = [e for e in ev
                if not any(lo <= e[0] <= hi for lo, hi, _ in merged)]
        nset = sum(1 for _, t, _ in rest
                   if t in ('set', 'setvar', 'draw'))
        ndel = sum(1 for _, t, _ in rest if t in ('delay', 'delayvar'))
        if nset >= 2 and ndel >= 1:
            a = Anim(name, 'oneshot')
            offs = [e[0] for e in rest if e[1] in ('set', 'setvar', 'draw',
                                                   'delay', 'delayvar')]
            a.body = (min(offs), max(offs))
            collect(a, {(off, tag) for off, tag, _ in rest})
            finish(a, name)

    rr.switch_setstates = sum(
        1 for ev in events.values() for off, tag, _ in ev
        if tag == 'set' and off not in consumed_sets)
    return rr


def mine_rooms(rooms_glob=None):
    from game_paths import GamePaths
    rooms_glob = rooms_glob or os.path.join(
        str(GamePaths().rooms), '*', 'scripts.json')
    id_map = _load_id_map()
    global_starters = mine_global_starters()
    out = {}
    for f in sorted(glob.glob(rooms_glob)):
        try:
            rr = _mine_room(f, id_map, global_starters)
        except Exception as e:
            print(f"WARN: {f}: {e}", file=sys.stderr)
            continue
        out[rr.room_dir] = rr
    return out


# ----------------------------------------------------------------- report --
def _fmt_pacing(a):
    parts = []
    if a.delays:
        lo, hi = min(a.delays), max(a.delays)
        parts.append(f"{len(a.delays)}xdelay "
                     + (f"{lo}t" if lo == hi else f"{lo}-{hi}t"))
    if a.var_delays:
        parts.append(f"{a.var_delays}xdelay(var)")
    if a.yields:
        parts.append(f"{a.yields}xyield")
    if a.randomized:
        parts.append("rand")
    return ' '.join(parts) or 'no-pacing'


def _fmt_trigger(a):
    if a.entry_reachable:
        return 'ENTRY'
    if a.span.startswith('OC_'):
        return 'verb'
    bits = []
    if a.started_from:
        bits.append(f"local: {','.join(a.started_from)}")
    if a.global_starters:
        bits.append(f"global: {','.join(a.global_starters)}")
    return '; '.join(bits) if bits else 'NOT-STARTED'


def _anim_dict(a, rr):
    return {
        'span': a.span, 'kind': a.kind,
        'objs': {str(o): sorted(s) for o, s in a.objs.items()},
        'inferred_objs': {str(o): sorted(s)
                          for o, s in a.inferred_objs.items()},
        'draw_objs': {str(o): c for o, c in a.draw_objs.items()},
        'delays': a.delays, 'var_delays': a.var_delays, 'yields': a.yields,
        'randomized': a.randomized, 'setstate_var': a.setstate_var,
        'undecoded_var': a.undecoded_var,
        'started_from': a.started_from,
        'global_starters': a.global_starters,
        'entry_reachable': a.entry_reachable,
        'instance_args': a.instance_args,
        'recursive_starts': a.recursive_starts,
        'images': {str(o): rr.img_status(o) for o in a.visible_objs()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--verbose', action='store_true',
                    help='also list one-shot sequences')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()

    rooms = mine_rooms()
    if args.json:
        print(json.dumps(
            {rd: {'room_id': rr.room_id, 'switches': rr.switch_setstates,
                  'anims': [_anim_dict(a, rr) for a in rr.anims]}
             for rd, rr in rooms.items()}, indent=1))
        return

    kinds = {'loop': 0, 'oneshot': 0, 'poll': 0}
    tot_missing = tot_cells = tot_bytes = 0
    for rd, rr in rooms.items():
        anims = rr.anims if args.verbose else [
            a for a in rr.anims if a.kind == 'loop']
        if not anims:
            continue
        print(f"\n== {rd} ==")
        for a in anims:
            kinds[a.kind] += 1
            nz_args = [v for v in a.instance_args if v]
            multi = ""
            if len(set(nz_args)) > 1:
                multi = (f"  args={nz_args} MULTI-INSTANCE("
                         + ("concurrent, REC" if a.recursive_starts
                            else "last wins") + ")")
            print(f"  {a.span:<12} {a.kind:<7} [{_fmt_trigger(a)}]  "
                  f"{_fmt_pacing(a)}" + multi
                  + (f"  +{a.undecoded_var} undecoded dyn-setState"
                     if a.undecoded_var else ""))
            for o in a.visible_objs():
                st, cells, size = rr.img_status(o)
                states = a.states_of(o)
                desc = f"states {states}" if states else ""
                if o in a.inferred_objs:
                    desc += " (rand-pick)"
                if a.draw_objs.get(o):
                    desc += f" draw x{a.draw_objs[o]}"
                img = {'ok': f"img {cells} cells {size} B",
                       'empty': "img EMPTY diff (baked into view)",
                       'missing': "img MISSING (bake gap)"}[st]
                if st == 'missing':
                    tot_missing += 1
                else:
                    tot_cells += cells
                    tot_bytes += size
                print(f"      obj {o:<5} {desc:<28} {img}")
    print(f"\nTOTALS: {kinds['loop']} anim loops"
          + (f", {kinds['oneshot']} one-shot sequences, "
             f"{kinds['poll']} poll/scene-state loops" if args.verbose else "")
          + f"; frame-object images: {tot_cells} cells / {tot_bytes} B "
          f"already in sidecars; {tot_missing} missing (bake gaps)")


if __name__ == '__main__':
    main()
