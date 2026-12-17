#!/usr/bin/env python3
"""
Placeholder audit: where can the outline "pirate" sprite reach the screen?

The engine draws that placeholder in exactly one case: an NPC in sprite slot
0/1 whose costume lookup misses (game/sprite_rom.s _load_npc_costume_frame
returns $FF, game/npc_masks.s then calls _load_pirate_sprites_to_temp):

  * the scripts dressed the actor (ACTOR_COSTUME_BASE, set by actorOps
    Costume, persists across rooms) in a costume the cart's NPC pool does not
    hold, or
  * nothing dressed it and there is no AC row for (room, actor) — actor_config
    has no role: sprite entry with a pooled costume there.

The ego never shows it, and the painted extra NPCs (GAME_XNPC) are simply
not drawn on a miss.  The ego has its own miss instead: a costume its scripts
put it in that the build did not pool (actor_config ego.pool_costumes) falls
back to the primary figure (sprite_rom.s _load_ego_frame) — Loom's room 13
showed the full-size walking Bobbin instead of CO_055, Bobbin on the log.
Those are reported too, as `ego`.

This module answers the question statically, per (room, actor, costume) the
scripts produce (costume_placements.room_costumes), per cart that ships the
room.  A placement is COVERED when any of these holds:

  hidden      actor_obj_map row `hidden` or `presence` for (room, actor):
              the actor draws no sprite there
  planted     actor_animations.json plants (room, actor, costume): the sprite
              hides while the planted figure shows
  compositor  the costume is drawn by the limb compositor
  bitmap      actor_config role bitmap / bitmap_fallback for (room, actor)
  pooled      the costume is in the cart's NPC pool (the build's own rule:
              render_npc_costume_pool, minus carts[].pool_exclude)

Otherwise it is one of:

  risk        a script dresses the actor in this costume (a literal
              actorOps Costume) and the dressing lives to a frame: the
              placeholder WILL show if the actor gets a slot
  transient   every dressing is overwritten by another Costume for the same
              actor before anything can yield (LS_207: Costume 112 then 108)
  inferred    the placement's scripts never dress the actor in it; the miner
              carried the costume over from another script.  Costumes do
              persist across rooms, so this can be real — or noise
  undressed   the scripts put the actor in the room but nothing there dresses
              it, and no AC row catches it: it wears whatever it last wore
  ego         a script dresses the EGO in a costume that is not its primary
              one and is neither pooled nor planted there: the primary figure
              shows instead (fix: the sprite row's enable adds it to
              ego.pool_costumes; carry-over guesses are not reported)

What is NOT modelled (each errs towards reporting too much, except the last):
the two-slot competition (an actor that never wins a slot never shows), dead
script paths, and the planted gap — between two planted chores a planted
actor's sprite can still show.  Computed operands (an actorOps Costume with
a variable actor or costume) are listed separately as `unresolved`.

CLI:
    python3 tools/curation/placeholder_audit.py --game mi1-ega
    python3 tools/curation/placeholder_audit.py --game mi1-ega --all --json -
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import costume_placements as cp                    # noqa: E402
from game_paths import GamePaths, add_game_arg     # noqa: E402

COVERED = ('hidden', 'planted', 'compositor', 'bitmap', 'pooled', 'excluded', 'none')
PROBLEMS = ('risk', 'ego', 'computed', 'inferred', 'undressed', 'transient')
# worst first: a placement's overall status is its worst cart's
SEVERITY = PROBLEMS + COVERED + ('unshipped',)

# Ops after which a costume set earlier may already have been drawn: anything
# that yields, changes room, or joins / leaves straight-line code.  Generous on
# purpose — a boundary too many only turns a "transient" into a "risk".
_BOUNDARY_OPS = {
    'yield', 'wait_message', 'delay', 'wait_actor', 'wait_camera', 'load_room',
    'label', 'jump', 'jump_unless', 'call_script', 'cutscene', 'end_cutscene',
    'begin_override', 'end_override', 'stop_self', 'stop_script', 'generic',
}


def _load(path, default):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def _costume_val(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _var_id(v):
    """'Var[274]' -> 274, else None."""
    if isinstance(v, str) and v.startswith('Var[') and v.endswith(']'):
        try:
            return int(v[4:-1])
        except ValueError:
            return None
    return None


def _script_facts(script):
    """One pass over a script (loops AS WRITTEN: an unrolled loop would read as
    a run of back-to-back dressings and look transient).  Returns

      dress   {(actor, costume): 'live'|'transient'} — literal actorOps Costume
              ops; transient = overwritten by another Costume for the same
              actor before anything can yield
      vdress  {(actor, var_id): 'live'|'transient'} — Costume(Var[N])
      puts    {(room, actor): 'live'|'transient'} — literal putActorInRoom;
              transient = moved to another room before a yield (room 18's
              LS_201 probes positions with put 18 / put 0)
      unresolved  Costume ops with a computed actor, or a costume that is
              neither literal nor a plain global
    """
    dress, vdress, puts, unresolved = {}, {}, {}, 0
    pend_c, pend_r = {}, {}           # actor -> costume key / room since the last boundary

    def flush():
        for a, c in pend_c.items():
            (vdress if c[0] == 'v' else dress)[(a, c[1])] = 'live'
        for a, r in pend_r.items():
            puts[(r, a)] = 'live'
        pend_c.clear()
        pend_r.clear()

    for ins in script.insts:
        op = ins.get('op')
        if op in _BOUNDARY_OPS:
            flush()
            continue
        if op == 'put_actor_room':
            a, r = cp._actor_id(ins.get('actor')), cp._lit(ins.get('room'))
            if a is None or r is None:
                continue
            prev = pend_r.get(a)
            if prev is not None and prev != r and prev != 0:
                puts.setdefault((prev, a), 'transient')
            pend_r[a] = r
            continue
        if op != 'actor_ops':
            continue
        a = cp._actor_id(ins.get('actor'))
        for entry in ins.get('ops') or []:
            if not (isinstance(entry, dict) and 'Costume' in entry):
                continue
            c, v = _costume_val(entry['Costume']), _var_id(entry['Costume'])
            if a is None or (c is None and v is None):
                unresolved += 1
                continue
            key = ('c', c) if c is not None else ('v', v)
            prev = pend_c.get(a)
            if prev is not None and prev != key:
                (vdress if prev[0] == 'v' else dress).setdefault((a, prev[1]), 'transient')
            pend_c[a] = key
    flush()
    return dress, vdress, {k: v for k, v in puts.items() if k[0] != 0}, unresolved


def _source_key(src):
    """'ir:LF_011/LS_207 (tag)' -> ('LF_011', 'LS_207'); None for actor_config."""
    if not src or not src.startswith('ir:'):
        return None
    s = src[3:].split(' ', 1)[0]
    folder, _, stem = s.partition('/')
    return (folder, stem) if stem else None


class Context:
    """Everything the audit reads, loaded once."""

    def __init__(self, game=None):
        self.gp = gp = GamePaths(game)
        self.game = gp.game
        self.cfg = _load(gp.actor_config, {})
        self.ego = int((self.cfg.get('ego') or {}).get('actor', 1))
        self.ego_primary = (self.cfg.get('ego') or {}).get('costume')
        man = gp.manifest()
        self.carts = []
        self.room_carts = defaultdict(list)
        self.room_names = {}
        for c in man.get('carts') or []:
            self.carts.append(c['id'])
            for r in c.get('rooms') or []:
                rid = r.get('scumm_id') if isinstance(r, dict) else r
                if rid is None:
                    continue
                self.room_carts[int(rid)].append(c['id'])
                if isinstance(r, dict) and r.get('name'):
                    self.room_names.setdefault(int(rid), r['name'])
        self.pool_exclude = {c['id']: {int(x) for x in c.get('pool_exclude') or []}
                             for c in man.get('carts') or []}
        # The build's pool (build_crt.render_npc_costume_pool): the `costumes`
        # LIST of every role: sprite actor, chore-only props, the ego's
        # non-primary costumes and the declared pool_costumes.
        pool = set()
        for rd in (self.cfg.get('rooms') or {}).values():
            for e in (rd.get('actors') or {}).values():
                if e.get('role') == 'sprite':
                    pool |= {int(c) for c in e.get('costumes') or []}
        pool |= {int(c) for c in self.cfg.get('chore_only_costumes') or []}
        pool |= {int(c) for c in (self.cfg.get('ego') or {}).get('pool_costumes') or []}
        pool |= {int(c) for c in self.cfg.get('pool_costumes') or []}
        self.pool = pool
        # planted: (room, actor) -> {costume or None}
        self.planted = defaultdict(set)
        for e in (_load(gp.actor_animations, {}).get('animations') or []):
            try:
                self.planted[(int(e['room']), int(e['actor']))].add(
                    None if e.get('costume') is None else int(e['costume']))
            except (KeyError, TypeError, ValueError):
                continue
        self.compositor = {int(k) for k in
                           (_load(gp.limb_compositor_decl, {}).get('costumes') or {})
                           if str(k).isdigit()}
        self.hidden = set()
        try:
            aom = gp.actor_obj_map()
        except Exception:
            aom = {}
        for room, rows in aom.items():
            if str(room).startswith('_'):
                continue
            for e in rows or []:
                if e.get('hidden') or e.get('presence'):
                    try:
                        self.hidden.add((int(room), int(e['actor_id'])))
                    except (KeyError, TypeError, ValueError):
                        pass
        # scripts: dressings / puts per script, the literal values each
        # global is ever assigned (resolves Costume(Var[N])), unresolved ops
        self.dress, self.vdress, self.puts = {}, {}, defaultdict(list)
        self.var_values = defaultdict(set)
        self.unresolved = []
        for s in cp._corpus(gp):
            w = s.as_written()
            d, vd, pt, n = _script_facts(w)
            if s.insts is not w.insts:
                # a dressing loop (costume_placements unrolls them): its
                # unrolled copies are real dressings — live, since the loop
                # body as written runs each one to a frame or not at all
                for k_ in _script_facts(s)[0]:
                    d.setdefault(k_, 'live')
            key = (s.folder, s.stem)
            self.dress[key], self.vdress[key] = d, vd
            for (room, a), kind in pt.items():
                self.puts[(room, a)].append((f'{s.folder}/{s.stem}', kind))
            for ins in w.insts:
                var = ins.get('var')
                if ins.get('op') == 'set_var' and isinstance(var, dict) \
                        and var.get('type') == 'global' and isinstance(var.get('id'), int):
                    val = cp._lit(ins.get('value'))
                    self.var_values[var['id']].add(val if isinstance(val, int) else None)
            if n:
                self.unresolved.append({'script': f'{s.folder}/{s.stem}', 'ops': n})

    def room_dressings(self, room, actor):
        """[(costume|None, script, kind)] — how the room's own scripts dress
        `actor`: literal costumes, and Costume(Var[N]) expanded to every
        literal N is assigned anywhere (None = N also takes a computed value,
        or is never assigned)."""
        folder = f'LF_{room:03d}'
        out = []
        for (f, stem), d in self.dress.items():
            if f != folder:
                continue
            for (a, c), kind in d.items():
                if a == actor:
                    out.append((c, f'{f}/{stem}', kind))
        for (f, stem), d in self.vdress.items():
            if f != folder:
                continue
            for (a, v), kind in d.items():
                if a != actor:
                    continue
                vals = self.var_values.get(v) or {None}
                for c in sorted(vals, key=lambda x: (x is None, x)):
                    out.append((c, f'{f}/{stem}', f'{kind} via Var[{v}]'))
        return out

    def role(self, room, actor):
        e = ((self.cfg.get('rooms') or {}).get(str(room)) or {}) \
            .get('actors', {}).get(str(actor))
        return e or {}

    def cart_pool(self, cart):
        return self.pool - self.pool_exclude.get(cart, set())

    def covered(self, room, actor, costume, cart):
        """The reason (room, actor, costume) cannot show the placeholder on
        `cart`, or None."""
        if (room, actor) in self.hidden:
            return 'hidden'
        pl = self.planted.get((room, actor), ())
        if costume in pl or None in pl:
            return 'planted'
        if costume is not None and costume in self.compositor:
            return 'compositor'
        if self.role(room, actor).get('role') in ('bitmap', 'bitmap_fallback'):
            return 'bitmap'
        if costume is not None and costume in self.cart_pool(cart):
            return 'pooled'
        if costume is not None and costume in self.pool_exclude.get(cart, ()):
            # the recipe declares it unreachable on this cart (game.json
            # carts[].pool_exclude, each with its _pool_exclude_note)
            return 'excluded'
        return None

    def ac_row(self, room, actor, cart):
        """True when the AC table has a row for (room, actor) on `cart`."""
        e = self.role(room, actor)
        if e.get('role') != 'sprite':
            return False
        pool = self.cart_pool(cart)
        return any(int(c) in pool for c in e.get('costumes') or [])


def _evidence(ctx, actor, costume, rows):
    """[(script, kind)] for the placement rows of one (room, actor, costume):
    kind = live | transient | inferred (the script never dresses the actor in
    it), or 'config' for an actor_config row."""
    ev = []
    for p in rows:
        for src in [p.get('source')] + list(p.get('also') or []):
            k = _source_key(src)
            if k is None:
                ev.append((src or '?', 'config'))
                continue
            kind = ctx.dress.get(k, {}).get((actor, costume), 'inferred')
            if kind == 'inferred' and any(
                    a == actor and costume in (ctx.var_values.get(v) or ())
                    for (a, v) in ctx.vdress.get(k, {})):
                kind = 'live'                 # Costume(Var[N]), N assigned it
            ev.append((f'{k[0]}/{k[1]}', kind))
    seen, out = set(), []
    for e in ev:
        if e not in seen:
            seen.add(e)
            out.append(e)
    return out


def _ego_row(ctx, room, co, rows):
    """The audit row for the ego worn in `co` in `room`, or None: the primary
    costume always draws, and a costume no script there provably dresses the
    ego in (a carry-over the miner guessed) is not reported."""
    if ctx.ego_primary is not None and co == int(ctx.ego_primary):
        return None
    ev = _evidence(ctx, ctx.ego, co, rows)
    kinds = {k for _, k in ev}
    if 'live' in kinds:
        uncovered = 'ego'
    elif 'transient' in kinds:
        uncovered = 'transient'
    else:
        return None
    per_cart = {cart: ctx.covered(room, ctx.ego, co, cart) or uncovered
                for cart in ctx.room_carts.get(room, [])}
    return {
        'room': room, 'room_name': ctx.room_names.get(room),
        'actor': ctx.ego, 'name': 'ego', 'costume': co, 'carts': per_cart,
        'status': _worst(list(per_cart.values())), 'role': 'ego',
        'sources': [{'script': s, 'kind': k} for s, k in ev
                    if k in ('live', 'transient')],
    }


def _worst(statuses):
    return min(statuses, key=SEVERITY.index) if statuses else 'unshipped'


def audit(game=None, refresh=False):
    """{'game', 'carts', 'rows': [...], 'unresolved': [...], 'counts': {...}}.
    One row per (room, actor, costume), plus one per undressed (room, actor)."""
    if refresh:
        cp._CACHE.clear()
        if hasattr(cp, '_CORPUS_CACHE'):
            cp._CORPUS_CACHE.clear()
    ctx = Context(game)
    place = defaultdict(list)                      # (room, actor, costume) -> rows
    for co, rows in cp.placements(ctx.game, refresh=refresh).items():
        for p in rows:
            if p.get('room') is None or p.get('actor') is None:
                continue
            place[(int(p['room']), int(p['actor']), int(co))].append(p)

    out = []
    dressed = set()
    for (room, actor, co), rows in sorted(place.items()):
        if co == 0:
            continue
        if actor == ctx.ego:
            row = _ego_row(ctx, room, co, rows)
            if row is not None:
                out.append(row)
            continue
        dressed.add((room, actor))
        ev = _evidence(ctx, actor, co, rows)
        kinds = {k for _, k in ev}
        if 'live' in kinds or 'config' in kinds:
            uncovered = 'risk'
        elif 'inferred' in kinds:
            uncovered = 'inferred'
        else:
            uncovered = 'transient'
        per_cart = {}
        for cart in ctx.room_carts.get(room, []):
            per_cart[cart] = ctx.covered(room, actor, co, cart) or uncovered
        out.append({
            'room': room, 'room_name': ctx.room_names.get(room),
            'actor': actor,
            'name': next((p.get('name') for p in rows if p.get('name')), None),
            'costume': co, 'carts': per_cart,
            'status': _worst(list(per_cart.values())),
            'role': ctx.role(room, actor).get('role'),
            'sources': [{'script': s, 'kind': k} for s, k in ev],
        })

    # Put in the room by a script but not among the placements: dressed by
    # the room's own scripts in a way the miner skipped (a computed position,
    # Costume(Var[N])), or not dressed there at all.
    for (room, actor), puts in sorted(ctx.puts.items()):
        if actor == ctx.ego or (room, actor) in dressed:
            continue
        carts = ctx.room_carts.get(room, [])
        base = {'room': room, 'room_name': ctx.room_names.get(room),
                'actor': actor, 'name': None,
                'role': ctx.role(room, actor).get('role')}
        put_src = [{'script': sc, 'kind': f'put {k}'} for sc, k in puts]
        if all(k == 'transient' for _, k in puts):
            out.append(dict(base, costume=None, status='transient',
                            carts={c: 'transient' for c in carts},
                            sources=put_src))
            continue
        cands = defaultdict(list)
        for c, sc, kind in ctx.room_dressings(room, actor):
            cands[c].append({'script': sc, 'kind': kind})
        if not cands:
            per_cart = {}
            for cart in carts:
                cov = ctx.covered(room, actor, None, cart)
                if cov is None and ctx.ac_row(room, actor, cart):
                    cov = 'pooled'
                per_cart[cart] = cov or 'undressed'
            out.append(dict(base, costume=None, carts=per_cart,
                            status=_worst(list(per_cart.values())),
                            sources=put_src))
            continue
        for c, srcs in sorted(cands.items(), key=lambda kv: (kv[0] is None, kv[0] or 0)):
            live = any(s_['kind'].startswith('live') for s_ in srcs)
            per_cart = {}
            for cart in carts:
                if c == 0:
                    cov = 'none'             # setCostume(0): draws nothing
                elif c is None:
                    cov = ctx.covered(room, actor, None, cart)
                else:
                    cov = ctx.covered(room, actor, c, cart)
                per_cart[cart] = cov or ('computed' if c is None else
                                         'risk' if live else 'transient')
            out.append(dict(base, costume=c, carts=per_cart,
                            status=_worst(list(per_cart.values())),
                            sources=srcs + put_src))

    counts = defaultdict(int)
    for r in out:
        counts[r['status']] += 1
    return {'game': ctx.game, 'carts': ctx.carts, 'rows': out,
            'unresolved': ctx.unresolved, 'counts': dict(counts)}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    add_game_arg(ap)
    ap.add_argument('--all', action='store_true', help='list covered rows too')
    ap.add_argument('--json', metavar='PATH', help="write JSON ('-' = stdout)")
    args = ap.parse_args()
    res = audit(getattr(args, 'game', None))
    if not args.all:
        res['rows'] = [r for r in res['rows'] if r['status'] in PROBLEMS]
    if args.json:
        txt = json.dumps(res, indent=1)
        if args.json == '-':
            print(txt)
        else:
            Path(args.json).write_text(txt + '\n')
        return
    print(f"{res['game']}: " + ', '.join(f'{k} {v}' for k, v in
                                         sorted(res['counts'].items(),
                                                key=lambda kv: SEVERITY.index(kv[0]))))
    for r in res['rows']:
        co = f"CO_{r['costume']:03d}" if r['costume'] is not None else '(undressed)'
        carts = ' '.join(f'{c}:{s}' for c, s in r['carts'].items()) or 'no cart'
        src = ', '.join(f"{s['script']}[{s['kind']}]" for s in r['sources'][:4])
        print(f"  {r['status']:9} room {r['room']:3} actor {r['actor']:2} {co:12} "
              f"{carts}  {src}")
    if res['unresolved']:
        print(f"  unresolved: {len(res['unresolved'])} script(s) dress a computed "
              f"actor/costume: " + ', '.join(u['script'] for u in res['unresolved'][:12]))


if __name__ == '__main__':
    main()
