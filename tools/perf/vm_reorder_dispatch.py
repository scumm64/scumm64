#!/usr/bin/env python3
"""Reorder vm_step_impl's dispatch chain by measured opcode frequency.

    tools/perf/vm_opcode_prof.py --seconds 30 --json /tmp/freq.json
    tools/perf/vm_reorder_dispatch.py --freq /tmp/freq.json --plan
    tools/perf/vm_reorder_dispatch.py --freq /tmp/freq.json --write

The chain is a linear `if / else if` on CACHED_OP, so an arm's POSITION is
its dispatch cost: every arm ahead of it costs ~9 cycles (lda/cmp/branch)
before its handler runs.  docs/plans/plan_perf_backlog.md §2.1.

Doing this by hand across 118 arms and 3,100 lines is how a handler quietly
ends up attached to the wrong condition, so the transform is mechanical:
arms are whole line ranges delimited by the `    else if (` lines, they are
permuted, and the first one is re-spelled `if` / the rest `else if`.
Nothing inside an arm is touched.

TWO INVARIANTS, both checked on every run:

  * ROUND TRIP - reordering by the identity permutation must reproduce the
    file byte for byte.  If it does not, the arm ranges are wrong and no
    output is written.
  * OVERLAP - two arms that can match the same opcode value are order
    dependent, because the later one is only ever reached for values the
    earlier one rejected.  tools/perf/vm_dispatch_overlap.py finds them; this
    re-derives them and REFUSES to emit an order that breaks one.

A comment block sitting between two arms belongs to the range of the arm it
FOLLOWS, so it travels with that arm.  That is intentional - a trailing
comment nearly always documents the arm above it - but a banner introducing
the NEXT arm will end up in the wrong place, so read the diff.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, json, os, re, sys

REPO = str(ROOT)
sys.path.insert(0, os.path.join(REPO, 'tools'))
from vm_dispatch_overlap import opcode_consts, matched          # noqa: E402

SRC = os.path.join(REPO, 'src', 'vm', 'vm_rom.c')

# Opcodes whose measured frequency is CAMERA- AND ROOM-dependent: the cursor
# script polls them every frame while the pointer is over an object, so a
# sample taken with a still pointer reads them as cold when they are not.
# They were hoisted to the chain head in the 2026-07-07 investigation for
# exactly that reason.  Keep them near the front whatever one sample says;
# the insurance costs ~8 cycles per opcode out of ~160.
# The VARIABLE forms matter as much as the literal ones and are easy to
# forget: the cursor script issues findObject with a var operand, so
# OP_FINDOBJ_V is the hot one, and the first pass at this floored only
# OP_FINDOBJ and left OP_FINDOBJ_V at chain position 96 — 864 cycles per
# execution, the single largest burn in a live play profile.
QUERY_FLOOR = ['OP_FINDOBJ_V',
               'OP_GETOWN', 'OP_GETOWN_VAR',
               'OP_GETSTATE', 'OP_GETSTATE_VAR',
               'OP_SETSTATE', 'OP_SETSTATE_VAR',
               'OP_IS_SCRIPT_RUNNING', 'OP_IS_SCRIPT_RUNNING_V',
               'OP_CLASSOFIS', 'OP_ACTORFROMPOS_V']
QUERY_FLOOR_POS = 20


def split_arms(text):
    """-> (head, [(cond, body_lines)], tail).

    An arm runs from its own `if (`/`else if (` line to the line before the
    next one; the final `else {` ends the chain.
    """
    lines = text.splitlines(keepends=True)
    start = next(i for i, l in enumerate(lines)
                 if l.startswith('void vm_step_impl'))
    idx = []
    end = None
    for i in range(start, len(lines)):
        if re.match(r'^    (else )?if \(', lines[i]):
            if idx and not lines[i].startswith('    else if ('):
                end = i           # a plain `if` after the chain ends it
                break
            idx.append(i)
        elif re.match(r'^    else \{', lines[i]) and idx:
            end = i
            break
    if end is None:
        sys.exit('could not find the end of the dispatch chain')
    arms = []
    for k, i in enumerate(idx):
        j = idx[k + 1] if k + 1 < len(idx) else end
        arms.append((lines[i], lines[i:j]))
    return ''.join(lines[:idx[0]]), arms, ''.join(lines[end:])


def render(head, arms, tail, order):
    out = [head]
    for n, k in enumerate(order):
        body = list(arms[k][1])
        first = body[0]
        if n == 0:
            body[0] = re.sub(r'^    else if \(', '    if (', first)
        else:
            body[0] = re.sub(r'^    if \(', '    else if (', first)
        out.append(''.join(body))
    out.append(tail)
    return ''.join(out)


def cond_of(arm_line):
    c = arm_line[arm_line.index('(') + 1:]
    return c.rstrip()


def full_cond(body):
    """The whole condition, which may span lines."""
    c = body[0]
    c = c[c.index('(') + 1:]
    k = 1
    while c.count('(') + 1 <= c.count(')') is False and False:
        break
    depth = 1 + c.count('(') - c.count(')')
    while depth > 0 and k < len(body):
        c += ' ' + body[k].strip()
        depth = 1 + c.count('(') - c.count(')')
        k += 1
    return ' '.join(c[:c.rindex(')')].split())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--freq', action='append', required=True,
                    help='a --json file from vm_opcode_prof.py; repeat to '
                         'pool several samples')
    ap.add_argument('--plan', action='store_true')
    ap.add_argument('--write', action='store_true')
    a = ap.parse_args()

    text = open(SRC).read()
    head, arms, tail = split_arms(text)
    n = len(arms)

    # INVARIANT 1: the identity permutation must be a no-op.
    if render(head, arms, tail, list(range(n))) != text:
        sys.exit('round-trip FAILED: the arm ranges do not reproduce the '
                 'file, so the parse is wrong.  Nothing written.')

    consts = opcode_consts()
    sets = [matched(full_cond(b), consts) for _c, b in arms]
    bad = [i for i, s in enumerate(sets) if s is None]
    if bad:
        for i in bad:
            print(f'  unanalysable arm: {full_cond(arms[i][1])[:90]}')
        sys.exit('cannot prove those arms safe to move.  Nothing written.')

    # INVARIANT 2: order-dependent pairs, re-derived here.
    pins = [(i, j) for i in range(n) for j in range(i + 1, n)
            if sets[i] & sets[j]]

    # hits per arm, pooled over the samples, matched by OPCODE VALUE rather
    # than by position: the compiled chain merges some source arms and drops
    # body-internal re-tests, so positions do not line up 1:1.
    hits = [0] * n
    pooled = 0
    for path in a.freq:
        d = json.load(open(path))
        pooled += d['total']
        for arm in d['arms']:
            v = first_value(arm['label'], consts)
            if v is None:
                continue
            for i, s in enumerate(sets):
                if v in s:
                    hits[i] += arm['hits']
                    break

    order = sorted(range(n), key=lambda i: (-hits[i], i))

    # the query floor
    names = {i: full_cond(arms[i][1]) for i in range(n)}
    for want in reversed(QUERY_FLOOR):   # insert-at-N reverses, so undo it
        i = next((k for k in range(n)
                  if re.search(r'CACHED_OP == %s\b' % want, names[k])), None)
        if i is None or order.index(i) < QUERY_FLOOR_POS:
            continue
        order.remove(i)
        order.insert(min(QUERY_FLOOR_POS, len(order)), i)

    # enforce the pins: move the earlier arm to just before the later one
    for _ in range(len(pins) + 1):
        moved = False
        for i, j in pins:
            if order.index(i) > order.index(j):
                order.remove(i)
                order.insert(order.index(j), i)
                moved = True
        if not moved:
            break
    for i, j in pins:
        if order.index(i) > order.index(j):
            sys.exit('could not satisfy the overlap pins.  Nothing written.')

    if a.plan:
        print(f'{n} arms, {pooled:,} opcodes pooled from {len(a.freq)} '
              f'sample(s), {len(pins)} order pin(s)')
        old = {k: k for k in range(n)}
        print(f'{"new":>4} {"old":>4} {"hits":>9}  arm')
        for newpos, k in enumerate(order):
            if newpos > 34 and hits[k] == 0:
                continue
            print(f'{newpos:>4} {old[k]:>4} {hits[k]:>9,}  '
                  f'{full_cond(arms[k][1])[:74]}')
        before = sum(hits[k] * k * 9 for k in range(n))
        after = sum(hits[k] * p * 9 for p, k in enumerate(order))
        print()
        print(f'failed-compare cycles over the pooled sample: '
              f'{before:,} -> {after:,}  ({100.0*(before-after)/max(1,before):.1f}% less)')
        if pooled:
            print(f'per opcode: {before/pooled:.0f} -> {after/pooled:.0f} cyc')

    if a.write:
        open(SRC, 'w').write(render(head, arms, tail, order))
        print(f'rewrote {SRC}')


def first_value(labelstr, consts):
    """A representative opcode value for a profiler arm label."""
    m = re.match(r'\(op&\$([0-9a-f]{2})\)==\$([0-9a-f]{2})', labelstr)
    if m:
        mask, want = int(m.group(1), 16), int(m.group(2), 16)
        for op in range(256):
            if op & mask == want:
                return op
        return None
    tok = labelstr.split('|')[0]
    if tok.startswith('$'):
        return int(tok[1:], 16)
    return consts.get(tok)


if __name__ == '__main__':
    main()
