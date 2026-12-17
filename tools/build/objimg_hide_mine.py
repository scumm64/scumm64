#!/usr/bin/env python3
"""Hide-miner: which objects can ever be ERASED (hidden) at runtime?

Feeds the objimg v2 "no-bg" strip in tools/build/build_crt.py. Every .objimg cell is
22 B = col,row + 10 B object half + 10 B baked-background half; the background
half is read ONLY when a script hides the object (setState state&$0F==0):
objimg_erase_object blits it at the baked cells, objimg_erase_object_at
(positioned objects, state bit 6) at the RoomObject position. An object no
shipped bytecode can ever hide never reads its background bytes — build_crt
strips them (12 B/cell, v2).

PARK-PAIR EXEMPTION (Slice B, the forest metaroom): a hide that is the
second half of a park pair — `OP_DRAW_OBJECT(obj, x >= room width)`
immediately followed by `OP_SETSTATE(obj, 0)` — never reads bg: the draw
positions the object off-room and sets state bit 6 (preserved by the
setState), so the drain's erase goes through the POSITIONED path at the
parked x and no-ops in the blit's column filter. Only unpaired hides (e.g.
the forest bridge's LS_203 `setState 502,0`, a genuine mid-scene hide at
the stamped position) count. This leans on two build invariants: (1)
build_room.py keeps every OP_DRAW_OBJECT target in the bundle's RoomObject
table (a scan miss would skip the positioning AND the bit-6 set), and (2)
objimg_draw.s blit_object refuses `v2 + erase` outright, so even a wrong
verdict degrades to a missing restore, never a corrupt blit.

Corpus (why two sources — see tools/convert/scumm2mi64/script_scan.py's warning that
the data/ir tree is NOT a complete corpus: OC scripts have no IR, and the IR
is lossy for some ops):

  * ROOM scripts — walk the CONVERTED bytecode in data/rooms/*/scripts.json
    (EN/EX/LS/OC all live in the one blob; ids are final SCUMM64 ids; per-room
    `_collision_sizes` applied) with scumm2mi64.util.iter_ops — the same
    OPCODE_SIZES invariant adjust_message_ids relies on. This is what caught
    the door bug: door Close verbs (`07 obj_lo obj_hi 00`) exist only in OC
    bytecode, never in IR.
  * GLOBAL scripts — walk the CONVERTED bytecode in
    data/<game>/global_scripts/global_scripts.bin (sliced by index.json), the
    same way rooms are walked.  The ORIGINAL global scripts are ALSO walked
    (through the dialect reader since plan_vanilla_and_recipes.md M2; MI1's
    frozen data/ir/global only with SCUMM64_HIDE_MINE_IR=1 or an explicit
    ir_global, for comparison), but only as an additive belt-and-braces
    source.  History: the IR is LOSSY for set_state (SC_025 /
    SC_026 emit a bare `{"op": "set_state"}` with NO obj and NO state), so an
    IR-only global corpus silently reported "nothing here can hide" for every
    door in the game.  That is the 2026-09-02 store-door bug: the storekeeper
    closes the shop door via `startScript(26, [door])` and SC_026's
    `setState(Local[0], 0)` is an OP_SETSTATE_VAR the IR walk could not see,
    so obj 121's background half was stripped, objimg_erase_object refused the
    v2 blob, and the door stayed drawn open forever (38 openable objects were
    mis-classified this way).

OP_SETSTATE_VAR with a hidden state makes the hidden object unknowable at
build time. If the site is in a ROOM's scripts (EN/EX/LS/OC), it is sound to
exclude just that room from stripping: room scripts die on room exit and an
erase only ever blits in the current room, so a room-local dynamic hide can
only erase that room's own objects (verified: none of the 7 shipped sites —
bar mug-pickup verbs + village street LS_209 — contain load_room, so none
survive into another room).

A GLOBAL-script dynamic hide could erase anything anywhere, so it is resolved
through its CALL SITES instead of failing the build outright: the arg-passing
ABI stages a global's Local[i] in Global[20+i] (`OP_LDI imm; OP_STG 20+i`)
immediately before `OP_START_GLOBAL n`, so every literal any caller can pass
to a dynamic-hide global is recoverable by a linear scan.  Those literals join
`hidden`.  A call site that stages its arg from a variable is NOT recoverable
-> assert_strippable() fails the build (strip would be unsound).

Synthetic objimg objects (id >= 1000, actor-animation frames) are erased by
the RA-table anim driver, not setState — build_crt always keeps their bg.

Usage:  python3 tools/build/objimg_hide_mine.py          # report
Import: mine() -> HideMine  (from repo root or src/: pass roots explicitly)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, collections, glob, json, os, re, sys

_TOOLS = str(TOOLS)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
from scumm2mi64.util import iter_ops           # noqa: E402
from scumm2mi64.opcodes import (OP_SETSTATE, OP_SETSTATE_VAR,  # noqa: E402
                                OP_DRAW_OBJECT, OP_LDI, OP_STG,
                                OP_START_GLOBAL)

_ROOT = os.path.dirname(_TOOLS)

# Global-script argument ABI (ls.py / build_global_scripts.py): a global's
# Local[i] is staged in Global[20+i] by the caller right before
# OP_START_GLOBAL.  Only the arg slots a dynamic-hide global can actually
# pass to setState matter, and no shipped global setStates past Local[1].
ARG_GLOBAL_BASE = 20
ARG_SLOTS = 2


class HideMine:
    def __init__(self):
        self.hidden = {}          # obj_id (SCUMM64) -> set of source tags
        self.bare_sites = []      # IR set_state ops the converter drops
        self.dynamic_rooms = {}   # scumm room id -> [sites]: room-local
                                  # OP_SETSTATE_VAR hides — exclude whole room
        self.var_hide_sites = []  # unresolvable AND unbounded (fatal for strip)
        self.unresolved_sites = []  # call sites staging an arg from a variable
        self.dyn_globals = {}     # global script id -> [OP_SETSTATE_VAR sites]
        self.arg_pool = set()     # every literal any caller passes to one
        self.resolved_args = 0    # call-site literals folded into `hidden`
        self.park_hides = 0       # pair-pattern hides exempted (never read bg)
        self.positioned = set()   # obj_id (SCUMM64) of every positioned
                                  # OP_DRAW_OBJECT target (x/y given, i.e.
                                  # not drawObject(obj,255,255)) — its
                                  # baked cells may be blitted elsewhere

    def never_hidden(self, obj_id):
        """True if no shipped bytecode can ever erase this object by id."""
        return obj_id not in self.hidden

    def room_strippable(self, scumm_room_id):
        """False if the room has a local dynamic hide (object unknowable) —
        no object of that room may be stripped."""
        return scumm_room_id not in self.dynamic_rooms

    def assert_strippable(self):
        if self.var_hide_sites:
            raise AssertionError(
                "objimg_hide_mine: a GLOBAL dynamic hide (OP_SETSTATE_VAR with "
                "hidden state) is reached from a call site that stages its "
                "object argument from a variable — the hidden object is "
                "unknowable, so the no-bg strip is unsound everywhere. "
                "Sites: " + ", ".join(sorted(set(self.var_hide_sites))))


def _load_id_map(obj_defs_path):
    """SCUMM id -> SCUMM64 id, replicating convert_scripts.py's two-pass rule
    (identity defaults first, explicit scumm_id remaps second so they win)."""
    defs = json.load(open(obj_defs_path))
    items = defs if isinstance(defs, list) else list(defs.values())
    # Hub carts: an object's real id is in id_by_cart, and its raw id is inert.
    from game_paths import GamePaths, apply_cart_ids
    if GamePaths().manifest()["limits"].get("object_cart_plan"):
        items = apply_cart_ids(items, None)
    id_map = {}
    for e in items:
        if isinstance(e, dict) and 'id' in e and 'scumm_id' not in e:
            id_map[int(e['id'])] = int(e['id'])
    for e in items:
        if isinstance(e, dict) and 'id' in e and 'scumm_id' in e:
            id_map[int(e['scumm_id'])] = int(e['id'])
    return id_map


def _span_kind(offset, sj):
    """Which script span of a scripts.json blob an offset falls in — for
    reporting and a possible EN-only strip."""
    spans = [(sj.get('entry_script', 0), 'EN')]
    if sj.get('exit_script') is not None:
        spans.append((sj['exit_script'], 'EX'))
    for e in sj.get('local_scripts', []):
        spans.append((e['offset'], f"LS_{e['script_num']}"))
    for e in sj.get('object_scripts', []):
        spans.append((e['offset'], f"OC_{e['obj_id']}v{e['verb']}"))
    spans.sort()
    kind = '?'
    for off, k in spans:
        if offset >= off:
            kind = k
    return kind


def _literal(x):
    if isinstance(x, dict) and x.get('type') == 'literal' and isinstance(x.get('value'), int):
        return x['value']
    if isinstance(x, int):
        return x
    return None


def _load_global_bytecode(index_path, blob_path):
    """script_id -> converted MI64 bytecode (list[int]).

    index.json `offset` is relative to the script's own 16K EF bank, and the
    blob is those banks concatenated in ascending bank order — see MEMORY
    "global_scripts_index_cart_relative".  Returns {} if either file is
    missing (the room-only corpus is still mined; callers report it)."""
    try:
        idx = json.load(open(index_path))
        blob = open(blob_path, 'rb').read()
    except Exception:
        return {}
    banks = [int(e['bank']) for e in idx.values() if 'bank' in e]
    if not banks:
        return {}
    base_bank = min(banks)
    out = {}
    for sid, e in idx.items():
        n = int(e.get('bytecode_size', 0))
        if n <= 0:
            continue
        off = (int(e['bank']) - base_bank) * 16384 + int(e['offset'])
        if off + n > len(blob):
            continue
        out[int(sid)] = list(blob[off:off + n])
    return out


def _scan_hides(bc, coll, m, tag, width=160, room_id=None, dyn_globals=None):
    """Walk one converted-bytecode blob for hide sites.

    `dyn_globals` is either None (room corpus: an OP_SETSTATE_VAR hide is
    room-local, so exclude the room) or a dict to record the site in (global
    corpus: the target is resolved later from the call sites)."""
    prev_draw = None          # (offset, obj, x) of the previous op iff 0x05
    for i, op in iter_ops(bc, coll):
        if op == OP_SETSTATE and i + 3 < len(bc):
            if (bc[i + 3] & 0x0F) == 0:
                obj = bc[i + 1] | (bc[i + 2] << 8)
                # park-pair exemption — see module docstring
                if (prev_draw is not None and prev_draw[0] == i - 6
                        and prev_draw[1] == obj and prev_draw[2] >= width):
                    m.park_hides += 1
                else:
                    m.hidden.setdefault(obj, set()).add(tag(i))
        elif op == OP_SETSTATE_VAR and i + 1 < len(bc):
            if (bc[i + 1] & 0x0F) == 0:
                if dyn_globals is None:
                    # room-local dynamic hide: can only erase THIS room's
                    # objects (room scripts die on exit; see module docstring)
                    m.dynamic_rooms.setdefault(room_id, []).append(tag(i))
                else:
                    dyn_globals.append(tag(i))
        if op == OP_DRAW_OBJECT and i + 5 < len(bc):
            prev_draw = (i, bc[i + 1] | (bc[i + 2] << 8),
                         bc[i + 3] | (bc[i + 4] << 8))
            m.positioned.add(prev_draw[1])
        else:
            prev_draw = None


def _resolve_start_global_args(bc, coll, m, tag):
    """Fold every literal a caller can pass to a dynamic-hide global into
    `hidden`.  The arg ABI is `OP_LDI imm16; OP_STG 20+i` (see ARG_GLOBAL_BASE)
    and the stores immediately precede OP_START_GLOBAL, so tracking the last
    literal written to each arg global is enough.  `None` means the slot was
    last written from something other than a literal (or never written since
    the last call) — unresolvable, so the site is fatal."""
    staged = [None] * ARG_SLOTS
    last_ldi = None
    for i, op in iter_ops(bc, coll):
        if op == OP_LDI and i + 2 < len(bc):
            last_ldi = bc[i + 1] | (bc[i + 2] << 8)
            continue
        if op == OP_STG and i + 1 < len(bc):
            slot = bc[i + 1] - ARG_GLOBAL_BASE
            if 0 <= slot < ARG_SLOTS:
                staged[slot] = last_ldi      # None when the value wasn't a literal
            last_ldi = None
            continue
        last_ldi = None
        if op == OP_START_GLOBAL and i + 1 < len(bc):
            sid = bc[i + 1]
            if sid not in m.dyn_globals:
                continue
            for slot, val in enumerate(staged):
                if val is None:
                    m.unresolved_sites.append(f"{tag(i)}->SC_{sid} arg{slot}")
                else:
                    m.hidden.setdefault(val, set()).add(f"{tag(i)}->SC_{sid}")
                    m.arg_pool.add(val)
                    m.resolved_args += 1


def mine(rooms_glob=None, ir_global=None, obj_defs=None):
    from game_paths import GamePaths
    _gp = GamePaths()
    rooms_glob = rooms_glob or os.path.join(str(_gp.rooms), '*', 'scripts.json')
    if ir_global is None and os.environ.get('SCUMM64_HIDE_MINE_IR', os.environ.get('MI64_HIDE_MINE_IR')) == '1':
        ir_global = str(_gp.ir_dir / 'global')
    obj_defs = obj_defs or str(_gp.object_defs)
    m = HideMine()

    # --- global scripts: converted bytecode (final SCUMM64 ids) ---
    # Mined BEFORE the rooms so m.dyn_globals is populated when the room pass
    # resolves OP_START_GLOBAL call sites.
    gbc = _load_global_bytecode(str(_gp.global_index), str(_gp.global_scripts_bin))
    for sid, bc in sorted(gbc.items()):
        sites = []
        _scan_hides(bc, {}, m, lambda i, s=sid: f"global/SC_{s:03d}@{i}",
                    dyn_globals=sites)
        if sites:
            m.dyn_globals[sid] = sites

    # --- room scripts: converted bytecode (EN/EX/LS/OC, final SCUMM64 ids) ---
    for f in sorted(glob.glob(rooms_glob)):
        try:
            sj = json.load(open(f))
        except Exception:
            continue
        bc = sj.get('bytecode')
        if not bc:
            continue
        room = os.path.basename(os.path.dirname(f))
        rm = re.search(r'room_(\d+)', room)
        room_id = int(rm.group(1)) if rm else -1
        coll = {int(k): v for k, v in (sj.get('_collision_sizes') or {}).items()}
        # room width in game px — DRAW_OBJECT x space; x >= width = parked
        try:
            width = int(json.load(open(os.path.join(
                os.path.dirname(f), 'room.json'))).get('width', 160))
        except Exception:
            width = 160
        tag = lambda i, r=room, s=sj: f"{r}/{_span_kind(i, s)}@{i}"  # noqa: E731
        _scan_hides(bc, coll, m, tag, width=width, room_id=room_id)
        _resolve_start_global_args(bc, coll, m, tag)

    # A global can also start a dynamic-hide global (SC_025/SC_026 are reached
    # from room OC verbs AND from other globals), so resolve their call sites
    # too — second pass, now that m.dyn_globals is complete.
    for sid, bc in sorted(gbc.items()):
        _resolve_start_global_args(bc, {}, m,
                                   lambda i, s=sid: f"global/SC_{s:03d}@{i}")

    # --- global scripts: original bytecode (or the IR), ADDITIVE ONLY ---
    # Literal setState(obj, 0) sites in the SOURCE scripts, SCUMM ids mapped
    # through the converter's id map.  They can only ever ADD known-literal
    # hides on top of the bytecode pass above — never the thing that decides
    # an object is strippable; non-literal sites are reported, not fatal.
    id_map = _load_id_map(obj_defs)

    if ir_global is None:
        from scumm_reader import iter_all_scripts
        seen = set()
        for kind, key, insts in iter_all_scripts():
            if kind != 'SC':
                break                       # iter_all_scripts yields SC first
            tag = f'global/SC_{key[0]:03d}'
            if key in seen:                 # the same script on another disk
                continue
            seen.add(key)
            for ins in insts:
                if ins.get('type') != 'set_state':
                    continue
                obj = _literal(ins.get('obj'))
                state = _literal(ins.get('state'))
                if obj is not None and state is not None:
                    if (state & 0x0F) == 0:
                        m.hidden.setdefault(id_map.get(obj, obj), set()).add(tag)
                else:
                    m.bare_sites.append(tag)
        ir_files = []
    else:
        ir_files = sorted(glob.glob(os.path.join(ir_global, '*.json')))

    def walk(o, tag):
        if isinstance(o, dict):
            if o.get('op') == 'set_state':
                obj = _literal(o.get('obj'))
                state = _literal(o.get('state'))
                if obj is not None and state is not None:
                    if (state & 0x0F) == 0:
                        m.hidden.setdefault(id_map.get(obj, obj), set()).add(tag)
                else:
                    # obj and/or state missing — the bytecode pass is the
                    # authority for these; recorded for the report only.
                    m.bare_sites.append(tag)
            for v in o.values():
                walk(v, tag)
        elif isinstance(o, list):
            for v in o:
                walk(v, tag)

    for f in ir_files:
        try:
            d = json.load(open(f))
        except Exception:
            continue
        walk(d, 'global/' + os.path.basename(f))

    # --- unresolvable call-site args: bounded over-approximation ------------
    # A few call sites pass a global's second argument from a variable rather
    # than a literal.  SCUMM64's arg ABI does NOT zero unused arg globals the way
    # SCUMM zeroes unpassed locals, so such a slot carries whatever the last
    # writer left in Global[20+slot] — in practice always an object id some
    # OTHER call site passes as a literal (the linked-door idiom
    # `startScript(26, [near_door, far_door])`).  Rather than fail the build on
    # a case the shipped game relies on, keep the background for EVERY object
    # in that literal pool: a strict superset of what those sites can erase,
    # costing only the bg halves of objects that are already erasable
    # elsewhere.  If the pool were empty the over-approximation would have no
    # bound, so that case stays fatal.
    if m.unresolved_sites:
        if not m.arg_pool:
            m.var_hide_sites.extend(m.unresolved_sites)
        else:
            for oid in m.arg_pool:
                m.hidden.setdefault(oid, set()).add(
                    f"arg-pool ({len(m.unresolved_sites)} unresolved call sites)")
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--verbose', action='store_true')
    args = ap.parse_args()
    m = mine()
    print(f"objects with a hide in shipped bytecode (keep bg): {len(m.hidden)}")
    print(f"park-pair hides exempted (positioned, never read bg): {m.park_hides}")
    print(f"non-literal global set_state sites (bytecode is authority): "
          f"{len(m.bare_sites)}")
    print(f"dynamic-hide globals: "
          f"{ {f'SC_{s:03d}': len(v) for s, v in sorted(m.dyn_globals.items())} }")
    print(f"call-site args resolved into hides: {m.resolved_args} "
          f"(literal pool: {len(m.arg_pool)} objects)")
    print(f"call sites staging an arg from a variable "
          f"(covered by the pool): {len(m.unresolved_sites)}")
    print(f"rooms excluded for local dynamic hides: "
          f"{ {r: len(v) for r, v in sorted(m.dynamic_rooms.items())} }")
    print(f"UNBOUNDED dynamic-hide sites (WOULD fail the strip): "
          f"{len(m.var_hide_sites)}")
    m.assert_strippable()
    by_kind = collections.Counter()
    for oid, tags in m.hidden.items():
        for t in tags:
            k = t.split('/', 1)[1].split('@')[0] if '/' in t else 'global'
            by_kind[k.split('_')[0]] += 1
    print("hide sites by script kind:", dict(by_kind))
    if args.verbose:
        for oid in sorted(m.hidden):
            print(f"  obj {oid}: {sorted(m.hidden[oid])}")


if __name__ == '__main__':
    main()
