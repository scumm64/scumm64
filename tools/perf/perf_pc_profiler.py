#!/usr/bin/env python3
"""SCUMM64 statistical PC-sampling profiler for VICE remote monitor.

Every monitor connection halts the CPU at a random execution point; `r`
gives the PC.  N samples => a cycle-weighted histogram of hot code.

Attribution:
  - The EF mode/bank shadows at $DF01/$DF00 (EF-RAM, read via `bank io`)
    say whether cart ROM is executing: mode $06/$07 = cart on.
  - Cart-on + bank 17 -> attribute via src/vm_rom_map.txt exports
    (the VM module maps $8000-$BFFF over the same addresses as MAIN
    RAM code — NEVER attribute a cart-window PC with game.lbl).
  - Cart-on + other banks -> reported as "ROM bank N $page".
  - Cart-off -> attribute via src/game.lbl.

CAVEAT: the monitor's `bank` setting is STICKY across connections — this
tool always restores `bank ram` before closing.  Known missing symbols in
vm_rom_map.txt: _vm_eval_stack_save/restore (samples there show up under
_vm_chain_restore_locals).

Caller-PC bucketing: when a cart-off PC lands in the MAIN
cc65 runtime-helper cluster (addeq0sp..first symbol after zerobss, from game.lbl
at startup), the 6502 SP + top return address are read IN THE SAME monitor
connection (closing a connection resumes the CPU) and the sample is
attributed to `HELPER-VIA:<caller>` — the VM tick runs stack-flattened, so
the top RA is the C body's call site.  If the RA is itself inside the
helper cluster, one more frame is walked.

Usage: perf_pc_profiler.py [--samples 200]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import socket, time, re, sys, os, argparse
from collections import Counter

REPO = str(ROOT)


def sample_once(helper_range=None, host='127.0.0.1', port=6510):
    """One halt sample. helper_range=(lo,hi) MAIN helper cluster; when the
    halt PC lands there (cart off), the top stack frame is read in the same
    connection. Returns (pc, efbank, efmode, sp, stack_bytes)."""
    s = socket.create_connection((host, port), timeout=3)
    s.settimeout(0.2)
    out = []
    def drain(tmax):
        end = time.time() + tmax
        while time.time() < end:
            try:
                d = s.recv(65536)
                if not d:
                    break
                out.append(d.decode('latin1'))
            except socket.timeout:
                break
    def send(c):
        s.sendall(c)
        time.sleep(0.02)
        drain(0.08)
    drain(0.12)
    for c in (b'r\n', b'bank io\n', b'm df00 df01\n', b'bank ram\n'):
        send(c)
    text = ''.join(out)
    pc = efbank = efmode = sp = None
    stack = []
    m = re.search(r'^\.;([0-9a-f]{4})\s+([0-9a-f]{2})\s+([0-9a-f]{2})\s+'
                  r'([0-9a-f]{2})\s+([0-9a-f]{2})', text, re.M)
    if m:
        pc, sp = int(m.group(1), 16), int(m.group(5), 16)
    m2 = re.search(r'>C:df00\s+([0-9a-f]{2})\s+([0-9a-f]{2})', text, re.I)
    if m2:
        efbank, efmode = int(m2.group(1), 16), int(m2.group(2), 16)
    cart_off = efmode not in (6, 7)
    if (helper_range and pc is not None and sp is not None and cart_off
            and helper_range[0] <= pc < helper_range[1] and sp <= 0xFD):
        out.clear()
        lo, hi = 0x101 + sp, min(0x101 + sp + 5, 0x1FF)
        send(f'm {lo:04x} {hi:04x}\n'.encode())
        send(b'bank ram\n')
        for mm in re.finditer(r'>C:01[0-9a-f]{2}((?:\s+[0-9a-f]{2})+)',
                              ''.join(out), re.I):
            stack += [int(b, 16) for b in mm.group(1).split()]
    s.close()
    return pc, efbank, efmode, sp, stack


def load_lbl(path):
    syms = []
    for line in open(path):
        p = line.split()
        if len(p) == 3 and p[0] == 'al':
            name = p[2].lstrip('.')
            # Skip linker config constants (__STACK_SIZE__=$0138 etc.) —
            # they are values, not code addresses, and used to swallow all
            # $0138-$18FF PCs ("RAM:__STACK_SIZE__" residue bucket).
            if name.startswith('__') and name.endswith('__'):
                continue
            syms.append((int(p[1], 16), name))
    return sorted(syms)


def load_vm_map(path):
    syms = {}
    in_exports = False
    for line in open(path):
        if 'Exports list by value' in line:
            in_exports = True
            continue
        if in_exports:
            if line.strip().startswith('---'):
                continue
            if not line.strip():
                if syms:
                    break
                continue
            toks = line.split()
            for i in range(0, len(toks) - 2, 3):
                try:
                    syms[toks[i]] = int(toks[i + 1], 16)
                except ValueError:
                    pass
    return sorted((a, n) for n, a in syms.items())


def attribute(pc, syms, maxdist=0x2000):
    best = None
    for addr, name in syms:
        if addr <= pc:
            best = (addr, name)
        else:
            break
    if best and pc - best[0] < maxdist:
        return best[1]
    return 'unknown'


def helper_cluster(game_syms):
    """(lo, hi) of the MAIN cc65 runtime-helper cluster, from live symbols.
    Helpers span addeq0sp .. zerobss; the first non-runtime symbol after
    (found at run time; it was _verb_grid until 2026-10-16) bounds it."""
    d = {n: a for a, n in game_syms}
    lo = d.get('addeq0sp')
    anchor = d.get('zerobss')
    if lo is None or anchor is None:
        return (0xB797, 0xBBBB)  # last known-good fallback
    hi = min((a for a, n in game_syms if a > anchor), default=anchor + 0x40)
    return (lo, hi)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--samples', type=int, default=200)
    args = ap.parse_args()
    game_syms = load_lbl(os.path.join(REPO, 'src', 'game.lbl'))
    # Prefer the full VICE label file (all symbols incl. non-cross-referenced
    # exports like _vm_eval_stack_save); the map's Exports list only carries
    # imported-somewhere exports. Falls back to the map for older builds.
    vm_lbl = os.path.join(REPO, 'src', 'vm_rom.lbl')
    if os.path.exists(vm_lbl):
        vm_syms = load_lbl(vm_lbl)
    else:
        vm_syms = load_vm_map(os.path.join(REPO, 'src', 'vm_rom_map.txt'))
    # Per-bank ROM module symbol maps (bank numbers = build_crt.py layout).
    bank_syms = {17: vm_syms}
    for bank, mapfile in ((4, 'bmpactor_map.txt'), (18, 'bmptext_map.txt')):
        p = os.path.join(REPO, 'src', mapfile)
        if os.path.exists(p):
            bank_syms[bank] = load_vm_map(p)
    hrange = helper_cluster(game_syms)
    print(f'helper cluster ${hrange[0]:04x}-${hrange[1]:04x}', file=sys.stderr)
    rows = []
    for i in range(args.samples):
        try:
            pc, efbank, efmode, sp, stack = sample_once(helper_range=hrange)
            if pc is not None:
                rows.append((pc, efbank, efmode, stack))
        except Exception:
            time.sleep(0.3)
        if (i + 1) % 50 == 0:
            print(f'  {i+1} samples...', file=sys.stderr)
        time.sleep(0.04)
    print(f'collected {len(rows)}')
    zones, funcs, via = Counter(), Counter(), Counter()
    for pc, efbank, efmode, stack in rows:
        cart_on = efmode in (6, 7)
        if cart_on and 0x8000 <= pc <= 0xBFFF:
            if efbank in bank_syms:
                zones[f'ROM bank {efbank}'] += 1
                funcs[f'BANK{efbank}:{attribute(pc, bank_syms[efbank])}'] += 1
            else:
                zones[f'ROM bank {efbank}'] += 1
                funcs[f'BANK{efbank}:${pc & 0xFF00:04x}'] += 1
        elif pc < 0x2000:
            # Low-RAM helpers/stubs ($0A00 column fill, $0AC2 mask reload,
            # $1D00 stub...) have no game.lbl symbols — bucket by page.
            zones['RAM low ($0000-$1FFF)'] += 1
            funcs[f'LOWRAM:${pc >> 8:02x}xx'] += 1
        elif hrange[0] <= pc < hrange[1]:
            zones['RAM main binary'] += 1
            hname = attribute(pc, game_syms)
            caller = None
            # JSR pushes (site+2); walk one extra frame if the RA is
            # itself inside the helper cluster.
            for off in (0, 2):
                if len(stack) >= off + 2:
                    ra = (stack[off] | (stack[off + 1] << 8)) - 2
                    if not (hrange[0] <= ra < hrange[1]):
                        caller = ra
                        break
            if caller is not None and 0x2000 <= caller <= 0xFFFF:
                cname = attribute(caller, game_syms)
                funcs[f'RAM:HELPER-VIA:{cname}'] += 1
                via[f'{hname} <- {cname} (${caller:04x})'] += 1
            else:
                funcs[f'RAM:HELPER:{hname}'] += 1
        else:
            zones['RAM main binary'] += 1
            funcs[f'RAM:{attribute(pc, game_syms)}'] += 1
    print('\n== zones ==')
    for z, n in zones.most_common():
        print(f'{n:4} {100*n/len(rows):5.1f}%  {z}')
    print('\n== functions ==')
    for f, n in funcs.most_common(30):
        print(f'{n:4} {100*n/len(rows):5.1f}%  {f}')
    if via:
        print('\n== helper hits by caller ==')
        for f, n in via.most_common(30):
            print(f'{n:4} {100*n/len(rows):5.1f}%  {f}')


if __name__ == '__main__':
    main()
