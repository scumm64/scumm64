#!/usr/bin/env python3
"""Report every explicit SCUMM actor scale the converted scripts set.

SCUMM's `actorOps setScale` (SCUMM64 sub-op ACTOROPS_SCALE) is the only source of
actor size variation besides the costume itself.  SCUMM64 does not scale at run
time: build_crt bakes the costume smaller instead (see `costume_scale_fracs`
there), driven by the per-actor
`scale` bytes in actor_config.json.  This tool finds the values to put there —
run it after converting new rooms, and add a `scale` to any actor it lists whose
value is not 255.

    python3 tools/checks/scan_actor_scales.py            # every converted room
    python3 tools/checks/scan_actor_scales.py --all      # include the 255 (full) ones

Actors named by a VARIABLE (`actor=Var[0]`) are printed separately: the actor id
is only known at run time, so those need a human to say which actors the calling
script passes in.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import re
import subprocess
import sys

_HERE = str(TOOLS)
_ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
import game_paths                                                  # noqa: E402

# "  00C5: 13 03 11 80 80     ACTOROPS_SCALE       actor=3"
_LINE = re.compile(r'^\s*[0-9A-F]{4}:\s+((?:[0-9A-F]{2} )+)\s*ACTOROPS_SCALE\s+actor=(\S+)')


def scan_room(scripts_json):
    """[(actor, scale)] for one room's scripts.json; actor may be 'Var[N]'."""
    out = []
    dis = subprocess.run([sys.executable, os.path.join(_HERE, 'convert/disasm_mi64.py'),
                          scripts_json, '--gaps'],
                         capture_output=True, text=True).stdout
    for line in dis.splitlines():
        m = _LINE.match(line)
        if not m:
            continue
        raw = m.group(1).split()
        # ... 11 <scale_x> <scale_y>: the scale byte is the one after the sub-op
        try:
            scale = int(raw[raw.index('11') + 1], 16)
        except (ValueError, IndexError):
            continue
        out.append((m.group(2), scale))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--all', action='store_true',
                    help='also list actors set to 255 (full size)')
    args = ap.parse_args()

    paths = game_paths.GamePaths()
    data_root = str(paths.base)
    cfg = {}
    try:
        cfg = json.load(open(os.path.join(data_root, 'actor_config.json')))
    except Exception:
        pass

    rooms_dir = str(paths.rooms)
    var_rows, hits = [], 0
    for name in sorted(os.listdir(rooms_dir)):
        sj = os.path.join(rooms_dir, name, 'scripts.json')
        if not os.path.exists(sj):
            continue
        room = re.search(r'room_(\d+)', name)
        room = str(int(room.group(1))) if room else name
        for actor, scale in scan_room(sj):
            if scale == 255 and not args.all:
                continue
            if not actor.isdigit():
                var_rows.append((room, name, actor, scale))
                continue
            hits += 1
            entry = (cfg.get('rooms', {}).get(room, {})
                        .get('actors', {}).get(actor, {}))
            have = entry.get('scale')
            costumes = entry.get('costumes')
            state = ('' if have == scale else
                     f'  <-- actor_config says {have!r}, ADD "scale": {scale}')
            print(f'room {room:>3} actor {actor:>2}  scale {scale:>3} '
                  f'({scale * 100 // 255:>3}%)  costumes={costumes}{state}')
    if var_rows:
        print('\nActor id is a variable — resolve by hand which actors the '
              'calling script passes:')
        for room, name, actor, scale in var_rows:
            print(f'room {room:>3} actor {actor:<9} scale {scale:>3} '
                  f'({scale * 100 // 255:>3}%)   [{name}]')
    if not hits and not var_rows:
        print('No explicit actor scales in the converted rooms.')


if __name__ == '__main__':
    main()
