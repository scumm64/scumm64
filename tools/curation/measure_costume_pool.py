#!/usr/bin/env python3
"""Measure what a game's actor costumes would cost in SCUMM64's NPC costume pool.

Read-only: it writes nothing in the repo (anim_frames.enumerate_costume is
called with use_cache=False); --json writes a per-costume report where asked.
Written for the Loom cart-2 budget (Loom plan M6.1); checked
against MI1 cart 2's real pool: byte-exact for every uncurated costume, and
MI1's curated/uncurated ratio is 1.346.

  SCUMM64_GAME=loom-ega python3 tools/curation/measure_costume_pool.py --carts cart1 cart2
  SCUMM64_GAME=mi1-ega  python3 tools/curation/measure_costume_pool.py --costumes 2 3 4 ...

Per costume it reports:
  base      the pool baker's own uncurated choice: min(v1 fixed 28-slot grid
            3584 B, v3 frame directory with no kept frames) -- exactly what
            build_crt.render_npc_costume_pool emits for an uncurated costume
  dk        v3 blob with anim_frames.default_keep (every anim, 1-in-4 frames)
            via bake_plan: an "everything curated" ceiling (bank-half cap 8192)
  full      every distinct non-blank frame of the costume x 128 B
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, collections, json, os, sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument('--repo', default=str(ROOT))
ap.add_argument('--carts', nargs='*', default=[])
ap.add_argument('--costumes', nargs='*', type=int, default=[])
ap.add_argument('--json', default=None)
a = ap.parse_args()
T = Path(a.repo) / 'tools'
sys.path[:0] = [str(T), str(T / 'convert' / 're')]

import render_costume as rc
import anim_frames as af
import pool_blob as pb
from game_paths import GamePaths

gp = GamePaths()


def size_costume(co):
    path = af.find_costume(co)
    if path is None:
        return None
    path = str(path)
    r = {'co': co, 'path': path}
    legacy = None
    try:
        b, _spr = rc.emit_npc_pool_blob(path)
        if b and len(b) == pb.V1_BLOB_SIZE:
            legacy = len(b)
    except Exception as e:
        r['v1_err'] = repr(e)
    v3 = None
    try:
        v = pb.build_pool_blob_v3(path, [], mirror=af.sprite_mirror(co)[0])
        if v is not None:
            v3 = len(v['blob']) + len(v['cx'])
            r['n_phys'] = v['n_phys']
    except Exception as e:
        r['v3_err'] = repr(e)
    cands = [x for x in (legacy, v3) if x is not None]
    if not cands:
        r['base'] = None
        r['fmt'] = 'unbakeable'
    else:
        r['base'] = min(cands)
        r['fmt'] = 'v3-dir' if (v3 is not None and (legacy is None or v3 < legacy)) else 'v1/v2'
    try:
        enum = af.enumerate_costume(path, use_cache=False, mirror=af.sprite_mirror(co)[0])
        r['num_anim'] = enum['num_anim']
        r['anims_nonblank'] = len(enum['anims'])
        r['frames'] = enum['total_frames']
        r['distinct'] = enum['distinct_count']
        r['full'] = enum['full_bytes']
        if r['base'] is not None:
            plan = af.bake_plan(enum, af.default_keep(enum))
            r['dk'] = plan['blob_bytes']
            r['dk_over'] = plan['over_ceiling']
        # chores present beyond init/walk/stand (anims >= 16) -> talk/gestures
        r['extra_anims'] = sum(1 for x in enum['anims'] if x['anim'] >= 16)
    except Exception as e:
        r['enum_err'] = repr(e)
    return r


def costume_refs():
    """(node -> {costume}) from actor_ops Costume(...) over all scripts."""
    import scumm_reader
    import prune_gscripts as pg
    edges, writes, args, _vs = pg.scumm_graph()
    refs = collections.defaultdict(set)          # node -> costumes
    actor_of = collections.defaultdict(set)      # costume -> actors
    unresolved = []
    for kind, key, insts in scumm_reader.iter_all_scripts():
        node = pg._node(kind, key)
        for ins in insts:
            if ins.get('type') != 'actor_ops':
                continue
            act = ins.get('actor', {})
            for op in ins.get('ops', []):
                if (op.get('sub', 0) & 0x1F) != 1:
                    continue
                v = op.get('val', {})
                t = v.get('type')
                if t == 'literal':
                    vals = {v['value']}
                elif t == 'global':
                    vals = set(writes.get(v['id'], ()))
                elif t == 'local' and node[0] == 'S':
                    vals = set(args.get((node[1], v['id']), ()))
                elif t == 'local' and kind == 'ROOM' and key[1].startswith('LS_'):
                    vals = set(args.get((int(key[1][3:]), v['id']), ()))
                else:
                    vals = set()
                vals = {x for x in vals if x and x > 0}
                if not vals:
                    unresolved.append((kind, key, v))
                for c in vals:
                    refs[node].add(c)
                    if act.get('type') == 'literal':
                        actor_of[c].add(act['value'])
    return refs, actor_of, unresolved


def cart_nodes(cart_id):
    import prune_gscripts as pg
    r = pg.compute(gp, cart_id)
    rooms = {x['scumm_id'] for x in r['cart']['rooms']}
    return rooms, r['keep']


out = {}
if a.carts:
    refs, actor_of, unresolved = costume_refs()
    cart_sets = {}
    for cid in a.carts:
        rooms, keep = cart_nodes(cid)
        cos = collections.defaultdict(set)
        for node, cs in refs.items():
            if node[0] == 'S' and node[1] in keep:
                for c in cs:
                    cos[c].add(f'SC_{node[1]}')
            elif node[0] == 'R' and node[1] in rooms:
                for c in cs:
                    cos[c].add(f'R{node[1]}')
            elif node[0] == 'O' and node[1][0] in rooms:
                for c in cs:
                    cos[c].add(f'R{node[1][0]}/OC{node[1][1]}')
        cart_sets[cid] = cos
        print(f'{cid}: {len(rooms)} rooms, {len(keep)} reachable globals, '
              f'{len(cos)} costumes referenced', file=sys.stderr)
    allc = sorted(set().union(*[set(c) for c in cart_sets.values()]))
    sizes = {}
    for co in allc:
        s = size_costume(co)
        if s is None:
            print(f'CO_{co:03d}: no .dmp', file=sys.stderr)
            continue
        sizes[co] = s
    out = {'carts': {k: {str(c): sorted(v) for c, v in d.items()} for k, d in cart_sets.items()},
           'sizes': {str(k): v for k, v in sizes.items()},
           'actor_of': {str(k): sorted(v) for k, v in actor_of.items()},
           'unresolved': [[k, list(key), v] for k, key, v in unresolved]}
else:
    out = {'sizes': {str(c): size_costume(c) for c in a.costumes}}

if a.json:
    Path(a.json).write_text(json.dumps(out, indent=1, default=str))
print(json.dumps({k: (len(v) if isinstance(v, (dict, list)) else v) for k, v in out.items()}))
