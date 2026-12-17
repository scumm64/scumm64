"""Whole-game SCUMM script scan.

Enumerates EVERY script the build can convert — global SC_*, room EN/EX/LS_*,
and object-code (OC) verb handlers — by disassembling the original .dmp
binaries with ScummV5Reader, and extracts cross-cutting facts:

  * scan_global_usage()  — which SCUMM globals the game itself reads/writes
                           (direct refs, set_var_range spans, indexed bases).
                           This is the ground truth that converter-owned global
                           claims (arg_overflow, class bits, _global_remap
                           targets) must be checked against. Scanning the
                           data/ir/ JSON tree is NOT sufficient: OC scripts
                           have no IR, and the IR is lossy for some ops.
  * scan_class_usage()   — every (obj, class) pair touched by setClass /
                           classOfIs, with set/tested provenance. Input to
                           class_alloc.py.

The scan is deterministic (sorted path iteration) and read-only.

History: three hand-maintained allocation systems (util._global_remap,
the old high_local_pool reserve, the --class-bit-map pins) each "verified"
their globals free by different partial methods, and ended up overlapping
(Global[176] class bits vs SC_002's overflow Local[7]; ~26 pool slots vs
remap targets). This module exists so every future verification runs against
the same complete corpus.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Set, Tuple

_RE_DIR = TOOLS / 'convert/re'
if str(_RE_DIR) not in sys.path:
    sys.path.insert(0, str(_RE_DIR))
_TOOLS_DIR = TOOLS
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from game_paths import GamePaths  # noqa: E402
from source_patches import dmp_bytes  # noqa: E402  (patches.json source_patches)

_DEFAULT_UNPACKED = GamePaths().unpacked


# The corpus walk lives in tools/lib/scumm_reader.py so tools that must not import
# the whole converter package (gen_object_defs_wholegame.py) can share it.
from scumm_reader import (  # noqa: E402
    disasm as _disasm, iter_all_scripts as _iter_all_scripts,
    oc_handlers as _oc_handlers)


def iter_all_scripts(unpacked_dir: Optional[Path] = None,
                     ) -> Iterator[Tuple[str, Tuple, List[Dict]]]:
    """See scumm_reader.iter_all_scripts (default: the active game)."""
    return _iter_all_scripts(unpacked_dir or _DEFAULT_UNPACKED)


# ---------------------------------------------------------------------------
# Global-variable usage
# ---------------------------------------------------------------------------

def _walk_var_refs(o, on_global, on_indexed):
    if isinstance(o, dict):
        t = o.get('type')
        if t == 'global' and isinstance(o.get('id'), int):
            on_global(o['id'])
        elif t == 'indexed' and isinstance(o.get('base'), int):
            on_indexed(o['base'])
            _walk_var_refs(o.get('index'), on_global, on_indexed)
            return
        for v in o.values():
            _walk_var_refs(v, on_global, on_indexed)
    elif isinstance(o, list):
        for v in o:
            _walk_var_refs(v, on_global, on_indexed)


def scan_global_usage(unpacked_dir: Optional[Path] = None) -> Dict:
    """Return the game's own SCUMM-global footprint:
      {
        'direct':  {gid: ref_count},          # plain Var[gid] reads/writes
        'ranges':  [(start_gid, count), ...], # set_var_range spans (writes!)
        'indexed': {base_gid, ...},           # Var[base + Var[i]] — open-ended
        'max_bit': int,                       # highest Bit[] index referenced
      }
    All ids are RAW SCUMM ids (pre-_global_remap). To get the footprint in
    SCUMM64's global space, map each id through util._global_remap and expand
    ranges/indexed conservatively.
    """
    direct: Dict[int, int] = {}
    ranges: List[Tuple[int, int]] = []
    indexed: Set[int] = set()
    max_bit = -1

    def on_global(gid):
        direct[gid] = direct.get(gid, 0) + 1

    def on_indexed(base):
        indexed.add(base)

    def walk_bits(o):
        nonlocal max_bit
        if isinstance(o, dict):
            if o.get('type') == 'bit' and isinstance(o.get('id'), int):
                max_bit = max(max_bit, o['id'])
            for v in o.values():
                walk_bits(v)
        elif isinstance(o, list):
            for v in o:
                walk_bits(v)

    for _kind, _key, insts in iter_all_scripts(unpacked_dir):
        for inst in insts:
            _walk_var_refs(inst, on_global, on_indexed)
            walk_bits(inst)
            if inst.get('type') == 'set_var_range':
                res = inst.get('result', {})
                if (isinstance(res, dict) and res.get('type') == 'global'
                        and isinstance(inst.get('count'), int)):
                    ranges.append((res['id'], inst['count']))

    return {'direct': direct, 'ranges': ranges,
            'indexed': indexed, 'max_bit': max_bit}


def game_effective_globals(usage: Dict) -> Set[int]:
    """Expand a scan_global_usage() result into the set of SCUMM64 global slots
    the game's own scripts touch AFTER conversion: applies _global_remap to
    direct refs and expands set_var_range spans (remapping each member).
    A global that lives in a RAM array (global_map.json array_members) has
    no table slot at all, as global_space.game_footprint already treats it."""
    from scumm2mi64.util import _global_remap
    from scumm2mi64 import game_config as _gc
    members = _gc.array_members()
    eff: Set[int] = set()
    for gid in usage['direct']:
        if gid not in members:
            eff.add(_global_remap.get(gid, gid))
    for start, count in usage['ranges']:
        for gid in range(start, start + count):
            if gid not in members:
                eff.add(_global_remap.get(gid, gid))
    return {g for g in eff if 0 <= g <= 255}


# ---------------------------------------------------------------------------
# Class usage (input to class_alloc.py)
# ---------------------------------------------------------------------------

def _literal(ref) -> Optional[int]:
    if isinstance(ref, int):
        return ref
    if isinstance(ref, dict) and ref.get('type') == 'literal':
        return ref.get('value')
    return None


_VAR_ME_GID = 7  # SCUMM VAR_ME: "the object this OC belongs to"


def room_object_ids(room_dir) -> set:
    """SCUMM ids of the objects one room owns."""
    out = set()
    for od in (Path(room_dir) / 'RO' / 'objects').glob('*'):
        head = od.name.split('_', 1)[0]
        if od.is_dir() and head.isdigit():
            out.add(int(head))
    return out


def scan_room_class_tests(room_dir) -> Dict[int, set]:
    """{base_class: {scumm_obj_id, ...}} for every classOfIs test in
    one room's own scripts (EN/EX/LS_NNN plus its object verb handlers).

    Used to resolve a `setClass(<variable>, [C])` — SCUMM's per-object class
    bitfield is indexed by a runtime value, but SCUMM64 stores each mutable class
    in a fixed packed bit, so a variable object has no single storage slot.
    The objects the SAME ROOM tests with class C are the only ones the write
    can be observed on, so emitting one compare-and-write per tested object is
    equivalent to the real thing, and small (rooms test a handful).
    (Room 18's LS_202 ties a rope to `Local[1]` and clears class 6 on it;
    LS_201/LS_203 test exactly objects 254 and 255 with class 6.)

    A test through a VARIABLE object (`classOfIs(Local[3], [131])`) can
    observe the class on any object the variable names, so it makes every
    object the room owns a candidate for that class; the caller keeps only
    those with a storage bit.  Room 4 (Loom) marks an examined owl hole with
    `setClass(Local[0], [131])` and replays the draft by walking holes
    171..174 with `classOfIs(Local[3], [131])` — no LITERAL test of class 3
    anywhere, so the mark was dropped and every hole sang one note.
    """
    room_dir = Path(room_dir)
    out: Dict[int, set] = {}
    room_objs = room_object_ids(room_dir)

    def collect(insts):
        for inst in insts:
            if inst.get('type') != 'class_of_is':
                continue
            obj = _literal(inst.get('obj', {}))
            objs = room_objs if obj is None else {obj}
            for cls_ref in inst.get('classes', []):
                cls = _literal(cls_ref)
                if cls is not None:
                    out.setdefault(cls & 0x7F, set()).update(objs)

    for dmp in sorted((room_dir / 'RO' / 'scripts').glob('*.dmp')):
        data = dmp_bytes(dmp)
        magic = data[4:6] if len(data) >= 6 else b''
        hdr = 6 if magic in (b'EN', b'EX') else 7
        if len(data) <= hdr:
            continue
        try:
            collect(_disasm(data[hdr:]))
        except Exception:  # noqa: BLE001 — survey scan, skip unreadable
            continue
    for oc in sorted((room_dir / 'RO' / 'objects').glob('*/OC.dmp')):
        data = dmp_bytes(oc)
        for _off, hb in _oc_handlers(data):
            try:
                collect(_disasm(hb))
            except Exception:  # noqa: BLE001
                continue
    return out


def scan_class_usage(unpacked_dir: Optional[Path] = None) -> Dict:
    """Return {(scumm_obj_id, base_class): {'set': bool, 'tested': bool,
                                            'where': set of label strings,
                                            'unresolved': bool}}
    for every setClass/classOfIs across all scripts. base_class strips the
    0x80 polarity bit (getClass ignores it). VAR_ME objs inside an OC resolve
    to that OC's own object id. Pairs whose obj or class could not be resolved
    to a literal are returned under key (None, None) with 'where' provenance
    so the caller can fail loud instead of silently under-allocating."""
    out: Dict = {}

    def rec(obj, cls, kind_label, is_set):
        key = (obj, cls)
        e = out.setdefault(key, {'set': False, 'tested': False,
                                 'where': set(), 'unresolved': obj is None})
        e['set'] |= is_set
        e['tested'] |= not is_set
        e['where'].add(kind_label)

    for kind, key, insts in iter_all_scripts(unpacked_dir):
        label = f"{kind}:{':'.join(str(k) for k in key)}"
        oc_self = key[1] if kind == 'OC' else None
        for inst in insts:
            t = inst.get('type')
            if t not in ('set_class', 'class_of_is'):
                continue
            obj_ref = inst.get('obj', {})
            obj = _literal(obj_ref)
            if (obj is None and oc_self is not None
                    and isinstance(obj_ref, dict)
                    and obj_ref.get('type') == 'global'
                    and obj_ref.get('id') == _VAR_ME_GID):
                obj = oc_self
            for cls_ref in inst.get('classes', []):
                cls = _literal(cls_ref)
                if obj is None or cls is None:
                    rec(None, None, label, t == 'set_class')
                else:
                    rec(obj, cls & 0x7F, label, t == 'set_class')
    return out


def scan_var_tested_classes(unpacked_dir: Optional[Path] = None
                            ) -> Dict[int, set]:
    """{base_class: {label, ...}} for every classOfIs whose OBJECT is a
    variable (VAR_ME inside an OC counts as literal, as in scan_class_usage)
    and whose class is a literal.  Such a test can name ANY object, so a
    set-only (obj, class) pair is not provably unread when its class appears
    here — class_alloc's "var_tested_promote" option uses this."""
    out: Dict[int, set] = {}
    for kind, key, insts in iter_all_scripts(unpacked_dir):
        label = f"{kind}:{':'.join(str(k) for k in key)}"
        oc_self = key[1] if kind == 'OC' else None
        for inst in insts:
            if inst.get('type') != 'class_of_is':
                continue
            obj_ref = inst.get('obj', {})
            if _literal(obj_ref) is not None:
                continue
            if (oc_self is not None and isinstance(obj_ref, dict)
                    and obj_ref.get('type') == 'global'
                    and obj_ref.get('id') == _VAR_ME_GID):
                continue
            for cls_ref in inst.get('classes', []):
                cls = _literal(cls_ref)
                if cls is not None:
                    out.setdefault(cls & 0x7F, set()).add(label)
    return out


if __name__ == '__main__':
    usage = scan_global_usage()
    eff = game_effective_globals(usage)
    print(f"direct global ids: {len(usage['direct'])}, "
          f"ranges: {usage['ranges']}, indexed bases: {sorted(usage['indexed'])}, "
          f"max Bit[] = {usage['max_bit']}")
    free = sorted(set(range(256)) - eff)
    print(f"effective (post-remap) game footprint: {len(eff)} globals")
    print(f"slots with NO game usage: {len(free)} → {free}")
