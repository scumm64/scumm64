"""Game globals that only ever hold a ROOM NUMBER, derived from the whole game.

A literal compared against such a global is a room id, never an object id, so
the comparison-RHS object remap (ls.py / oc.py, via
opcodes.cmp_rhs_is_object_id) must leave it alone.  This extends
opcodes.NON_OBJECT_ENGINE_VARS, which lists the v4/v5 *engine* vars with that
property, to the *script* globals a game uses as copies of VAR_ROOM, for
example MI1's "previous room" (SC_007: `Var[101] = VAR_ROOM`).  Room 61's
entry script tests `Var[101] == 85` (arrived from the Melee map), and 85 is
also a SCUMM object id, so the literal was rewritten to its compact id 69 and
the test could never pass.

Derived, not listed: a global qualifies when EVERY write to it anywhere in
the game (global scripts, room scripts, object scripts) is `g = VAR_ROOM`.
Nothing game-specific is named here, so any v4/v5 title gets the same rule.

Conservative on purpose:
  * any other write kind (a move of another value, any op with a result,
    increment/decrement, set_var_range) disqualifies the global;
  * an indexed write `Var[base + x]` disqualifies every global it can reach:
    exactly base+x when x is a literal, every global >= base when x is not;
  * a global that is never written is not included (nothing proves it
    holds a room).
The scan reads the ORIGINAL bytecode through the dialect reader
(tools/lib/scumm_reader.py), so a write the converter later drops still counts.
It read the descumm-derived IR (data/<game>/ir/) until 2026-10-05 — same
result on MI1; a game without IR (Loom) no longer scans an empty tree.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import os
import sys
from functools import lru_cache
from typing import FrozenSet

sys.path.insert(0, str(TOOLS))
from scumm_reader import iter_all_scripts as _iter_all_scripts  # noqa: E402

VAR_ROOM_GID = 4
_RMW_OPS = ('increment', 'decrement')


def _is_var_room(ref) -> bool:
    return (isinstance(ref, dict) and ref.get('type') == 'global'
            and ref.get('id') == VAR_ROOM_GID)


@lru_cache(maxsize=1)
def room_holding_globals() -> FrozenSet[int]:
    room_writes = set()      # gids written with `= VAR_ROOM`
    other_writes = set()     # gids written with anything else
    open_floor = None        # lowest base of a variable-indexed write

    def write(dst, is_room, span=1):
        nonlocal open_floor
        if not isinstance(dst, dict):
            return
        if dst.get('type') == 'global' and isinstance(dst.get('id'), int):
            if is_room:
                room_writes.add(dst['id'])
            else:
                other_writes.update(range(dst['id'], dst['id'] + span))
        elif dst.get('type') == 'indexed':
            # A literal index is folded by the reader into a plain global,
            # so an 'indexed' destination always has a runtime index.
            base = dst.get('base')
            if not isinstance(base, int):
                open_floor = 0           # unknown shape: trust nothing
            elif open_floor is None or base < open_floor:
                open_floor = base

    for _kind, _key, insts in _iter_all_scripts():
        for i in insts:
            t = i.get('type')
            if 'result' in i:
                write(i['result'],
                      t == 'move' and _is_var_room(i.get('value')),
                      i.get('count', 1) if t == 'set_var_range' else 1)
            elif t in _RMW_OPS:
                write(i.get('var'), False)
    return frozenset(g for g in room_writes - other_writes
                     if g != VAR_ROOM_GID
                     and (open_floor is None or g < open_floor))
