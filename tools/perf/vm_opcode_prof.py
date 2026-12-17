#!/usr/bin/env python3
"""Exact opcode-frequency census for the VM's linear dispatch chain.

    tools/perf/vm_opcode_prof.py --seconds 20 [--port 6511]
    tools/perf/vm_opcode_prof.py --static            # chain layout only, no VICE

Answers docs/plans/plan_perf_backlog.md §2.1 — "which opcodes actually run, and what
does their position in the if/else chain cost?" — with NO instrumentation in
the build.

HOW IT WORKS
------------
`vm_step_impl` dispatches with a linear `if (CACHED_OP == ...)` chain, which
cc65 lowers to a run of `lda $CFE9 / cmp #imm / bne next_arm` (8-9 cycles per
arm that misses).  VICE's profiler counts every instruction execution, so the
execution count at arm N's `cmp` IS the number of opcodes that got that far.
The difference between consecutive `cmp` sites is therefore the exact hit count
of the opcode tested at the earlier site.  No sampling, no statistics.

The chain is walked through its own BRANCHES (bne -> next arm, beq -> body, so
the next site is the fall-through), never by linear disassembly: cc65 emits
jump tables inside the handler bodies and a linear walk desyncs on them.

TRAPS (each has produced a wrong or empty answer before — see
docs/plans/plan_perf_backlog.md §4):
  * `prof disass` stalls for seconds mid-dump.  Read until the socket goes
    QUIET, not until the first gap, or you parse the header alone.
  * VICE decodes its disassembly from memory AS CURRENTLY BANKED, so Bank-17
    mnemonics are garbage.  Opcodes come from src/vm_rom.bin; only the counts
    come from the profiler.
  * Camera position and the running-script population both move these numbers.
    Record ego x / scx / slot population beside any figure.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse, os, re, socket, sys, time

REPO = str(ROOT)
ROM_BASE = 0x8000
CACHED_OP = 0xCFE9

ROW = re.compile(r'^\s*([\d,]+)\s+([\d.]+)%\s+([\d,]+)\s+([\d.]+)'
                 r'(?:\s+[\d.]+%)?\s+\*?\s*\.?\w?:?([0-9a-f]{4})\s')
ENTERED = re.compile(r'Entered\s+([\d,]+)\s+time')
TOTCYC  = re.compile(r'Total\s+([\d,]+)\s+cycles')
SELFCYC = re.compile(r'Self\s+([\d,]+)\s+cycles')


def sym(name, lbl='vm_rom.lbl'):
    with open(os.path.join(REPO, 'src', lbl)) as f:
        for line in f:
            t = line.split()
            if len(t) == 3 and t[2].lstrip('.') == name:
                return int(t[1], 16)
    sys.exit(f'symbol {name} not found in {lbl}')


def next_sym_after(addr, lbl='vm_rom.lbl'):
    syms = []
    with open(os.path.join(REPO, 'src', lbl)) as f:
        for line in f:
            t = line.split()
            if len(t) == 3 and t[0] == 'al' \
                    and not t[2].lstrip('.').startswith('__'):
                syms.append(int(t[1], 16))
    later = sorted(a for a in syms if a > addr)
    return later[0] if later else ROM_BASE + 0x4000


def scan_clusters(rom, start, end):
    """Every `lda $CFE9 [/ and #m] / cmp #i ...` cluster in [start, end).

    -> [(addr, [(mask, imm), ...])] in ADDRESS order.  A cluster gathers the
    run of compares that follow, so `||` groups and cc65's masked set-tests
    (`and #$1F / cmp #$1E` == "one of 0x1E,0x3E,...") stay together as the one
    arm they are in the source.

    This is a SUPERSET of the dispatch chain: a handler body that re-tests
    CACHED_OP (OP_DRAW_OBJECT_V does) lands here too.  The profiler's counts
    sieve those out later — see pick_chain.
    """
    def b(a):
        return rom[a - ROM_BASE]

    out, a, pending = [], start, []
    while a < end - 6:
        is_head = (b(a) == 0xAD and b(a + 1) == (CACHED_OP & 0xFF)
                   and b(a + 2) == (CACHED_OP >> 8))
        if not is_head and a not in pending:
            a += 1
            continue
        head, p, tests, mask = a, a + (3 if is_head else 0), [], None
        # `lda $CFE9 / bne` with no compare at all is the `== 0` arm: cc65
        # tests the zero flag the load already set.  OP_NOP is arm 0 and it
        # would otherwise be invisible.
        if is_head and b(p) in (0xD0, 0xF0):
            out.append((head, [(None, 0x00)]))
            pending.append(p + 2 + ((b(p + 1) ^ 0x80) - 0x80)
                           if b(p) == 0xF0 else p + 2)
            a = p + 2
            continue
        last_target = None
        while p < end - 2:
            if b(p) == 0xAD and b(p + 1) == (CACHED_OP & 0xFF) \
                    and b(p + 2) == (CACHED_OP >> 8):
                p += 3                      # cc65 reloads between alternates
                mask = None
                continue
            if b(p) == 0x29:                # and #mask -> set membership
                mask = b(p + 1)
                p += 2
                continue
            if b(p) == 0xC9:                # cmp #imm
                tests.append((mask, b(p + 1)))
                p += 2
                if b(p) in (0xD0, 0xF0):    # bne / beq
                    last_target = p + 2 + ((b(p + 1) ^ 0x80) - 0x80)
                    p += 2
                continue
            break
        if tests:
            out.append((head, tests))
            # The next arm may reuse the accumulator and so start with a bare
            # `cmp #imm` - no `lda $CFE9` to find it by.  OP_YIELD does, and it
            # is one of the hottest opcodes in the game.
            if last_target is not None and last_target > p \
                    and last_target < end and b(last_target) == 0xC9:
                pending.append(last_target)
        a = max(p, a + 1)
        pending = [t for t in pending if t >= a]
    return out


def pick_chain(clusters, count_at):
    """Keep the clusters that form the dispatch chain itself.

    scan_clusters returns a SUPERSET.  Two kinds of cluster are not chain arms
    and both look identical statically:

      * a handler body that re-tests CACHED_OP (OP_DRAW_OBJECT_V does);
      * the EXCLUSION compares of a masked set-test arm - `(op & 0x1F) == 0x13
        && op != OP_PICKUP && ...` compiles to compares that run only when the
        mask already matched, so their counts are tiny.

    Reach is non-increasing along a linear chain, and every arm is reached at
    least as often as the one after it, so the chain is the LONGEST
    non-increasing subsequence of the counts in address order.  That is the
    discriminator: admitting a low-count body test would force dropping every
    real arm behind it, so the longest run cannot contain one.  Ties go to the
    subsequence carrying the most traffic.

    Trailing never-reached clusters carry no traffic and are dropped.
    """
    counts = [count_at(h) or 0 for h, _t in clusters]
    n = len(counts)
    last_live = max((i for i, c in enumerate(counts) if c), default=-1)
    if last_live < 0:
        return []
    n = last_live + 1
    # best[i] = (length, traffic, prev) of the best chain ENDING at i
    best = [(1, counts[i], -1) for i in range(n)]
    for i in range(n):
        if counts[i] == 0:
            best[i] = (0, 0, -1)
            continue
        for j in range(i):
            if counts[j] >= counts[i] and best[j][0]:
                cand = (best[j][0] + 1, best[j][1] + counts[i], j)
                if cand[:2] > best[i][:2]:
                    best[i] = cand
    end = max(range(n), key=lambda i: best[i][:2])
    out, i = [], end
    while i >= 0:
        out.append((clusters[i][0], clusters[i][1], counts[i]))
        i = best[i][2]
    return out[::-1]


def mon_read(cmd, port, quiet=1.5, tmax=60.0):
    s = socket.create_connection(('127.0.0.1', port), timeout=3)
    s.settimeout(0.25)
    out, end, last = [], time.time() + tmax, time.time()
    s.sendall((cmd + '\n').encode())
    while time.time() < end:
        try:
            d = s.recv(65536)
            if not d:
                break
            out.append(d.decode('latin1'))
            last = time.time()
        except socket.timeout:
            if out and time.time() - last > quiet:
                break
    s.close()
    return ''.join(out)


def dump(port, addr):
    raw = mon_read(f'prof disass ${addr:04x}', port)
    entered, rows, tot, self_ = None, {}, None, None
    for line in raw.splitlines():
        m = ENTERED.search(line)
        if m and entered is None:
            entered = int(m.group(1).replace(',', ''))
        m = TOTCYC.search(line)
        if m and tot is None:
            tot = int(m.group(1).replace(',', ''))
        m = SELFCYC.search(line)
        if m and self_ is None:
            self_ = int(m.group(1).replace(',', ''))
        m = ROW.match(line)
        if m:
            cyc, _pct, times, _avg, a = m.groups()
            rows[int(a, 16)] = (int(times.replace(',', '')),
                                int(cyc.replace(',', '')))
    return entered, rows, raw, tot, self_


def opname(op, names):
    return names.get(op, f'${op:02x}')


def load_opnames():
    """opcode value -> OP_ name, from the #defines in vm/vm_rom.c."""
    names = {}
    pat = re.compile(r'^#define\s+(OP_\w+)\s+(0x[0-9A-Fa-f]+)')
    with open(os.path.join(REPO, 'src', 'vm', 'vm_rom.c')) as f:
        for line in f:
            m = pat.match(line)
            if m:
                names.setdefault(int(m.group(2), 16), m.group(1))
    return names


