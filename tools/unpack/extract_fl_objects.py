#!/usr/bin/env python3
"""FL objects: which library object each room borrows, and where it is drawn.

SCUMM v5 `loadFlObject(obj, room)` (resourceRoutines 20) copies object `obj`
from library room `room` into the current room's object table, code and image
(ScummVM object.cpp loadFlObject).  MI2's are pure images: the Dinky jungle
(rooms 96..98) stamps scenery from rooms 99..102, Rapp Scallion's coffin
(room 19) animates his ghost from rooms 104..107.

SCUMM64 has no runtime object import, so the build makes each FL object an
ordinary object of the room that loads it (its HOST): convert_room.py adds it
to the host's objects.json, gen_object_patches.py bakes its images there,
gen_object_defs_wholegame.py counts it as the host's.  The scripts' own
loadFlObject then does nothing (the converter skips resourceRoutines), and
drawObject(obj, setXY) / setImage work on it like on any room object.

The host of a room or object script is its room; a global script's hosts are
the rooms whose scripts start it by literal.  An image is baked where the
scripts draw it: every literal drawObject(obj, setXY(x, y)) in the host's
scripts is a placement (8-px cells, SCUMM coordinates).

Pseudo-room scenery (the jungle): a host's ENTRY script that draws FL
objects inside an `if (VAR_ROOM == alias)` branch of a pseudo-room of that
host (pseudorooms.json), unconditionally within the branch, stamps a fixed
picture for that alias.  Those draws are not placements: they go to
"scenery" (host -> alias -> [[obj, x, y], ...] in draw order) and
tools/graphics/fl_alias_views.py bakes each alias its own view and z-plane.  An object
some other script also draws stays an ordinary object there.

Writes data/<game>/fl_objects.json:
    {"objects": {"<obj>": {"lib_room": R, "hosts": {"<room>": [[x, y], ...]}}},
     "scenery": {"<host>": {"<alias>": [[obj, x, y], ...]}}}

Usage: python3 tools/unpack/extract_fl_objects.py [-o OUT]   (game from $SCUMM64_GAME)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402
from scumm_reader import iter_all_scripts  # noqa: E402


def _lit(v):
    return v['value'] if isinstance(v, dict) and v.get('type') == 'literal' else None


_VAR_ROOM = 4


def _alias_branches(insts, aliases):
    """{instruction offset: alias} for the instructions an entry script runs
    unconditionally inside `if (VAR_ROOM == alias)` for one of `aliases`.
    A branch is the cond_eq's fall-through up to its target; an instruction
    some other forward jump inside the branch can skip is left out."""
    out = {}
    for b in insts:
        if b.get('type') != 'cond_eq':
            continue
        v, a = b.get('var') or {}, _lit(b.get('value'))
        if v.get('type') != 'global' or v.get('id') != _VAR_ROOM or a not in aliases:
            continue
        lo, hi = b['offset'] + b['length'], b['target']
        body = [i for i in insts if lo <= i['offset'] < hi]
        skips = [(j['offset'], j['target']) for j in body
                 if 'target' in j and j['target'] > j['offset']
                 and not (j['type'] == 'jump' and j['target'] >= hi)]
        for i in body:
            if not any(o < i['offset'] < t for o, t in skips):
                out[i['offset']] = a
    return out


def extract():
    loads = []        # (src, lib_room, obj)
    draws = []        # (src, obj, x, y)
    scenery = []      # (host, alias, obj, x, y)
    starts = defaultdict(set)   # global script -> rooms that start it
    gstarts = defaultdict(set)  # global script -> global scripts that start it
    pseudo = {}
    pp = GamePaths().pseudorooms
    if pp.exists():
        pseudo = {int(h): set(a) for h, a in json.loads(pp.read_text()).items()}
    for kind, key, insts in iter_all_scripts():
        src = ('SC', key[0]) if kind == 'SC' else ('ROOM', key[0])
        branch = {}
        if kind != 'SC' and key[1] == 'EN' and key[0] in pseudo:
            branch = _alias_branches(insts, pseudo[key[0]])
        for i in insts:
            t = i.get('type')
            if t == 'resource' and (i.get('sub', 0) & 0x1F) == 0x14:
                room, obj = _lit(i.get('res')), _lit(i.get('res2'))
                if room is None or obj is None:
                    sys.exit(f"extract_fl_objects: {kind} {key}: loadFlObject "
                             f"with a variable operand at {i['offset']}")
                loads.append((src, room, obj))
            elif t == 'draw_object' and 'x' in i:
                obj, x, y = _lit(i.get('obj')), _lit(i.get('x')), _lit(i.get('y'))
                if obj is not None and x is not None and y is not None and x != 0xFF:
                    if i['offset'] in branch:
                        scenery.append((src[1], branch[i['offset']], obj, x, y))
                    else:
                        draws.append((src, obj, x, y))
            elif t in ('start_script', 'chain_script'):
                s = _lit(i.get('script'))
                if s is not None:
                    (starts if src[0] == 'ROOM' else gstarts)[s].add(src[1])

    def hosts(src):
        if src[0] == 'ROOM':
            return {src[1]}
        if starts.get(src[1]):
            return starts[src[1]]
        # Started only by other global scripts (Indy4 SC_172 <- SC_169): the
        # hosts are the rooms that start any global caller, transitively.
        seen, todo, out = {src[1]}, [src[1]], set()
        while todo:
            for caller in gstarts.get(todo.pop(), ()):
                if caller not in seen:
                    seen.add(caller)
                    out |= starts.get(caller, set())
                    todo.append(caller)
        return out

    out = {}
    for src, lib, obj in loads:
        hs = hosts(src)
        if not hs:
            sys.exit(f"extract_fl_objects: SC_{src[1]:03d} loads FL object "
                     f"{obj} but no room script starts it")
        e = out.setdefault(obj, {'lib_room': lib, 'hosts': {}})
        if e['lib_room'] != lib:
            sys.exit(f"extract_fl_objects: object {obj} loaded from rooms "
                     f"{e['lib_room']} and {lib}")
        for h in hs:
            e['hosts'].setdefault(h, set())
    for src, obj, x, y in draws:
        if obj not in out:
            continue
        for h in hosts(src):
            if h in out[obj]['hosts']:
                out[obj]['hosts'][h].add((x, y))
    scen = defaultdict(lambda: defaultdict(list))
    for host, alias, obj, x, y in scenery:
        if obj not in out:
            continue          # a room's own object, drawn by the room as usual
        if out[obj]['hosts'].get(host):
            sys.exit(f"extract_fl_objects: object {obj} is pseudo-room scenery "
                     f"of room {host} and also drawn there by another script")
        scen[host][alias].append([obj, x, y])
    return {'objects': {
        str(o): {'lib_room': e['lib_room'],
                 'hosts': {str(h): sorted([list(p) for p in ps])
                           for h, ps in sorted(e['hosts'].items())}}
        for o, e in sorted(out.items())},
        'scenery': {str(h): {str(a): d for a, d in sorted(al.items())}
                    for h, al in sorted(scen.items())}}


def load(game=None):
    """{obj: {'lib_room': int, 'hosts': {room: [(x, y), ...]}}}, or {} when
    the game has no fl_objects.json."""
    p = GamePaths(game).base / 'fl_objects.json'
    if not p.exists():
        return {}
    raw = json.loads(p.read_text())['objects']
    return {int(o): {'lib_room': e['lib_room'],
                     'hosts': {int(h): [tuple(xy) for xy in ps]
                               for h, ps in e['hosts'].items()}}
            for o, e in raw.items()}


def scenery(game=None):
    """{host: {alias: [(obj, lib_room, x_cell, y_cell), ...]}} in draw order:
    the FL objects each pseudo-room's entry branch stamps (see the module
    doc), or {} when the game has none."""
    p = GamePaths(game).base / 'fl_objects.json'
    if not p.exists():
        return {}
    raw = json.loads(p.read_text())
    libs = {int(o): e['lib_room'] for o, e in raw['objects'].items()}
    return {int(h): {int(a): [(o, libs[o], x, y) for o, x, y in d]
                     for a, d in al.items()}
            for h, al in raw.get('scenery', {}).items()}


def for_host(room, game=None):
    """[(obj, lib_room, x_cell, y_cell)] for the FL objects room `room` draws
    at exactly one place.  An object drawn at several places in one host (the
    jungle's pseudo-rooms) is not handled yet and is left out."""
    rows = []
    for obj, e in sorted(load(game).items()):
        ps = e['hosts'].get(room)
        if ps is not None and len(ps) == 1:
            rows.append((obj, e['lib_room'], ps[0][0], ps[0][1]))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('-o', '--out')
    args = ap.parse_args()
    data = extract()
    out = Path(args.out) if args.out else GamePaths().base / 'fl_objects.json'
    out.write_text(json.dumps(data, indent=1) + '\n')
    objs = data['objects']
    single = sum(1 for e in objs.values() for ps in e['hosts'].values() if len(ps) == 1)
    multi = sum(1 for e in objs.values() for ps in e['hosts'].values() if len(ps) > 1)
    scen = sum(len(al) for al in data['scenery'].values())
    print(f"extract_fl_objects: {len(objs)} FL objects, {single} host placements "
          f"with one position, {multi} with several (not handled), "
          f"{scen} pseudo-room sceneries -> {out}")


if __name__ == '__main__':
    main()
