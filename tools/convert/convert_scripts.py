#!/usr/bin/env python3
"""
Convert SCUMM scripts to MI64 bytecode format.

Generates scripts.json for room bundles from SCUMM v5 .dmp binary files.

Conversion pipeline:

  1. PRE-SCAN: scan_called_scripts_binary() reads raw .dmp binaries via
     ScummV5Reader to find startScript(N) references.

  2. BINARY READER for EN/EX/LS:  .dmp → convert_script_binary() → bytecode
     Reads SCUMM v5 bytecode directly via scumm_disasm.py.
     Handles dialogue, cutscenes, conditionals, actor ops, and all
     standard instruction types.

  3. BINARY READER for OC (--auto-objects):  OC.dmp → convert_oc_binary() → bytecode
     Parses OC header + verb table from binary, converts to MI64 bytecode.

Usage:
    # Room 28 (all scripts included by default):
    python convert_scripts.py data/unpacked/DISK01/LE/LF_028 \\
        --entry EN --x-scale 0.5 \\
        --auto-objects --obj-defs data/object_defs.json \\
        --output data/rooms/room_028_bar/scripts.json

    # Simple room:
    python convert_scripts.py data/unpacked/DISK01/LE/LF_038 \\
        --entry LS_203 --x-scale 0.5

Coordinate System:
    SCUMM uses 320x144 play area (plus 56 pixels for verbs/inventory below).
    For 160-pixel wide C64 rooms, use --x-scale 0.5 to halve X coordinates.
    Y coordinates typically don't need scaling (144 stays 144).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import re
import sys
import json
import argparse
from pathlib import Path
from typing import Optional

# Re-export everything from sub-modules so existing importers
# (test files, build_global_scripts.py, etc.) continue to work.
from scumm2mi64 import *
from scumm2mi64 import (
    bit_to_var_and_bit,
    ScriptConverter, adjust_message_ids,
    _var_literal, _var_global_id, _var_local_id, _var_bit_id,
    _emit_var_load, _emit_var_store, _emit_var_store_check,
    _eval_constant_expression, _global_remap,
    convert_oc_binary, convert_script_binary,
    scan_called_scripts_binary, scan_script_meta_binary,
    _scan_bytecode_for_start_scripts, _scan_oc_called_scripts,
)


def extract_scumm_id_from_path(dmp_path: Path) -> Optional[int]:
    """Extract SCUMM object ID from OC.dmp parent directory name (e.g., '0331_hunk of meat' -> 331)."""
    parent = dmp_path.parent.name
    m = re.match(r'0*(\d+)', parent)
    return int(m.group(1)) if m else None


def main():
    # Dialect gate: refuse unsupported SCUMM versions loudly (v3 = Loom EGA
    # needs the script_v3 opcode delta + var-map normalization first).
    from scumm2mi64 import game_config
    game_config.require_supported_dialect()
    parser = argparse.ArgumentParser(description='Convert SCUMM scripts to MI64 bytecode')
    parser.add_argument('room_dir', help='Path to decompiled room directory (e.g., decompiled/LF_038)')
    parser.add_argument('--x-scale', type=float, default=0.5,
                        help='X coordinate scale factor (default: 0.5 for 320->160)')
    parser.add_argument('--y-scale', type=float, default=1.0,
                        help='Y coordinate scale factor (default: 1.0)')
    parser.add_argument('--output', '-o', help='Output JSON file', default=None)
    parser.add_argument('--verbose', '-v', action='store_true', help='Verbose output')
    parser.add_argument('--entry-only', action='store_true',
                        help='Only convert entry script (EN.txt)')
    parser.add_argument('--script', help='Convert specific script as entry (e.g., LS_203)')
    parser.add_argument('--entry', help='Use this script as entry (e.g., LS_203 instead of EN)')
    parser.add_argument('--rooms-dir', type=Path, default=None,
                        help='Path to data/rooms/ for resolving object walk positions '
                             '(used by loadRoomWithEgo with -1,-1 coords)')
    parser.add_argument('--id-map', type=str, default=None,
                        help='SCUMM->SCUMM64 ID remapping, e.g. "331:20,378:21,901:22"')
    parser.add_argument('--obj-defs', type=Path, default=None,
                        help='Path to object_defs.json for auto-deriving SCUMM->SCUMM64 ID map')
    parser.add_argument('--cart', default=None,
                        help='cart id — resolve per-cart object ids in the '
                             'SCUMM->SCUMM64 id map (3c)')
    parser.add_argument('--class-bit-map', type=str, default=None,
                        help='Class->bit mapping, e.g. "901.134:21.0" meaning '
                             'classOfIs(901,[134]) maps to Global[21] bit 0. '
                             'Entries here OVERRIDE --class-bit-map-file (pins).')
    parser.add_argument('--class-bit-map-file', type=Path, default=None,
                        help='Generated class-bit map (data/class_bit_map.json '
                             'from python3 -m scumm2mi64.class_alloc).')
    parser.add_argument('--global-remap', type=str, default=None,
                        help='Remap high SCUMM globals (>255) to low SCUMM64 globals, '
                             'e.g. "271:200,276:201"')
    parser.add_argument('--auto-objects', action='store_true',
                        help='Auto-discover all OC.dmp files under room_dir/RO/objects/ '
                             'and process them. Handles spaces in directory names. '
                             'Requires --obj-defs for SCUMM→SCUMM64 ID resolution.')
    parser.add_argument('--exclude-script', action='append', type=int,
                        metavar='NUM',
                        help='Exclude LS_N from output (can repeat). '
                             'All scripts included by default.')
    parser.add_argument('--exclude-object', action='append', type=int,
                        metavar='SCUMM_ID',
                        help='Exclude OC scripts for SCUMM object ID (can repeat). '
                             'Reduces bundle size when object scripts overflow safe RAM.')
    parser.add_argument('--no-global-index', action='store_true',
                        help='convert without a global-script index (every '
                             'startScript to a global is then dropped)')
    parser.add_argument('--global-script-index', type=Path, default=None,
                        help='Path to global_scripts/index.json for OP_START_GLOBAL emission')
    parser.add_argument('--init-state', action='append', type=str,
                        metavar='OBJ:STATE',
                        help='Set initial object state in entry script (SCUMM id, remapped): '
                             '--init-state 323:0 emits SETSTATE(323,0). '
                             'Needed when SCUMM64 default state (1) is wrong. (can repeat)')
    parser.add_argument('--full-entry',
                        action=argparse.BooleanOptionalAction, default=True,
                        help='Convert EN script through the full LS conversion path '
                             'to preserve conditional logic (game state checks, branching). '
                             'On by default; pass --no-full-entry to fall back to the '
                             'legacy basic extractor (drops conditional startScripts and '
                             'gated bit-writes).')
    parser.add_argument('--verb-script', type=int, default=None,
                        metavar='SCRIPT_NUM',
                        help='Set verb_script to the bytecode offset of LS_N. '
                             'Used when EN does not assign VAR_VERB_SCRIPT but a '
                             'room-local script acts as the verb handler (e.g., '
                             '--verb-script 200 for rooms where LS_200 is the verb handler).')

    args = parser.parse_args()

    # Converter/engine global claims must be mutually disjoint (the June 2026
    # Global[176] class-bit/high-local collision shipped because they weren't).
    from scumm2mi64.global_registry import check_disjoint
    check_disjoint()

    room_dir = Path(args.room_dir)
    if not room_dir.exists():
        print(f"Error: Directory not found: {room_dir}", file=sys.stderr)
        sys.exit(1)
    # Room number from the LF_NNN dir name, for high-local pool keying.
    _rm = re.search(r'LF_(\d+)', room_dir.name)
    _room_num = int(_rm.group(1)) if _rm else None
    ScriptConverter.wide_msg = game_config.room_msg_wide(_room_num)

    # Objects THIS ROOM tests with each class — the resolution set for a
    # setClass whose object is a variable (SCUMM indexes a real per-object
    # class array; SCUMM64 stores each mutable class in a fixed packed bit, so a
    # variable object has no single slot and the write used to be dropped).
    # See scumm2mi64.opcodes.emit_var_class_bit_write.
    from scumm2mi64.script_scan import scan_room_class_tests
    try:
        _var_class_candidates = {c: sorted(objs) for c, objs
                                 in scan_room_class_tests(room_dir).items()}
    except Exception as _e:  # noqa: BLE001 — advisory scan, never fail a build
        print(f"  WARNING: room class-test scan failed ({_e!r}); "
              f"variable-object setClass will stay dropped")
        _var_class_candidates = {}
    if _var_class_candidates:
        print(f"  Room class tests (var-obj setClass resolution set): "
              f"{_var_class_candidates}")

    # Parse --id-map
    id_map = {}
    portable_scumm_ids = set()
    if args.id_map:
        for pair in args.id_map.split(','):
            parts = pair.strip().split(':')
            if len(parts) == 2:
                id_map[int(parts[0])] = int(parts[1])
        print(f"ID map: {id_map}")

    # Auto-derive ID map from --obj-defs.
    # Two-pass: identity defaults first, explicit `scumm_id` remaps second so
    # the latter wins.  Without this, a defaulted {id: 312} (scumm_id implicit
    # to 312) would mask a later {id: 38, scumm_id: 312} just because of file
    # ordering — caught when adding 20 pickupable remaps for the MAX_OBJECTS
    # 40→58 bump, where four scumm_ids
    # (312/586/630/683) had pre-existing identity entries that silently shadowed
    # the explicit remaps and left object_scripts emitting raw SCUMM ids.
    if args.obj_defs:
        with open(args.obj_defs) as f:
            obj_defs = json.load(f)
        from game_paths import apply_cart_ids  # 3c per-cart id resolution
        obj_defs = apply_cart_ids(obj_defs, args.cart)
        cli_keys = set(id_map.keys())  # snapshot CLI --id-map entries (priority)
        # Pass 1: identity defaults (entries without an explicit scumm_id).
        for entry in obj_defs:
            if 'scumm_id' not in entry:
                sid = entry['id']
                if sid not in cli_keys:
                    id_map[sid] = entry['id']
        # Pass 2: explicit remaps overwrite identity defaults from pass 1
        # (but still defer to CLI --id-map).
        for entry in obj_defs:
            if 'scumm_id' in entry:
                sid = entry['scumm_id']
                if sid not in cli_keys:
                    id_map[sid] = entry['id']
        if id_map:
            print(f"ID map (from obj-defs): {id_map}")
        # Objects that can travel in the inventory.  Their verb handlers run
        # while ANY room is loaded, so startScript(N>=200) inside them must be
        # resolved at runtime rather than baked to the home room's LS offset.
        # See convert_oc_binary(oc_portable=...).
        for entry in obj_defs:
            if 'pickupable' in entry.get('flags', []):
                portable_scumm_ids.add(entry.get('scumm_id', entry['id']))
        print(f"Portable (pickupable) objects: {len(portable_scumm_ids)}")

    # Pool objects of THIS room that its scripts may hold under the raw SCUMM
    # id (opcodes._emit_obj_match).  Skipped: a raw number below the actor
    # ceiling, or one that is another object's run-time id (ambiguous).
    from scumm2mi64.script_scan import room_object_ids
    _run_ids = set(id_map.values())
    ScriptConverter.raw_class_ids = {
        id_map[o]: o for o in sorted(room_object_ids(room_dir))
        if id_map.get(o, 0) >= game_config.pool_base()
        and o >= game_config.num_actors() and o not in _run_ids}

    # Load --class-bit-map-file (generated), then apply --class-bit-map
    # entries on top as overriding pins.
    class_bit_map = {}
    if args.class_bit_map_file:
        from scumm2mi64.class_alloc import load_map
        class_bit_map, _seeds = load_map(args.class_bit_map_file)
        print(f"Class-bit map file: {len(class_bit_map)} entries "
              f"from {args.class_bit_map_file}")
    if args.class_bit_map:
        for entry in args.class_bit_map.split(','):
            # Format: "obj.class:global.bit"
            parts = entry.strip().split(':')
            if len(parts) == 2:
                oc = parts[0].split('.')
                gb = parts[1].split('.')
                if len(oc) == 2 and len(gb) == 2:
                    class_bit_map[(int(oc[0]), int(oc[1]))] = (int(gb[0]), int(gb[1]))
        print(f"Class-bit map: {class_bit_map}")

    # Parse --global-remap — modify the shared dict in convert.util
    import scumm2mi64.util
    if args.global_remap:
        for entry in args.global_remap.split(','):
            parts = entry.strip().split(':')
            if len(parts) == 2:
                scumm2mi64.util._global_remap[int(parts[0])] = int(parts[1])
        print(f"Global remap: {scumm2mi64.util._global_remap}")

    # Auto-default --rooms-dir so put_actor / load_room guardrails and
    # loadRoomWithEgo walk-position lookups work when the flag isn't passed
    # explicitly. regenerate_scripts.sh relies on this.
    if args.rooms_dir is None:
        from game_paths import GamePaths
        auto_rooms_dir = GamePaths().rooms
        if auto_rooms_dir.exists():
            args.rooms_dir = auto_rooms_dir

    # Load global script index (set of available global script numbers)
    # Auto-detect default index so startScript(N) can map to OP_START_GLOBAL
    # even when the CLI flag isn't passed.
    if args.global_script_index is None:
        from game_paths import GamePaths
        auto_global_index = GamePaths().global_index
        if auto_global_index.exists():
            args.global_script_index = auto_global_index
    global_script_set = set()
    if args.global_script_index and args.global_script_index.exists():
        with open(args.global_script_index) as f:
            gs_index = json.load(f)
        global_script_set = {int(k) for k in gs_index.keys()}
        print(f"Global script index: {len(global_script_set)} scripts available")
    elif not args.no_global_index:
        # Without the index every startScript to a global script is DROPPED
        # (oc.py: "not a known global"), silently shipping a room whose
        # scripts never start its globals (plan_vanilla_and_recipes.md G5).
        sys.exit("convert_scripts: no global-script index "
                 f"({args.global_script_index or GamePaths().global_index}). "
                 "Build it first (make GAME=<game> global-scripts, or "
                 "make GAME=<game> derived), or pass --no-global-index to "
                 "convert without one on purpose.")

    # --- Adopted room-local scripts ("global_script_adopt" in patches.json) ---
    # A room whose bundle would blow the 16KB one-EF-bank cap can hoist one of
    # its local scripts into the global-script blob under a free global number.
    # Here (the ROOM side) that means three things: don't emit the script into
    # the bundle, renumber every literal startScript/stopScript that targets it
    # so the VM routes it as a global (the dispatch rule is purely numeric,
    # >=200 -> room LS table, <200 -> global index), and — because
    # vm_kill_room_slots preserves global-bank slots across a room change where
    # a room-local one is killed — optionally stop it from the room's EX script
    # so the original lifetime is preserved.
    #
    # The "when" flag is deliberately NOT honoured here: it selects which global
    # blob carries the script, and a room bundle is built once for every cart.
    # build_crt.py fails the build if a cart packs an adopting room whose
    # adoption is inactive for that cart's blob.
    adopt_remap, adopt_exclude, adopt_stop_on_exit = {}, set(), []
    if _room_num is not None:
        from scumm2mi64 import game_config as _gc
        for _a in _gc.section('global_script_adopt'):
            if _a['from_room'] != _room_num:
                continue
            adopt_remap[_a['local_script']] = _a['as']
            adopt_exclude.add(_a['local_script'])
            global_script_set.add(_a['as'])
            if _a.get('stop_on_room_exit'):
                adopt_stop_on_exit.append(_a['as'])
            print(f"  Adopted: LS_{_a['local_script']} of this room is global "
                  f"SC_{_a['as']:03d} — excluded from the bundle, call sites "
                  f"renumbered")

    print(f"Converting scripts from: {room_dir}")
    print(f"X scale: {args.x_scale}, Y scale: {args.y_scale}")
    print()

    def find_script_dmp(base_name, search_dir):
        """Find a script .dmp path (RO/scripts first, then room dir)."""
        dmp_path = search_dir / "RO" / "scripts" / f"{base_name}.dmp"
        if dmp_path.exists():
            return dmp_path
        dmp_path = search_dir / f"{base_name}.dmp"
        if dmp_path.exists():
            return dmp_path
        return None

    if args.script or args.entry:
        # Convert single/specific script as entry
        script_name = args.script or args.entry
        script_dmp_path = find_script_dmp(script_name, room_dir)
        if not script_dmp_path:
            print(f"Error: Script .dmp not found: {script_name} in {room_dir}", file=sys.stderr)
            sys.exit(1)

        # ================================================================
        # Pre-scan: find startScript(N) references by scanning raw .dmp
        # binaries. Also collects, for prologue sizing:
        #   max_args_to[N]     — most args any literal start/chain site
        #                        passes to script N
        #   ls_local_refs[N]   — highest Local[i] referenced inside LS_N
        # ================================================================
        called_scripts = set()
        max_args_to = {}
        ls_local_refs = {}
        dmp_scripts_dir = room_dir / "RO" / "scripts"
        if dmp_scripts_dir.exists():
            for dmp_path in sorted(dmp_scripts_dir.glob("*.dmp")):
                max_ref = scan_script_meta_binary(dmp_path, called_scripts,
                                                 max_args_to)
                m = re.match(r'LS_(\d+)$', dmp_path.stem)
                if m and max_ref is not None:
                    ls_local_refs[int(m.group(1))] = max_ref
        if args.auto_objects:
            objects_dir = room_dir / "RO" / "objects"
            if objects_dir.exists():
                for oc_path in objects_dir.glob("*/OC.dmp"):
                    scan_script_meta_binary(oc_path, called_scripts,
                                            max_args_to)
        if called_scripts:
            print(f"Called scripts (Local[0]→Global[20]): {called_scripts}")

        # ================================================================
        # Prologue sizing for called room-local scripts.
        #
        # A called LS gets an entry prologue copying Global[20..20+N-1] →
        # Local[0..N-1] with N = min(5, max_local_ref+1, max args passed).
        # The legacy hardcoded 1-arg prologue silently dropped every arg
        # past the first (room 30's safe-demo LS_201 never saw its repeat
        # count, so the storekeeper always demoed pull-push-pull-push).
        # N stays 1 unless a multi-arg literal site exists, so verb-script
        # and var-form start paths convert byte-identically. Mirrors the
        # global-script sizer in build_global_scripts.py, clamped by the
        # observed call arity (unpassed args must stay 0 — slot init
        # clears locals; callers zero-fill Global[2x] up to N).
        # ================================================================
        local_prologue_counts = {}
        from scumm2mi64 import high_locals
        from scumm2mi64.util import LOCAL_ARG_OVERFLOW, arg_stage_global
        LOCAL_ARG_OVERFLOW.clear()
        for _num in sorted(called_scripts):
            if not isinstance(_num, int) or _num < 200:
                continue
            _margs = max_args_to.get(_num, 0)
            _refs = ls_local_refs.get(_num, -1)
            _n = 1
            if _margs >= 2 and _refs >= 1:
                _n = min(_refs + 1, _margs)
            if _n > high_locals.ARG_WINDOW:
                # Past Global[20..24]: ride in global_space.arg_overflow (the
                # callee's prologue copies them into Local[5..]), or keep the
                # 5 cap when the game reserves too few.
                _ovg = high_locals.arg_overflow()
                _want = _n - high_locals.ARG_WINDOW
                if len(_ovg) >= _want:
                    _ov = {high_locals.ARG_WINDOW + i: _ovg[i]
                           for i in range(_want)}
                    LOCAL_ARG_OVERFLOW[_num] = _ov
                    print(f"  LS_{_num}: args {high_locals.ARG_WINDOW}.."
                          f"{_n - 1} via arg_overflow globals {_ov}")
                else:
                    print(f"    WARNING: LS_{_num} takes {_n} args but "
                          f"global_space.arg_overflow has {len(_ovg)} slots "
                          f"for the {_want} past {high_locals.ARG_WINDOW}; "
                          f"they are dropped")
                    _n = high_locals.ARG_WINDOW
            local_prologue_counts[_num] = _n
            if _n > 1:
                print(f"  LS_{_num}: {_n}-arg prologue "
                      f"(max Local[{_refs}] read, {_margs} args passed)")

        # ----------------------------------------------------------------
        # Same zero-fill, for GLOBAL callees (script id < 200).
        #
        # SCUMM's runScript zeroes a slot's locals before copying args, so an
        # unpassed arg reads as 0.  SCUMM64 passes args through Global[20+i] and
        # the CALLEE's prologue copies them, so a site staging fewer args than
        # the callee reads leaks whatever the previous caller left there.  The
        # emitters in ls.py/oc.py already zero-fill up to
        # local_prologue_counts[target] — but this table only ever held ROOM-
        # LOCAL scripts (the `< 200` skip above), so room -> global calls never
        # filled.  That is how room 30's `startScript(26, [door])` handed
        # SC_026 a stale Var[21] as its second argument; it happened to be the
        # right linked door, which is the only reason the shop door worked.
        # build_global_scripts.py has done this for global -> global calls
        # since the SC_098/SC_110 fix (see compute_prologue_arg_count).
        #
        # CLAMPED TO 2 — only Global[20] and Global[21] are pure argument
        # slots.  Global[22]/[23] are the verb object / USE-target channel the
        # engine stages directly (obj_class.s writes $CC4C/$CC4E), and
        # Global[24] is Var[24] (VAR_CUTSCENEEXIT_KEY, seeded by
        # game_limits.h).  Zero-filling those would wipe live engine state, so
        # a callee reading Local[2..4] keeps its stale-arg exposure for now;
        # fixing that needs the arg window separated from the verb channel,
        # not a wider fill.
        _ARG_SLOTS_SAFE_TO_FILL = 2
        try:
            from build_global_scripts import compute_prologue_arg_count
        except ImportError:
            compute_prologue_arg_count = None
        if compute_prologue_arg_count is not None:
            for _num in sorted(called_scripts):
                if not isinstance(_num, int) or _num >= 200:
                    continue
                _reads = compute_prologue_arg_count(_num)
                _n = min(_reads, _ARG_SLOTS_SAFE_TO_FILL)
                if _n > 1:
                    local_prologue_counts[_num] = _n
                    print(f"  SC_{_num:03d}: callers zero-fill Global[20..{20 + _n - 1}]"
                          f" (prologue reads {_reads} args)")

        # ================================================================
        # Pre-discover local script numbers for forward reference resolution
        # ================================================================
        exclude_set = set(args.exclude_script) if args.exclude_script else None
        pre_ls_nums = set()
        for ls_path in sorted(room_dir.glob("LS_*.txt")):
            pre_ls_nums.add(int(re.search(r'LS_(\d+)', ls_path.name).group(1)))
        dmp_scripts_dir_pre = room_dir / "RO" / "scripts"
        if dmp_scripts_dir_pre.exists():
            for dmp_path in sorted(dmp_scripts_dir_pre.glob("LS_*.dmp")):
                pre_ls_nums.add(int(re.search(r'LS_(\d+)', dmp_path.name).group(1)))
        if exclude_set is not None:
            pre_ls_nums -= exclude_set
        # Adopted scripts live in the global blob now, not this bundle: drop
        # them from known_local_scripts so a call site classifies the REMAPPED
        # number as global instead of emitting a room-local forward ref.
        pre_ls_nums -= adopt_exclude
        known_local_scripts = pre_ls_nums

        # ================================================================
        # Pass 1: Convert entry script and local scripts, building script_offsets
        # ================================================================
        entry_source = script_dmp_path.name if script_dmp_path else script_path.name
        print(f"Converting entry script: {entry_source}")
        converter = ScriptConverter(x_scale=args.x_scale, y_scale=args.y_scale,
                                    rooms_dir=args.rooms_dir, id_map=id_map,
                                    class_bit_map=class_bit_map,
                                    global_script_set=global_script_set,
                                    known_local_scripts=known_local_scripts,
                                    local_prologue_counts=local_prologue_counts,
                                    script_num_remap=adopt_remap,
                                    var_class_candidates=_var_class_candidates)

        # Parse --init-state pairs and attach to converter.  The CLI takes
        # SCUMM ids; SETSTATE carries RUNTIME ids, so remap like every other
        # object operand.  Emitting the raw id once aimed room 35's
        # `--init-state 116:254` (grim spectre, runtime 40116) at compact id
        # 116 — the voodoo lady's door — and the global class-24 store
        # carried that "untouchable" into room 29, sealing the player in.
        if args.init_state:
            for pair in args.init_state:
                parts = pair.split(':')
                if len(parts) == 2:
                    converter.init_states.append(
                        (converter.remap_id(int(parts[0])), int(parts[1])))
            if converter.init_states:
                print(f"  Init states: {converter.init_states}")

        # EN/EX can index locals past Local[6] too (Loom room 41's EN fills
        # Local[6..8]): OP_LOCALS gives the slot a frame (keys ('R', room,
        # EN_KEY/EX_KEY)).
        if _room_num is not None and script_dmp_path.stem == 'EN':
            from scumm2mi64 import high_locals
            high_locals.begin_script(converter, ('R', _room_num, high_locals.EN_KEY))

        # Convert entry script via binary reader
        print(f"  Using binary reader: {script_dmp_path}")
        entry_ok = convert_script_binary(
            script_dmp_path, converter,
            x_scale=args.x_scale, y_scale=args.y_scale,
            id_map=id_map, script_offsets={},
            class_bit_map=class_bit_map, rooms_dir=args.rooms_dir,
            global_script_set=global_script_set,
            full_entry=args.full_entry)
        if not entry_ok:
            print(f"Error: Binary reader failed for {script_dmp_path}", file=sys.stderr)
            sys.exit(1)


        entry_script_offset = 0
        if (script_name.upper().startswith("SC_") and
                converter.first_stop_offset is not None):
            # SC_ scripts have a preamble (LDG/STL/LDROOM/STOP) that runs from
            # the parent room to trigger a room transition.  Skip past the first
            # STOP so the entry script begins at the greeting/setup code that
            # follows, rather than re-executing the LDROOM (infinite reload).
            entry_script_offset = converter.first_stop_offset + 1

        result = {
            "entry_script": entry_script_offset,
            "exit_script": None,
            "object_scripts": [],
            "bytecode": converter.bytecode,
            "messages": converter.messages,
            "_disasm": list(converter.disasm),
            "_collision_sizes": {str(pos): size for pos, size in converter.colliding_opcode_sizes.items()}
        }
        if converter.fullscreen:
            result["fullscreen"] = True
            print(f"  Fullscreen room detected (setScreen)")
        print(f"  Entry: {len(converter.bytecode)} bytes, {len(converter.messages)} messages")

        # Convert exit script — routed through full LS conversion. Run
        # synchronously by the engine just
        # before vm_kill_room_slots in game_change_room.s.
        exit_converter = None
        ex_dmp_path = room_dir / "RO" / "scripts" / "EX.dmp"
        # An adopted script needs its stop emitted even in a room with no EX
        # resource of its own, so the converter is built whenever either the
        # resource or a lifetime guard exists.
        if ex_dmp_path.exists() or adopt_stop_on_exit:
            exit_converter = ScriptConverter(x_scale=args.x_scale, y_scale=args.y_scale,
                                             rooms_dir=args.rooms_dir, id_map=id_map,
                                             class_bit_map=class_bit_map,
                                             global_script_set=global_script_set,
                                             known_local_scripts=known_local_scripts,
                                             local_prologue_counts=local_prologue_counts,
                                             script_num_remap=adopt_remap,
                                             var_class_candidates=_var_class_candidates)
            # Adopted scripts are global-banked, so vm_kill_room_slots
            # preserves them across a room change where the original
            # room-local script was killed.  Emitting the stop at the HEAD of
            # EX (which game_change_room.s runs synchronously just before
            # vm_kill_room_slots) restores the original lifetime exactly.
            for _sc in adopt_stop_on_exit:
                exit_converter.emit(OP_STOP_SCRIPT, _sc & 0xFF)
                print(f"  Exit: stopScript({_sc}) — adopted-script lifetime guard")
            if _room_num is not None:
                from scumm2mi64 import high_locals
                high_locals.begin_script(exit_converter,
                                         ('R', _room_num, high_locals.EX_KEY))
            if not ex_dmp_path.exists():
                exit_converter.emit(OP_STOP)
                print("  Exit: synthesised (room has no EX resource)")
            elif convert_script_binary(ex_dmp_path, exit_converter,
                                       x_scale=args.x_scale, y_scale=args.y_scale,
                                       id_map=id_map, script_offsets={},
                                       class_bit_map=class_bit_map, rooms_dir=args.rooms_dir,
                                       global_script_set=global_script_set):
                print(f"Converting exit script: EX.dmp (binary reader)")
            elif adopt_stop_on_exit:
                # EX failed to convert but the lifetime guard must survive.
                exit_converter.bytecode = exit_converter.bytecode[:2 * len(adopt_stop_on_exit)]
                exit_converter.emit(OP_STOP)
                print("  Exit: EX conversion failed — keeping the adopted-script "
                      "stop guard only")
            else:
                exit_converter = None


        if exit_converter is not None and exit_converter.bytecode:
            exit_offset = len(result["bytecode"])
            result["exit_script"] = exit_offset
            if exit_offset > 0:
                exit_converter.adjust_jump_offsets(exit_offset)
            msg_offset = len(result["messages"])
            if msg_offset > 0 and exit_converter.messages:
                adjust_message_ids(exit_converter.bytecode, msg_offset, exit_converter.colliding_opcode_sizes)
            result["messages"].extend(exit_converter.messages)
            result["bytecode"].extend(exit_converter.bytecode)
            for pos, size in exit_converter.colliding_opcode_sizes.items():
                result["_collision_sizes"][str(pos + exit_offset)] = size
            for line in exit_converter.disasm:
                m2 = re.match(r'\[\s*(\d+)\] (.*)', line)
                if m2:
                    result["_disasm"].append(f"[{int(m2.group(1)) + exit_offset:3d}] {m2.group(2)}")
            # Stash EX-local positions for forward-ref translation below
            # (after all_startscript_fixups list is constructed).
            exit_converter._combined_offset = exit_offset
            print(f"  Exit: offset={exit_offset}, {len(exit_converter.bytecode)} bytes, {len(exit_converter.messages)} messages")

        # Convert local scripts (LS_*) and record offsets
        script_offsets = {}
        exclude_set = set(args.exclude_script) if args.exclude_script else None
        ls_files = {}  # ls_num -> Path
        dmp_scripts_dir = room_dir / "RO" / "scripts"
        if dmp_scripts_dir.exists():
            for dmp_path in sorted(dmp_scripts_dir.glob("LS_*.dmp")):
                ls_num = int(re.search(r'LS_(\d+)', dmp_path.name).group(1))
                ls_files[ls_num] = dmp_path

        # known_local_scripts already built during pre-discovery above
        # Track forward reference fixups across all scripts: (combined_bytecode_pos, script_num)
        # Start with any fixups from the EN converter (entry script startScript calls)
        all_startscript_fixups = list(converter.startscript_fixups)

        # Translate EX-local fixups into combined-bytecode positions. EX is now
        # routed through full LS conversion, so
        # any startScript(LS_xxx) forward refs in EX land here.
        if exit_converter is not None and getattr(exit_converter, '_combined_offset', None) is not None:
            ex_off = exit_converter._combined_offset
            for local_pos, target_script_num in exit_converter.startscript_fixups:
                all_startscript_fixups.append((ex_off + local_pos, target_script_num))

        for ls_num in sorted(ls_files.keys()):
            ls_path = ls_files[ls_num]
            if ls_num in adopt_exclude:
                print(f"  Skipping LS_{ls_num} — adopted into the global blob "
                      f"as SC_{adopt_remap[ls_num]:03d}")
                continue
            if exclude_set is not None and ls_num in exclude_set:
                continue
            print(f"Converting local script {ls_num}: {ls_path.name}")

            ls_converter = ScriptConverter(x_scale=args.x_scale, y_scale=args.y_scale,
                                           rooms_dir=args.rooms_dir, id_map=id_map,
                                           script_offsets=script_offsets,
                                           called_scripts=called_scripts,
                                           class_bit_map=class_bit_map,
                                           global_script_set=global_script_set,
                                           known_local_scripts=known_local_scripts,
                                           local_prologue_counts=local_prologue_counts,
                                           script_num_remap=adopt_remap,
                                           var_class_candidates=_var_class_candidates)
            ls_converter.script_num = ls_num
            # Local[7+]: OP_LOCALS first, ahead of the arg prologue (nothing
            # for scripts using only Local[0..6]).  _room_num is derived from
            # the room dir name (LF_NNN); None -> no frame.
            if _room_num is not None:
                from scumm2mi64 import high_locals
                high_locals.begin_script(ls_converter, ('R', _room_num, ls_num))
            # Mark as called script if it appears in the called_scripts set
            if ls_num in called_scripts:
                ls_converter.is_called_script = True
                # Prologue: copy args Global[20..20+N-1] to Local[0..N-1]
                # (N from the pre-scan sizer above; 1 for the common case)
                _n_args = local_prologue_counts.get(ls_num, 1)
                for _ai in range(_n_args):
                    ls_converter.emit(OP_LDG, arg_stage_global(ls_num, _ai))
                    ls_converter.emit(OP_STL, _ai)
                print(f"  (called script: args Global[20..{19 + _n_args}] "
                      f"→ Local[0..{_n_args - 1}])")

            ls_dmp_path = ls_path
            # patches.json "maze_oracle": this room's reachability probe walks
            # invisible actors SCUMM64 cannot host, so it is replaced by a table
            # computed from the room's own layout scripts and box geometry
            # (tools/convert/maze_oracle.py, which also self-verifies the table).
            _maze_spec = (game_config.section('maze_oracle') or {}).get(str(_room_num))
            if _maze_spec and ls_path.stem == _maze_spec['probe_script']:
                import maze_oracle
                import scumm2mi64.opcodes as _ops
                import scumm2mi64.util as _u
                _n = maze_oracle.emit_probe(
                    ls_converter, maze_oracle.Maze(_room_num, _maze_spec),
                    remap=lambda o: id_map.get(o, o),
                    gremap=lambda g: _u._global_remap.get(g, g), ops=_ops,
                    x_scale=args.x_scale)
                ls_converter.resolve_fixups()
                print(f"  LS_{ls_num}: replaced by the maze-oracle probe "
                      f"({len(ls_converter.bytecode)} B, {_n} answers verified)")
                ls_ok = True
            else:
                ls_ok = convert_script_binary(
                    ls_dmp_path, ls_converter,
                    x_scale=args.x_scale, y_scale=args.y_scale,
                    id_map=id_map, script_offsets=script_offsets,
                    class_bit_map=class_bit_map, rooms_dir=args.rooms_dir,
                    global_script_set=global_script_set)
            if not ls_ok:
                print(f"  Warning: Binary reader failed for LS_{ls_num}; skipping")
                continue


            if ls_converter.bytecode:
                script_offset = len(result["bytecode"])

                # Skip leading OP_STOP bytes in LS scripts.
                # These occur when descumm -5 -u -i decompiles Event header
                # data as code, producing stray stopObjectCode() instructions
                # before the real script code starts.
                num_leading_stops = 0
                while (num_leading_stops < len(ls_converter.bytecode) - 1
                       and ls_converter.bytecode[num_leading_stops] == OP_STOP):
                    num_leading_stops += 1
                if num_leading_stops > 0:
                    print(f"  Warning: LS_{ls_num} has {num_leading_stops} leading STOP(s), entry point adjusted +{num_leading_stops}")

                script_offsets[ls_num] = script_offset + num_leading_stops

                # Adjust jump targets by append offset (jumps are local to ls_converter,
                # but need to be absolute in the combined bytecode)
                if script_offset > 0:
                    ls_converter.adjust_jump_offsets(script_offset)

                # Merge messages with ID adjustment
                msg_offset = len(result["messages"])
                if msg_offset > 0 and ls_converter.messages:
                    adjust_message_ids(ls_converter.bytecode, msg_offset, ls_converter.colliding_opcode_sizes)
                result["messages"].extend(ls_converter.messages)

                result["bytecode"].extend(ls_converter.bytecode)
                for pos, size in ls_converter.colliding_opcode_sizes.items():
                    result["_collision_sizes"][str(pos + script_offset)] = size
                for line in ls_converter.disasm:
                    m2 = re.match(r'\[\s*(\d+)\] (.*)', line)
                    if m2:
                        result["_disasm"].append(f"[{int(m2.group(1)) + script_offset:3d}] {m2.group(2)}")
                print(f"  LS_{ls_num}: offset={script_offset}, {len(ls_converter.bytecode)} bytes, {len(ls_converter.messages)} messages")

                # Collect forward reference fixups, translating local positions to combined bytecode positions
                for local_pos, target_script_num in ls_converter.startscript_fixups:
                    all_startscript_fixups.append((script_offset + local_pos, target_script_num))

        # Resolve forward reference fixups — patch placeholder 0x0000 words with real offsets
        if all_startscript_fixups:
            for combined_pos, target_script_num in all_startscript_fixups:
                if target_script_num in script_offsets:
                    real_offset = script_offsets[target_script_num]
                    result["bytecode"][combined_pos] = real_offset & 0xFF
                    result["bytecode"][combined_pos + 1] = (real_offset >> 8) & 0xFF
                    print(f"  Patched forward ref: startScript({target_script_num}) at bytecode[{combined_pos}] -> offset {real_offset}")
                else:
                    print(f"  WARNING: Forward ref startScript({target_script_num}) at bytecode[{combined_pos}] — target script not found!")

        # (There is no sentence-script fixup pass any more.  VAR_SENTENCE_SCRIPT
        # is emitted as a plain script NUMBER and resolved against the current
        # room's LS table at dispatch time — see the note in ls.py.)

        if script_offsets:
            print(f"Script offsets: {script_offsets}")

        # Persist room-local script offsets so build_room.py can serialize them
        # into the bundle's LS table (used at runtime for dynamic startScript
        # dispatch — startScript(var) where the var resolves to ID >= 200).
        result["local_scripts"] = [
            {"script_num": int(num), "offset": int(off)}
            for num, off in sorted(script_offsets.items())
        ]

        # Store the SCUMM script_num if the entry script explicitly assigns
        # VAR_VERB_SCRIPT to a room-local script. SCUMM's default is global
        # script 4 (en_verb_script_target==4 or None); rooms that override
        # it (e.g., r28 uses LS_202) get the script_num stored in the
        # bundle header so game_change_room() can set Global[32]. Engine
        # resolves script_num → bundle offset at click time via
        # rom_vm_start_local_script_nested.
        # Rooms without an override get verb_script=0xFFFF (none).
        en_vst = getattr(converter, 'en_verb_script_target', None)
        if en_vst is not None and en_vst != 4 and en_vst in script_offsets:
            result["verb_script"] = en_vst
            print(f"  verb_script: LS_{en_vst}, Global[32] (script_num)")
        # CLI override: --verb-script N forces verb_script to LS_N
        if args.verb_script is not None and args.verb_script in script_offsets:
            result["verb_script"] = args.verb_script
            print(f"  verb_script (CLI): LS_{args.verb_script}, Global[32]")

        # ================================================================
        # Pass 2: Convert object scripts (can now reference script_offsets)
        # ================================================================




        # Handle --auto-objects: auto-discover all OC.dmp files in room_dir/RO/objects/
        if args.auto_objects:
            objects_dir = room_dir / "RO" / "objects"
            if objects_dir.exists():
                oc_files = sorted(objects_dir.glob("*/OC.dmp"))
                print(f"\nAuto-discovering object scripts: {len(oc_files)} OC.dmp files found")

                # Build set of valid room object IDs from objects.json
                # OC scripts for objects not in the room (e.g., inventory items
                # defined in the same LF directory) are skipped — they can't be
                # clicked and waste precious bundle RAM.
                room_object_ids = set()
                room_objects_json = room_dir / "objects.json"
                if room_objects_json.exists():
                    with open(room_objects_json) as f:
                        for obj in json.load(f):
                            room_object_ids.add(obj['id'])
                    print(f"  Room objects filter: {len(room_object_ids)} objects from objects.json")

                binary_ok = 0
                binary_fail = 0
                for oc_path in oc_files:
                    scumm_id = extract_scumm_id_from_path(oc_path)
                    if scumm_id is None:
                        print(f"  Warning: Cannot extract SCUMM ID from: {oc_path.parent.name}")
                        continue

                    if scumm_id not in id_map:
                        obj_id = scumm_id
                    else:
                        obj_id = id_map[scumm_id]

                    # Skip explicitly excluded objects (--exclude-object)
                    exclude_obj_set = set(args.exclude_object) if args.exclude_object else None
                    if exclude_obj_set and scumm_id in exclude_obj_set:
                        print(f"  Skipping obj {obj_id} (SCUMM {scumm_id}, excluded via --exclude-object)")
                        continue

                    # Try binary reader first (no descumm dependency)
                    handlers = convert_oc_binary(
                        oc_path, obj_id, scumm_id,
                        x_scale=args.x_scale, y_scale=args.y_scale,
                        id_map=id_map, script_offsets=script_offsets,
                        class_bit_map=class_bit_map, rooms_dir=args.rooms_dir,
                        global_script_set=global_script_set,
                        local_prologue_counts=local_prologue_counts,
                        script_num_remap=adopt_remap,
                        var_class_candidates=_var_class_candidates,
                        oc_portable=(scumm_id in portable_scumm_ids))

                    if handlers is not None:
                        for handler in handlers:
                            verbs = handler['verbs']
                            bc = handler['bytecode']
                            if len(bc) > 1:
                                offset = len(result["bytecode"])
                                tmp_conv = ScriptConverter()
                                tmp_conv.bytecode = list(bc)
                                tmp_conv.fixups = handler.get('fixups', [])
                                # Carry the handler's variable-size-opcode
                                # overrides (classOfIs etc.) so the message-id
                                # scan below doesn't desync after them.
                                tmp_conv.colliding_opcode_sizes = dict(
                                    handler.get('colliding_opcode_sizes', {}))
                                tmp_conv.adjust_jump_offsets(offset)
                                msg_base = len(result["messages"])
                                adjust_message_ids(tmp_conv.bytecode, msg_base, tmp_conv.colliding_opcode_sizes)
                                result["bytecode"].extend(tmp_conv.bytecode)
                                for pos, size in tmp_conv.colliding_opcode_sizes.items():
                                    result["_collision_sizes"][str(pos + offset)] = size
                                result["messages"].extend(handler['messages'])
                                for line in handler['disasm']:
                                    m2 = re.match(r'\[\s*(\d+)\] (.*)', line)
                                    if m2:
                                        result["_disasm"].append(f"[{int(m2.group(1)) + offset:3d}] {m2.group(2)}")
                                for scumm_verb, mi64_verb in verbs:
                                    result["object_scripts"].append({
                                        "obj_id": obj_id,
                                        "verb": mi64_verb,
                                        "offset": offset
                                    })
                                verb_str = ','.join(f'0x{sv:02X}→{mv}' for sv, mv in verbs)
                                print(f"  obj={obj_id} (SCUMM {scumm_id}) verb=[{verb_str}]: offset={offset}, {len(bc)} bytes")
                        binary_ok += 1
                    else:
                        binary_fail += 1

                if binary_ok or binary_fail:
                    print(f"\n  Object scripts: {binary_ok} converted, {binary_fail} skipped")
            else:
                print(f"Warning: Objects directory not found: {objects_dir}")


    # Determine output path
    if args.output:
        output_path = Path(args.output)
    else:
        output_path = room_dir / "scripts.json"

    # Write output
    with open(output_path, 'w') as f:
        json.dump(result, f, indent=4)

    print()
    print(f"Written: {output_path}")
    print(f"  Bytecode: {len(result['bytecode'])} bytes")
    print(f"  Messages: {len(result['messages'])}")
    if result.get('_disasm'):
        print(f"  Disasm: {len(result['_disasm'])} annotations")

    # Also print bytecode for inspection
    if args.verbose:
        print()
        print("Bytecode:")
        for i in range(0, len(result['bytecode']), 16):
            chunk = result['bytecode'][i:i+16]
            hex_str = ' '.join(f'{b:02X}' for b in chunk)
            print(f"  {i:04X}: {hex_str}")
        if result.get('_disasm'):
            print()
            print("Disassembly:")
            for line in result['_disasm']:
                print(f"  {line}")


if __name__ == '__main__':
    main()
