"""SCUMM Local[7..MAX_LOCAL]: which scripts need a VM local frame.

SCUMM64 VM slots hold Local[0..6] natively.  Since 2026-10-17 the VM also holds
Local[7..MAX_LOCAL] itself, in a per-slot FRAME from a small pool
(docs/archive/plan_vm_high_locals.md, src/vm/vm_local_frames.inc).  A script whose
top local is >= 7 starts with OP_LOCALS, which claims the frame; after that
OP_LDL / OP_STL reach Local[7..] like any other local, and the local-array
opcodes reach the frame through ext_hi = 0.

This module replaces high_local_pool.py, which remapped those locals onto
reserved SCUMM globals.  That design shared storage between script NUMBERS,
so two running instances of one script (Indy3 SC_073 starts SC_56 twice)
collided, and it cost 11 of MI1's globals.

MAX_LOCAL is per game (game.json limits.max_local, also read by
tools/build/gen_game_limits.py for the engine): the frame size is
2 * (MAX_LOCAL - 6).  A script past it is a build error, never a silent drop.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import os
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

import sys as _sys
_sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402
from scumm_reader import iter_all_scripts as _iter_all_scripts  # noqa: E402
from scumm2mi64.local_arrays import constant_local_arrays  # noqa: E402

# SCUMM64 slot native local capacity: Local[0..MAX_NATIVE_LOCAL] live in the slot.
MAX_NATIVE_LOCAL = 6

# Keys for a room's entry/exit scripts (LS numbers are >= 200).  EN fills
# Local[6..8] in Loom's room 41.
EN_KEY, EX_KEY = 0, 1

# Args travel through Global[20..24] (global_space.arg_staging).  An arg past
# that window rides in global_space.arg_overflow (optional; arg 5 in its
# first slot, ...) and the callee's prologue copies it into Local[5..].
# MI1's only user is room 011's LS_201 (the vista rock's arc, 8 args).
ARG_WINDOW = 5


def max_local() -> int:
    """game.json limits.max_local: the top local the VM frame holds."""
    return GamePaths().manifest()['limits']['max_local']


def arg_overflow() -> List[int]:
    """game.json global_space.arg_overflow: staging globals for args >= 5."""
    return list(GamePaths().manifest()['global_space'].get('arg_overflow', []))


@lru_cache(maxsize=1)
def global_arg_overflow() -> Dict[int, Dict[int, int]]:
    """{global script num: {arg index: staging global}} for every GLOBAL
    script some call site starts or chains with more than ARG_WINDOW args
    (literal callee id only).  The slots come from global_space.arg_overflow,
    the same window room-local callees use (convert_scripts.py); a game that
    reserves too few keeps the ARG_WINDOW cap for that callee and the extra
    args are dropped, with a warning.  Indy3's SC_89 (the flight-map route,
    7 args from SC_084/091/110) and SC_132 (6, from SC_131) are the first
    users; MI1 and Loom have no such call, so their bytecode is unchanged.
    Read by util.arg_stage_global (callers) and build_global_scripts.
    compute_prologue_arg_count (the callee's prologue)."""
    arity: Dict[int, int] = {}
    for _kind, _key, insts in _iter_all_scripts():
        for ins in insts:
            if ins.get('type') not in ('start_script', 'chain_script'):
                continue
            s = ins.get('script')
            if not (isinstance(s, dict) and s.get('type') == 'literal'):
                continue
            num = s.get('value')
            if not isinstance(num, int) or num >= 200:
                continue
            n = len(ins.get('args') or [])
            if n > arity.get(num, 0):
                arity[num] = n
    ovg = arg_overflow()
    out: Dict[int, Dict[int, int]] = {}
    for num, n in sorted(arity.items()):
        if n <= ARG_WINDOW:
            continue
        want = n - ARG_WINDOW
        if len(ovg) < want:
            print(f"    WARNING: SC_{num:03d} is called with {n} args but "
                  f"global_space.arg_overflow has {len(ovg)} slots for the "
                  f"{want} past {ARG_WINDOW}; args {ARG_WINDOW + len(ovg)}.."
                  f"{n - 1} are dropped")
        out[num] = {ARG_WINDOW + i: ovg[i]
                    for i in range(min(want, len(ovg)))}
    return out


def _local_ids(o, ids):
    if isinstance(o, dict):
        if o.get('type') == 'local' and isinstance(o.get('id'), int):
            ids.add(o['id'])
        for v in o.values():
            _local_ids(v, ids)
    elif isinstance(o, list):
        for v in o:
            _local_ids(v, ids)


def _local_array_ids(insts) -> set:
    """Locals a script reaches only through ARRAYS (plan M2.9b):
      * every member of a setVarRange(Local[n], k, ...) span — _local_ids
        sees just Local[n];
      * (constant arrays — local_arrays.py — are skipped entirely: they
        become inline OP_LDTAB tables and need no storage)
      * for a script that indexes its locals (Local[n + Var[i]], reader base
        0x4000|n), every local from n up to the end of the setVarRange spans
        that fill it."""
    out, bases = set(), set()
    const = constant_local_arrays(insts)

    def walk(o):
        if isinstance(o, dict):
            b = o.get('base')
            if (o.get('type') == 'indexed' and isinstance(b, int)
                    and 0x4000 <= b < 0x8000):
                if b - 0x4000 not in const:
                    bases.add(b - 0x4000)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    const_fills = {off for off, _v in const.values()}
    spans = []
    for ins in insts:
        res = ins.get('result')
        if ins.get('offset') in const_fills and ins.get('type') == 'set_var_range':
            continue
        if (ins.get('type') == 'set_var_range' and isinstance(res, dict)
                and res.get('type') == 'local'
                and isinstance(ins.get('count'), int)):
            spans.append((res['id'], res['id'] + ins['count']))
        walk(ins)
    for lo, hi in spans:
        out.update(range(lo, hi))
    if bases:
        top = max([b for b in bases]
                  + [hi - 1 for lo, hi in spans if lo in bases])
        out.update(bases)
        out.update(range(min(bases), top + 1))
    return out


@lru_cache(maxsize=1)
def _high_locals_by_key() -> Dict[Tuple, List[int]]:
    """Scan the game's original bytecode once (dialect reader, every copy on
    every disk): {script_key: sorted high-local ids (> MAX_NATIVE_LOCAL),
    read or written}.  Global scripts key as ('G', num); room-local LS_
    scripts as ('R', room, num), EN/EX as ('R', room, EN_KEY/EX_KEY).  OC
    handlers are not scanned: a Local[7+] in one is dropped with a warning
    by the emit paths (none in MI1, Loom or Indy3, 2026-10-17)."""
    out: Dict[Tuple, set] = {}
    for kind, key, insts in _iter_all_scripts():
        if kind == 'SC':
            k = ('G', key[0])
        elif kind == 'ROOM' and key[1].startswith('LS_'):
            k = ('R', key[0], int(key[1][3:]))
        elif kind == 'ROOM' and key[1] in ('EN', 'EX'):
            k = ('R', key[0], EN_KEY if key[1] == 'EN' else EX_KEY)
        else:
            continue
        # Constant local arrays become inline OP_LDTAB tables and their fills
        # are dropped: they need no storage.
        const_fills = {off for off, _v in constant_local_arrays(insts).values()}
        body = [i for i in insts if i.get('offset') not in const_fills
                or i.get('type') != 'set_var_range']
        ids = set()
        _local_ids(body, ids)
        arr = _local_array_ids(insts)
        ids |= arr
        _USED.setdefault(k, set()).update(ids)
        if arr or const_fills or any(
                i.get('type') == 'set_var_range'
                and (i.get('result') or {}).get('type') == 'local'
                for i in insts):
            _ARRAYS.add(k)
        hi = {i for i in ids if i > MAX_NATIVE_LOCAL}
        if hi:
            out.setdefault(k, set()).update(hi)
    return {k: sorted(v) for k, v in out.items()}


# Filled by _high_locals_by_key: every local a script touches, and the scripts
# that reach locals through arrays.
_USED: Dict[Tuple, set] = {}
_ARRAYS: set = set()

# Native locals a high local may move into: past the arg window, so no
# caller's argument lands there (an overflow arg does, but then the script
# reads it and the slot is not free).
_SPARE_NATIVE = tuple(range(ARG_WINDOW, MAX_NATIVE_LOCAL + 1))


@lru_cache(maxsize=1)
def _compact_enabled() -> bool:
    """game.json limits.compact_high_locals (opt-in: it renumbers bytecode)."""
    return bool(GamePaths().manifest()['limits'].get('compact_high_locals'))


def low_remap(key) -> Dict[int, int]:
    """{high local: spare native local} when ALL of the script's Local[7+]
    fit in native locals it never touches (5..6), else {}.  Such a script
    needs no frame: the pool is small (MI2: 5 frames) and a script waiting
    for one at its OP_LOCALS does nothing at all.  MI2 room 66 (the wreck):
    four LS_204 fish and LS_203 hold all five, so the room's verb script
    LS_207 (Local[9] only) parked on every click and "Swim to" never swam.
    Scripts with local arrays keep their layout."""
    if not _compact_enabled():
        return {}
    key = tuple(key)
    his = _high_locals_by_key().get(key, [])
    if not his or key in _ARRAYS:
        return {}
    free = [n for n in _SPARE_NATIVE if n not in _USED.get(key, ())]
    if len(his) > len(free):
        return {}
    return dict(zip(his, free))


def remap_insts(insts, remap: Dict[int, int]):
    """Rename the script's locals per low_remap (IR rewrite)."""
    if not remap:
        return insts

    def walk(o):
        if isinstance(o, dict):
            if o.get('type') == 'local' and o.get('id') in remap:
                return {**o, 'id': remap[o['id']]}
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o
    return [walk(i) for i in insts]


def needs_frame(key) -> bool:
    """True when the script `key` touches Local[7+]: it gets OP_LOCALS.
    Raises when it touches a local past the game's MAX_LOCAL."""
    his = _high_locals_by_key().get(tuple(key), [])
    if his and his[-1] > max_local():
        raise RuntimeError(
            f"high locals: {key} uses Local[{his[-1]}] but game.json "
            f"limits.max_local is {max_local()} — raise it (the VM frame "
            f"is 2*(max_local-6) bytes; gen_game_limits.py checks the pool "
            f"still fits $1D46-$1D9F)")
    return bool(his) and not low_remap(key)


def begin_script(conv, key) -> None:
    """Bind a converter to script `key`: emit OP_LOCALS (before any local
    access, ahead of the arg prologue) when it needs a frame.  A script whose
    high locals move into spare native ones (low_remap) instead zeroes those:
    SCUMM starts every non-arg local at 0, and a native local of a reused or
    chained-into slot holds whatever was there."""
    from scumm2mi64.opcodes import OP_LOCALS, OP_LDI, OP_STL
    conv.has_frame = needs_frame(key)
    conv.low_local_remap = low_remap(key)
    if conv.has_frame:
        conv.emit(OP_LOCALS)
    for n in sorted(conv.low_local_remap.values()):
        conv.emit(OP_LDI, 0, 0)
        conv.emit(OP_STL, n)


if __name__ == '__main__':
    for k, hi in sorted(_high_locals_by_key().items(), key=str):
        print(k, hi)
