#!/usr/bin/env python3
"""Find the rooms whose scripts call createBoxMatrix(), for the walkbox BFS.

WHY THIS EXISTS
---------------
`setBoxFlags(box, 128)` sets kBoxInvisible.  In SCUMM v4/v5 that flag does
NOT affect pathfinding: `Actor::walkActor` routes through `getNextBox()`,
which reads the precomputed BOXM matrix straight out of the room resource.
The flag is consulted in exactly one place — `Actor::adjustXYToBeInBox()`,
i.e. when *choosing a destination box*.  An actor standing in, or walking
through, a locked box is perfectly normal.

The one thing that makes a lock affect a path is an explicit
`createBoxMatrix()`, which rebuilds BOXM through `areBoxesNeighbors()` —
and that returns false the moment either box carries kBoxInvisible.  Rooms
that re-lock their boxes as a layout mechanism call it; everything else
never does.

SCUMM64's BFS used to mask locked boxes unconditionally, i.e. it behaved as if
createBoxMatrix() ran continuously.  That is right for the layout rooms and
wrong everywhere else, and the divergence is not cosmetic: room 12's entry
script locks boxes 9-12 whenever the monkey head is shut, and SC_091 (the
monkey-head-key cutscene) parks the ego at 876,80 — inside box 11, whose
only neighbour is the equally locked box 10.  In SCUMM you walk straight
back out over the static matrix; in SCUMM64 every click resolved to "no path"
and the player was sealed in permanently.

So the mask has to be conditional, and *which rooms rebuild the matrix* is
game knowledge.  It is derived here from the IR (the decompiled ORIGINAL
bytecode, so a call the converter later drops still counts) rather than
declared, so it cannot rot when a room is re-extracted.

Output: data/<game>/box_matrix_rooms.json, consumed by
tools/build/gen_game_limits.py -> GAME_BOXMATRIX_ROOMS in src/game/game_limits.inc,
read by gfx/walkbox_asm.s's box_locked_path.

Usage:
    python3 tools/unpack/extract_box_matrix_rooms.py          # active $SCUMM64_GAME
    python3 tools/unpack/extract_box_matrix_rooms.py -o PATH
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, add_game_arg  # noqa: E402

_ROOM_DIR_RE = re.compile(r'^LF_(\d+)$')


def scan_room(room_dir: Path) -> bool:
    """True if any script in this room's IR calls createBoxMatrix()."""
    for path in sorted(room_dir.glob('*.json')):
        try:
            with open(path) as f:
                doc = json.load(f)
        except (OSError, ValueError):
            continue
        insts = doc.get('instructions', doc) if isinstance(doc, dict) else doc
        if not isinstance(insts, list):
            continue
        for inst in insts:
            if not isinstance(inst, dict):
                continue
            if (inst.get('op') == 'generic'
                    and str(inst.get('scumm_op', '')) == 'createBoxMatrix'):
                return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    add_game_arg(ap)
    ap.add_argument('-o', '--output', help='output path (default: '
                                           'data/<game>/box_matrix_rooms.json)')
    ap.add_argument('--ir', action='store_true',
                    help="scan MI1's frozen descumm IR instead of the reader (legacy; "
                         "identical result, plan_vanilla_and_recipes.md M2)")
    args = ap.parse_args()

    gp = GamePaths(getattr(args, 'game', None))
    base = Path(gp.base)
    ir_rooms = base / 'ir' / 'rooms'
    rooms = []
    if args.ir and ir_rooms.is_dir():
        source = 'the IR'
        for room_dir in sorted(ir_rooms.iterdir()):
            m = _ROOM_DIR_RE.match(room_dir.name)
            if not m or not room_dir.is_dir():
                continue
            if scan_room(room_dir):
                rooms.append(int(m.group(1)))
    else:
        # No IR (plan_loom_ega_v3.md 2.12: never regenerated for a new
        # game) — scan with the dialect reader: matrixOps sub-op 4 in any
        # room / object script.  v3 has no matrixOps at all (0x30 is
        # setBoxFlags, which never rebuilds the matrix — ScummVM
        # o3_setBoxFlags), so a v3 game's list is empty by construction.
        source = 'the dialect reader'
        from scumm_reader import iter_all_scripts
        for kind, key, insts in iter_all_scripts():
            if kind in ('ROOM', 'OC') and any(
                    i.get('type') == 'matrix_ops' and i.get('sub') == 4
                    for i in insts):
                rooms.append(int(key[0]))

    # A pseudo-room runs its parent's scripts, so it inherits the parent's
    # answer.  (No MI1 room needs this today; it is here so adding one later
    # cannot silently give the pseudo-rooms the wrong pathing rule.)
    pseudo_path = base / 'pseudorooms.json'
    if pseudo_path.exists():
        with open(pseudo_path) as f:
            pseudo = json.load(f)
        for parent, children in pseudo.items():
            if int(parent) in rooms:
                rooms.extend(int(c) for c in children)

    rooms = sorted(set(rooms))
    bad = [r for r in rooms if not (1 <= r <= 254)]
    if bad:
        # 0 terminates the table and $FF is NO_BOX-adjacent noise; neither is
        # a real room id, but fail loudly rather than emit a broken table.
        sys.exit(f"extract_box_matrix_rooms: room id(s) out of range {bad}")

    out_path = Path(args.output) if args.output else base / 'box_matrix_rooms.json'
    doc = {
        "_comment": (
            f"Rooms whose scripts call createBoxMatrix(), harvested from {source} "
            "by tools/unpack/extract_box_matrix_rooms.py. SCUMM v4/v5 pathfinding "
            "reads the static BOXM matrix, so a setBoxFlags lock only gates "
            "DESTINATION selection (Actor::adjustXYToBeInBox) — it does not "
            "make a box impassable. createBoxMatrix() is the one call that "
            "rebuilds BOXM through areBoxesNeighbors(), which drops any pair "
            "where either box is kBoxInvisible; only in these rooms does a "
            "lock also gate the path. gfx/walkbox_asm.s's box_locked_path "
            "masks the BFS by the live flags for these rooms and ignores them "
            "everywhere else."),
        "box_matrix_rooms": rooms,
    }
    with open(out_path, 'w') as f:
        json.dump(doc, f, indent=2)
        f.write('\n')
    print(f"box-matrix rooms: {rooms or '(none)'} -> {out_path}")


if __name__ == '__main__':
    main()
