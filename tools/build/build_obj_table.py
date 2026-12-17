#!/usr/bin/env python3
"""
build_obj_table.py - Generate C object definition table from JSON

Reads data/object_defs.json and produces src/game/obj_table_gen.c with a sorted
const array of object properties for ROM lookup via binary search.

Usage:
    python3 tools/build/build_obj_table.py data/object_defs.json -o src/game/obj_table_gen.c
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import argparse
import glob
import os
import sys

# Flag name -> C constant mapping
FLAG_MAP = {
    "pickupable": "OBJ_PICKUPABLE",
    "openable":   "OBJ_OPENABLE",
    "talkable":   "OBJ_TALKABLE",
    "person":     "OBJ_PERSON",
    "locked":     "OBJ_LOCKED",
    "invisible":  "OBJ_INVISIBLE",
}


def flags_to_c(flags_list):
    """Convert list of flag names to C expression."""
    if not flags_list:
        return "0"
    c_flags = []
    for f in flags_list:
        if f in FLAG_MAP:
            c_flags.append(FLAG_MAP[f])
        else:
            print(f"WARNING: Unknown flag '{f}', skipping", file=sys.stderr)
    return " | ".join(c_flags) if c_flags else "0"


def scan_pickupable_objects_reader(unpacked_dir=None):
    """SCUMM object ids whose verb table (OC.dmp) has a Pick-up handler
    (verb 11), read from the original object scripts -- every game, MI1 too
    since plan_vanilla_and_recipes.md M2 (2026-11-16).  Identical to the
    frozen IR scan on MI1 (938 objects, 75 with Pick-up)."""
    from game_paths import GamePaths
    from scumm_reader import oc_verb_table
    from source_patches import dmp_bytes
    root = unpacked_dir or GamePaths().unpacked
    pickupable = set()
    for oc in sorted(root.glob('DISK*/LE/LF_*/RO/objects/*/OC.dmp')):
        try:
            oid = int(oc.parent.name.split('_')[0])
        except ValueError:
            continue
        if any(verb == 11 for verb, _off in oc_verb_table(dmp_bytes(oc))):
            pickupable.add(oid)
    return pickupable


def scan_pickupable_objects(ir_objects_dir):
    """Scan IR object data for objects with verb_id=11 (Pick-up).
    Returns a set of SCUMM object IDs that are pickupable.  MI1's frozen
    descumm IR, only with --ir-objects (for comparison)."""
    pickupable = set()
    if not os.path.isdir(ir_objects_dir):
        return pickupable
    for path in glob.glob(os.path.join(ir_objects_dir, "*.json")):
        with open(path) as f:
            obj = json.load(f)
        for v in obj.get("verbs", []):
            if v.get("verb_id") == 11:
                pickupable.add(obj["id"])
                break
    return pickupable


def main():
    parser = argparse.ArgumentParser(description="Generate object definition table")
    parser.add_argument("input", help="Input JSON file (data/object_defs.json)")
    parser.add_argument("-o", "--output", required=True, help="Output C file")
    parser.add_argument("--ir-objects", default=None,
                        help="read the Pick-up verbs from this descumm IR objects "
                             "dir instead of the original object scripts (MI1 "
                             "legacy, for comparison)")
    parser.add_argument("--room-table", default=None,
                        help="Path to room_table_gen.inc to filter objects by active rooms")
    parser.add_argument("--cart", default=None,
                        help="cart id — resolve per-cart object ids (3c)")
    args = parser.parse_args()

    project_root = str(ROOT)

    # Auto-detect room table if not specified
    if args.room_table is None:
        auto_path = os.path.join(project_root, "src", "game", "room_table_gen.inc")
        if os.path.isfile(auto_path):
            args.room_table = auto_path

    # Objects with a Pick-up verb handler (verb 11) get the pickupable flag.
    if args.ir_objects:
        ir_pickupable = scan_pickupable_objects(args.ir_objects)
        print(f"IR scan: {len(ir_pickupable)} objects with Pick-up verb (verb_id=11)")
    else:
        ir_pickupable = scan_pickupable_objects_reader()
        print(f"Object scripts: {len(ir_pickupable)} objects with a Pick-up verb (11)")

    with open(args.input, "r") as f:
        defs = json.load(f)

    # 3c: resolve each entry's compact id to the active cart's id-space
    # (no-op when no entry carries id_by_cart / --cart is absent).
    from game_paths import apply_cart_ids
    defs = apply_cart_ids(defs, args.cart)

    # Auto-add pickupable flag for objects with a Pick-up handler
    if ir_pickupable:
        defs_by_scumm = {}
        for d in defs:
            sid = d.get("scumm_id", d["id"])
            defs_by_scumm[sid] = d

        added = 0
        for scumm_id in ir_pickupable:
            if scumm_id in defs_by_scumm:
                d = defs_by_scumm[scumm_id]
                if "pickupable" not in d.get("flags", []):
                    d.setdefault("flags", []).append("pickupable")
                    added += 1
        if added:
            print(f"  Auto-added pickupable flag to {added} existing objects")

    # Filter to active rooms only (if room table available).
    #
    # EXCEPT a pickupable object: it travels with the player, so its home room
    # is not where it is used.  The table is what obj_get_initial_room() reads,
    # and that room is the key obj_get_name() looks the object's name up under
    # (objects.c) — drop the entry and the room falls back to current_room, the
    # lookup misses, and the name comes back NULL.  On a single-cart build that
    # is invisible (every room is active); across the cart-1 -> cart-2 hand-off
    # it blanked the whole carried inventory, because every part-1 item's home
    # room lives on the other cart.  Names for those rooms ARE in the name bank
    # (build_name_bank.py unions every cart's room dirs), so keeping the entry
    # is all that is needed.
    if args.room_table:
        import re as _re
        with open(args.room_table) as f:
            room_content = f.read()
        active_rooms = set(int(m.group(1)) for m in _re.finditer(r'{\s*(\d+),', room_content))
        before = len(defs)
        defs = [d for d in defs if d.get("initial_room", 0) in active_rooms
                or d.get("initial_room", 0) == 0
                or "pickupable" in d.get("flags", [])]
        print(f"Room filter: {before} -> {len(defs)} objects ({before - len(defs)} from inactive rooms excluded)")

    # Only COMPACT objects (id < MAX_OBJECTS) need obj_table entries: the table
    # serves obj_get_initial_room, which is only ever called for compact ids
    # (room-only objects >= MAX_OBJECTS — incl. the whole-game migration's pool
    # ids >= 40000 — resolve their room from the room bundle).  Including them
    # also overflowed the 8-bit OBJ_TABLE_COUNT scan counter in sprite_rom.s
    # (object-model migration 2026-07-26).
    from game_paths import GamePaths
    _max_obj = int(GamePaths().manifest()['limits']['max_objects'])
    before2 = len(defs)
    defs = [d for d in defs if d["id"] < _max_obj]
    if before2 != len(defs):
        print(f"Compact filter: {before2} -> {len(defs)} objects (room-only excluded from obj_table)")

    # sprite_rom.s scans the table with `ldx #OBJ_TABLE_COUNT` — an 8-bit
    # counter, so 255 entries is a hard ceiling (256 would load 0 and scan
    # nothing).  The whole-game compact set is 202 today; this asserts rather
    # than silently truncating the scan if a future game or flag change pushes
    # past it.
    if len(defs) > 255:
        print(f"ERROR: {len(defs)} obj_table entries exceeds the 8-bit "
              f"OBJ_TABLE_COUNT scan limit of 255 (sprite_rom.s)",
              file=sys.stderr)
        sys.exit(1)

    # Sort by ID for binary search
    defs.sort(key=lambda d: d["id"])

    # Validate no duplicate IDs
    ids_seen = set()
    for d in defs:
        if d["id"] in ids_seen:
            print(f"ERROR: Duplicate object ID {d['id']}", file=sys.stderr)
            sys.exit(1)
        ids_seen.add(d["id"])

    lines = []
    lines.append("// Auto-generated by build_obj_table.py - DO NOT EDIT")
    lines.append("// Object definition table sorted by ID for binary search")
    lines.append("")
    lines.append("#include \"objects.h\"")
    lines.append("")
    lines.append(f"#define OBJ_TABLE_COUNT {len(defs)}")
    lines.append("")
    lines.append("// Compact object flags entry (no name/look_text - those are in name bank)")
    lines.append("typedef struct {")
    lines.append("    u16 id;")
    lines.append("    u8 flags;")
    lines.append("    u8 initial_room;")
    lines.append("} ObjTableEntry;")
    lines.append("")
    lines.append(f"static const ObjTableEntry obj_table[{len(defs)}] = {{")

    for d in defs:
        obj_id = d["id"]
        flags = flags_to_c(d.get("flags", []))
        room = d.get("initial_room", 0)
        name = d.get("name", "")
        comment = f"  // {name}" if name else ""
        lines.append(f"    {{ {obj_id}, ({flags}), {room} }},{comment}")

    lines.append("};")
    lines.append("")

    with open(args.output, "w") as f:
        f.write("\n".join(lines) + "\n")

    # Also emit a binary table for CRT ROM packing (Bank 3 ROMH)
    # Format: 4 bytes per entry: id_lo, id_hi, flags, initial_room
    FLAG_VALS = {"pickupable": 0x01, "openable": 0x02, "talkable": 0x04,
                 "person": 0x08, "locked": 0x10, "invisible": 0x20}
    bin_data = bytearray()
    for d in defs:
        obj_id = d["id"]
        flags_byte = 0
        for f in d.get("flags", []):
            flags_byte |= FLAG_VALS.get(f, 0)
        room = d.get("initial_room", 0)
        bin_data.extend([obj_id & 0xFF, (obj_id >> 8) & 0xFF, flags_byte, room])
    bin_path = args.output.replace(".c", ".bin")
    with open(bin_path, "wb") as f:
        f.write(bin_data)
    print(f"Generated {bin_path}: {len(defs)} entries, {len(bin_data)} bytes")

    # Also emit a .inc with the entry count so sprite_rom.s can stay in sync.
    # Before this file existed, sprite_rom.s hardcoded OBJ_TABLE_COUNT and
    # silently drifted from the C side every time defs grew.
    inc_path = args.output.replace(".c", ".inc")
    with open(inc_path, "w") as f:
        f.write("; Auto-generated by build_obj_table.py - DO NOT EDIT\n")
        f.write(f"OBJ_TABLE_COUNT = {len(defs)}\n")
    print(f"Generated {inc_path}: OBJ_TABLE_COUNT = {len(defs)}")


if __name__ == "__main__":
    main()
