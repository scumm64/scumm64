#!/usr/bin/env python3
"""Extract the set of objects whose RUNTIME POSITION a script ever reads.

Why this exists
---------------
A room bundle's object table carries an 11-byte RoomObject row per object:

    obj_id u16 | x u16 | y u8 | width u16 | height u8 | walk_x u16 | walk_y u8

That table lives in the bundle's RAM-resident prefix, which the ROMH copier
caps at 8 pages ($0C20-$141F, 2048 B).  Most of a metaroom's scenery pieces
(MI1's forest, the hell maze, the closeup animation rooms) are in the table for
ONE reason: `drawObject(obj, x, y)` repositions them at runtime and the
positioned objimg blit reads that position back.  Those two consumers need only
`obj_id, x, y` — the first 5 bytes — so such an object can ship a short row and
save 6 bytes.  See docs/room_bundles.md "Scenery table".

The trap this tool guards
-------------------------
`drawObject` does not only move the hit box: ScummVM's v4 `o5_drawObject`
shifts **walk_x/walk_y by the draw delta**, and `getObjectXYPos()` returns that
shifted point UNCLAMPED.  MI1's forest depends on it — obj 668's walk point ends
up at (169,111), off the right edge of the 160-wide room, and SC_002's
`getDist(ego, 668) <= 16` gate is what lets you cross to the Sword Master.
Give an object like that
a short row and the puzzle dies silently.

So an object may only be shortened if **nothing ever consumes its position**.
This tool produces that exclusion set by scanning the structured IR — the
decompiled original bytecode, before any converter lossiness — which makes it
conservative in the safe direction: an op the converter later DROPS still
counts as a reference here.

It is deliberately blunt about operands: for the `generic` ops it harvests every
integer in the decompiled `raw` text, and for `getDist` / `do_sentence` every
literal in the subtree.  That over-collects (verb numbers, actor ids, constants)
and therefore only ever REFUSES to shorten a row.  Never make it cleverer
without re-verifying the forest crossing and the hell maze.

Two sources (plan_loom_ega_v3.md 2.12: the descumm-text IR is frozen MI1
input, never regenerated for a new game):
  * reader — default, every game: the dialect reader over every global, room
    and OC script (scumm_reader.iter_all_scripts).
  * IR    — only with --ir (MI1's frozen descumm IR; it never covered the OC
    scripts, so its list is short -- plan_vanilla_and_recipes.md M2).  Same op set, same bluntness:
    every literal and bare integer of a matching instruction is harvested.

Usage:
    python3 tools/unpack/extract_position_targets.py            # active $SCUMM64_GAME
    python3 tools/unpack/extract_position_targets.py -o PATH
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
from game_paths import GamePaths  # noqa: E402

# `generic` SCUMM ops that walk/place/measure against an object's runtime
# position.  Keep this list OVER-inclusive.
POSITION_GENERIC_OPS = (
    "walkActorToObject",
    "walkActorToActor",
    "putActorAtObject",
    "faceActor",
    "startObject",
    "loadRoomWithEgo",
)

# Structured IR ops / idents whose whole subtree is harvested for literals.
POSITION_SUBTREE_IDENTS = ("getDist",)
POSITION_SUBTREE_OPS = ("do_sentence",)

_INT_RE = re.compile(r"\d+")
_LITERAL_RE = re.compile(r'"value":\s*(\d+)')


def scan_node(node, out):
    """Recursively harvest position-target ids from one IR node."""
    if isinstance(node, dict):
        if node.get("op") == "generic":
            if str(node.get("scumm_op", "")) in POSITION_GENERIC_OPS:
                out.update(int(m) for m in _INT_RE.findall(str(node.get("raw", ""))))
        if node.get("op") in POSITION_SUBTREE_OPS:
            out.update(int(m) for m in _LITERAL_RE.findall(json.dumps(node)))
        if "op" in node:
            # getDist's operands sit in the ENCLOSING expression, not under the
            # ident, so harvest every literal of any statement whose subtree
            # mentions it.  The IR nests blocks, so this runs at every nesting
            # level and the innermost containing statement bounds the harvest.
            blob = json.dumps(node)
            if any(f'"{name}"' in blob for name in POSITION_SUBTREE_IDENTS):
                out.update(int(m) for m in _LITERAL_RE.findall(blob))
        for value in node.values():
            scan_node(value, out)
    elif isinstance(node, list):
        for value in node:
            scan_node(value, out)


# Reader instruction types for the same ops (scumm_reader type names).
POSITION_READER_TYPES = (
    "walk_actor_to_object",
    "walk_actor_to_actor",
    "put_actor_at_object",
    "face_actor",
    "start_object",
    "load_room_with_ego",
    "get_dist",
    "do_sentence",
)
_READER_SKIP_KEYS = ("offset", "opcode", "length", "type")

# HIT_TEST_ROOMS — the second thing a short row drops is the hotspot
# (width/height), which findObject reads.  ScummVM's findObject has no name
# test: a nameless, scriptless object is still found, and a room's own click
# handler may depend on that.  MI2's library card catalog (room 31) is the
# case: its twelve drawers are nameless objects with no verb scripts, and
# LS_200 maps a click to a drawer with `findObject(VAR_VIRT_MOUSE_X/Y) - 307`;
# room 32 picks its drawer tabs 345..349 the same way.  Shortened, every click
# returned 0 and LS_200 took its "clicked nothing" branch back to the library.
# What is kept follows the findObject result (_scan_hit_tests): ids it is
# compared with keep their rows (hit_test_ids); a result used in arithmetic
# indexes a run of objects, so that whole ROOM keeps every row
# (hit_test_rooms).
# Global scripts' findObject (the hover/sentence line) is not counted: it only
# looks for something to name, which a nameless row never offers.


def _harvest_ints(node, out):
    """Every integer under an instruction (literal values, bare x/y/dist)."""
    if isinstance(node, dict):
        for k, v in node.items():
            if k in _READER_SKIP_KEYS and not isinstance(v, (dict, list)):
                continue
            _harvest_ints(v, out)
    elif isinstance(node, list):
        for v in node:
            _harvest_ints(v, out)
    elif isinstance(node, int) and not isinstance(node, bool):
        out.add(node)


def _ref_key(ref):
    return (ref.get("type"), ref.get("id")) if isinstance(ref, dict) else None


def _scan_hit_tests(room, instrs, hit_rooms: set, hit_ids: set):
    """Follow each findObject result through the rest of one room script.

    A literal the result is COMPARED with is an object the script expects to
    find: that id is a hit target (MI2 room 32's drawer tabs 345..349).  A
    result that feeds ARITHMETIC indexes a run of objects (MI2 room 31's
    `findObject(...) - 307` over its twelve drawers): the whole room is a
    hit-test room.  A result that is only tested for zero or stored names
    nothing in particular and adds nothing."""
    results = set()
    for ins in instrs:
        itype = ins.get("type")
        if itype == "find_object":
            k = _ref_key(ins.get("result"))
            if k:
                results.add(k)
            continue
        if not results:
            continue
        if itype in ("cond_eq", "cond_ne", "cond_lt", "cond_le",
                     "cond_gt", "cond_ge"):
            a, b = ins.get("var", {}), ins.get("value", {})
            for x, y in ((a, b), (b, a)):
                if (_ref_key(x) in results and isinstance(y, dict)
                        and y.get("type") == "literal"):
                    hit_ids.add(y["value"])
        elif itype == "expression":
            if any(_ref_key(op.get("val")) in results
                   for op in ins.get("ops", ()) if isinstance(op, dict)):
                hit_rooms.add(room)
        elif itype in ("add", "subtract", "multiply", "divide"):
            if _ref_key(ins.get("result")) in results:
                hit_rooms.add(room)


def scan_reader(out: set, hit_test_rooms: set = None,
                hit_test_ids: set = None) -> int:
    """Reader backend: returns the number of scripts scanned.

    hit_test_rooms / hit_test_ids (optional) collect what the rooms' OWN
    scripts (EN/EX/LS or an OC handler) hit-test with findObject — see
    HIT_TEST_ROOMS below and _scan_hit_tests."""
    from scumm_reader import iter_all_scripts
    n = 0
    for kind, key, instrs in iter_all_scripts():
        n += 1
        for ins in instrs:
            if ins.get("type") in POSITION_READER_TYPES:
                _harvest_ints(ins, out)
        if hit_test_rooms is not None and kind in ("ROOM", "OC"):
            _scan_hit_tests(key[0], instrs, hit_test_rooms, hit_test_ids)
    return n


def scan_file(path: Path, out: set):
    try:
        doc = json.load(open(path))
    except Exception as exc:                      # noqa: BLE001
        print(f"  warning: {path}: {exc}", file=sys.stderr)
        return
    scan_node(doc, out)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", help="output JSON (default: <game>/position_targets.json)")
    ap.add_argument("--ir", help="scan this descumm IR root instead of the reader (MI1 legacy, for comparison)")
    args = ap.parse_args()

    gp = GamePaths()
    ir_root = Path(args.ir) if args.ir else Path(gp.base) / "ir"
    out_path = Path(args.output) if args.output else Path(gp.base) / "position_targets.json"

    ids: set = set()
    hit_rooms: set = set()
    hit_ids: set = set()
    # The dialect reader is the source for every game (plan_vanilla_and_recipes
    # M2).  MI1's frozen descumm IR is read only on request: its scan covers
    # room + global scripts but never the object verb scripts, so it missed
    # 141 real targets (startObject / loadRoomWithEgo inside OC scripts) that
    # the reader finds -- objects whose rows were shortened although a script
    # reads their position.
    if args.ir and ir_root.is_dir():
        source = "ir"
        files = sorted(ir_root.glob("rooms/*/*.json")) + sorted(ir_root.glob("global/*.json"))
        for path in files:
            scan_file(path, ids)
        scanned = len(files)
    elif args.ir:
        print(f"FATAL: IR root not found: {ir_root}", file=sys.stderr)
        return 2
    else:
        source = "reader"
        scanned = scan_reader(ids, hit_rooms, hit_ids)

    payload = {
        "_comment": (
            "Objects whose RUNTIME position a script may read, harvested from the IR by "
            "tools/unpack/extract_position_targets.py.  build_room.py must NOT give any of these a "
            "short (5-byte) scenery row: drawObject shifts walk_x/walk_y by the draw delta and "
            "getObjectXYPos returns it unclamped, which is what MI1's forest crossing "
            "(obj 668, getDist<=16) depends on.  Ids are SCUMM ids; the list is deliberately "
            "over-inclusive (it harvests every integer in the relevant decompiled ops), so it "
            "can only ever refuse to shorten a row."
        ),
        "source_ops": sorted(POSITION_GENERIC_OPS + POSITION_SUBTREE_IDENTS + POSITION_SUBTREE_OPS),
        "scanned_files": scanned,
        "position_target_scumm_ids": sorted(ids),
    }
    if source == "reader":
        payload["source"] = "reader"
        # Rooms whose own scripts call findObject: build_room.py ships every
        # object there as a full row (HIT_TEST_ROOMS above).
        payload["hit_test_rooms"] = sorted(hit_rooms)
        payload["hit_test_scumm_ids"] = sorted(hit_ids)
    out_path.write_text(json.dumps(payload, indent=1) + "\n")
    print(f"Scanned {scanned} {'IR files' if source == 'ir' else 'scripts (reader)'} -> {len(ids)} position-target ids"
          + (f", {len(hit_rooms)} hit-test rooms, {len(hit_ids)} hit-test ids"
             if source == "reader" else ""))
    print(f"Written: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
