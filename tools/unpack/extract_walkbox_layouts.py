#!/usr/bin/env python3
"""Extract per-layout walkbox unlock sets for rooms that re-lock their boxes.

Why this exists
---------------
`convert_room.py` derives each box's neighbours from the original SCUMM BOXM
matrix, and the engine stores 8 adjacency slots per box (`BOX_NUM_ADJ`, the
17-byte box record).  MI1's hell maze (room 39) has boxes with **ten** raw
neighbours, so it cannot be converted as-is.

But the raw matrix is not what the original game walks on.  A room whose scripts
lock and unlock boxes calls `createBoxMatrix()` afterwards, and ScummVM's
`areBoxesNeighbors()` returns false the moment *either* box carries
`kBoxInvisible` — so the matrix SCUMM actually paths over only ever contains
pairs that are unlocked **at the same time**.  Room 39 re-rolls its layout
constantly (`LS_200` picks 1 of 10 for the left half, `LS_201` 1 of 8 for the
right), and each layout unlocks ~4-11 boxes out of 61.

So the faithful adjacency is the union, over every reachable lock state, of the
induced subgraph on the unlocked boxes.  For room 39 that drops the maximum
degree from **10 to exactly 8** — the existing engine cap — and the edge count
from 147 to 76.  SCUMM64's BFS then filters by the live flags at runtime, giving
the same reachability SCUMM gets from its rebuilt matrix.

This tool produces the input for that: the lock ranges and the per-layout unlock
sets, read out of the IR (the decompiled ORIGINAL bytecode).  Which scripts are
layout dispatchers is game knowledge, so it comes from `patches.json`
(`walkbox_layout_scripts`), not from the tool guessing.

Shapes recognised (both are the canonical SCUMM idioms):

  lock range      move Local[N] = A ; LOOP: setBoxFlags(Local[N],128)
                  ; Local[N]++ ; unless (Local[N] > B) goto LOOP      -> A..B
  explicit lock   setBoxFlags(<lit>, 128)
  layout          a maximal RUN of setBoxFlags(<lit>, 0) ops, runs being
                  separated by the next screen's drawObject calls

Why runs and not the `unless (Local[0] == K)` chain that actually selects the
layout: neither available source exposes it.  The IR flattens the chain and
keeps only the FIRST test (`src/deprecated/ir/parser.py` is deprecated for
reasons like this), and the descumm on PATH cannot decode LS_200 at all — it
desyncs at $0256 with "ERROR: do_resource: unhandled subop 0".  What the IR
does preserve, in order, is every drawObject and every setBoxFlags, and a
metaroom screen is exactly "stamp these pieces, then unlock these boxes".  So
the run boundaries reconstruct the blocks.  Verified against the committed
listing in src/deprecated/decompiled/LF_039/: all 18 of room 39's layouts come
back byte-identical, so this is a reconstruction with a checked answer rather
than a guess.

Anything it cannot parse is simply not emitted, and `convert_room.py` then
leaves that room's adjacency alone — the failure mode is "no prune", never a
silently wrong one.

Usage:
    python3 tools/unpack/extract_walkbox_layouts.py            # active $SCUMM64_GAME
    python3 tools/unpack/extract_walkbox_layouts.py -o PATH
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

_SBF_RE = re.compile(r"setBoxFlags\(\s*([A-Za-z0-9_\[\]]+)\s*,\s*(\d+)\s*\)")


def _lit(node):
    """Literal value of an IR operand node, or None."""
    if isinstance(node, dict) and node.get("type") == "literal":
        return node.get("value")
    return None


def _sbf(inst):
    """(box_text, flag) for a generic setBoxFlags op, else None."""
    if inst.get("op") != "generic" or str(inst.get("scumm_op", "")) != "setBoxFlags":
        return None
    m = _SBF_RE.search(str(inst.get("raw", "")))
    if not m:
        return None
    return m.group(1), int(m.group(2))


def scan_script(insts):
    """-> (locked_boxes:set, layouts:{layout_id: set(boxes)}) for one script."""
    locked, layouts = set(), {}

    # --- lock ranges: move / setBoxFlags(var,128) / inc / jump_unless back ---
    for i, inst in enumerate(insts):
        if inst.get("op") != "set_var":
            continue
        var = inst.get("var") or {}
        start = _lit(inst.get("value"))
        if var.get("type") != "local" or start is None:
            continue
        # tolerate a label between the move and the loop top
        j = i + 1
        if j < len(insts) and insts[j].get("op") == "label":
            j += 1
        if j + 2 >= len(insts):
            continue
        body, inc, cond = insts[j], insts[j + 1], insts[j + 2]
        got = _sbf(body)
        if not got or got[1] != 128 or not got[0].startswith("Local["):
            continue
        if inc.get("op") != "inc_var":
            continue
        if cond.get("op") != "jump_unless":
            continue
        bound = _lit((cond.get("cond") or {}).get("right"))
        if bound is None or bound < start:
            continue
        locked.update(range(start, bound + 1))

    # --- explicit literal locks ---
    for inst in insts:
        got = _sbf(inst)
        if got and got[1] == 128 and got[0].isdigit():
            locked.add(int(got[0]))

    # --- layouts: maximal runs of setBoxFlags(<lit>, 0), split by drawObject ---
    run, index = [], 0
    for inst in insts:
        if inst.get("op") == "draw_object":
            if run:
                layouts[str(index)] = set(run)
                index += 1
                run = []
            continue
        got = _sbf(inst)
        if got and got[1] == 0 and got[0].isdigit():
            run.append(int(got[0]))
    if run:
        layouts[str(index)] = set(run)
    return locked, layouts


def scan_dmp(base, room_id, name):
    """(locked, {i: set(open boxes)}) from the ORIGINAL script, through the
    dialect reader and maze_oracle's layout-dispatch parser.  The parser keys
    layouts by the script's selector value K; they are renumbered 0..n-1 in K
    order, the order the IR scan's runs came in, so the output is unchanged."""
    import glob
    import maze_oracle
    hits = glob.glob(str(base / "unpacked" / "DISK*" / "LE" / f"LF_{room_id:03d}"
                         / "RO" / "scripts" / f"{name}.dmp"))
    if not hits:
        print(f"  room {room_id}: {name}.dmp missing — skipped", file=sys.stderr)
        return None, None
    lk, lay, _sel, _rec = maze_oracle.parse_layout_script(maze_oracle.read_script(hits[0]))
    return set(lk), {i: set(lay[k]["open"]) for i, k in enumerate(sorted(lay))}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output")
    ap.add_argument("--ir", action="store_true",
                    help="scan MI1's frozen descumm IR instead of the original .dmp "
                         "(legacy; identical output, plan_vanilla_and_recipes.md M2)")
    args = ap.parse_args()

    gp = GamePaths()
    base = Path(gp.base)
    patches = json.load(open(gp.patches))
    spec = patches.get("walkbox_layout_scripts") or {}
    out_path = Path(args.output) if args.output else base / "walkbox_layouts.json"

    rooms = {}
    entries = [(k, v) for k, v in spec.items() if not str(k).startswith("_")]
    for room_id, scripts in sorted(entries, key=lambda kv: int(kv[0])):
        ir_dir = base / "ir" / "rooms" / f"LF_{int(room_id):03d}"
        locked, per_script = set(), {}
        for name in scripts:
            if args.ir:
                path = ir_dir / f"{name}.json"
                if not path.exists():
                    print(f"  room {room_id}: {path} missing — skipped", file=sys.stderr)
                    continue
                lk, lay = scan_script(json.load(open(path)).get("instructions", []))
            else:
                lk, lay = scan_dmp(base, int(room_id), name)
                if lk is None:
                    continue
            locked |= lk
            if lay:
                per_script[name] = {k: sorted(v) for k, v in sorted(lay.items(),
                                                                   key=lambda kv: int(kv[0]))}
        if not per_script:
            print(f"  room {room_id}: no layout blocks recognised — skipped", file=sys.stderr)
            continue
        rooms[str(room_id)] = {"locked": sorted(locked), "layouts": per_script}
        n = sum(len(v) for v in per_script.values())
        print(f"  room {room_id}: {len(locked)} boxes locked, "
              f"{n} layouts across {len(per_script)} script(s)")

    payload = {
        "_comment": (
            "Per-layout walkbox unlock sets for rooms whose scripts re-lock their "
            "boxes, harvested from the IR by tools/unpack/extract_walkbox_layouts.py. "
            "convert_room.py uses these to keep only adjacency pairs that are "
            "unlocked AT THE SAME TIME in some reachable state -- which is what "
            "SCUMM itself paths over, since createBoxMatrix() rebuilds the matrix "
            "through areBoxesNeighbors(), and that returns false for any pair "
            "where either box is kBoxInvisible. Boxes outside 'locked' are never "
            "locked by these scripts and so are always available."
        ),
        "rooms": rooms,
    }
    out_path.write_text(json.dumps(payload, indent=1) + "\n")
    print(f"Written: {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
