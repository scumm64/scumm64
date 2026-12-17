#!/usr/bin/env python3
"""
Name-aware diff between ScummVM and MI64 opcode trace JSONL streams.

Both sides emit JSONL with {seq, room, slot, script, pc, op, name, ...}.
This tool normalizes opcode names (strips o4_/o5_ prefix, lowercases, drops
underscores, applies an alias map), splits each trace into per-(slot,script)
runs, pairs the Nth run of script X on side A with the Nth run on side B,
and reports the first divergence per pair using difflib alignment.

PC and `bytes` are not compared — the converter renumbers opcodes and rewrites
script layouts, so those will never match. The signal is the opcode-name
sequence per script run.

Usage:
  diff_opcode_trace.py SCUMMVM.jsonl SCUMM64.jsonl
  diff_opcode_trace.py SCUMMVM.jsonl SCUMM64.jsonl --script 203
  diff_opcode_trace.py SCUMMVM.jsonl SCUMM64.jsonl --all
  diff_opcode_trace.py SCUMMVM.jsonl SCUMM64.jsonl --ignore breakhere

Follow-up: when tools/emulator/trace_opcodes.py learns to emit a "vars" field
matching the ScummVM tracer, add a --vars mode that diffs var writes per
matched run. That's usually a more precise bug locator than opcode flow.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import sys
from collections import defaultdict
from difflib import SequenceMatcher

VERSION_PREFIX_RE = re.compile(r'^o[3-8]_')

# Built-in alias groups: opcodes SCUMM64 collapsed or renamed relative to v4/v5.
# Each group is a set of names (already normalized: lowercase, no underscores,
# no o[N]_ prefix) that should compare equal. Extend at runtime with
# --alias-map FILE (JSON: [["a","b","c"], ...]).
#
# Conservative on purpose — better to flag a false-positive divergence and
# add an alias than to silently mask a real bug behind too-loose matching.
DEFAULT_ALIAS_GROUPS = [
    # SCUMM64 collapses loadRoom + loadRoomWithEgo into OP_LDROOM
    # (sentinel obj_id 0xFFFE in the operand signals "with ego").
    {'loadroom', 'loadroomwithego'},
    # SCUMM64 OP_WALKTO_BASE with bit-encoded operands covers the family.
    {'walkactorto', 'walkactortoactor', 'walkactortoobject', 'walkto'},
    # SCUMM64 OP_PUTACTINROOM with var-room variants.
    {'putactor', 'putactoratobject', 'putactorinroom', 'putactinroom'},
    # ifClassOfIs renumbered + renamed.
    {'ifclassofis', 'classofis'},
]


def build_alias_canon(groups):
    canon = {}
    for g in groups:
        c = min(g)
        for n in g:
            canon[n] = c
    return canon


def normalize(name, canon):
    if not name:
        return '<empty>'
    n = VERSION_PREFIX_RE.sub('', name).lower().replace('_', '')
    return canon.get(n, n)


def load_trace(path, canon):
    events = []
    with open(path) as f:
        for lineno, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError as e:
                print(f"warn: {path}:{lineno}: skipping malformed line: {e}",
                      file=sys.stderr)
                continue
            ev['_norm'] = normalize(ev.get('name', ''), canon)
            events.append(ev)
    return events


def extract_runs(events):
    """Walk events in seq order, grouping consecutive ops on the same (slot,
    script) into a single run. A new run starts when a slot's script changes
    or when a slot first appears."""
    runs = []
    open_per_slot = {}  # slot -> index into runs
    for ev in events:
        slot, script = ev['slot'], ev['script']
        cur = open_per_slot.get(slot)
        if cur is not None and runs[cur]['script'] == script:
            runs[cur]['ops'].append(ev['_norm'])
            runs[cur]['events'].append(ev)
        else:
            runs.append({
                'script': script,
                'slot': slot,
                'start_seq': ev['seq'],
                'ops': [ev['_norm']],
                'events': [ev],
            })
            open_per_slot[slot] = len(runs) - 1
    return runs


def pair_runs(runs_a, runs_b):
    """Pair the Nth run of script X on side A with the Nth run on side B."""
    by_script_a = defaultdict(list)
    by_script_b = defaultdict(list)
    for r in runs_a:
        by_script_a[r['script']].append(r)
    for r in runs_b:
        by_script_b[r['script']].append(r)
    pairs = []
    a_only, b_only = [], []
    for sid in sorted(set(by_script_a) | set(by_script_b)):
        la, lb = by_script_a[sid], by_script_b[sid]
        n = min(len(la), len(lb))
        for i in range(n):
            pairs.append((sid, i, la[i], lb[i]))
        for r in la[n:]:
            a_only.append((sid, r))
        for r in lb[n:]:
            b_only.append((sid, r))
    return pairs, a_only, b_only


def diff_run(ra, rb):
    return SequenceMatcher(a=ra['ops'], b=rb['ops'],
                           autojunk=False).get_opcodes()


def first_nonequal(opcodes):
    for idx, (tag, *_) in enumerate(opcodes):
        if tag != 'equal':
            return idx
    return None


class Pal:
    def __init__(self, enable):
        self.RED = '\033[91m' if enable else ''
        self.GRN = '\033[92m' if enable else ''
        self.YEL = '\033[93m' if enable else ''
        self.DIM = '\033[2m' if enable else ''
        self.RST = '\033[0m' if enable else ''


def fmt_ev(name, ev):
    return f"{name:<24} (seq={ev['seq']}, pc=${ev.get('pc', 0):04X})"


def render_summary(pairs, p):
    print(f"\n{'script':>7} {'inst':>4} {'A_ops':>6} {'B_ops':>6}  status")
    print('-' * 70)
    matched = mismatched = 0
    for sid, inst, ra, rb in pairs:
        ops = diff_run(ra, rb)
        idx = first_nonequal(ops)
        if idx is None and len(ra['ops']) == len(rb['ops']):
            status = f"{p.GRN}MATCH{p.RST}"
            matched += 1
        elif idx is None:
            status = f"{p.YEL}MATCH (length differs){p.RST}"
            matched += 1
        else:
            tag, i1, i2, j1, j2 = ops[idx]
            a_op = ra['ops'][i1] if i1 < len(ra['ops']) else '<end>'
            b_op = rb['ops'][j1] if j1 < len(rb['ops']) else '<end>'
            status = f"{p.RED}{tag:>7}{p.RST} A[{i1}]={a_op} vs B[{j1}]={b_op}"
            mismatched += 1
        print(f"{sid:>7} {inst:>4} {len(ra['ops']):>6} {len(rb['ops']):>6}  {status}")
    print()
    print(f"{p.GRN}{matched} matched{p.RST}, {p.RED}{mismatched} mismatched{p.RST}")


def render_detail(sid, inst, ra, rb, context, p):
    print(f"\n=== Script {sid} instance {inst} ===")
    print(f"  A: slot {ra['slot']}  start seq {ra['start_seq']}  {len(ra['ops'])} ops")
    print(f"  B: slot {rb['slot']}  start seq {rb['start_seq']}  {len(rb['ops'])} ops")

    ops = diff_run(ra, rb)
    idx = first_nonequal(ops)
    if idx is None:
        if len(ra['ops']) == len(rb['ops']):
            print(f"  {p.GRN}fully matched{p.RST}")
        else:
            print(f"  {p.YEL}matched but length differs{p.RST}")
        return

    # Leading context: tail of the equal region just before the divergence
    if idx > 0:
        tag, i1, i2, j1, j2 = ops[idx - 1]
        assert tag == 'equal'
        start = max(i1, i2 - context)
        for k in range(start, i2):
            ev_a = ra['events'][k]
            ev_b = rb['events'][j1 + (k - i1)]
            name = ra['ops'][k]
            print(f"  {p.DIM}={p.RST} A[{k:4}] {fmt_ev(name, ev_a)}   "
                  f"B[{j1+(k-i1):4}] {fmt_ev(name, ev_b)}")

    # Divergent region
    tag, i1, i2, j1, j2 = ops[idx]
    if tag in ('replace', 'delete'):
        for k in range(i1, i2):
            ev = ra['events'][k]
            print(f"  {p.RED}-{p.RST} A[{k:4}] {fmt_ev(ra['ops'][k], ev)}")
    if tag in ('replace', 'insert'):
        for k in range(j1, j2):
            ev = rb['events'][k]
            print(f"  {p.RED}+{p.RST} B[{k:4}] {fmt_ev(rb['ops'][k], ev)}")

    # Trailing context: head of the next equal region (if any) so you can see
    # whether the streams resynchronized
    if idx + 1 < len(ops):
        tag, i1, i2, j1, j2 = ops[idx + 1]
        if tag == 'equal':
            end = min(i2, i1 + context)
            for k in range(i1, end):
                ev_a = ra['events'][k]
                ev_b = rb['events'][j1 + (k - i1)]
                name = ra['ops'][k]
                print(f"  {p.DIM}={p.RST} A[{k:4}] {fmt_ev(name, ev_a)}   "
                      f"B[{j1+(k-i1):4}] {fmt_ev(name, ev_b)}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('trace_a', help='Reference trace (typically ScummVM)')
    ap.add_argument('trace_b', help='Trace under test (typically SCUMM64 cart)')
    ap.add_argument('--script', type=int, action='append', metavar='ID',
                    help='Show full diff for this script id (repeatable)')
    ap.add_argument('--all', action='store_true',
                    help='Show full diff for every mismatched script')
    ap.add_argument('--ignore', metavar='NORM_NAME', action='append', default=[],
                    help='Drop opcodes with this normalized name from both '
                         'sides before diffing (repeatable). Examples: '
                         'breakhere, yield, delay')
    ap.add_argument('--alias-map', metavar='FILE',
                    help='Extra alias groups as JSON: [["a","b"], ...]. '
                         'Names are normalized before being added.')
    ap.add_argument('--context', type=int, default=5,
                    help='Equal-op lines before/after divergence (default: 5)')
    ap.add_argument('--no-color', action='store_true')
    args = ap.parse_args()

    p = Pal(not args.no_color and sys.stdout.isatty())

    groups = [set(g) for g in DEFAULT_ALIAS_GROUPS]
    if args.alias_map:
        with open(args.alias_map) as f:
            extra = json.load(f)
        for g in extra:
            groups.append({n.lower().replace('_', '') for n in g})
    canon = build_alias_canon(groups)
    ignore = set(args.ignore)

    events_a = load_trace(args.trace_a, canon)
    events_b = load_trace(args.trace_b, canon)
    if ignore:
        events_a = [e for e in events_a if e['_norm'] not in ignore]
        events_b = [e for e in events_b if e['_norm'] not in ignore]

    runs_a = extract_runs(events_a)
    runs_b = extract_runs(events_b)
    pairs, a_only, b_only = pair_runs(runs_a, runs_b)

    print(f"A: {args.trace_a}  ({len(events_a)} ops, {len(runs_a)} runs)")
    print(f"B: {args.trace_b}  ({len(events_b)} ops, {len(runs_b)} runs)")

    if a_only:
        print(f"\n{p.YEL}Runs only in A:{p.RST}")
        for sid, r in a_only:
            print(f"  script {sid} slot {r['slot']} "
                  f"start seq {r['start_seq']} ({len(r['ops'])} ops)")
    if b_only:
        print(f"\n{p.YEL}Runs only in B:{p.RST}")
        for sid, r in b_only:
            print(f"  script {sid} slot {r['slot']} "
                  f"start seq {r['start_seq']} ({len(r['ops'])} ops)")

    render_summary(pairs, p)

    if args.all:
        targets = pairs
    elif args.script:
        wanted = set(args.script)
        targets = [t for t in pairs if t[0] in wanted]
    else:
        targets = []

    for sid, inst, ra, rb in targets:
        render_detail(sid, inst, ra, rb, args.context, p)


if __name__ == '__main__':
    main()
