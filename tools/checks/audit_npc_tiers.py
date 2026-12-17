#!/usr/bin/env python3
"""Which sprite NPCs would draw smaller than full size, where, and doing what.

An NPC sprite picks its perspective tier at
runtime from its own walkbox and feet Y (sprite_rom.s npc_pick_size), but only
for a costume listed in actor_config `scale_tiered_costumes`, and each listed
costume costs 3 CP-index rows and ~11 KB of cart.  This report says which
costumes are worth it.

For every room of the chosen cart that scales (build_crt.room_scale_tiers) and
every actor drawn in it (actor_config role "sprite" or "bitmap", plus actors a
script places there that actor_config does not list), it collects the literal
put/walk targets from the converted scripts: room scripts, and global scripts'
put_actor_room/put_actor pairs naming that room or, without one, the room the
global script is stored with (the object IR carries no instruction bodies),
resolves each to a box the way the engine does (inside a box, else the closest
one: maze_oracle.adjust_xy) and to the tier the RS row gives that box at that
Y.  It also lists the actor's chores (animate with an anim below 248) in those
scripts: a chore at a reduced tier shows the stand/walk frame instead (M5).

Script-computed targets (variables, getActorX ...) cannot be resolved here and
are counted as "unresolved".  The report reads the build's own data, so run it
from a tree whose room data is current.

    SCUMM64_GAME=mi1-ega python3 tools/checks/audit_npc_tiers.py --cart cart1
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import contextlib
import glob
import io
import json
import os
import re
import struct
import sys

HERE = str(TOOLS)
sys.path.insert(0, HERE)
import maze_oracle as mo                                  # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    import build_crt as bc                                # noqa: E402

from game_paths import GamePaths                         # noqa: E402

TIER_PCT = {0: 100, 1: 83, 2: 67, 3: 50}


def boxes(room):
    bx = bc._room_block(room, 'BX')
    out = []
    for i in range(bx[0] if bx else 0):
        c = struct.unpack('<8h', bx[1 + 20 * i:1 + 20 * i + 16])
        out.append(((c[0], c[1]), (c[2], c[3]), (c[4], c[5]), (c[6], c[7])))
    return out


def tier_at(st, box, y):
    """rs_tier_mapped (game/actor_scale.s), in Python."""
    box_tier, ramps = st
    if box is None or box >= len(box_tier):
        return 0
    b = box_tier[box]
    if b < 128:
        return b & 3
    r = ramps[(b & 3) * 4:(b & 3) * 4 + 4]
    yy = max(0, min(255, y))
    passed = sum(1 for bp in r[:3] if yy >= bp)
    return passed if r[3] else 3 - passed


def lit(v):
    return v.get('value') if isinstance(v, dict) and v.get('type') == 'literal' else None


WALK_TO_OBJ = re.compile(r'walkActorToObject\((\d+),(\d+)\)')


def object_walk_spots(ir):
    """{object id: (walk_x, walk_y)} from the object IR metadata."""
    out = {}
    for f in glob.glob(os.path.join(ir, 'objects', '*.json')):
        try:
            m = json.load(open(f)).get('metadata', {})
            out[int(os.path.basename(f)[:4])] = (m.get('walk_x'), m.get('walk_y'))
        except (ValueError, OSError):
            continue
    return out


def scan(instrs, room_of_script, walk_spots):
    """Yield (actor, room, kind, x, y) and ('chore', actor, room, anim)."""
    cur_room = {}                 # actor -> room, from put_actor_room in this script
    for ins in instrs:
        op = ins.get('op')
        a = lit(ins.get('actor'))
        # walkActorToObject(a, obj) has no IR op of its own: walk to the
        # object's walk spot (Stan's boats, SC_056 -- missed until 2026-10-27).
        m = WALK_TO_OBJ.search(ins.get('raw', '')) if op == 'generic' else None
        if m:
            a, obj = int(m.group(1)), int(m.group(2))
            r = cur_room.get(a, room_of_script)
            if r is not None:
                x, y = walk_spots.get(obj, (None, None))
                yield ('pos', a, r, 'walk_to_object', x, y)
            continue
        if op == 'put_actor_room':
            r = lit(ins.get('room'))
            if a is not None and r is not None:
                cur_room[a] = r
        elif op in ('put_actor', 'walk_to'):
            r = cur_room.get(a, room_of_script)
            if a is None or r is None:
                continue
            x, y = lit(ins.get('x')), lit(ins.get('y'))
            yield ('pos', a, r, op, x, y)
        elif op == 'actor_ops' and a is not None:
            for o in ins.get('ops', []):
                if isinstance(o, dict) and str(o.get('Costume', '')).isdigit():
                    yield ('costume', a, int(o['Costume']))
        elif op == 'animate':
            n = lit(ins.get('anim'))
            r = cur_room.get(a, room_of_script)
            if a is not None and r is not None and n is not None and n < 248:
                yield ('chore', a, r, n)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--cart', default='cart1', help="game.json cart id")
    args = ap.parse_args()
    data = str(GamePaths().base)
    game = json.load(open(os.path.join(data, 'game.json')))
    cfg = json.load(open(os.path.join(data, 'actor_config.json')))
    cart = next(c for c in game['carts'] if c['id'] == args.cart)
    rooms = {r['scumm_id']: r.get('name', '') for r in cart['rooms']}
    tiered = {int(c) for c in cfg.get('scale_tiered_costumes', [])}

    hits = {}                                   # (room, actor) -> [(op,x,y)]
    walk_spots = object_walk_spots(os.path.join(data, 'ir'))
    chores = {}                                 # (room, actor) -> {anim}
    script_costumes = {}                        # actor -> {costume}, any script
    ir = os.path.join(data, 'ir')
    files = [(f, int(os.path.basename(os.path.dirname(f))[3:]))
             for f in glob.glob(os.path.join(ir, 'rooms', 'LF_*', '*.json'))]
    # A global script with no put_actor_room of its own moves actors in the
    # room it is stored with (MI1 keeps Stan's sales walk, SC_056, in LF_059):
    # default to that room, from the unpacked layout.
    home = {}
    for d in glob.glob(os.path.join(data, 'unpacked', 'DISK*', 'LE', 'LF_*', 'SC_*.dmp')):
        home[os.path.basename(d)[:-4]] = int(os.path.basename(os.path.dirname(d))[3:])
    files += [(f, home.get(os.path.basename(f)[:-5]))
              for f in glob.glob(os.path.join(ir, 'global', '*.json'))]
    for f, room in files:
        try:
            instrs = json.load(open(f)).get('instructions', [])
        except (ValueError, OSError):
            continue
        for ev in scan(instrs, room, walk_spots):
            if ev[0] == 'costume':
                script_costumes.setdefault(ev[1], set()).add(ev[2])
            elif ev[0] == 'pos':
                _, a, r, op, x, y = ev
                hits.setdefault((r, a), []).append((op, x, y))
            else:
                _, a, r, n = ev
                chores.setdefault((r, a), set()).add(n)

    print(f"Sprite NPCs in scaled rooms of {args.cart} "
          f"(tiered costumes: {sorted(tiered)})")
    for room in sorted(rooms):
        with contextlib.redirect_stdout(io.StringIO()):
            st = bc.room_scale_tiers(room)
        if st is None:
            continue
        actors = {int(aid): a for aid, a in
                  cfg['rooms'].get(str(room), {}).get('actors', {}).items()
                  if a.get('role') in ('sprite', 'bitmap')}
        # Actors a script places here that actor_config does not list for the
        # room (a global cutscene's visitor): drawn as sprites, costume from
        # the scripts' setCostume.
        for (r, aid) in hits:
            if r == room and aid not in actors and aid > 1:
                actors[aid] = {'role': 'sprite', '_script': True,
                               'costumes': sorted(script_costumes.get(aid, []))}
        if not actors:
            continue
        bl = boxes(room)
        print(f"\nroom {room} {rooms[room]}")
        for aid, a in sorted(actors.items()):
            cos = [int(c) for c in a.get('costumes') or []]
            tag = ' [tiered]' if set(cos) & tiered else ''
            seen, unresolved = {}, 0
            for op, x, y in hits.get((room, aid), []):
                if x is None or y is None:
                    unresolved += 1
                    continue
                box = mo.adjust_xy(bl, set(range(len(bl))), (x, y))[1] if bl else None
                t = tier_at(st, box, y)
                tag_op = {'put_actor': 'p', 'walk_to': 'w'}.get(op, 'o')  # o = to object
                seen.setdefault(t, []).append(f"{tag_op}({x},{y})b{box}")
            role = a.get('role')
            note = ' (placed by a script; costume set by scripts)' if a.get('_script') else ''
            note += ('  planted while it stands; a SPRITE (tier applies) while it '
                     'moves or animates off its planted frames') if role == 'bitmap' else ''
            print(f"  actor {aid:2d} CO {cos}{tag}{note}")
            for t in sorted(seen):
                print(f"     tier {t} ({TIER_PCT[t]:3d}%): {' '.join(seen[t])}")
            if unresolved:
                print(f"     {unresolved} target(s) computed by the script (unresolved)")
            if not seen and not unresolved:
                print("     no put/walk target in the scripts")
            ch = chores.get((room, aid))
            if ch and any(t > 0 for t in seen):
                print(f"     chores here: {sorted(ch)} "
                      "(a reduced tier shows stand/walk instead, M5)")


if __name__ == '__main__':
    main()
