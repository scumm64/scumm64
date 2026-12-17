#!/usr/bin/env python3
"""Room-transition graph of a SCUMM game, for choosing and checking cart seams.

Nodes are global scripts ('S', n), rooms the ego is in ('R', n: every script
of the room, object handlers included) and rooms only shown ('V', n: a bare
loadRoom shows a room for a cutscene and runs its entry/exit/local scripts,
but nobody can click its objects).  Edges come from the original bytecode:
startScript/chainScript (literal ids) -> S, loadRoom -> V,
loadRoomWithEgo / putActorInRoom(ego) -> R.  Variable operands are dropped.

A game-wide phase flag (a Bit[] that switches the world's state, e.g. Loom's
endgame Bit[3451]) is evaluated per phase: in phase p, a branch on the flag
follows only the side p takes, and every script that sets the flag starts
phase 1.  Without it, endgame exits back to early areas make every room
reachable from everywhere.

    SCUMM64_GAME=loom-ega python3 tools/convert/room_graph.py --seam 72 --phase-bit 3451
    SCUMM64_GAME=loom-ega python3 tools/convert/room_graph.py --seam 72 --phase-bit 3451 \\
        --phase1-scripts 104 --check cart1 cart2

(Loom: SC_104 is the Loom's unmaking, started by casting a draft on the Loom
in room 9; the player only learns that draft in the endgame.)

The report lists cart 1 (reachable from --start before the seam script or the
phase flag), cart 2 (reachable from the seam script, both phases), and the
FIRST-HOP phase-1 edges from cart 2 into cart-1-only rooms.  Those need a
human look: a cutscene view (V), or an exit whose object a script made
untouchable, needs no more than the room (or nothing).  --check compares
with game.json's carts and prints reachable rooms a cart lacks.

The analysis is static and conservative about state other than the phase
flag (object classes, other variables), so it over-reports; it never reads
converted MI64 bytecode.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
import scumm_reader  # noqa: E402
from game_paths import GamePaths  # noqa: E402

EGO_VAR = {'type': 'global', 'id': 1}     # VAR_EGO (v3/v4/v5)


def _lit(o):
    return o.get('value') if isinstance(o, dict) and o.get('type') == 'literal' else None


def _is_ego(o):
    return _lit(o) == 1 or o == EGO_VAR


def _reach(insts, flag, phase):
    """Reachable instructions with branches on Bit[flag] resolved for `phase`
    (jumpRelative semantics: cond_zero jumps when the var is nonzero,
    cond_not_zero when it is zero)."""
    by_off = {ins['offset']: k for k, ins in enumerate(insts)}
    seen, work = set(), [0]
    fvar = {'type': 'bit', 'id': flag} if flag is not None else None
    while work:
        k = by_off.get(work.pop())
        while k is not None and k < len(insts) and k not in seen:
            seen.add(k)
            ins = insts[k]
            t = ins.get('type')
            if fvar and t in ('cond_zero', 'cond_not_zero') and ins.get('var') == fvar:
                jumps = (phase != 0) if t == 'cond_zero' else (phase == 0)
                if jumps:
                    work.append(ins['target'])
                    break
                k += 1
                continue
            if isinstance(ins.get('target'), int):
                work.append(ins['target'])
            if t == 'stop':
                break
            if t == 'jump' and not (k and insts[k - 1].get('type') == 'begin_override'):
                break
            k += 1
    return [insts[k] for k in sorted(seen)]


def build_graph(flag):
    edges = {0: collections.defaultdict(set), 1: collections.defaultdict(set)}
    setters = set()
    for kind, key, insts in scumm_reader.iter_all_scripts():
        src = ('S', key[0]) if kind == 'SC' else (('R', key[0]) if kind == 'OC' else ('V', key[0]))
        for phase in (0, 1):
            for ins in _reach(insts, flag, phase):
                t = ins.get('type')
                room = None
                if t == 'load_room':
                    v = _lit(ins['room'])
                    if v:
                        edges[phase][src].add(('V', v))
                elif t == 'load_room_with_ego':
                    room = _lit(ins['room'])
                elif t == 'put_actor_in_room' and _is_ego(ins['actor']):
                    room = _lit(ins['room'])
                elif t in ('start_script', 'chain_script'):
                    v = _lit(ins['script'])
                    if v is not None and v < 200:      # 200+ = room-local
                        edges[phase][src].add(('S', v))
                elif (flag is not None and phase == 0 and t == 'move'
                      and ins.get('result') == {'type': 'bit', 'id': flag}
                      and _lit(ins.get('value'))
                      and (kind == 'SC' or key[1] == 'EN')):
                    # a global script, or a room whose ENTRY sets it: being
                    # there means phase 1.  A local or object script that
                    # sets it is one event among the room's others.
                    setters.add(src)
                if room:
                    edges[phase][src].add(('R', room))
                    edges[phase][('R', room)].add(('V', room))
    # a room script that sets the flag starts phase 1 for the whole room
    setters |= {('R', n) for k, n in list(setters) if k == 'V'}
    return edges, setters


def bfs(edges, starts, stop=()):
    seen, work = set(), list(starts)
    while work:
        n = work.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in stop and n not in starts:
            continue
        work.extend(edges.get(n, ()))
    return seen


def rooms(nodes, kinds='RV'):
    return sorted({n for k, n in nodes if k in kinds})


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--start', type=int, default=1, help='boot script (default SC_1)')
    ap.add_argument('--seam', type=int, required=True, help='global script that starts cart 2')
    ap.add_argument('--phase-bit', type=int, help='Bit[] id of a game-wide phase flag')
    ap.add_argument('--phase1-scripts', type=int, nargs='*', default=[],
                    metavar='N',
                    help='global scripts a human found reachable only in '
                         'phase 1 although no flag guards them (e.g. started '
                         'by a draft the player learns late): treated as '
                         'phase-flag setters')
    ap.add_argument('--check', nargs=2, metavar=('CART1', 'CART2'),
                    help="compare with these game.json carts")
    args = ap.parse_args()

    edges, setters = build_graph(args.phase_bit)
    setters |= {('S', n) for n in args.phase1_scripts}
    seam = ('S', args.seam)
    c1 = bfs(edges[0], [('S', args.start)], stop=setters | {seam})
    c1.discard(seam)
    c2_0 = bfs(edges[0], [seam], stop=setters)
    entries = [n for n in setters if n in c2_0]
    c2_1 = bfs(edges[1], entries)
    only1 = set(rooms(c1)) - set(rooms(c2_0))

    print(f"phase-flag setters: {sorted(setters)}")
    print(f"cart 1 ({len(rooms(c1))} rooms): {rooms(c1)}")
    print(f"cart 2 before the flag ({len(rooms(c2_0))}): {rooms(c2_0)}")

    # phase 1 from cart 2, stopping at cart-1-only rooms: the first-hop leaks
    seen, work = set(), list(entries)
    leaks = collections.defaultdict(set)
    while work:
        n = work.pop()
        if n in seen:
            continue
        seen.add(n)
        for m in edges[1].get(n, ()):
            if m[0] in 'RV' and m[1] in only1:
                leaks[m].add(n)
            else:
                work.append(m)
    print(f"cart 2 after the flag, short of cart-1-only rooms: {rooms(seen)}")
    print("first-hop phase-1 edges into cart-1-only rooms (review each):")
    for m, srcs in sorted(leaks.items()):
        what = 'view only' if m[0] == 'V' else 'ego enters'
        print(f"  room {m[1]:3d} ({what}) <- {sorted(srcs)}")
    print(f"(full phase-1 closure, unreviewed: {len(rooms(c2_1))} rooms)")

    if args.check:
        carts = {c['id']: {r['scumm_id'] for r in c['rooms']}
                 for c in GamePaths().manifest()['carts']}
        for cid, need in ((args.check[0], set(rooms(c1))),
                          (args.check[1], set(rooms(c2_0)) | set(rooms(seen)))):
            missing = sorted(need - carts[cid])
            print(f"--check {cid}: {'OK' if not missing else f'MISSING {missing}'}")


if __name__ == '__main__':
    main()
