#!/usr/bin/env python3
"""Cluster AdLib patches by their proposed SID configuration.

Reads every music AD.dmp under data/unpacked, runs the heuristic mapper
on each instrument, and groups the results into clusters of equivalent
SID configurations. Reports:

  - Strict clusters: every SID-config field must match exactly. This
    answers "how many literal library entries does the heuristic produce?"
  - Loose clusters: archetype + waveform + gate_release only. This
    answers "how many distinct sound types do we need to design?" — the
    ADSR variations within a loose cluster are tunings, not new patches.

Strict cluster size ~= literal coverage; loose cluster size ~= perceptual
coverage. Big gap = ADSR is the main differentiator within a sound type.
Small gap = patches really are independently designed and the library
must be commensurate.

Usage:
    python3 tools/audio/cluster_sid_patches.py
    python3 tools/audio/cluster_sid_patches.py --root data/unpacked --top 12
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import hashlib
import json
import os
import sys
from typing import Dict, List, Tuple

sys.path.insert(0, str(TOOLS))
from parse_adlib_sound import (read_file, strip_chunk_header, parse_header,
                               parse_events, stats_for, MUSIC_FLAG)
from map_adlib_to_sid import map_instrument
from survey_adlib_corpus import find_music_files, dedupe_by_hash, lf_so, parse_to_ir


def strict_key(sid: Dict) -> Tuple:
    return (sid["waveform"], sid["pwm"],
            sid["attack"], sid["decay"], sid["sustain"], sid["release"],
            sid["gate_release"], sid["pwm_lfo"], sid["pitch_vibrato"])


def loose_key(archetype: str, sid: Dict) -> Tuple:
    return (archetype, sid["waveform"], sid["gate_release"])


def fmt_strict(key: Tuple) -> str:
    waveform, pwm, a, d, s, r, gate, pwml, vib = key
    parts = [waveform]
    if pwm:
        parts.append(f"pwm={pwm}")
    parts.append(f"ADSR={a}/{d}/{s}/{r}")
    parts.append("gate" if gate else "fire&forget")
    if pwml:
        parts.append("pwm_lfo")
    if vib:
        parts.append("vib")
    return ", ".join(parts)


def fmt_loose(key: Tuple) -> str:
    arch, waveform, gate = key
    return f"{arch} + {waveform} + {'gate' if gate else 'fire&forget'}"


def coverage_curve(sizes: List[int], total: int, targets=(50, 70, 80, 90, 95, 100)):
    """Return list of (target_pct, num_clusters_needed)."""
    out = []
    cum = 0
    next_t = 0
    for i, sz in enumerate(sizes, 1):
        cum += sz
        pct = 100 * cum / total
        while next_t < len(targets) and pct >= targets[next_t]:
            out.append((targets[next_t], i))
            next_t += 1
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--root", default="data/unpacked")
    ap.add_argument("--top", type=int, default=10,
                    help="how many top strict clusters to detail (default: 10)")
    args = ap.parse_args()

    music = find_music_files(args.root)
    groups = dedupe_by_hash(music)
    unique_paths = sorted(p[0] for p in groups.values())

    # slot = single (track, channel) instance — active channels only
    slots = []   # [(track_id, channel, archetype, sid_dict, adlib_raw_hex)]
    inactive = 0
    for path in unique_paths:
        try:
            ir = parse_to_ir(path)
        except SystemExit:
            continue
        lf, so = lf_so(path)
        track_id = f"{lf}/{so}"
        for ins in ir["instruments"]:
            m = map_instrument(ins, ir["events"])
            if m["archetype"] == "INACTIVE":
                inactive += 1
                continue
            slots.append((track_id, m["channel"], m["archetype"],
                         m["sid_patch"], ins["raw"]))

    total = len(slots)
    distinct_adlib = len({s[4] for s in slots})

    if inactive:
        print(f"// filtered {inactive} inactive instrument slots (declared but unplayed)",
              file=sys.stderr)

    # Strict clustering
    strict: Dict[Tuple, List] = collections.defaultdict(list)
    for s in slots:
        strict[strict_key(s[3])].append(s)

    # Loose clustering
    loose: Dict[Tuple, List] = collections.defaultdict(list)
    for s in slots:
        loose[loose_key(s[2], s[3])].append(s)

    print(f"=== SID-config clustering ===")
    print(f"Total instrument slots: {total}")
    print(f"Distinct AdLib patches (raw 14-byte): {distinct_adlib}")
    print()

    # Strict summary
    strict_sorted = sorted(strict.items(), key=lambda kv: -len(kv[1]))
    print(f"Strict clusters (exact SID config): {len(strict_sorted)}")
    sizes = [len(v) for _, v in strict_sorted]
    cov = coverage_curve(sizes, total)
    for tgt, n in cov:
        print(f"  {tgt:>3}% of slots covered by top {n} strict cluster(s)")
    singletons = sum(1 for v in sizes if v == 1)
    print(f"  Singleton clusters: {singletons} ({100*singletons/len(strict):.1f}% of clusters, "
          f"{100*singletons/total:.1f}% of slots)")
    print()

    # Loose summary
    loose_sorted = sorted(loose.items(), key=lambda kv: -len(kv[1]))
    print(f"Loose clusters (archetype + waveform + gate): {len(loose_sorted)}")
    print(f"  Largest: {len(loose_sorted[0][1])} slots ({fmt_loose(loose_sorted[0][0])})")
    print()

    print("All loose clusters:")
    print(f"  {'cluster':<48} {'slots':>6}  {'%':>5}  used in tracks")
    for key, members in loose_sorted:
        tracks = sorted({m[0] for m in members})
        pct = 100 * len(members) / total
        track_str = ", ".join(tracks) if len(tracks) <= 5 else \
                    f"{', '.join(tracks[:4])}, ... ({len(tracks)} total)"
        print(f"  {fmt_loose(key):<48} {len(members):>6}  {pct:>4.1f}%  {track_str}")
    print()

    # Top strict clusters
    print(f"Top {args.top} strict clusters (exact SID config tuple):")
    for i, (key, members) in enumerate(strict_sorted[:args.top], 1):
        tracks = collections.Counter(m[0] for m in members)
        print(f"\n  Cluster {i}: {len(members)} slots ({100*len(members)/total:.1f}%)")
        print(f"    SID config: {fmt_strict(key)}")
        print(f"    Archetypes in cluster: "
              f"{dict(collections.Counter(m[2] for m in members))}")
        # Show top 5 tracks
        top_tracks = tracks.most_common(5)
        print(f"    Used in {len(tracks)} track(s); top: "
              f"{', '.join(f'{t}({n})' for t, n in top_tracks)}")
        # Show how many distinct AdLib patches reduced to this SID config
        distinct_adlib_in_cluster = len({m[4] for m in members})
        print(f"    Distinct AdLib patches collapsed to this SID config: "
              f"{distinct_adlib_in_cluster}")

    print()

    # Compression ratio
    print("Library-size summary:")
    print(f"  AdLib patch fingerprints  : {distinct_adlib}")
    print(f"  Strict SID clusters       : {len(strict)} "
          f"({100*len(strict)/distinct_adlib:.1f}% of AdLib distinct)")
    print(f"  Loose SID clusters        : {len(loose)} "
          f"({100*len(loose)/distinct_adlib:.1f}% of AdLib distinct)")
    print(f"  Compression: {distinct_adlib} AdLib -> "
          f"{len(strict)} strict -> {len(loose)} loose")

    return 0


if __name__ == "__main__":
    sys.exit(main())
