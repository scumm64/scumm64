#!/usr/bin/env python3
"""Corpus-wide survey of AdLib music in the unpacked SCUMM data.

Walks every SO_*/AD.dmp under data/unpacked, filters to music tracks
(payload byte 2 == 0x80), dedups by content hash, and runs the parser
+ heuristic mapper on each unique track. Then prints aggregate stats:

  - Number of unique tracks vs total instrument slots
  - Patch fingerprint reuse across songs (which patches show up where)
  - Archetype distribution across all instrument slots
  - Coverage curve: how many distinct patches cover N% of slots
    (sized the per-game SID instrument-library budget)

Caches IR JSON on disk under data/ir/sounds/ so re-runs are cheap.

Usage:
    python3 tools/audio/survey_adlib_corpus.py
    python3 tools/audio/survey_adlib_corpus.py --root data/unpacked
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import hashlib
import json
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(TOOLS))
from parse_adlib_sound import (read_file, strip_chunk_header, parse_header,
                               parse_events, stats_for, MUSIC_FLAG)
from map_adlib_to_sid import map_instrument


def find_music_files(root: str) -> List[str]:
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            if fn != "AD.dmp":
                continue
            full = os.path.join(dirpath, fn)
            with open(full, "rb") as f:
                head = f.read(9)
            if len(head) >= 9 and head[8] == MUSIC_FLAG:
                out.append(full)
    return sorted(out)


def dedupe_by_hash(paths: List[str]) -> Dict[str, List[str]]:
    """Return {sha1_hex: [paths sharing that content]}."""
    groups: Dict[str, List[str]] = collections.defaultdict(list)
    for p in paths:
        with open(p, "rb") as f:
            h = hashlib.sha1(f.read()).hexdigest()
        groups[h].append(p)
    return dict(groups)


def lf_so(path: str) -> Tuple[Optional[str], Optional[str]]:
    lf = re.search(r"LF_(\d+)", path)
    so = re.search(r"SO_(\d+)", path)
    return (lf.group(0) if lf else None,
            so.group(0) if so else None)


def parse_to_ir(path: str) -> Dict:
    """Run the parser on a music AD.dmp and return the IR dict (no disk write)."""
    blob = read_file(path)
    payload, declared, tag = strip_chunk_header(blob)
    header = parse_header(payload)
    events, end_off = parse_events(payload)
    s = stats_for(events)
    return {
        "version":     "1.0",
        "type":        "adlib_sound",
        "metadata":    {"source_file": path, "file_size": len(blob)},
        "header":      {k: v for k, v in header.items() if k != "instruments"},
        "instruments": header["instruments"],
        "events":      events,
        "event_stream_end_payload": end_off,
        "stats":       s,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--root", default="data/unpacked",
                    help="root dir to walk for AD.dmp files")
    ap.add_argument("--top-patches", type=int, default=15,
                    help="how many most-reused patches to list (default: 15)")
    args = ap.parse_args()

    music_files = find_music_files(args.root)
    groups = dedupe_by_hash(music_files)
    unique_tracks = sorted(groups.items(), key=lambda kv: kv[1][0])

    print(f"=== AdLib corpus survey ===")
    print(f"Music files found: {len(music_files)}")
    print(f"Unique tracks (by content hash): {len(unique_tracks)}")
    print()

    # Parse + map each unique track. We classify EVERY declared instrument
    # slot, then filter to active ones (channels that actually play notes).
    # Inactive slots are header-declared placeholders; counting them inflates
    # both the patch-reuse and the library-size figures.
    per_track_results = []     # [(canonical_path, ir, [active mappings])]
    patch_locations: Dict[str, List[Tuple[str, int]]] = collections.defaultdict(list)
    archetype_count: Dict[str, int] = collections.Counter()
    inactive_total = 0

    for sha, paths in unique_tracks:
        canonical = paths[0]
        try:
            ir = parse_to_ir(canonical)
        except SystemExit as e:
            print(f"  skip {canonical}: {e}")
            continue
        all_mapped = [map_instrument(ins, ir["events"]) for ins in ir["instruments"]]
        active = [m for m in all_mapped if m["archetype"] != "INACTIVE"]
        inactive_total += sum(1 for m in all_mapped if m["archetype"] == "INACTIVE")
        per_track_results.append((canonical, ir, active))

        lf, so = lf_so(canonical)
        for m in active:
            patch_hash = hashlib.sha1(
                bytes.fromhex(ir["instruments"][m["instr_index"]]["raw"])
            ).hexdigest()[:10]
            patch_locations[patch_hash].append((f"{lf}/{so}", m["channel"]))
            archetype_count[m["archetype"]] += 1

    total_slots = sum(len(m) for _, _, m in per_track_results)
    print(f"Active instrument slots across unique tracks: {total_slots}")
    print(f"Inactive slots filtered (declared in header but no note events): {inactive_total}")
    print(f"Distinct patch fingerprints (by 14-byte content, active only): {len(patch_locations)}")
    print()

    # Per-track overview
    print("Tracks (sorted by event count):")
    rows = []
    for path, ir, mapped in per_track_results:
        lf, so = lf_so(path)
        n_events = ir["stats"]["total_events"]
        n_notes = ir["stats"]["note_on"]
        dur_ticks = ir["stats"]["duration_ticks"]
        ticks = ir["header"]["ticks"]
        # tempo math from render_adlib_midi: effective rate Hz = 472 * ticks / 128 (non-Loom)
        dur_s = dur_ticks * 128 / (472 * ticks) if ticks else 0
        n_instr = len(mapped)
        archs = collections.Counter(m["archetype"] for m in mapped)
        archs_s = " ".join(f"{k}={v}" for k, v in sorted(archs.items()))
        rows.append((n_notes, f"{lf}/{so}", n_instr, n_events, f"{dur_s:.1f}s",
                     archs_s,
                     "loop" if ir["header"]["looping"] else "once"))
    rows.sort(reverse=True)
    print(f"  {'track':<14} {'instr':>5} {'events':>7} {'notes':>5} {'dur':>7}  loop  archetypes")
    for notes, name, n_instr, n_events, dur_s, archs_s, loop in rows:
        print(f"  {name:<14} {n_instr:>5} {n_events:>7} {notes:>5} {dur_s:>7}  {loop:<4}  {archs_s}")
    print()

    # Archetype distribution
    print("Archetype distribution across all instrument slots:")
    for arch, count in sorted(archetype_count.items(), key=lambda kv: -kv[1]):
        pct = 100 * count / total_slots if total_slots else 0
        bar = "#" * int(40 * count / max(archetype_count.values()))
        print(f"  {arch:<16} {count:>4} ({pct:5.1f}%)  {bar}")
    print()

    # Top reused patches
    print(f"Top {args.top_patches} most-reused patches (fingerprint -> uses):")
    sorted_patches = sorted(patch_locations.items(), key=lambda kv: -len(kv[1]))
    for fp, locations in sorted_patches[:args.top_patches]:
        print(f"  {fp}  used in {len(locations)} slot(s):")
        # Group by track for readability
        by_track: Dict[str, List[int]] = collections.defaultdict(list)
        for track_id, ch in locations:
            by_track[track_id].append(ch)
        for track_id, chans in sorted(by_track.items()):
            print(f"      {track_id}: ch{','.join(str(c) for c in chans)}")
    print()

    # Coverage curve
    print("Coverage curve (cumulative % of slots covered by top-N patches):")
    cum = 0
    targets = [50, 70, 80, 90, 95, 100]
    next_target = 0
    for i, (_fp, locs) in enumerate(sorted_patches, 1):
        cum += len(locs)
        pct = 100 * cum / total_slots
        while next_target < len(targets) and pct >= targets[next_target]:
            print(f"  {targets[next_target]:>3}% covered after {i} patches "
                  f"(of {len(sorted_patches)} distinct)")
            next_target += 1
    print()

    # Patches that are unique to one track (1-use patches)
    one_offs = [fp for fp, locs in sorted_patches if len(locs) == 1]
    print(f"One-off patches (used in exactly one slot): {len(one_offs)} "
          f"({100*len(one_offs)/len(sorted_patches):.1f}% of distinct)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
