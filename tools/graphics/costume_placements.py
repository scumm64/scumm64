#!/usr/bin/env python3
"""
Where does a costume actually appear, and where does the game put it?

Costing a figure as a planted bitmap needs a room and a position — but the
catalog's sprite rows come from a per-costume CSV and carry neither, so the
curation GUI had nothing to default to (and defaulted to "room 0").  Both
facts are in the data already; this mines them.

Two sources, best first:

  actor_config.json  — the curated per-room actor table.  For `role: bitmap`
                       actors it carries the exact x/y/anim the pipeline bakes
                       at, which is the authoritative answer.  Covers ~41 of
                       the 114 costumes.
  the scripts        — global + room scripts (_corpus).  Walking each script in order
                       and tracking `actor_ops {Costume: N}` -> actor, then
                       `put_actor {x,y}` / `put_actor_room {room}` for that
                       actor, recovers the SCRIPTED placements for the rest.

The script positions are what SCUMM itself uses (BM pixels in the room's own
320-wide space), so they drop straight into gen_actor_patches --x/--y.

The ego is dressed in one script and positioned in another more often than
any NPC: a cutscene ends with `putActorInRoom(ego, R); putActor(ego, x, y);
loadRoom(R)` and R's entry script, seeing the bit the cutscene set, dresses
him in the cutscene costume (SC_104 lands Guybrush at (344, 105) on the beach
and room 20's EN puts him in CO_072, face down in the sand).  Those ARRIVALS
(_ego_arrivals) fill the position of an ego costume row whose own script has
none, when the room has a single arrival spot or when the bit the dressing
script tests is one an arrival script sets.  Without it the GUI planted the
sand pose at its (160, 130) fallback, in the water.

CLI:
    python3 tools/graphics/costume_placements.py --costume 48
    python3 tools/graphics/costume_placements.py --all --json -
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import subprocess
import re
import os
import sys
from collections import defaultdict
from pathlib import Path

_TOOLS = TOOLS
for _p in (_TOOLS, _TOOLS / 'convert/re'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from game_paths import GamePaths, add_game_arg          # noqa: E402

_CACHE = {}


# ------------------------------------------------------------ script corpus --
# Every miner below walks the game's GLOBAL and ROOM (EN/EX/LS) scripts as a
# list of instructions in one schema: the descumm-text IR's (op names
# put_actor_room / animate / walk_to / jump_unless ..., named globals as
# {'name': 'VAR_EGO'}).  The instructions come from the original bytecode
# through the dialect reader for every game (plan_vanilla_and_recipes.md M2),
# translated into that schema by _ir_shape.  MI1's frozen IR
# snapshot (data/<game>/ir/{global,rooms}) is read only with
# SCUMM64_COSTUME_PLACEMENTS_IR=1, for comparison: it dropped the operands of
# every variable-operand op (putActor(a, Var, Var), animateCostume(a, Var),
# loadRoom(Var), startScript(Var / background ...)).
#
# Object verb scripts (OC) are not in the corpus: the IR never had them, and
# the one miner that needs them (_oc_starters) reads them itself.

class _Script:
    """One script of the corpus: folder ('global' or 'LF_nnn'), stem
    ('SC_001', 'EN', 'LS_200'), instructions in the IR schema."""
    __slots__ = ('folder', 'stem', 'insts', 'base', 'raw')

    def __init__(self, folder, stem, insts, base, raw=None):
        self.folder, self.stem, self.insts, self.base = folder, stem, insts, base
        self.raw = insts if raw is None else raw    # before _unroll_dressing_loops

    def as_written(self):
        return _Script(self.folder, self.stem, self.raw, self.base)

    @property
    def where(self):
        """'global/SC_001' or 'rooms/LF_016/LS_200' (the IR's relative path)."""
        return (f'global/{self.stem}' if self.folder == 'global'
                else f'rooms/{self.folder}/{self.stem}')


def _use_ir():
    return os.environ.get('SCUMM64_COSTUME_PLACEMENTS_IR', os.environ.get('MI64_COSTUME_PLACEMENTS_IR')) == '1'


def _node(n):
    """A reader operand in the IR's node shape (named globals by name)."""
    if not isinstance(n, dict):
        return n
    if n.get('type') == 'global' and isinstance(n.get('id'), int):
        from scumm_disasm import VAR_NAMES
        name = VAR_NAMES.get(n['id'])
        if name is not None:
            return {'type': 'global', 'name': name}
    return n


def _coord(n):
    """A coordinate operand: a literal word is signed (ScummVM reads putActor /
    walkActorTo x,y with getVarOrDirectWord, an int16) -- room 83's Stan walks
    to x=-25, which the reader returns as 65511."""
    if isinstance(n, dict) and n.get('type') == 'literal' \
            and isinstance(n.get('value'), int) and n['value'] >= 0x8000:
        return {'type': 'literal', 'value': n['value'] - 0x10000}
    return _node(n)


def _node_text(n):
    """descumm's spelling of an operand: Var[241], Local[0], Bit[12], 7."""
    if not isinstance(n, dict):
        return str(n)
    t = n.get('type')
    if t == 'literal':
        return str(n.get('value'))
    if t == 'global':
        from scumm_disasm import VAR_NAMES
        return VAR_NAMES.get(n.get('id'), f"Var[{n.get('id')}]")
    if t == 'local':
        return f"Local[{n.get('id')}]"
    if t == 'bit':
        return f"Bit[{n.get('id')}]"
    return 'a computed value'


_COND_OPS = {'cond_eq': 'eq', 'cond_ne': 'ne', 'cond_lt': 'lt',
             'cond_le': 'le', 'cond_gt': 'gt', 'cond_ge': 'ge'}


def _ir_shape(insts):
    """Reader instructions -> the IR schema this module mines (only the ops
    it reads; the rest are dropped)."""
    out = []
    for x in insts:
        t = x.get('type')
        if t == 'actor_ops':
            ops = []
            for sub in x.get('ops') or []:
                sb = sub.get('sub', -1) & 0x1F
                if sb == 0x01:                   # SO_COSTUME
                    v = sub.get('val')
                    ops.append({'Costume': (str(v['value'])
                                            if v.get('type') == 'literal'
                                            else _node_text(v))})
                elif sb == 0x09:                 # SO_ELEVATION
                    v = _coord(sub.get('val') or {})   # an int16, as putActor's
                    ops.append({'Elevation': (str(v['value'])
                                              if v.get('type') == 'literal'
                                              else _node_text(v))})
                elif sb == 0x05:                 # SO_TALK_ANIMATION
                    ops.append({'TalkAnimNr': f"{_node_text(sub.get('a1'))},"
                                              f"{_node_text(sub.get('a2'))}"})
                elif sb == 0x0D:                 # SO_ACTOR_NAME (descumm quotes it)
                    ops.append({'Name': '"' + str(sub.get('name', '')) + '"'})
                elif sb == 0x11:                 # SO_ACTOR_SCALE (v4: one operand)
                    ops.append({'Scale': ','.join(
                        _node_text(sub[k]) for k in ('a1', 'a2') if k in sub)})
            out.append({'op': 'actor_ops', 'actor': _node(x.get('actor')),
                        'ops': ops})
        elif t == 'put_actor_in_room':
            out.append({'op': 'put_actor_room', 'actor': _node(x.get('actor')),
                        'room': _node(x.get('room'))})
        elif t in ('put_actor', 'walk_actor_to'):
            out.append({'op': 'put_actor' if t == 'put_actor' else 'walk_to',
                        'actor': _node(x.get('actor')),
                        'x': _coord(x.get('x')), 'y': _coord(x.get('y'))})
        elif t == 'put_actor_at_object':
            out.append({'op': 'put_actor_at_object',
                        'actor': _node(x.get('actor')), 'obj': _node(x.get('obj'))})
        elif t == 'load_room':
            out.append({'op': 'load_room', 'room': _node(x.get('room'))})
        elif t == 'set_var_range':
            # setVarRange(Local[n], k, [..]): a script's table of spots
            r = x.get('result') or {}
            if r.get('type') == 'local' and all(isinstance(v, int)
                                                for v in x.get('values') or []):
                out.append({'op': 'local_array', 'base': r.get('id'),
                            'values': list(x.get('values') or [])})
        elif t == 'move':
            r = x.get('result') or {}
            v = x.get('value') or {}
            if (r.get('type') == 'local' and v.get('type') == 'indexed'
                    and isinstance(v.get('base'), int) and v['base'] & 0x4000):
                # Local[a] = Local[base + i]: a pick from a local table
                out.append({'op': 'pick_local', 'local': r.get('id'),
                            'base': v['base'] & 0x0FFF})
            if r.get('type') == 'bit':
                out.append({'op': 'set_bit', 'bit': r,
                            'value': _node(x.get('value'))})
            else:
                out.append({'op': 'set_var', 'var': _node(r),
                            'value': _node(x.get('value'))})
        elif t == 'cond_not_zero':
            # `if (V)`: the IR's jump_unless with the bare variable as cond
            out.append({'op': 'jump_unless', 'cond': _node(x.get('var'))})
        elif t in _COND_OPS:
            out.append({'op': 'jump_unless',
                        'cond': {'type': 'expr', 'op': _COND_OPS[t],
                                 'left': _node(x.get('var')),
                                 'right': _node(x.get('value'))}})
        elif t in ('start_script', 'chain_script'):
            out.append({'op': 'call_script', 'script': _node(x.get('script'))})
        elif t == 'animate_actor':
            out.append({'op': 'animate', 'actor': _node(x.get('actor')),
                        'anim': _node(x.get('anim'))})
        elif t == 'print':
            out.append({'op': 'print', 'actor': _node(x.get('actor'))})
        elif t == 'set_class':
            # the IR keeps literal class bytes only
            out.append({'op': 'set_class', 'obj': _node(x.get('obj')),
                        'classes': [c['value'] for c in x.get('classes') or []
                                    if isinstance(c, dict)
                                    and c.get('type') == 'literal']})
    return out


def _same_var(a, b):
    return (isinstance(a, dict) and isinstance(b, dict) and a.get('type') == b.get('type')
            and a.get('type') in ('local', 'global') and a.get('id') == b.get('id'))


def _subst(node, var, value):
    """`node` with every operand that is `var` replaced by the literal."""
    if _same_var(node, var):
        return {'type': 'literal', 'value': value}
    if isinstance(node, dict):
        return {k: _subst(v, var, value) for k, v in node.items()}
    if isinstance(node, list):
        return [_subst(v, var, value) for v in node]
    return node


def _unroll_dressing_loops(insts):
    """Counted loops that DRESS actors, unrolled:

        L = 2;  do { actorOps(L, [Costume(12)]) ... ; L++ } while (L <= 4)

    Loom room 5's entry script dresses its three fires this way; the actor
    operand is a variable, so every miner skipped it and the curator found
    nobody wearing CO_012.  Only a loop of exactly this shape is touched: a
    literal start right before the body, the increment right before the
    backward test, no other write to the variable, no other jump, and an
    actorOps of the variable that sets a literal costume; at most 16 turns."""
    at = {x['offset']: k for k, x in enumerate(insts)}
    out, done = [], 0
    for j, x in enumerate(insts):
        var, bound = x.get('var'), x.get('value')
        s = at.get(x.get('target'))
        turn = {0x44: 0, 0x38: 1, 0x48: 1}.get((x.get('opcode') or 0) & 0x7F)
        # 0x44 jumps back while var <= N, 0x38 while var < N, 0x48 while var != N
        if (turn is None or s is None or not (done < s < j - 1)
                or not isinstance(bound, dict) or bound.get('type') != 'literal'):
            continue
        init, inc, body = insts[s - 1], insts[j - 1], insts[s:j - 1]
        if not (init.get('type') == 'move' and _same_var(init.get('result'), var)
                and (init.get('value') or {}).get('type') == 'literal'
                and inc.get('type') == 'increment' and _same_var(inc.get('var'), var)):
            continue
        # A forward jump that lands inside the body (an `if` around a palette
        # op: Loom room 24's LS_201 dresses actors 3..6 in CO_065 so) is fine;
        # any other jump is not.
        if any(('target' in b and not (b['offset'] < b['target']
                                       <= inc['offset']))
               or _same_var(b.get('result'), var)
               or (b.get('type') in ('increment', 'decrement')
                   and _same_var(b.get('var'), var)) for b in body):
            continue
        if not any(b.get('type') == 'actor_ops' and _same_var(b.get('actor'), var)
                   and any(o.get('sub', -1) & 0x1F == 1
                           and (o.get('val') or {}).get('type') == 'literal'
                           for o in b.get('ops') or []) for b in body):
            continue
        first, last = init['value']['value'], bound['value'] - turn
        if not 0 <= last - first < 16:
            continue
        out += insts[done:j - 1]        # the body as written stays too: it is
        for v in range(first, last + 1):
            out += [_subst(b, var, v) for b in body]
        done = j - 1                    # what _scan_unbound files by room
    return out + insts[done:]


_CORPUS_CACHE = {}


def _corpus(gp):
    """[_Script] — global scripts (folder 'global', by stem), then each room's
    scripts (folder 'LF_nnn', by stem), one copy each."""
    key = (str(gp.base), _use_ir())
    if key in _CORPUS_CACHE:
        return _CORPUS_CACHE[key]
    out = []
    if _use_ir():
        gdir, root = gp.ir_dir / 'global', gp.ir_dir / 'rooms'
        files = [('global', f) for f in sorted(gdir.glob('*.json'))] \
            if gdir.is_dir() else []
        if root.is_dir():
            files += [(lf.name, f) for lf in sorted(root.iterdir()) if lf.is_dir()
                      for f in sorted(lf.glob('*.json'))]
        for folder, f in files:
            try:
                d = json.load(open(f))
            except Exception:
                continue
            if isinstance(d, dict):
                out.append(_Script(folder, f.stem,
                                   d.get('instructions') or [], gp.base))
        _CORPUS_CACHE[key] = out
        return out

    import contextlib
    import io
    from scumm_reader import make_reader, reachable
    from source_patches import dmp_bytes
    game = gp.game
    seen = {}
    for sc in sorted(gp.unpacked.glob('DISK*/LE/LF_*/SC_*.dmp')):
        seen.setdefault(('global', sc.stem), (sc, 6))
    for dmp in sorted(gp.unpacked.glob('DISK*/LE/LF_*/RO/scripts/*.dmp')):
        seen.setdefault((dmp.parts[-4], dmp.stem), (dmp, None))
    failures = []
    for (folder, stem), (path, hdr) in sorted(
            seen.items(), key=lambda kv: (kv[0][0] != 'global', kv[0])):
        data = dmp_bytes(path)
        if hdr is None:
            hdr = 6 if data[4:6] in (b'EN', b'EX') else 7
        if len(data) <= hdr:
            continue
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                insts = reachable(make_reader(data[hdr:], game).disasm_all())
        except Exception as exc:                 # noqa: BLE001
            failures.append(f'{path}: {exc!r}')
            continue
        out.append(_Script(folder, stem, _ir_shape(_unroll_dressing_loops(insts)),
                           gp.base, _ir_shape(insts)))
    if failures:
        print(f'costume_placements: {len(failures)} script(s) failed to '
              f'disassemble, their placements are MISSING: {failures[:5]}',
              file=sys.stderr)
    _CORPUS_CACHE[key] = out
    return out


def _gp_for_base(base):
    """The GamePaths whose data dir is `base` (the _Script.base back-link)."""
    return GamePaths(Path(base).name)


def script_corpus(gp):
    """Public: the global + room script corpus in the IR schema (see _corpus);
    shared with gen_actor_config.py.  Loops are NOT unrolled here: the actors a
    loop dresses would enter the generated actor_config of every game."""
    return [s.as_written() for s in _corpus(gp)]


def room_scripts(gp):
    """Public: [(room, folder, [_Script])] (see _room_folders), loops as written."""
    return [(r, f, [s.as_written() for s in ss]) for r, f, ss in _room_folders(gp)]


def _globals(gp):
    return [s for s in _corpus(gp) if s.folder == 'global']


def _room_folders(gp):
    """[(room, folder, [_Script])] in folder order."""
    by = defaultdict(list)
    for s in _corpus(gp):
        if s.folder != 'global':
            by[s.folder].append(s)
    out = []
    for folder in sorted(by):
        try:
            room = int(folder.split('_')[1])
        except (IndexError, ValueError):
            continue
        out.append((room, folder, by[folder]))
    return out


def _lit(node):
    """A literal operand's value, or None when the script computes it."""
    if isinstance(node, dict) and node.get('type') == 'literal':
        return node.get('value')
    return None


def from_actor_config(gp):
    """costume -> [placement] from the curated actor table."""
    out = defaultdict(list)
    try:
        cfg = json.load(open(gp.actor_config))
    except Exception:
        return out
    for rid, rd in (cfg.get('rooms') or {}).items():
        for aid, a in (rd.get('actors') or {}).items():
            cos = a.get('costumes') or ([a['costume']] if a.get('costume') else [])
            for co in cos:
                out[int(co)].append({
                    'room': int(rid), 'actor': int(aid),
                    'x': a.get('x'), 'y': a.get('y'), 'anim': a.get('anim'),
                    'role': a.get('role'),
                    'source': 'actor_config',
                    'name': (a.get('name') or '').strip('"') or None,
                })
    return out


def _note_elevation(elev, a, sub):
    """Track actorOps Elevation(e) for actor `a` in `elev` (a literal; any
    other operand forgets it: the height is then unknown)."""
    if isinstance(sub, dict) and 'Elevation' in sub:
        try:
            elev[a] = int(sub['Elevation'])
        except (TypeError, ValueError):
            elev.pop(a, None)


def _lifted(y, a, elev):
    """A put's y as the figure is DRAWN: SCUMM draws an actor at
    _pos.y - _elevation (ScummVM Actor::drawActorCostume), and a planted
    entry's y is the drawn spot.  Loom room 9's LS_210 puts the rift (actor
    10, CO_054) at (160, 150) with Elevation(100): unlifted, a new planted
    draft took y 150, below the 144-px room, and the bake said "lands
    off-room"."""
    return y - elev.get(a, 0)


def _put_spot(path, ins, room):
    """(x, y) a put_actor / put_actor_at_object names, (None, None) when it is
    computed.  At an object = its walk-to spot (ScummVM getObjectXYPos, and
    what ls.py converts it to): Loom room 9 puts actor 11 (CO_049) at the
    distaff, object 271, at (224, 130)."""
    if ins['op'] == 'put_actor':
        return _lit(ins.get('x')), _lit(ins.get('y'))
    obj = _lit(ins.get('obj'))
    if obj is None or room is None:
        return None, None
    return _object_walk_spot(_gp_for_base(path.base), room, obj) or (None, None)


def _table_spots(ins, arrays, picks):
    """[(x, y)] when a put_actor's x and y are locals picked (same index)
    from two equal-length setVarRange tables, else None."""
    xn, yn = ins.get('x') or {}, ins.get('y') or {}
    if xn.get('type') != 'local' or yn.get('type') != 'local':
        return None
    bx, by = picks.get(xn.get('id')), picks.get(yn.get('id'))
    xs, ys = arrays.get(bx), arrays.get(by)
    if not xs or not ys or len(xs) != len(ys):
        return None
    return list(zip(xs, ys))


def _scan(path):
    """(actor->costumes, [(actor, x, y, room_override, script, worn)]) for one
    script; `worn` is the set of costumes this script dressed the actor in
    since it last put it anywhere — every branch of an if/else that dresses it
    two ways (room 11's LS_207: CO_112 or CO_108) — or None when it did not
    dress it itself.  A third value, {actor: costumes}, is what the script
    dresses an actor in and never puts anywhere afterwards: the actor stays
    where another script put it (room 21's LS_201 turns actor 2 into CO_074
    where the entry script stood it as CO_006).  `path` is a _Script."""
    costumes, puts, room_of, worn, put_since = defaultdict(set), [], {}, {}, set()
    elev = {}
    arrays, picks = {}, {}            # Local tables, Local <- table picks
    for ins in path.insts:
        op = ins.get('op')
        if op == 'local_array':
            arrays[ins['base']] = ins['values']
            continue
        if op == 'pick_local':
            picks[ins['local']] = ins['base']
            continue
        if op == 'actor_ops':
            a = _lit(ins.get('actor'))
            if a is None:
                continue
            for sub in ins.get('ops') or []:
                _note_elevation(elev, a, sub)
                if isinstance(sub, dict) and 'Costume' in sub:
                    try:
                        costumes[a].add(int(sub['Costume']))
                        if a in put_since or a not in worn:
                            worn[a] = set()     # a new dressing after a put
                            put_since.discard(a)
                        worn[a].add(int(sub['Costume']))
                    except (TypeError, ValueError):
                        pass
        elif op == 'put_actor_room':
            a, r = _lit(ins.get('actor')), _lit(ins.get('room'))
            if a is not None and r is not None:
                room_of[a] = r
        elif op in ('put_actor', 'put_actor_at_object'):
            a = _lit(ins.get('actor'))
            m = re.match(r'LF_(\d+)$', str(path.folder))
            x, y = _put_spot(path, ins, room_of.get(a, int(m.group(1)) if m else None))
            spots = _table_spots(ins, arrays, picks) if x is None else None
            if a is not None and spots:
                # putActor(a, Local[x], Local[y]) with both picked from the
                # script's own setVarRange tables (room 18's LS_200 sparkles:
                # five spots, one chosen at random): every spot is a placement
                for sx, sy in spots:
                    puts.append((a, sx, _lifted(sy, a, elev), room_of.get(a),
                                 path.stem, frozenset(worn[a]) if a in worn else None))
                put_since.add(a)
                continue
            if a is not None and x is not None and y is not None:
                puts.append((a, x, _lifted(y, a, elev), room_of.get(a), path.stem,
                             frozenset(worn[a]) if a in worn else None))
                put_since.add(a)
    unplaced = {a: set(c) for a, c in worn.items() if a not in put_since}
    return costumes, puts, unplaced


def _scan_unbound(path, ego=None):
    """Costumes a script dresses a COMPUTED actor in (`actor_ops(Local[0],
    [Costume(114)])` — the room-58 fireflies, spawned on whatever actor id
    the caller passes) or the ego (`actor_ops(VAR_EGO, [Costume(35)])`).
    _scan skips these because nobody can say WHICH actor or WHERE, but the
    costume still provably appears in the script's room.  Returns
    ({costume: who}, {costume: (x, y)}): who = 'ego' | 'local0' (the actor is
    the script's start arg — see _local0_start_args) | 'computed actor'; the
    second map is where the script then puts the EGO in that costume (SC_062:
    costume 60, the tied-up Guybrush, at (136, 121)), which is the default
    spot for a planted figure of it.  Costume 0 is "no costume" and is
    skipped.

    `ego` (the ego's actor id; global scripts only, pass 4): a global may also
    name the ego by number — SC_104 walks actor 1 to the cannon, dresses it in
    CO_080 and plays the climb-in there, in the room that started it, before
    loadRoom(87).  Such a dressing counts as the ego's while the script is
    still in the starting room (no load_room / put_actor_room of the ego yet),
    placed where the script last walked or put the ego.  A dressing AFTER a
    literal `load_room(R)` / `put_actor_room(ego, R)` is filed under R instead
    (the third map, {costume: room}): SC_105 blacks out the galley, shows the
    sea, reloads room 14 and only then dresses actor 1 in CO_110 (Guybrush
    prone, chore 3 = getting up) — that costume lives in the galley, not in
    the rooms that start the script.  The ego keeps its position across a
    load_room (only put_actor_room moves it), so the last walk/put still
    places it."""
    out, ego_at, dressed, moved = {}, {}, set(), {}
    ego_pos, left, before, cur_room = None, False, {}, None

    def is_lit_ego(actor):
        return ego is not None and _lit(actor) == ego

    for ins in path.insts:
        actor = ins.get('actor')
        op = ins.get('op')
        if op == 'load_room':
            left = True
            cur_room = _lit(ins.get('room')) or None   # room 0 = nowhere
        elif op == 'put_actor_room' and (
                is_lit_ego(actor) or (isinstance(actor, dict)
                                      and actor.get('name') == 'VAR_EGO')):
            left = True
            cur_room = _lit(ins.get('room')) or None
            ego_pos = None                             # moved: old spot is stale
        if op in ('walk_to', 'put_actor') and is_lit_ego(actor):
            x, y = _lit(ins.get('x')), _lit(ins.get('y'))
            if x is not None and y is not None:
                ego_pos = (x, y)
        if is_lit_ego(actor) and op == 'actor_ops' and (
                not left or cur_room is not None):
            for sub in ins.get('ops') or []:
                if isinstance(sub, dict) and 'Costume' in sub:
                    try:
                        co = int(sub['Costume'])
                    except (TypeError, ValueError):
                        continue
                    if co:
                        out.setdefault(co, 'ego')
                        if left:
                            moved.setdefault(co, cur_room)
                        if ego_pos is not None:
                            before.setdefault(co, ego_pos)
            continue
        if op == 'put_actor' and isinstance(actor, dict) \
                and actor.get('name') == 'VAR_EGO':
            x, y = _lit(ins.get('x')), _lit(ins.get('y'))
            if x is not None and y is not None:
                for co in dressed:
                    ego_at.setdefault(co, (x, y))
            dressed = set()
            continue
        if op != 'actor_ops' or _lit(actor) is not None:
            continue
        if isinstance(actor, dict) and actor.get('name') == 'VAR_EGO':
            who = 'ego'
        elif isinstance(actor, dict) and actor.get('type') == 'local' \
                and actor.get('id') == 0:
            who = 'local0'
        else:
            who = 'computed actor'

        for sub in ins.get('ops') or []:
            if isinstance(sub, dict) and 'Costume' in sub:
                try:
                    co = int(sub['Costume'])
                except (TypeError, ValueError):
                    continue
                if co:
                    out.setdefault(co, who)
                    if who == 'ego':
                        # Only what it wears NOW takes the next put: SC_091
                        # plays CO_078 at the ear in room 69, changes back to
                        # CO_001, then puts it at (876, 80) back in room 12.
                        dressed = {co}
    for co, pos in before.items():
        ego_at.setdefault(co, pos)
    return out, ego_at, moved


def _is_ego(node, ego):
    """Does an actor operand name the ego — VAR_EGO or its literal id?"""
    if isinstance(node, dict) and node.get('name') == 'VAR_EGO':
        return True
    return _lit(node) == ego


def _bit_id(node):
    b = node.get('id') if isinstance(node, dict) and node.get('type') == 'bit' else None
    return b if isinstance(b, int) else None


def _ego_arrivals(gp):
    """{room: [{'x', 'y', 'source', 'bits'}]} — where scripts land the EGO in
    a room they are not running in: `put_actor_room(ego, R)` followed by a
    literal `put_actor(ego, x, y)` (before a load_room or another room put).
    `bits` are the bits the same script sets to 1, so a costume the room's
    entry script applies under `jump_unless bit B` can be matched to the
    arrival that raised B (SC_104 sets Bit[398] on the way to room 20;
    LF_020/EN dresses the ego in CO_072 only when Bit[398] is set)."""
    ego = _ego_actor(gp)
    out = defaultdict(list)
    for f in _corpus(gp):
        ins = f.insts
        bits = {_bit_id(n.get('bit')) for n in ins
                if n.get('op') == 'set_bit' and _lit(n.get('value')) == 1} - {None}
        src = f'{f.folder}/{f.stem}'
        pend = None
        for n in ins:
            op = n.get('op')
            if op == 'put_actor_room' and _is_ego(n.get('actor'), ego):
                pend = _lit(n.get('room'))
            elif op == 'put_actor' and pend is not None and _is_ego(n.get('actor'), ego):
                x, y = _lit(n.get('x')), _lit(n.get('y'))
                if x is not None and y is not None:
                    out[pend].append({'x': x, 'y': y, 'source': src, 'bits': bits})
                pend = None
            elif op == 'load_room':
                pend = None
    return out


def _ego_gate_bits(path):
    """{costume: {bit ids}} — for each costume a script puts on the EGO, the
    bits its `jump_unless` tests before that actor_ops (the gates the
    dressing sits under, coarsely)."""
    out, tested = {}, set()
    for ins in path.insts:
        if ins.get('op') == 'jump_unless':
            b = _bit_id(ins.get('cond'))
            if b is not None:
                tested.add(b)
            continue
        actor = ins.get('actor')
        if ins.get('op') != 'actor_ops' or not (isinstance(actor, dict)
                                               and actor.get('name') == 'VAR_EGO'):
            continue
        for sub in ins.get('ops') or []:
            if isinstance(sub, dict) and 'Costume' in sub:
                try:
                    out.setdefault(int(sub['Costume']), set()).update(tested)
                except (TypeError, ValueError):
                    pass
    return out


def _arrival_for(arrivals, room, gate_bits):
    """The one arrival spot an ego costume row in `room` can take: the
    room's single arrival position, else the single position among the
    arrivals that set a bit the dressing is gated on.  None when it is
    not that clear — a wrong confident spot is worse than the fallback."""
    rows = arrivals.get(room) or []
    gated = [r for r in rows if r['bits'] & set(gate_bits or ())]
    spots = {(r['x'], r['y']) for r in gated}
    how = 'bit-matched'
    if len(spots) != 1:
        gated, how = rows, "the room's only arrival"
        spots = {(r['x'], r['y']) for r in gated}
        if len(spots) != 1:
            return None
    x, y = spots.pop()
    return {'x': x, 'y': y, 'how': how,
            'source': sorted({r['source'] for r in gated})[0]}


def _local0_start_args(gp, room):
    """{script name: {literal actor ids}} — what Local[0] holds in each of a
    room's local scripts, read from the CONVERTED bytecode because the IR
    drops startScript's target and args.  The converter stages a start arg as
    `LDI v / STG G20 / CALL` (or `LDL Local[0] / STG G20 / CALL` to pass its
    own arg on), and every callee opens with `LDG G20 / STL Local[0]`.  Room
    58's fireflies: EN starts LS_201 with 3 and 4, LS_201 hands its Local[0]
    to LS_202, which dresses it in CO_114."""
    try:
        from scumm2mi64.util import iter_ops
        from scumm2mi64.opcodes import (OP_CALL, OP_CALL_BG, OP_CALL_REC,
                                        OP_CALL_BG_REC, OP_LDI, OP_LDL, OP_STG)
        from anim_object_recon import _spans
        sp = next(iter(sorted(gp.rooms.glob(f'room_{room:03d}_*/scripts.json'))))
        sj = json.load(open(sp))
    except Exception:
        return {}
    bc = sj.get('bytecode') or []
    coll = {int(k): v for k, v in (sj.get('_collision_sizes') or {}).items()}
    spans = _spans(sj, len(bc))

    def span_of(off):
        return next((n for s, e, n in spans if s <= off < e), None)

    lits, passes = defaultdict(set), set()          # passes: (caller, callee)
    prev = []
    for i, op in iter_ops(bc, coll):
        if (op in (OP_CALL, OP_CALL_BG, OP_CALL_REC, OP_CALL_BG_REC)
                and i + 2 < len(bc) and len(prev) >= 2):
            (o2, j2), (o1, j1) = prev[-2], prev[-1]
            child = span_of(bc[i + 1] | (bc[i + 2] << 8))
            if child and o1 == OP_STG and bc[j1 + 1] == 20:
                if o2 == OP_LDI:
                    lits[child].add(bc[j2 + 1] | (bc[j2 + 2] << 8))
                elif o2 == OP_LDL and bc[j2 + 1] == 0:
                    passes.add((span_of(i), child))
        prev = (prev + [(op, i)])[-2:]
    changed = True
    while changed:
        changed = False
        for caller, child in passes:
            new = lits.get(caller, set()) - lits[child]
            if new:
                lits[child] |= new
                changed = True
    return {k: v for k, v in lits.items() if v}


def _scan_global_places(path):
    """[(actor, room, x, y)] for a GLOBAL script, which carries its own room.

    A room script is scoped by the directory it lives in; a global one places
    actors wherever the cutscene needs them, so the room comes from its own
    put_actor_room.  Emits on the put_actor_room itself (a cutscene often
    places an actor with no explicit coordinates) and again with coordinates
    when a put_actor follows.

    Each entry carries the costume the script last dressed the actor in
    before that put (None when it has not dressed it yet), so a cutscene that
    changes costume on the way does not file every costume at every spot:
    SC_104 plays CO_080 at the cannon in the room it runs from, then loads
    room 87 and puts the ego there in CO_083 — CO_080 was filed under room
    87, so its curated row could never play.
    """
    room_of, seen, out, wearing = {}, set(), [], {}
    elev = {}
    for ins in path.insts:
        op = ins.get('op')
        if op == 'actor_ops':
            a = _lit(ins.get('actor'))
            for sub in ins.get('ops') or [] if a is not None else []:
                _note_elevation(elev, a, sub)
                if isinstance(sub, dict) and 'Costume' in sub:
                    try:
                        wearing[a] = int(sub['Costume'])
                    except (TypeError, ValueError):
                        continue
                    # dressed in place after its last put (SC_118: LeChuck
                    # put at (121, 116), then dressed in CO_096): the new
                    # costume stands at that spot too
                    last = next((o for o in reversed(out) if o[0] == a), None)
                    if last is not None and last[1] == room_of.get(a):
                        out.append(last[:4] + (wearing[a],))
        elif op == 'put_actor_room':
            a, r = _lit(ins.get('actor')), _lit(ins.get('room'))
            if a is None or r in (None, 0):
                continue
            room_of[a] = r
            if (a, r) not in seen:
                seen.add((a, r))
                out.append((a, r, None, None, wearing.get(a)))
        elif op in ('put_actor', 'put_actor_at_object'):
            a = _lit(ins.get('actor'))
            r = room_of.get(a)
            x, y = _put_spot(path, ins, r)
            if a is None or r is None or x is None or y is None:
                continue
            out = [o for o in out if o[:2] != (a, r) or o[2] is not None]
            out.append((a, r, x, _lifted(y, a, elev), wearing.get(a)))
    return out


def _ego_actor(gp):
    """The game's ego actor id (actor_config "ego"), 1 when unstated."""
    try:
        return int(json.load(open(gp.actor_config)).get('ego', {}).get('actor', 1))
    except Exception:
        return 1


def _oc_starters(gp):
    """{global script stem: {(room, scumm object id)}} — the object verb handlers
    that start each global.  The corpus carries no handler bodies, so this
    reads them from the original bytecode (room 19's nozzle Use starts SC_104,
    the climb into the cannon)."""
    out = defaultdict(set)
    try:
        import scumm_reader as _sr
        for kind, key, insts in _sr.iter_all_scripts(gp.unpacked):
            if kind != 'OC':
                continue
            for ins in insts:
                if ins.get('type') == 'start_script':
                    v = _lit(ins.get('script'))
                    if v is not None:
                        out[f'SC_{v:03d}'].add((int(key[0]), int(key[1])))
    except Exception as exc:
        # Not silent: without this scan every global an object handler starts
        # has no room, and its costume row drops out of the GUI's room filter.
        print(f'costume_placements: object handler scan failed, rooms of '
              f'globals they start are MISSING: {exc!r}', file=sys.stderr)
    return out


def _object_walk_spot(gp, room, obj):
    """(x, y) an object's OBHD names as its walk-to spot, or None."""
    for f in sorted(gp.unpacked.glob(
            f'DISK*/LE/LF_{room:03d}/RO/objects/{obj:04d}_*/OBHD.xml')):
        text = f.read_text(errors='replace')
        x = re.search(r'<walk_x>(-?\d+)</walk_x>', text)
        y = re.search(r'<walk_y>(-?\d+)</walk_y>', text)
        # (0, 0) is an object with no walk spot of its own
        if x and y and (int(x.group(1)) or int(y.group(1))):
            return int(x.group(1)), int(y.group(1))
    return None


def _handler_spot(gp, starters, stem, room):
    """Where the ego stands when `room`'s object handler starts this global: a
    sentence walks it to the object first, so a cutscene costume it puts on
    plays at that object's walk spot (SC_091 at the ear of room 69).  None
    unless every starter in the room agrees."""
    spots = {_object_walk_spot(gp, r, obj)
             for r, obj in starters.get(stem, ()) if r == room}
    return spots.pop() if len(spots) == 1 else None    # None may be the one spot


def _global_rooms(gp, starters=None):
    """{global script stem: {rooms}} — the rooms whose scripts start each
    global, directly or through other globals.  A global has no room of its
    own, so this is the only room an actor it cannot name (the ego) can be
    filed under: room 83's EN starts SC_062, which dresses the ego in CO_060."""
    gscripts = {f.stem: f for f in _globals(gp)}
    folders = _room_folders(gp)
    if not gscripts or not folders:
        return {}
    known = set(gscripts)

    def calls(script):
        out = set()
        for ins in script.insts:
            v = _lit(ins.get('script')) if ins.get('op') == 'call_script' else None
            if v is not None and f'SC_{v:03d}' in known:
                out.add(f'SC_{v:03d}')
        return out

    rooms = defaultdict(set)
    for room, _folder, files in folders:
        for f in files:
            for g in calls(f):
                rooms[g].add(room)
    # Object verb handlers start globals too.
    for g, where in (_oc_starters(gp) if starters is None else starters).items():
        if g in known:
            rooms[g].update(r for r, _obj in where)
    edges = {g: calls(gscripts[g]) for g in known}
    changed = True
    while changed:
        changed = False
        for caller, callees in edges.items():
            for g in callees:
                new = rooms.get(caller, set()) - rooms[g]
                if new:
                    rooms[g] |= new
                    changed = True
    return {g: r for g, r in rooms.items() if r}


def from_ir(gp):
    """costume -> [placement] recovered from the converted scripts.

    Scoped per ROOM, not per script, and seeded with the global scripts: SCUMM
    routinely dresses an actor in one script (the room's entry, or a global
    cutscene) and positions it in another, so a per-file scan finds the
    put_actor with no idea who is wearing what.  An actor may be dressed more
    than once, so every candidate costume is recorded and the caller sees the
    script it came from.
    """
    out = defaultdict(list)
    folders = _room_folders(gp)
    if not folders:
        return out

    ego = _ego_actor(gp)
    world = defaultdict(set)                       # actor -> costumes, globally
    gscripts = _globals(gp)
    if gscripts:
        for f in gscripts:
            cos, _puts, _unplaced = _scan(f)
            for a, c in cos.items():
                world[a] |= c
            # A global CUTSCENE dresses an actor and puts it in a room of its
            # own choosing (SC_117/SC_118 put actor 6 in CO_054 into room 72).
            # Scoping by room DIRECTORY misses those entirely, so the costume
            # looks like it is only ever worn where a room script dresses it —
            # and an actor nobody mined has no AC row, which is why it renders
            # as the placeholder silhouette.
            for a, room, x, y, now in _scan_global_places(f):
                cands = {now} if now is not None else \
                    (cos.get(a, ()) or world.get(a, ()))
                for co in cands:
                    out[co].append({
                        'room': room, 'actor': a, 'x': x, 'y': y,
                        'anim': None, 'role': None,
                        'source': f'ir:global/{f.stem}',
                        'ambiguous': len(cands) > 1,
                        'name': None,
                    })

    arrivals = _ego_arrivals(gp)                   # room -> where scripts land the ego
    for room, lfname, files in folders:
        local, restyled = defaultdict(set), defaultdict(set)
        for f in files:                            # pass 1: who wears what here
            sc = _scan(f)
            for a, cos in sc[0].items():
                local[a] |= cos
            for a, cos in sc[2].items():           # dressed in place, not put
                restyled[a] |= cos
        for f in files:                            # pass 2: where they are put
            for a, x, y, r_over, script, own in _scan(f)[1]:
                # a script that dresses the actor itself before putting it
                # there says which costume stands at that spot (room 53's
                # actor 8: CO_086 at (280, 116) in LS_203, CO_088 at
                # (547, 28) in LS_215); otherwise any costume worn here
                cands = (set(own) | restyled.get(a, set())) if own else \
                    (local.get(a) or world.get(a) or set())
                for co in cands:
                    out[co].append({
                        'room': r_over if r_over is not None else room,
                        'actor': a, 'x': x, 'y': y, 'anim': None, 'role': None,
                        'source': f'ir:{lfname}/{script}',
                        'ambiguous': len(cands) > 1,
                        'name': None,
                    })
        # pass 3: worn by a computed actor or the ego — room known, actor/position not.
        # Recorded after the positioned rows so a planted default never picks it.
        # A Local[0] actor is resolved through the start chain when it can be.
        args = None
        for f in files:
            # `ego`: a room script may name the ego by number too — Loom's
            # room 13 EN dresses actor 1 in CO_055 (Bobbin on the log) with no
            # VAR_EGO in sight, and without this the ego-pool action never
            # learnt the costume was the ego's.
            unbound, ego_at, moved = _scan_unbound(f, ego)
            gates = None
            for co, who in sorted(unbound.items()):
                actors = [None]
                if who == 'local0':
                    if args is None:
                        args = _local0_start_args(gp, room)
                    actors = sorted(args.get(f.stem, ())) or [None]
                elif who == 'ego':
                    actors = [ego]
                x, y = ego_at.get(co, (None, None)) if who == 'ego' else (None, None)
                tag = ('ego' if who == 'ego' else
                       'start arg' if actors != [None] else
                       'computed actor' if who == 'local0' else who)
                if who == 'ego' and x is None:
                    # dressed here, positioned by the script that brought the
                    # ego to this room (SC_104 -> room 20's EN, CO_072)
                    if gates is None:
                        gates = _ego_gate_bits(f)
                    arr = _arrival_for(arrivals, room, gates.get(co))
                    if arr is not None:
                        x, y = arr['x'], arr['y']
                        tag = f"ego, placed by {arr['source']}: {arr['how']}"
                for a in actors:
                    out[co].append({
                        # dressed after the script took the ego elsewhere
                        'room': moved.get(co) or room if who == 'ego' else room,
                        'actor': a, 'x': x, 'y': y,
                        'anim': None, 'role': None,
                        'source': f'ir:{lfname}/{f.stem} ({tag})',
                        'ambiguous': False, 'name': None,
                    })

    # pass 4: the ego dressed by a GLOBAL script, filed under the rooms that
    # start it (_global_rooms).  The ego is the one actor a global can dress
    # without naming, and a cutscene costume is exactly what a planted figure
    # of the ego is made of (room 83's SC_062: CO_060, tied to the idol).
    if gscripts:
        starters = _oc_starters(gp)
        groom = _global_rooms(gp, starters)
        for f in gscripts:
            unbound, ego_at, moved = _scan_unbound(f, ego)
            gates = None
            for co, who in sorted(unbound.items()):
                if who != 'ego':
                    continue
                x0, y0 = ego_at.get(co, (None, None))
                # dressed after the script changed room: that room, not the
                # starters (SC_105 -> CO_110 in the galley)
                rooms = ([moved[co]] if co in moved
                         else sorted(groom.get(f.stem, ())))
                for room in rooms:
                    x, y, tag = x0, y0, 'ego'
                    if x is None:
                        if gates is None:
                            gates = _ego_gate_bits(f)
                        arr = _arrival_for(arrivals, room, gates.get(co))
                        if arr is not None:
                            x, y = arr['x'], arr['y']
                            tag = f"ego, placed by {arr['source']}: {arr['how']}"
                        else:
                            spot = _handler_spot(gp, starters, f.stem, room)
                            if spot is not None:
                                x, y = spot
                                tag = 'ego, at the walk spot of the object that starts it'
                    out[co].append({
                        'room': room, 'actor': ego, 'x': x, 'y': y,
                        'anim': None, 'role': None,
                        'source': f'ir:global/{f.stem} ({tag})',
                        'ambiguous': False, 'name': None,
                    })
    return out


def placements(game=None, refresh=False):
    """costume -> [placement], actor_config entries first, then IR, deduped
    on (room, x, y)."""
    gp = GamePaths(game)
    key = str(gp.base)
    if not refresh and key in _CACHE:
        return _CACHE[key]

    merged = defaultdict(list)
    cfg = from_actor_config(gp)
    ir = from_ir(gp)
    for co in set(cfg) | set(ir):
        seen, rows = {}, []
        for p in cfg.get(co, []) + ir.get(co, []):
            # positionless rows (computed placements) are told apart by actor
            sig = ((p['room'], p['x'], p['y']) if p['x'] is not None
                   else (p['room'], 'actor', p['actor']))
            if sig in seen:
                # keep who else puts it there: an actor_config row hides the
                # room script that mined it (Loom room 8's LS_200 Elders),
                # and the planted-spot picker ranks the room's own scripts
                kept = seen[sig]
                if p.get('source') and p['source'] != kept.get('source'):
                    kept.setdefault('also', []).append(p['source'])
                continue
            p = dict(p)
            seen[sig] = p
            rows.append(p)
        merged[co] = rows
    _CACHE[key] = merged
    return merged


def for_costume(costume, game=None):
    return placements(game).get(int(costume), [])


def room_costumes(game=None):
    """{(room, actor): {costume}} — every costume the scripts (and
    actor_config) dress an actor in while it is in a room.  Feeds the build's
    inferred costume gate: a planted figure of one costume must not show while
    its actor wears another there (room 83's actor 10 is LeChuck's ship in
    LS_202 and the governor in LS_201)."""
    out = defaultdict(set)
    for co, rows in placements(game).items():
        for p in rows:
            if p.get('actor') is not None:
                out[(p['room'], p['actor'])].add(int(co))
    return out


def main():
    ap = argparse.ArgumentParser()
    add_game_arg(ap)
    ap.add_argument('--costume', type=int)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--json', default=None)
    args = ap.parse_args()

    pl = placements(args.game)
    if args.json:
        blob = json.dumps({str(k): v for k, v in sorted(pl.items())}, indent=1)
        if args.json == '-':
            print(blob)
        else:
            Path(args.json).write_text(blob + '\n')
        return 0

    if args.costume is not None:
        rows = pl.get(args.costume, [])
        if not rows:
            print(f'CO_{args.costume:03d}: no placement found')
            return 0
        print(f'CO_{args.costume:03d}: {len(rows)} placement(s)')
        for p in rows:
            print(f"  room {p['room']:>3}  x={str(p['x']):<5} y={str(p['y']):<5} "
                  f"actor {p['actor']}  {p['source']}"
                  + (f"  [{p['name']}]" if p.get('name') else ''))
        return 0

    covered = sum(1 for v in pl.values() if v)
    print(f'{covered} costumes with at least one placement')
    for co in sorted(pl):
        rooms = sorted({p['room'] for p in pl[co]})
        print(f"  CO_{co:03d}: rooms {rooms}")
    return 0


if __name__ == '__main__':
    sys.exit(main())


# --------------------------------------------------------- scripted facing --
def scripted_facing(costume, game=None, room=None, actor=None):
    """The facing the SCRIPTS pin this costume's actor to, as an oldDir 0..3.

    SCUMM decides a costume's mirror from the ACTOR'S FACING, not from the anim
    index (ScummVM `ClassicCostumeRenderer::setFacing`, costume.cpp:1123:
    `_mirror = newDirToOldDir(a->getFacing()) != 0 || _loaded._mirror`).  Our
    renderers instead infer it from `anim % 4`, which is only the facing for the
    standard directional chores (stand 4+dir, walk 8+dir).  An actor whose
    direction is set once by a 244..251 command and then driven with gesture
    anims breaks that inference: every anim ≡ 0 (mod 4) renders un-mirrored
    while the game renders it mirrored.  CO_014 (the Melee citizen) is the
    worked example — LS_200 does `animate(3, 250)` once, oldDir 2, and he never
    turns again.

    Returns {'olddir', 'room', 'actor', 'source'} for the LAST direction
    command seen for an actor wearing this costume, or None when no script
    pins one (then the per-anim default is as good a guess as any).  With
    `room` (and `actor`), only commands there count — one costume can face
    different ways in different rooms: CO_049, the Sea Monkey, is turned W in
    room 87 and S in room 83.
    """
    want = int(costume)
    best = None
    gp = GamePaths(game)
    for lf_room, lfname, files in _room_folders(gp):
        if room is not None and lf_room != int(room):
            continue
        wearers = set()                      # actors wearing `costume` here
        for f in files:
            for a, cos in _scan(f)[0].items():
                if want in cos and (actor is None or a == int(actor)):
                    wearers.add(a)
        if not wearers:
            continue
        for f in files:
            for ins in f.insts:
                if ins.get('op') != 'animate':
                    continue
                a = _lit(ins.get('actor'))
                v = _lit(ins.get('anim'))
                if a in wearers and isinstance(v, int) and 244 <= v <= 251:
                    best = {'olddir': v & 3, 'room': lf_room, 'actor': a,
                            'source': f'{lfname}/{f.stem}: animate({a},{v})'}
    return best


def facing_mirror(olddir, costume_header_mirror=False):
    """ScummVM setFacing: mirrored for every facing except oldDir 0."""
    return (olddir != 0) or bool(costume_header_mirror)


# ------------------------------------------------------ scripted chores --
_CHORE_CACHE = {}


def talk_defaults(game=None):
    """(start, stop) talk chores an actor has until a script sets TalkAnimNr
    (ScummVM Actor::initActor: 4/5 for v3+, 5/4 for v0-v2; gen_game_limits)."""
    try:
        v = int(GamePaths(game).manifest().get('scumm_version', 4))
    except Exception:
        v = 4
    return (5, 4) if v <= 2 else (4, 5)


def _actor_id(node):
    """A literal actor id; VAR_EGO resolves to actor 1 (every v3-v5 boot
    script SCUMM64 runs puts the ego in actor 1); else None."""
    v = _lit(node)
    if v is not None:
        return v
    if isinstance(node, dict) and node.get('name') == 'VAR_EGO':
        return 1
    return None


from toolpath import DESCUMM as _DESCUMM  # noqa: E402
_VAR_ANIM_CACHE = {}


def _descumm_var_animates(path):
    """The animateCostume calls whose CHORE is a variable, in script order, as
    [(actor id or None, chore text)] — read from the ORIGINAL script through
    descumm.  The IR snapshot (data/<game>/ir, no generator in the tree)
    stores the variable-chore form as a bare {"op": "animate"} with neither
    operand, so the chore miner could not even name the actor: room 16's
    seesaw is posed by animateCostume(11, Var[241]) from its entry script and
    LS_200, and the GUI listed nothing for actor 11.  Each empty IR animate is
    the next of these, in order.  IR corpus only (SCUMM64_COSTUME_PLACEMENTS_IR=1):
    the reader keeps the operands."""
    key = (str(path.base), path.where)
    if key in _VAR_ANIM_CACHE:
        return _VAR_ANIM_CACHE[key]
    out = []
    try:
        base = Path(path.base)
        if path.folder != 'global':
            pat = f'*/LE/{path.folder}/RO/scripts/{path.stem}.dmp'
        else:
            pat = f'*/LE/*/{path.stem}.dmp'
        dmps = sorted((base / 'unpacked').glob(pat))
        if dmps and os.path.exists(_DESCUMM):
            txt = subprocess.run([_DESCUMM, '-4', str(dmps[0])], capture_output=True,
                                 text=True, timeout=60).stdout
            for m in re.finditer(r'animateCostume\(([^,()]+),\s*(.+?)\);', txt):
                actor_s, chore_s = m.group(1).strip(), m.group(2).strip()
                if re.fullmatch(r'-?\d+', chore_s):
                    continue                          # a literal: the IR has it
                if actor_s == 'VAR_EGO':
                    a = 1
                elif re.fullmatch(r'\d+', actor_s):
                    a = int(actor_s)
                else:
                    a = None
                out.append((a, chore_s))
    except Exception:
        out = []
    _VAR_ANIM_CACHE[key] = out
    return out


_GLOBAL_HINT_CACHE = {}


def _global_hints(base):
    """{global id: {'set': {value: [where]}, 'cmp': {value: [where]}}} over the
    whole corpus: what the scripts assign a global and what they compare it with,
    so a variable chore can say which values it takes (Var[241], the seesaw
    position: set to 2 by SC_001, compared with 1 and 7 by LS_200)."""
    key = (str(base), _use_ir())
    if key in _GLOBAL_HINT_CACHE:
        return _GLOBAL_HINT_CACHE[key]
    hints = {}

    def rec(gid, kind, val, where):
        hints.setdefault(gid, {'set': {}, 'cmp': {}})[kind].setdefault(val, []).append(where)

    def gid_of(node):
        if isinstance(node, dict) and node.get('type') == 'global' and isinstance(node.get('id'), int):
            return node['id']
        return None

    def walk_cond(c, where):
        if not isinstance(c, dict):
            return
        if c.get('type') == 'expr':
            l, r = c.get('left'), c.get('right')
            for a, b in ((l, r), (r, l)):
                g, v = gid_of(a), _lit(b)
                if g is not None and v is not None and c.get('op') in ('eq', 'ne', 'lt', 'le', 'gt', 'ge'):
                    rec(g, 'cmp', v, where)
            walk_cond(l, where)
            walk_cond(r, where)
            walk_cond(c.get('operand'), where)

    for f in _corpus(_gp_for_base(base)):
        where = f.where
        for ins in f.insts:
            if ins.get('op') == 'set_var':
                g, v = gid_of(ins.get('var')), _lit(ins.get('value'))
                if g is not None and v is not None:
                    rec(g, 'set', v, where)
            elif ins.get('op') == 'jump_unless':
                walk_cond(ins.get('cond'), where)
    _GLOBAL_HINT_CACHE[key] = hints
    return hints


def _variable_chore_note(chore_text, path):
    """'Var[241] — the scripts set it to 2 (global/SC_001) and compare it with
    1, 7 (rooms/LF_016/LS_200)' for a plain global; the bare text otherwise."""
    m = re.fullmatch(r'Var\[(\d+)\]', chore_text or '')
    if not m:
        return chore_text or 'a computed chore'
    h = _global_hints(path.base).get(int(m.group(1)))
    if not h:
        return chore_text
    bits = []
    for kind, verb in (('set', 'set it to'), ('cmp', 'compare it with')):
        if h[kind]:
            vals = ', '.join(f"{v} ({', '.join(sorted(set(w))[:3])})"
                             for v, w in sorted(h[kind].items()))
            bits.append(f'{verb} {vals}')
    return chore_text + (' — the scripts ' + ' and '.join(bits) if bits else '')


def _chore_events(path):
    """[(kind, actor, value, where)] for one script, in order.  kind is
    'chore' (literal animate N < 244), 'chore?' (computed chore; value = the
    chore's source text when the original script gave it, see
    _descumm_var_animates), 'talk' ((start, stop) from a literal TalkAnimNr),
    'talk?' (computed pair), 'speaks' (a print with that actor) or 'room'
    (put_actor_room: value is the room).  `actor` None = computed."""
    out, stem = [], path.stem
    var_anims = None
    for ins in path.insts:
        op = ins.get('op')
        if op == 'animate':
            if 'actor' not in ins and 'anim' not in ins:
                # the IR lost both operands: a variable-chore animate
                if var_anims is None:
                    var_anims = list(_descumm_var_animates(path))
                a, text = var_anims.pop(0) if var_anims else (None, None)
                out.append(('chore?', a, _variable_chore_note(text, path), stem))
                continue
            a = _actor_id(ins.get('actor'))
            v = _lit(ins.get('anim'))
            if v is None and isinstance(ins.get('anim'), dict):
                # the reader keeps a variable chore's operand
                out.append(('chore?', a, _variable_chore_note(
                    _node_text(ins['anim']), path), stem))
            elif v is None:
                out.append(('chore?', a, None, stem))
            elif isinstance(v, int) and v < 244:
                out.append(('chore', a, v, stem))
        elif op == 'actor_ops':
            a = _actor_id(ins.get('actor'))
            for sub in ins.get('ops') or []:
                if not (isinstance(sub, dict) and 'TalkAnimNr' in sub):
                    continue
                try:
                    st, sp = (int(x) for x in str(sub['TalkAnimNr']).split(','))
                    out.append(('talk', a, (st, sp), stem))
                except ValueError:
                    out.append(('talk?', a, str(sub['TalkAnimNr']), stem))
        elif op == 'print':
            a = _actor_id(ins.get('actor'))
            if a is not None and a != 255:
                out.append(('speaks', a, None, stem))
        elif op == 'put_actor_room':
            a, r = _lit(ins.get('actor')), _lit(ins.get('room'))
            if a is not None and r not in (None, 0):
                out.append(('room', a, r, stem))
    return out


CLASS_NEVER_CLIP, CLASS_ALWAYS_CLIP = 20, 21   # ScummVM object.h


def actor_clips(game=None):
    """{(room, actor): 'always' | 'never'} — the z-plane class a script gives
    an actor it puts in a room (setClass(actor, [128|21]) = AlwaysClip: masked
    by every z-plane wherever it stands; [128|20] = NeverClip).  Taken from the
    scripts that both set the class and put that actor in the room by number;
    the last such set wins.  Room 83's LS_202 makes LeChuck's ship (actor 10)
    AlwaysClip, so it sails into the dark top-left of the room's z-plane.
    Failing that, from one room's own scripts together: room 29's LS_205 sets
    the cauldron's class (and parks it in room 0), LS_200 puts it in room 29."""
    gp = GamePaths(game)
    out = {}
    per_room = defaultdict(lambda: ({}, defaultdict(set)))   # folder -> (clip, rooms)
    for path in _corpus(gp):
        clip, rooms = {}, defaultdict(set)
        for ins in path.insts:
            op = ins.get('op')
            if op == 'set_class':
                a = _actor_id(ins.get('obj'))
                if a is None or not 0 < a < 16:
                    continue
                for c in ins.get('classes') or []:
                    if not isinstance(c, int) or not c & 0x80:
                        continue
                    if c & 0x7F == CLASS_ALWAYS_CLIP:
                        clip[a] = 'always'
                    elif c & 0x7F == CLASS_NEVER_CLIP:
                        clip[a] = 'never'
            elif op == 'put_actor_room':
                a, r = _actor_id(ins.get('actor')), _lit(ins.get('room'))
                if a is not None and r not in (None, 0):
                    rooms[a].add(r)
        for a, kind in clip.items():
            for r in rooms.get(a, ()):
                out[(r, a)] = kind
        if path.folder != 'global':                     # a room's own script
            fclip, frooms = per_room[path.folder]
            fclip.update(clip)
            for a, rs in rooms.items():
                frooms[a] |= rs
    for fclip, frooms in per_room.values():
        for a, kind in fclip.items():
            for r in frooms.get(a, ()):
                out.setdefault((r, a), kind)
    return out


def room_puts(game=None):
    """Who the converted scripts put in which room: (literal, computed) where
    `literal` = {(room, actor)} for every put_actor_room with both operands
    literal (VAR_EGO counts as the ego), and `computed` = the rooms some
    put_actor_room targets with a COMPUTED actor (it may be anyone).  Entry and
    exit scripts included — they are where a room seats its regulars.  Feeds
    the build check that a room-gated planted figure can ever appear."""
    gp = GamePaths(game)
    literal, computed = set(), set()
    for path in _corpus(gp):
        for ins in path.insts:
            if ins.get('op') != 'put_actor_room':
                continue
            a, r = _actor_id(ins.get('actor')), _lit(ins.get('room'))
            if r in (None, 0):
                continue
            if a is None:
                computed.add(r)
            else:
                literal.add((r, a))
    return literal, computed


def scripted_chores(game=None, refresh=False):
    """{(room, actor): record} — what the converted scripts make each actor DO
    (plan_planted_chore_sequences §6.1), so the curation GUI can list the
    chores to curate instead of "pick any frames".

    record = {'chores': {chore: [where]}, 'talk': [(start, stop, where)],
              'speaks': [where], 'unresolved': [str]}

    Room scripts count for their own room.  A global script's events count for
    the room it last put that actor in (put_actor_room in the same script);
    with no such room they land under room None ("anywhere this actor is").
    Computed actors and chores are listed as unresolved, never guessed.
    """
    gp = GamePaths(game)
    key = (str(gp.base), _use_ir())
    if not refresh and key in _CHORE_CACHE:
        return _CHORE_CACHE[key]
    out = {}

    def rec(room, actor):
        return out.setdefault((room, actor), {'chores': {}, 'talk': [],
                                              'speaks': [], 'unresolved': []})

    def feed(events, room_default, tag):
        room_of = {}
        for kind, a, v, stem in events:
            where = f'{tag}/{stem}'
            if kind == 'room':
                room_of[a] = v
                continue
            if a is None:
                if room_default is not None:
                    rec(room_default, None)['unresolved'].append(
                        f'{where}: {kind.rstrip("?")} on a computed actor')
                continue
            r = room_of.get(a, room_default)
            R = rec(r, a)
            if kind == 'chore':
                R['chores'].setdefault(v, []).append(where)
            elif kind == 'chore?':
                R['unresolved'].append(f'{where}: animate with a variable chore '
                                       f'({v})' if v else
                                       f'{where}: animate with a computed chore')
            elif kind == 'talk':
                R['talk'].append((v[0], v[1], where))
            elif kind == 'talk?':
                R['unresolved'].append(f'{where}: TalkAnimNr({v})')
            elif kind == 'speaks':
                if where not in R['speaks']:
                    R['speaks'].append(where)

    for f in _globals(gp):
        feed(_chore_events(f), None, 'global')
    for room, lfname, files in _room_folders(gp):
        for f in files:
            feed(_chore_events(f), room, lfname)
    _CHORE_CACHE[key] = out
    return out


def chores_for(room, actor, game=None):
    """The chore list to curate for one (room, actor): every chore the room's
    scripts (and global scripts that put the actor in this room) post, plus
    the talk pair when the actor speaks here.

    Global events whose room is unknown are NOT folded in: a global script
    animating "actor 4" may mean any room's actor 4 (SC_067's TalkAnimNr(12,13)
    is not the room-38 lookout's), so they are returned apart as `maybe`.

    Returns {'chores': [{'chore', 'why': [where], 'talk': 'start'|'stop'|None}],
             'talk': [start, stop], 'talk_source', 'speaks', 'maybe':
             [{'chore', 'why'}], 'unresolved'}."""
    sc = scripted_chores(game)
    empty = {'chores': {}, 'talk': [], 'speaks': [], 'unresolved': []}
    here = sc.get((room, actor)) or empty
    anywhere = sc.get((None, actor)) or empty

    def uniq(xs):
        return list(dict.fromkeys(xs))
    chores = {ch: uniq(wh) for ch, wh in here['chores'].items()}
    if here['talk']:
        talk, tsrc = here['talk'][-1][:2], here['talk'][-1][2]
    else:
        talk, tsrc = talk_defaults(game), 'engine default (initActor)'
    speaks = uniq(here['speaks'])
    rows = []
    if speaks:
        for role, ch in (('start', talk[0]), ('stop', talk[1])):
            rows.append({'chore': ch, 'talk': role,
                         'why': [f'talk {role}: {tsrc}'] + chores.pop(ch, [])})
    rows += [{'chore': ch, 'why': wh, 'talk': None} for ch, wh in sorted(chores.items())]
    listed = {r['chore'] for r in rows}
    maybe = [{'chore': ch, 'why': uniq(wh)} for ch, wh in sorted(anywhere['chores'].items())
             if ch not in listed]
    other_talk = sorted({tuple(t[:2]) for t in here['talk']} - {tuple(talk)})
    unresolved = uniq(here['unresolved']) + [f'also TalkAnimNr{p}' for p in other_talk]
    return {'chores': rows, 'talk': list(talk), 'talk_source': tsrc,
            'speaks': speaks, 'maybe': maybe, 'unresolved': unresolved}


def scripted_facings(costume, game=None):
    """{oldDir: [where]} — every facing the scripts give an actor wearing this
    costume (animate 244..251 on a wearer in that room).  An actor no script
    turns keeps initActor's facing, South (oldDir 2); that is not listed.  The
    curation GUI checks a sprite chore is curated at each of these, since the
    cart plays the row of the actor's facing and otherwise falls back to the
    chore's first row."""
    want = int(costume)
    out = {}
    for _room, lfname, files in _room_folders(GamePaths(game)):
        wearers = {a for f in files for a, cos in _scan(f)[0].items() if want in cos}
        if not wearers:
            continue
        for f in files:
            for ins in f.insts:
                if ins.get('op') != 'animate':
                    continue
                a, v = _lit(ins.get('actor')), _lit(ins.get('anim'))
                if a in wearers and isinstance(v, int) and 244 <= v <= 251:
                    w = f'{lfname}/{f.stem}: animate({a},{v})'
                    if w not in out.setdefault(v & 3, []):
                        out[v & 3].append(w)
    return out
