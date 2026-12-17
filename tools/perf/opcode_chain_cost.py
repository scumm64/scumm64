#!/usr/bin/env python3
"""Price the VM's opcode dispatch chain from static script frequencies.

`vm_step_impl` (vm/vm_rom.c) dispatches through a 112-link `else if` chain over
`CACHED_OP`, which is `volatile` — so cc65 re-reads $CFE9 for every link, at
9 cycles each.  Dispatch cost is
therefore 9 x the link's position in the chain, which makes the chain's ORDER
a free variable: moving frequent opcodes earlier costs nothing and changes no
behaviour.

This walks every converted script with the converter's own `iter_ops` (the
single authoritative size table — see the OPCODE_SIZES invariant in CONTRIBUTING.md;
a private walker would desync on the variable-length opcodes) and weights each
chain position by how often that opcode appears.

Two caveats on the number it prints:

  * the histogram is STATIC.  A loop body executes far more often than its
    static count suggests, so the true dynamic weighting differs.  Use
    `perf_fps_sampler.py verify` (a `make SLOTPROF=1` build) for the dynamic
    total — opcodes/pass and cycles/opcode — and treat this as the ordering
    hint, not the cost model.
  * it walks each room's bytecode blob linearly from offset 0, which is how
    `adjust_message_ids` reads it, so inter-script padding is included.

Context for the result: §15.4 measured the whole interpreter at ~10% of a
pass, so reordering is worth ~5% and a jump table is NOT the lever it looks
like.

Usage:  python3 tools/perf/opcode_chain_cost.py     (from the repo root)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json, sys, glob, re, collections, os

REPO = str(ROOT)
sys.path.insert(0, os.path.join(REPO, 'tools'))
from scumm2mi64.util import iter_ops

GAME = os.environ.get('SCUMM64_GAME', os.environ.get('MI64_GAME', 'mi1-ega'))
CYCLES_PER_LINK = 9        # volatile re-read of CACHED_OP, §11.5


def main():
    hist = collections.Counter()
    nfiles = 0
    pattern = os.path.join(REPO, 'data', GAME, 'rooms', '*', 'scripts.json')
    for f in sorted(glob.glob(pattern)):
        j = json.load(open(f))
        bc = j.get('bytecode')
        if not bc:
            continue
        nfiles += 1
        cs = {int(k): v for k, v in (j.get('_collision_sizes') or {}).items()}
        for _, op in iter_ops(bc, cs):
            hist[op] += 1
    if not nfiles:
        sys.exit(f'no scripts.json under data/{GAME}/rooms/')

    src = open(os.path.join(REPO, 'src', 'vm', 'vm_rom.c')).read()
    body = src[src.index('void vm_step_impl(void)'):]
    names = [m.group(1) for m in
             re.finditer(r'(?:else\s+)?if\s*\(\s*CACHED_OP\s*==\s*(\w+)', body)]
    defs = dict(re.findall(r'#define\s+(OP_\w+)\s+\(?(0x[0-9A-Fa-f]+)', src))
    pos = {}
    for n, nm in enumerate(names):
        v = defs.get(nm) or (nm if nm.startswith('0x') else None)
        if v:
            pos.setdefault(int(v, 16), n)      # first test wins
    inv = {v: k for k, v in defs.items()}

    tot = sum(hist.values())
    known = [(c, op) for op, c in hist.items() if op in pos]
    cnt = sum(c for c, _ in known)
    cur = sum(c * pos[op] for c, op in known) / cnt
    ranked = sorted(hist.items(), key=lambda kv: -kv[1])
    best = {op: n for n, (op, _) in enumerate(ranked)}
    opt = sum(c * best[op] for c, op in known) / cnt

    print(f'{nfiles} room script files, {tot} opcodes, {cnt} mapped to one of '
          f'{len(names)} chain links')
    print(f'weighted mean chain position, current order   : {cur:5.1f} '
          f'(~{cur*CYCLES_PER_LINK:.0f} cycles of chain walk per opcode)')
    print(f'weighted mean chain position, frequency order : {opt:5.1f} '
          f'(~{opt*CYCLES_PER_LINK:.0f} cycles)')
    print(f'available: {cur-opt:.1f} links = ~{(cur-opt)*CYCLES_PER_LINK:.0f} '
          f'cycles/opcode, by reordering alone — zero bytes, no behaviour change')
    print('\nopcode                  static%   cum%   chain link')
    cum = 0.0
    for op, c in ranked[:25]:
        cum += 100 * c / tot
        print(f'  ${op:02x} {inv.get(f"0x{op:02x}", ""):<22} {100*c/tot:5.1f}  '
              f'{cum:5.1f}   {pos.get(op, "not in chain")}')


if __name__ == '__main__':
    main()