def label(tests, names):
    """Human name for an arm, which may test several values or a masked set."""
    parts = []
    for mask, imm in tests:
        if mask is None:
            parts.append(opname(imm, names))
        else:
            parts.append(f'(op&${mask:02x})==${imm:02x}')
    return '|'.join(parts[:3]) + ('|...' if len(parts) > 3 else '')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--seconds', type=float, default=20)
    ap.add_argument('--port', type=int, default=6511)
    ap.add_argument('--static', action='store_true',
                    help='print the chain layout and exit (no VICE needed)')
    ap.add_argument('--step-addr', type=lambda v: int(v, 16), default=None,
                    help='hex address of _vm_step_impl in the RUNNING build, '
                         'when profiling a cart older than src/vm_rom.bin')
    ap.add_argument('--top', type=int, default=40)
    ap.add_argument('--json', metavar='PATH',
                    help='also write {addr, hits} per arm, for '
                         'tools/perf/vm_reorder_dispatch.py to consume')
    ap.add_argument('--raw', action='store_true')
    ap.add_argument('--audit', action='store_true',
                    help='print every cluster with its raw profiler count, '
                         'and whether the sieve kept it')
    a = ap.parse_args()

    rom = open(os.path.join(REPO, 'src', 'vm_rom.bin'), 'rb').read()
    names = load_opnames()
    step = sym('_vm_step_impl')
    end = next_sym_after(step)
    clusters = scan_clusters(rom, step, end)
    if not clusters:
        sys.exit('no dispatch chain found at _vm_step_impl - has it changed?')

    if a.static:
        print(f'_vm_step_impl ${step:04x}-${end:04x}: '
              f'{len(clusters)} compare clusters')
        for i, (addr, tests) in enumerate(clusters):
            print(f'  {i:3d}  ${addr:04x}  {label(tests, names)}')
        return

    run = a.step_addr or step
    delta = run - step
    mon_read('prof on', a.port, quiet=0.4, tmax=3)
    time.sleep(a.seconds)
    for _ in range(3):
        entered, rows, raw, tot, self_ = dump(a.port, run)
        if len(rows) > 8:
            break
    mon_read('prof off', a.port, quiet=0.4, tmax=3)
    if a.raw:
        print(raw)
    if not rows:
        sys.exit('no rows parsed - profiling unsupported, or wrong port?\n'
                 + raw[:800])

    chain = pick_chain(clusters, lambda h: rows.get(h + delta, (0, 0))[0])
    if a.audit:
        kept = {h for h, _t, _n in chain}
        for i, (h, t) in enumerate(clusters):
            r = rows.get(h + delta)
            print(f'{i:>4} ${h:04x} {"KEEP" if h in kept else "drop"} '
                  f'{(r[0] if r else 0):>10,}  {label(t, names)}')
        print()
    dropped = len(clusters) - len(chain)

    # hits(arm i) = reach(i) - reach(i+1).  The last arm's fall-through is the
    # final else, which we cannot see, so it is reported as the residual.
    arms = []
    for i, (addr, tests, reach) in enumerate(chain):
        nxt = chain[i + 1][2] if i + 1 < len(chain) else 0
        arms.append((i, addr, tests, reach, max(0, reach - nxt)))

    total = chain[0][2] if chain else 0
    print(f'_vm_step_impl entered {entered:,} times; '
          f'{total:,} opcodes reached the chain head '
          f'({len(chain)} arms, {dropped} body-internal re-tests dropped)')
    print()
    print(f'{"pos":>4} {"addr":>6} {"hits":>10} {"%":>6} {"cum%":>6} '
          f'{"miss-cyc":>12}  arm')
    cum = 0
    burn = 0
    for i, addr, tests, reach, n in sorted(arms, key=lambda r: -r[4]):
        if n == 0:
            continue
        cum += n
        b = n * i * 9
        burn += b
        print(f'{i:>4} ${addr:04x} {n:>10,} {100.0*n/max(1,total):>5.1f}% '
              f'{100.0*cum/max(1,total):>5.1f}% {b:>12,}  '
              f'{label(tests, names)}')
        if cum >= 0.999 * total:
            break

    if a.json:
        import json
        with open(a.json, 'w') as f:
            json.dump({'total': total,
                       'self_cycles': self_, 'total_cycles': tot,
                       'arms': [{'addr': f'${ad:04x}', 'pos': i, 'hits': n,
                                 'label': label(t, names)}
                                for i, ad, t, _r, n in arms]}, f, indent=1)
        print(f'\nwrote {a.json}')

    # every arm, including the zero-hit ones, pays into the total
    burn = sum(n * i * 9 for i, _a, _t, _r, n in arms)
    freq = sorted(arms, key=lambda r: -r[4])
    ideal = sum(n * r * 9 for r, (_i, _a, _t, _re, n) in enumerate(freq))
    print()
    print(f'failed-compare cycles, CURRENT order:   {burn:>12,}')
    print(f'the same traffic at FREQUENCY order:    {ideal:>12,}'
          f'   ({100.0*(burn-ideal)/max(1,burn):.1f}% less)')
    if total:
        print(f'per opcode: {burn/total:.0f} cyc now -> {ideal/total:.0f} cyc '
              f'reordered  (a jump table would be ~0)')
    if self_ and tot:
        print()
        print(f'_vm_step_impl self {self_:,} cyc, total (with callees) '
              f'{tot:,} cyc, in this window')
        print(f'the failed compares are {100.0*burn/self_:.0f}% of that self '
              f'time and {100.0*burn/tot:.0f}% of the VM\'s total;')
        print(f'a frequency reorder would leave {100.0*ideal/tot:.0f}% '
              f'of total, so it is worth ~{100.0*(burn-ideal)/tot:.1f}% of '
              f'every cycle the VM spends.')


if __name__ == '__main__':
    main()
