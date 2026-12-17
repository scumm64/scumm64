#!/usr/bin/env python3
"""Voice-collision analysis for parsed AdLib sound IR.

Consumes the IR JSON produced by parse_adlib_sound.py and reports:

  1. Per-channel uptime: total ticks each channel had at least one note
     sounding, plus how many distinct notes it played.
  2. Polyphony histogram: how many ticks were spent with N simultaneous
     notes active (across all channels and across all voices).
  3. Pairwise channel overlap: for each (i, j) channel pair, ticks both
     channels had a note sounding simultaneously.
  4. Best-3-channel subsets for SID: brute-force every 3-of-N subset and
     report (a) note-on events lost from dropped channels and (b) tick-time
     of overlapping >=4-voice moments still present after the drop.

The 3-voice analysis assumes the SID conversion will keep three whole
AdLib channels and discard the others outright — a deliberately blunt
baseline. A real converter will probably mix-and-match (e.g. fold ch5
melody into ch2 during ch5's silent stretches), but this report sizes
the worst case so we know how much information that smarter strategy
has to recover.

Usage:
    python3 tools/audio/analyze_adlib_polyphony.py data/ir/sounds/LF_028/SO_101.json
    python3 tools/audio/analyze_adlib_polyphony.py <ir.json> --keep 3
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import sys
from itertools import combinations
from typing import Dict, List, Set, Tuple


def load_ir(path: str) -> Dict:
    with open(path) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")
    return ir


def build_timeline(events: List[Dict]) -> List[Tuple[int, str, int, int]]:
    """Return list of (t, kind, channel, note) for note_on / note_off only.

    Per-channel notes are tracked as a multiset since the same channel may
    have overlapping notes (rare in practice but possible).
    """
    out = []
    for e in events:
        if e["type"] in ("note_on", "note_off"):
            out.append((e["t"], e["type"], e["channel"], e["note"]))
    out.sort(key=lambda r: (r[0], 0 if r[1] == "note_off" else 1))
    return out


def per_channel_uptime(timeline) -> Tuple[Dict[int, int], int]:
    """Return ({channel: ticks_sounding}, total_song_ticks)."""
    last_t = 0
    counts: Dict[int, int] = {}        # channel -> active note count
    uptime: Dict[int, int] = {}        # channel -> ticks
    total = 0
    for t, kind, ch, _note in timeline:
        dt = t - last_t
        if dt > 0:
            for c, n in counts.items():
                if n > 0:
                    uptime[c] = uptime.get(c, 0) + dt
            total = t
        if kind == "note_on":
            counts[ch] = counts.get(ch, 0) + 1
        else:
            counts[ch] = max(0, counts.get(ch, 0) - 1)
        last_t = t
    return uptime, total


def polyphony_histogram(timeline) -> Tuple[Dict[int, int], int]:
    """Return ({simultaneous_voices: ticks_at_that_polyphony}, total_ticks)."""
    last_t = 0
    counts: Dict[int, int] = {}
    hist: Dict[int, int] = {}
    total = 0
    for t, kind, ch, _note in timeline:
        dt = t - last_t
        if dt > 0:
            voices = sum(1 for n in counts.values() if n > 0)
            hist[voices] = hist.get(voices, 0) + dt
            total += dt
        if kind == "note_on":
            counts[ch] = counts.get(ch, 0) + 1
        else:
            counts[ch] = max(0, counts.get(ch, 0) - 1)
        last_t = t
    return hist, total


def pairwise_overlap(timeline, channels: Set[int]) -> Dict[Tuple[int, int], int]:
    """Return {(i, j): overlap_ticks} for i < j."""
    last_t = 0
    counts: Dict[int, int] = {}
    overlap: Dict[Tuple[int, int], int] = {}
    chans = sorted(channels)
    for t, kind, ch, _note in timeline:
        dt = t - last_t
        if dt > 0:
            active = [c for c in chans if counts.get(c, 0) > 0]
            for i in range(len(active)):
                for j in range(i + 1, len(active)):
                    key = (active[i], active[j])
                    overlap[key] = overlap.get(key, 0) + dt
        if kind == "note_on":
            counts[ch] = counts.get(ch, 0) + 1
        else:
            counts[ch] = max(0, counts.get(ch, 0) - 1)
        last_t = t
    return overlap


def subset_metrics(timeline, kept: Set[int]):
    """Score a kept-channel subset.

    Returns dict with:
      notes_dropped    -- count of note_on events on dropped channels
      ticks_dropped    -- tick-weighted active time of dropped channels
                          (sum over dropped channels of their uptime)
      ticks_over_budget -- ticks where the kept channels alone still had
                           more simultaneous notes than the budget. Counted
                           per-event-boundary.
    Caller supplies kept set; budget = len(kept).
    """
    last_t = 0
    counts: Dict[int, int] = {}
    notes_dropped = 0
    ticks_dropped = 0
    ticks_over_budget = 0
    budget = len(kept)
    for t, kind, ch, _note in timeline:
        dt = t - last_t
        if dt > 0:
            kept_voices = sum(1 for c, n in counts.items() if n > 0 and c in kept)
            dropped_active = sum(1 for c, n in counts.items() if n > 0 and c not in kept)
            if dropped_active:
                ticks_dropped += dt
            if kept_voices > budget:
                ticks_over_budget += dt
        if kind == "note_on":
            counts[ch] = counts.get(ch, 0) + 1
            if ch not in kept:
                notes_dropped += 1
        else:
            counts[ch] = max(0, counts.get(ch, 0) - 1)
        last_t = t
    return {
        "notes_dropped":     notes_dropped,
        "ticks_dropped":     ticks_dropped,
        "ticks_over_budget": ticks_over_budget,
    }


def fmt_ticks(ticks: int, total: int) -> str:
    pct = 100 * ticks / total if total else 0
    return f"{ticks:>6} ticks ({pct:5.1f}%)"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to IR JSON from parse_adlib_sound.py")
    ap.add_argument("--keep", type=int, default=3,
                    help="voice budget for subset analysis (default: 3 = SID)")
    ap.add_argument("--top", type=int, default=8,
                    help="show top N subsets by 'notes kept' (default: 8)")
    args = ap.parse_args()

    ir = load_ir(args.ir)
    events = ir["events"]
    timeline = build_timeline(events)

    channels = sorted({e["channel"] for e in events if e["type"] in ("note_on", "note_off")})
    notes_total = sum(1 for e in events if e["type"] == "note_on")
    per_ch_notes: Dict[int, int] = {}
    for e in events:
        if e["type"] == "note_on":
            per_ch_notes[e["channel"]] = per_ch_notes.get(e["channel"], 0) + 1

    print(f"=== Voice-collision report: {args.ir} ===")
    print(f"Channels in use: {channels}")
    print(f"Total note_on events: {notes_total}")
    print(f"Total song duration: {ir['stats']['duration_ticks']} ticks")
    print()

    # 1. Per-channel uptime
    uptime, total_song = per_channel_uptime(timeline)
    print("Per-channel uptime (ticks any note sounding on that channel):")
    print(f"  {'ch':>3}  {'notes':>6}  {'uptime':>20}")
    for ch in channels:
        u = uptime.get(ch, 0)
        print(f"  {ch:>3}  {per_ch_notes.get(ch, 0):>6}  {fmt_ticks(u, total_song)}")
    print()

    # 2. Polyphony histogram
    hist, total = polyphony_histogram(timeline)
    print("Polyphony histogram (ticks spent with N simultaneous voices):")
    print(f"  {'voices':>6}  {'ticks':>20}  bar")
    max_count = max(hist.values()) if hist else 1
    for v in sorted(hist.keys()):
        bar_len = int(40 * hist[v] / max_count)
        print(f"  {v:>6}  {fmt_ticks(hist[v], total)}  {'#' * bar_len}")
    print(f"  total covered: {total} ticks")
    print()

    # 3. Pairwise overlap (top entries)
    overlap = pairwise_overlap(timeline, set(channels))
    if overlap:
        print("Top-10 pairwise channel overlap (both sounding at once):")
        print(f"  {'pair':>10}  {'overlap':>20}")
        for (i, j), tk in sorted(overlap.items(), key=lambda x: -x[1])[:10]:
            print(f"  ch{i}-ch{j:<2}  {fmt_ticks(tk, total_song)}")
        print()

    # 4. Best subsets at a given budget
    if len(channels) > args.keep:
        print(f"Subset analysis: keep {args.keep} of {len(channels)} channels.")
        print("  notes_dropped = note_ons we lose by dropping the other channels")
        print("  ticks_dropped = tick-time when any dropped channel was sounding")
        print("  over_budget   = ticks where KEPT channels alone exceed the budget")
        print()
        rows = []
        for subset in combinations(channels, args.keep):
            kept = set(subset)
            m = subset_metrics(timeline, kept)
            kept_notes = sum(per_ch_notes.get(c, 0) for c in kept)
            rows.append((subset, kept_notes, m))
        rows.sort(key=lambda r: -r[1])
        print(f"  Top {args.top} subsets ranked by notes-kept:")
        print(f"  {'subset':>20}  {'notes_kept':>10}  {'notes_dropped':>13}  "
              f"{'ticks_dropped':>13}  {'over_budget':>11}")
        for subset, kept_notes, m in rows[:args.top]:
            sset = "{" + ",".join(f"ch{c}" for c in subset) + "}"
            print(f"  {sset:>20}  {kept_notes:>10}  {m['notes_dropped']:>13}  "
                  f"{m['ticks_dropped']:>13}  {m['ticks_over_budget']:>11}")
        print()
        # Show the absolute worst too — sometimes informative
        print(f"  Worst {min(3, len(rows))} subsets (most notes lost):")
        for subset, kept_notes, m in rows[-3:]:
            sset = "{" + ",".join(f"ch{c}" for c in subset) + "}"
            print(f"  {sset:>20}  {kept_notes:>10}  {m['notes_dropped']:>13}  "
                  f"{m['ticks_dropped']:>13}  {m['ticks_over_budget']:>11}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
