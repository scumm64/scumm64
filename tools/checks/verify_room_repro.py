#!/usr/bin/env python3
"""
Non-destructive reproducibility check for per-room SOURCE assets.

Regenerates every room's source files from data/unpacked/ into a scratch dir
(via tools/build/regenerate_rooms.sh --out), then classifies each file against the
committed copy in data/rooms/. Proves what would survive a "delete data/rooms
and rebuild from unpacked/" without touching the committed tree.

Usage:
    python3 tools/checks/verify_room_repro.py            # full sweep + report
    python3 tools/checks/verify_room_repro.py --keep DIR # write scratch to DIR, keep it
    python3 tools/checks/verify_room_repro.py --no-regen --scratch DIR  # diff only

Classifications (per file):
    BYTE_MATCH   byte-identical
    PIXEL_MATCH  PNG: pixels identical, only metadata (tIME) differs  -> reproducible
    JSON_EQUAL   JSON: semantically equal (whitespace/key order)
    FLAGS0_ONLY  walkboxes: only difference is repro adding flags:0    -> equivalent
    WB_NONZERO   walkboxes: repro carries nonzero SCUMM flags committed lacks (drift)
    NAME_ONLY    room.json: only the display-name string differs       -> cosmetic
    REAL_DIFF    a real semantic difference -> inspect (hand-edit or tool drift)
    PIXEL_DIFF   PNG pixels actually differ
    SHAPE_DIFF   PNG dimensions differ
    ONLY_COMMITTED / ONLY_REPRO / ABSENT_BOTH
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, json, subprocess, sys, tempfile, shutil, os
from pathlib import Path

ROOT = ROOT
from game_paths import GamePaths  # noqa: E402
COMMIT = GamePaths().rooms
SRC_FILES = ["room.json", "walkboxes.json", "objects.json", "view.png", "zplane.png"]
HANDAUTH_SCRIPTS = {"room_059_stans", "room_063_map", "room_088_fighting"}
BENIGN = {"BYTE_MATCH", "PIXEL_MATCH", "JSON_EQUAL", "FLAGS0_ONLY", "NAME_ONLY", "ABSENT_BOTH"}


def png_equal(a, b):
    from PIL import Image
    import numpy as np
    ia = np.array(Image.open(a).convert("RGB")); ib = np.array(Image.open(b).convert("RGB"))
    if ia.shape != ib.shape:
        return "SHAPE_DIFF"
    return "PIXEL_MATCH" if (ia == ib).all() else "PIXEL_DIFF"


def jload(p):
    return json.load(open(p))


def classify(fname, a: Path, b: Path):
    if not a.exists() and not b.exists():
        return "ABSENT_BOTH"
    if not a.exists():
        return "ONLY_REPRO"
    if not b.exists():
        return "ONLY_COMMITTED"
    if a.read_bytes() == b.read_bytes():
        return "BYTE_MATCH"
    if fname.endswith(".png"):
        return png_equal(a, b)
    if fname == "room.json":
        ja, jb = jload(a), jload(b)
        if {k: v for k, v in ja.items() if k != "name"} == {k: v for k, v in jb.items() if k != "name"}:
            return "NAME_ONLY"
        return "REAL_DIFF"
    if fname == "walkboxes.json":
        ja, jb = jload(a), jload(b)
        def strip0(boxes):
            out = []
            for bx in boxes:
                bx = dict(bx)
                if bx.get("flags", 0) == 0:
                    bx.pop("flags", None)
                out.append(bx)
            return out
        if strip0(ja) == strip0(jb):
            return "FLAGS0_ONLY"
        if any(bx.get("flags", 0) != 0 for bx in jb):
            return "WB_NONZERO"
        return "REAL_DIFF"
    try:
        if jload(a) == jload(b):
            return "JSON_EQUAL"
    except Exception:
        pass
    return "REAL_DIFF"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", metavar="DIR", help="scratch dir to use and keep")
    ap.add_argument("--scratch", metavar="DIR", help="existing scratch dir (with --no-regen)")
    ap.add_argument("--no-regen", action="store_true", help="skip regeneration; diff existing --scratch")
    args = ap.parse_args()

    tmp = None
    if args.no_regen:
        scratch = Path(args.scratch); assert scratch.exists()
    else:
        scratch = Path(args.keep) if args.keep else Path(tempfile.mkdtemp(prefix="mi64_repro_"))
        if not args.keep:
            tmp = scratch
        scratch.mkdir(parents=True, exist_ok=True)
        print(f"Regenerating all rooms -> {scratch} ...", file=sys.stderr)
        rc = subprocess.run(["bash", str(ROOT / "tools" / "build/regenerate_rooms.sh"),
                             "--out", str(scratch)],
                            cwd=ROOT, stdout=subprocess.DEVNULL).returncode
        if rc != 0:
            print("regenerate_rooms.sh reported failures (continuing to diff)", file=sys.stderr)

    rooms = sorted(d.name for d in COMMIT.iterdir() if d.name.startswith("room_"))
    counts, nonbenign = {}, {}
    print(f"{'room':28} " + " ".join(f"{f.split('.')[0][:9]:>9}" for f in SRC_FILES))
    print("-" * 80)
    for room in rooms:
        cells = []
        for f in SRC_FILES:
            c = classify(f, COMMIT / room / f, scratch / room / f)
            counts[c] = counts.get(c, 0) + 1
            cells.append(c)
            if c not in BENIGN:
                nonbenign.setdefault(room, {})[f] = c
        mark = " *HAND-SCRIPT" if room in HANDAUTH_SCRIPTS else ""
        print(f"{room:28} " + " ".join(f"{c[:9]:>9}" for c in cells) + mark)

    print("\n=== TALLY ===")
    for k in sorted(counts, key=lambda k: -counts[k]):
        print(f"  {counts[k]:3}  {k}")
    print("\n=== NEEDS A HUMAN LOOK (non-benign) ===")
    if not nonbenign:
        print("  (none)")
    for room, d in nonbenign.items():
        print(f"  {room}: {d}")

    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
