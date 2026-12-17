#!/usr/bin/env python3
"""Is the VM dispatch chain safe to REORDER?

    tools/perf/vm_dispatch_overlap.py            # report
    tools/perf/vm_dispatch_overlap.py --sets     # + each arm's matched opcodes

`vm_step_impl` picks a handler with a linear `if / else if` chain on
CACHED_OP, so an arm's predicate is only ever evaluated for opcodes that every
EARLIER arm rejected.  Reordering the chain by measured frequency
(docs/plans/plan_perf_backlog.md §2.1) is therefore only sound where no two arms can
match the same opcode value: an arm whose set overlaps an earlier one is
relying on chain position for its meaning, and moving it changes behaviour
SILENTLY - the wrong handler runs for that opcode.

This evaluates every arm's condition over all 256 opcode values and reports:
  * overlapping pairs, which pin a relative order;
  * opcode values no arm claims (the final `else`);
  * arms that claim nothing (dead code).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, re, sys

REPO = str(ROOT)
SRC = os.path.join(REPO, 'src', 'vm', 'vm_rom.c')


def opcode_consts():
    """OP_* / *_BASE #defines that are byte constants."""
    out = {}
    pat = re.compile(r'^#define\s+(\w+)\s+(0x[0-9A-Fa-f]+|\d+)\b')
    # the opcode numbers live in vm_rom.c; the *_BASE / ACTOROPS_* companions
    # are in romcall.h, and an unresolved one silently makes an arm look
    # unanalysable rather than wrong - so read both.
    for path in (SRC, os.path.join(REPO, 'src', 'rom', 'romcall.h')):
        with open(path) as f:
            for line in f:
                m = pat.match(line)
                if m:
                    v = int(m.group(2), 0)
                    if v <= 0xFF:
                        out.setdefault(m.group(1), v)
    return out


def arms():
    """[(line, raw condition)] for every top-level arm of the chain."""
    lines = open(SRC).read().splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith('void vm_step_impl'))
    out = []
    for i in range(start, len(lines)):
        l = lines[i]
        if re.match(r'^    if \(', l) and out:
            break          # the chain is over; this is a following statement
        if re.match(r'^    (else )?if \(', l):
            cond, j = l, i
            while cond.count('(') > cond.count(')'):
                j += 1
                cond += ' ' + lines[j].strip()
            cond = cond[cond.index('(') + 1:cond.rindex(')')]
            out.append((i + 1, ' '.join(cond.split())))
        elif l.startswith('}') and out:
            break
    return out


def matched(cond, consts):
    """The set of opcode values for which `cond` is true, or None if the
    condition is not a pure function of CACHED_OP."""
    if 'CACHED_OP' not in cond:
        return None
    expr = cond
    for name, val in sorted(consts.items(), key=lambda kv: -len(kv[0])):
        expr = re.sub(r'\b%s\b' % re.escape(name), str(val), expr)
    expr = expr.replace('CACHED_OP', 'op')
    expr = re.sub(r'&&', ' and ', expr)
    expr = re.sub(r'\|\|', ' or ', expr)
    expr = re.sub(r'!=', ' __NE__ ', expr)
    expr = re.sub(r'==', ' __EQ__ ', expr)
    expr = expr.replace('__NE__', '!=').replace('__EQ__', '==')
    # every remaining identifier must be `op`; hex literals are not
    # identifiers, so strip them before looking
    stripped = re.sub(r'\b0[xX][0-9a-fA-F]+\b', '0', expr)
    if set(re.findall(r'[A-Za-z_]\w*', stripped)) - {'op', 'and', 'or', 'not'}:
        return None                      # an identifier we did not resolve
    got = set()
    for op in range(256):
        try:
            if eval(expr, {'__builtins__': {}}, {'op': op}):
                got.add(op)
        except Exception:
            return None
    return got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sets', action='store_true')
    a = ap.parse_args()

    consts = opcode_consts()
    rows, unparsed = [], []
    for line, cond in arms():
        s = matched(cond, consts)
        if s is None:
            unparsed.append((line, cond))
        else:
            rows.append((line, cond, s))

    print(f'{len(rows)} arms resolved, {len(unparsed)} not a pure function '
          f'of CACHED_OP')
    for line, cond in unparsed:
        print(f'  NOT PURE  vm_rom.c:{line}  {cond[:90]}')

    if a.sets:
        print()
        for line, cond, s in rows:
            vals = ','.join(f'${v:02x}' for v in sorted(s)[:12])
            print(f'  vm_rom.c:{line:<5} {len(s):>3} '
                  f'{vals}{" ..." if len(s) > 12 else ""}   {cond[:60]}')

    print()
    bad = 0
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            both = rows[i][2] & rows[j][2]
            if both:
                bad += 1
                print(f'  OVERLAP {",".join(f"${v:02x}" for v in sorted(both))}'
                      f'  vm_rom.c:{rows[i][0]} before vm_rom.c:{rows[j][0]}')
                print(f'          earlier: {rows[i][1][:78]}')
                print(f'          later:   {rows[j][1][:78]}')
    dead = [r for r in rows if not r[2]]
    for line, cond, _s in dead:
        print(f'  DEAD ARM  vm_rom.c:{line}  matches no opcode: {cond[:70]}')

    claimed = set()
    for _l, _c, s in rows:
        claimed |= s
    print()
    print(f'{len(claimed)}/256 opcode values are claimed; '
          f'{256 - len(claimed)} fall through to the final else')
    if bad == 0 and not unparsed:
        print('NO OVERLAPS - the chain may be reordered freely.')
    else:
        print(f'{bad} overlapping pair(s): those relative orders are LOAD '
              f'BEARING and must be preserved.')
    # Overlaps are a CONSTRAINT, not a failure: they say which relative
    # orders a reorder must keep.  An arm we could not analyse IS a failure -
    # it means this gate no longer covers the chain.
    return 1 if unparsed else 0


if __name__ == '__main__':
    sys.exit(main())
