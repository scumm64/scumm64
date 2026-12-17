#!/usr/bin/env python3
"""Shimmer re-bake: give every frame of an ambient object animation a FULL
set of cells.

The problem. A frame object's .objimg blob only holds cells where that
frame's composite differs from the bare room view. Two consequences for
same-bbox frame GROUPS (bar fire 325-327, kitchen pot 898-900, hellcliff
fires, patron poses...):
  * the pose that is drawn INTO the original BM background diffs to
    (nearly) nothing -> its draw is a visual no-op (1/3 of the bar fire's
    draws; 10 of 17 church candle frames);
  * two frames' diffs need not cover the same cells -> switching frames
    can leave remnant cells of the previous pose on screen (the diff
    assumes "what's underneath is the bare view", which stops being true
    the moment another frame has drawn).

The fix (data-only, no engine change). For each ambient-loop row of
data/animation_catalog.json, partition its frame objects by identical
bbox; within every >=2-member subgroup, re-diff each member against the
bare view and EXPAND its cell list to the union of the subgroup's changed
cells. A cell a frame "doesn't change" still gets written — with that
frame's own composited pixels (for the baked pose that IS the view's
pixels). Every draw then fully replaces the previous frame: no no-ops,
no remnants. The bg (erase) half stays the bare-view cell, so hide
semantics are unchanged (most of these objects are never hidden and get
the v2 no-bg strip at pack time anyway).

Surgical by design: the existing sidecar is parsed and ONLY the subgroup
members' blobs are replaced — synthetic actor-animation objects (>= 1000)
and every unrelated object pass through byte-identical (a full room regen
would drop the synthetics and churn other blobs through png2prg's
non-determinism).

Union-expansion cannot help a frame whose whole GROUP quantizes identical
to the view (singleton bboxes, e.g. separate candles whose lit pose is
sub-quantization): those are reported as "still empty" for a future
perceptual pass (hue/contrast nudge at quantization).

Usage:
  python3 tools/graphics/rebake_anim_frames.py [--room N] [--dry-run] [-v]
Requires data/unpacked (original game files) like every bake tool.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import struct
import sys
import tempfile
from pathlib import Path

REPO = ROOT
sys.path.insert(0, str(REPO / "tools"))

import gen_object_patches as gop  # noqa: E402
from gen_object_patches import (  # noqa: E402
    ega_indices_from_ppm, composite, quantize_and_encode, cell_bytes,
    diff_object, build_sidecar, parse_sidecar, verify_sidecar,
    iter_room_objects, find_room_dir,
)
from objimg_hide_mine import _load_id_map  # noqa: E402

from game_paths import GamePaths  # noqa: E402

_GP = GamePaths()
ROOMS_DIR = _GP.rooms
CATALOG = _GP.animation_catalog


def catalog_groups():
    """room_id -> [ [runtime obj ids] ] from ambient-loop object rows."""
    rows = json.load(open(CATALOG))["rows"]
    out = {}
    for r in rows:
        if (r.get("backend") == "object" and r.get("include")
                and r.get("class") == "ambient-loop" and r.get("objs")):
            out.setdefault(r["room"], []).append(list(r["objs"]))
    return out


def runtime_to_scumm():
    """Reverse of the converter's SCUMM->runtime id map (identity for the
    ext ids ambient frames use; warn on genuine ambiguity)."""
    fwd = _load_id_map(str(_GP.object_defs))
    rev = {}
    for scumm, run in fwd.items():
        rev.setdefault(run, set()).add(scumm)
    return rev


def room_sidecar_path(room_id):
    hits = sorted(ROOMS_DIR.glob(f"room_{room_id:03d}_*"))
    for d in hits:
        p = d / f"{d.name}.objimg"
        if p.exists():
            return p
    return None


def rebake_room(room_id, groups, rev_map, dry_run=False, verbose=False):
    sidecar_path = room_sidecar_path(room_id)
    ro = find_room_dir(room_id)
    if sidecar_path is None or ro is None or not (ro / "BM.ppm").exists():
        print(f"room {room_id}: missing sidecar/unpacked/BM.ppm — skipped")
        return None

    # runtime ids -> SCUMM ids (sidecar & OBHD key space)
    def to_scumm(rid):
        cands = rev_map.get(rid, {rid})
        if len(cands) > 1:
            print(f"  WARN: runtime id {rid} ambiguous {sorted(cands)} — "
                  f"using identity")
            return rid
        return next(iter(cands))

    scumm_groups = [[to_scumm(o) for o in g] for g in groups]
    wanted = {o for g in scumm_groups for o in g}

    # object headers/images for the wanted ids
    objs = {oid: (x, y, w_strips, height, oi)
            for oid, _name, x, y, w_strips, height, oi
            in iter_room_objects(ro) if oid in wanted}
    missing = wanted - set(objs)
    if missing:
        print(f"  note: no OI image for {sorted(missing)} (skipped)")

    room, records = parse_sidecar(sidecar_path.read_bytes())
    by_id = {r["obj_id"]: r for r in records}

    bg, W, H = ega_indices_from_ppm(ro / "BM.ppm")
    stats = {"expanded_frames": 0, "added_cells": 0, "still_empty": [],
             "groups": 0}
    with tempfile.TemporaryDirectory() as td, gop.room_quant(room, W):
        tmp = Path(td)
        clean_chunks, _ = quantize_and_encode(bg, W, H, W, tmp, "clean")

        # fresh per-frame diffs (only for wanted objects)
        fresh = {}   # scumm id -> {"bbox": (c0,r0,cols,rows), "cells": [...],
                     #              "chunks": comp_chunks}
        for oid, (x, y, w_strips, height, oi) in objs.items():
            if oid not in by_id:
                print(f"  note: obj {oid} not in sidecar — skipped")
                continue
            ox, oy = x * 8, y * 8
            px = gop.object_pixels(oi, w_strips, height)
            if px is None:
                print(f"  WARN: obj {oid} image decode failed — skipped")
                continue
            comp_chunks, _ = quantize_and_encode(
                composite(bg, px, ox, oy), W, H, W, tmp, f"o{oid}")
            col0, row0 = ox // 8, oy // 8
            col1, row1 = col0 + w_strips - 1, (oy + height - 1) // 8
            cells = diff_object(clean_chunks, comp_chunks,
                                col0, row0, col1, row1)
            fresh[oid] = {"bbox": (col0, row0, w_strips, row1 - row0 + 1),
                          "cells": cells, "chunks": comp_chunks}

        # partition each catalog row's objs by identical bbox; union-expand.
        # Dedupe subgroups across rows — the same frame pool can appear in
        # several catalog rows (bar 341-367 is in both the LS_208 and the
        # LS_209 row) and must be processed once.
        seen_subgroups = set()
        for g in scumm_groups:
            by_bbox = {}
            for oid in g:
                if oid in fresh:
                    by_bbox.setdefault(fresh[oid]["bbox"], []).append(oid)
            for bbox, members in by_bbox.items():
                key = frozenset(members)
                if key in seen_subgroups:
                    continue
                seen_subgroups.add(key)
                if len(members) < 2:
                    # singleton — union can't help; report if empty
                    for oid in members:
                        if not fresh[oid]["cells"]:
                            stats["still_empty"].append(oid)
                    continue
                stats["groups"] += 1
                union = sorted({(c["row"], c["col"])
                                for m in members
                                for c in fresh[m]["cells"]})
                if not union:
                    stats["still_empty"] += members
                    continue
                for oid in members:
                    have = {(c["row"], c["col"]) for c in fresh[oid]["cells"]}
                    cells = list(fresh[oid]["cells"])
                    added = 0
                    for row, col in union:
                        if (row, col) in have:
                            continue
                        p = cell_bytes(fresh[oid]["chunks"], col, row)
                        c = cell_bytes(clean_chunks, col, row)
                        if p is None or c is None:
                            continue
                        cells.append({
                            "col": col, "row": row,
                            "bitmap": list(p[0]), "screen": p[1],
                            "color": p[2],
                            "bg_bitmap": list(c[0]), "bg_screen": c[1],
                            "bg_color": c[2]})
                        added += 1
                    cells.sort(key=lambda c: (c["row"], c["col"]))
                    rec = by_id[oid]
                    if (rec["col0"], rec["row0"], rec["cols"], rec["rows"]) \
                            != fresh[oid]["bbox"]:
                        print(f"  WARN: obj {oid} sidecar bbox "
                              f"{(rec['col0'], rec['row0'], rec['cols'], rec['rows'])}"
                              f" != OBHD {fresh[oid]['bbox']} — skipped")
                        continue
                    old_n = len(rec["cells"])
                    old_pos = {(c["row"], c["col"]) for c in rec["cells"]}
                    new_pos = {(c["row"], c["col"]) for c in cells}
                    if added == 0 and old_pos == new_pos:
                        # coverage unchanged — keep the SHIPPED bytes;
                        # re-encoding would only churn blobs through
                        # png2prg's non-determinism
                        continue
                    rec["cells"] = cells
                    stats["expanded_frames"] += 1
                    stats["added_cells"] += len(cells) - old_n
                    if verbose:
                        print(f"  obj {oid}: {old_n} -> {len(cells)} cells"
                              f" (union {len(union)})")

    new_sidecar = build_sidecar(room, records)
    verify_sidecar(room, records, new_sidecar)
    old_size = sidecar_path.stat().st_size
    if not dry_run:
        sidecar_path.write_bytes(new_sidecar)
    print(f"room {room_id}: {stats['groups']} same-bbox groups, "
          f"{stats['expanded_frames']} frames re-baked, "
          f"{stats['added_cells']:+d} cells; sidecar {old_size} -> "
          f"{len(new_sidecar)} B"
          + (f"; STILL-EMPTY singletons: {sorted(stats['still_empty'])}"
             if stats["still_empty"] else "")
          + ("  [dry-run]" if dry_run else ""))
    return stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--room", type=int, help="only this room")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    groups = catalog_groups()
    rev = runtime_to_scumm()
    tot_frames = tot_cells = 0
    empty = []
    for room_id in sorted(groups):
        if args.room and room_id != args.room:
            continue
        st = rebake_room(room_id, groups[room_id], rev,
                         dry_run=args.dry_run, verbose=args.verbose)
        if st:
            tot_frames += st["expanded_frames"]
            tot_cells += st["added_cells"]
            empty += [(room_id, o) for o in st["still_empty"]]
    print(f"\nTOTAL: {tot_frames} frames re-baked, {tot_cells:+d} cells "
          f"(~{tot_cells * 12} B on cart after v2 strip)")
    if empty:
        print(f"still-empty (need perceptual nudge pass, not union): {empty}")


if __name__ == "__main__":
    main()
