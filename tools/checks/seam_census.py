#!/usr/bin/env python3
"""Seam census for a multi-cart game (Zak FM-Towns first; MI2-shaped data).

For every literal room change in every script (loadRoom, loadRoomWithEgo,
putActorInRoom, Resource.* preloads excluded), and every
cart that carries that script, report the target rooms the cart does NOT
carry.  Each hit is either a seam (a cart swap is needed there) or a gap in
the cart plan (a room missing from a cart that should carry it).

Pseudo-room aliases (>= 128) resolve to their host through the game's
pseudorooms.json.  A room script runs on every cart that carries its room;
a global script or an object handler's room decides likewise; global
scripts run on every cart.

    python3 tools/checks/seam_census.py --game zak-towns            # summary
    python3 tools/checks/seam_census.py --game zak-towns --verbose  # every site

Variable targets (loadRoomWithEgo(Var[314], Var[315], ...)) are listed
separately with --var: the census cannot resolve them.

Read-only: needs `make unpack` and descumm (on PATH, or /usr/games/descumm).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402

from toolpath import DESCUMM  # noqa: E402
ROOM_OPS = [
    # v3 loadRoomWithEgo(obj, room, x, y); v4/v5 dumps show (obj, room)
    (re.compile(r'loadRoomWithEgo\((?:[^,()]+),(\d+)[,)]'), 'loadRoomWithEgo'),
    # a scene load, not Resource.loadRoom (a preload)
    (re.compile(r'(?<![.\w])loadRoom\((\d+)\)'), 'loadRoom'),
    (re.compile(r'putActorInRoom\((?:[^,()]+),(\d+)\)'), 'putActorInRoom'),
]


def descumm(path, oc=False, version=3):
    if oc:
        args = [DESCUMM, f'-{version}', '-z', '-o', str(path)]
        return subprocess.run(args, capture_output=True, text=True).stdout
    # descumm reads the small-header (6/7-byte) blocks itself; stripping
    # them and passing -u misaligns it.
    return subprocess.run([DESCUMM, f'-{version}', '-z', str(path)],
                          capture_output=True, text=True).stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--game', required=True)
    ap.add_argument('--verbose', action='store_true')
    a = ap.parse_args()
    gp = GamePaths(a.game)
    man = gp.manifest()
    plan = man['limits']['object_cart_plan']['carts']
    carts = {c: set(v) for c, v in plan.items()}
    pseudo = json.loads((gp.base / 'pseudorooms.json').read_text())
    host = {al: int(h) for h, als in pseudo.items() if not h.startswith('_')
            for al in als}
    unpacked = gp.unpacked

    def resolve(r):
        return host.get(r, r)

    hits = defaultdict(list)    # (cart, target_host) -> [site]
    for lf in sorted(unpacked.glob('DISK*/LE/LF_*')):
        ro = lf / 'RO'
        room = int(lf.name[3:]) if ro.is_dir() else None
        on = ([c for c, rs in carts.items() if room in rs] if room is not None
              else list(carts))
        srcs = []
        if ro.is_dir():
            srcs += [(p, False, f'room {room} {p.stem}')
                     for p in sorted((ro / 'scripts').glob('*.dmp'))]
            srcs += [(p, True, f'room {room} obj {p.parent.name}')
                     for p in sorted((ro / 'objects').glob('*/OC.dmp'))]
        srcs += [(p, False, f'{p.stem} (global)')
                 for p in sorted(lf.glob('SC_*.dmp'))]
        for path, oc, label in srcs:
            gl = path.name.startswith('SC_')
            where = list(carts) if gl else on
            text = descumm(path, oc=oc)
            for line in text.splitlines():
                for rx, op in ROOM_OPS:
                    for m in rx.finditer(line):
                        t = int(m.group(1))
                        if t == 0:
                            continue
                        h = resolve(t)
                        for c in where:
                            if h not in carts[c]:
                                hits[(c, h)].append(
                                    f'{label}: {op}({t}{"->" + str(h) if h != t else ""})'
                                    f'  {line.strip()[:70]}')
    missing_anywhere = {h for (_c, h) in hits
                        if not any(h in rs for rs in carts.values())}
    by_cart = defaultdict(dict)
    for (c, h), sites in hits.items():
        by_cart[c][h] = sites
    for c in sorted(by_cart):
        print(f'== cart {c}: {len(by_cart[c])} target rooms not carried')
        for h in sorted(by_cart[c]):
            sites = by_cart[c][h]
            tag = ' (on NO cart)' if h in missing_anywhere else ''
            print(f'  room {h}{tag}: {len(sites)} site(s)')
            for s in (sites if a.verbose else sites[:3]):
                print(f'      {s}')
            if not a.verbose and len(sites) > 3:
                print(f'      ... {len(sites) - 3} more')


if __name__ == '__main__':
    main()
