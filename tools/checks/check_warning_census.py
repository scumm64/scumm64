#!/usr/bin/env python3
"""Converter warning census gate (plan_loom_ega_v3.md M2.13).

Every diagnostic the converter prints while converting a game (global
scripts + every room) must belong to a bucket in the game's checked-in
allowlist, data/<game>/warning_census.json, which gives each bucket a
reason and the milestone that retires it.  The gate fails when:

  * a diagnostic line matches no bucket          (a NEW kind of loss), or
  * a bucket's count or its set of sites changes (a known loss spread, or
    shrank — ratchet the allowlist down in the same commit that fixed it).

A "diagnostic" is any line containing WARNING / Warning: / DROPPED.  Its
site is the room ("=== Room NNN ===" header from the recipe) or, for the
global-script log, the global script the line belongs to (build_global_
scripts prints "  SC_NNN: <n> bytes" AFTER that script's diagnostics).

Usage:
    python3 tools/checks/check_warning_census.py --game loom-ega LOG [LOG ...]
    python3 tools/checks/check_warning_census.py --game loom-ega --propose LOG ...
        (print the observed buckets as JSON — for review, never auto-write)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402

DIAG_RE = re.compile(r'\bWARNING\b|\bWarning:|\bDROPPED\b')
ROOM_RE = re.compile(r'^=== Room (\d+)')
GSCRIPT_RE = re.compile(r'^\s+(SC_\d+): \d+ bytes')


def collect(logs):
    """[(site, line)] for every diagnostic line in the logs."""
    out = []
    for log in logs:
        site, pending = None, []
        for raw in Path(log).read_text(errors='replace').splitlines():
            m = ROOM_RE.match(raw)
            if m:
                site = f"room {int(m.group(1))}"
                continue
            m = GSCRIPT_RE.match(raw)
            if m:
                out.extend((m.group(1), ln) for ln in pending)
                pending = []
                continue
            if DIAG_RE.search(raw):
                line = raw.strip()
                if site is None:
                    pending.append(line)        # global log: site comes after
                else:
                    out.append((site, line))
        out.extend(('global (unattributed)', ln) for ln in pending)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--game', required=True)
    ap.add_argument('--propose', action='store_true',
                    help='print observed counts/sites per bucket as JSON')
    ap.add_argument('logs', nargs='+')
    args = ap.parse_args()

    path = GamePaths(args.game).base / 'warning_census.json'
    census = json.loads(path.read_text())
    buckets = census['buckets']
    pats = [(b['id'], re.compile(b['match'])) for b in buckets]

    seen = defaultdict(list)
    unknown = []
    for site, line in collect(args.logs):
        for bid, rx in pats:
            if rx.search(line):
                seen[bid].append(site)
                break
        else:
            unknown.append((site, line))

    if args.propose:
        print(json.dumps({b: {'count': len(s), 'sites': sorted(set(s))}
                          for b, s in sorted(seen.items())}, indent=1))
        if unknown:
            print(f"\n{len(unknown)} unmatched lines:")
            for site, line in unknown:
                print(f"  [{site}] {line}")
        return 0

    errors = []
    for site, line in unknown:
        errors.append(f"NEW diagnostic (no bucket) [{site}]: {line}")
    # A bucket may hold other numbers for another input (a translation whose
    # longer text truncates more messages): "by_input": {id: {count, sites}}.
    input_id = GamePaths(args.game).input_id()
    for b in buckets:
        b = {**b, **b.get('by_input', {}).get(input_id or '', {})}
        got = seen.get(b['id'], [])
        if len(got) != b['count']:
            errors.append(f"bucket {b['id']}: count {len(got)} != allowed "
                          f"{b['count']} ({b['milestone']})")
        new_sites = sorted(set(got) - set(b['sites']))
        gone_sites = sorted(set(b['sites']) - set(got))
        if new_sites:
            errors.append(f"bucket {b['id']}: NEW sites {new_sites}")
        if gone_sites:
            errors.append(f"bucket {b['id']}: sites no longer warn "
                          f"{gone_sites} — ratchet the allowlist down")
    total = sum(len(v) for v in seen.values()) + len(unknown)
    if errors:
        print(f"warning census ({args.game}): FAIL — {len(errors)} problem(s) "
              f"in {total} diagnostics vs {path}", file=sys.stderr)
        for e in errors:
            print(f"  {e}", file=sys.stderr)
        return 1
    print(f"warning census ({args.game}): OK — {total} diagnostics in "
          f"{len(buckets)} allowlisted buckets")
    return 0


if __name__ == '__main__':
    sys.exit(main())
