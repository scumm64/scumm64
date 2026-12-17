#!/usr/bin/env python3
"""Per-SCRIPT VM cost, cycle-exact, with no engine code.

    vice_slot_trace.py --seconds 15                 # who spends the VM's time
    vice_slot_trace.py --seconds 17 --walk 600 131  # start an ego walk first
    vice_slot_trace.py --seconds 4 --count opcode   # + opcodes / window reloads per run

VICE's profiler (tools/perf/vice_profile.py) attributes cycles per CALL SITE, so
every script the VM runs is folded into one `_vm_run_one_slot` row.  This
puts exec breakpoints on both `jsr _vm_run_one_slot` sites in Bank 17 and on
their return addresses, reads the monitor STOPWATCH at each, and charges the
interval (exclusive of nested runs) to the slot's script id
(SCRIPT_ID_TABLE).  The emulator halts at every hit, but the stopwatch counts
emulated cycles, so the numbers are exact; only wall time stretches (~1x for
a plain trace, slower with --count).

Bank 17 has no room for an in-engine hook, which is why this exists
(docs/debugging.md "Per-script cost").  Notes:
  * MAIN RAM shares $8000-$BFFF with the ROM banks, so a hit counts only when
    the bytes at the PC are the Bank-17 jsr (MAIN code at the same address
    stops the CPU too and is skipped).
  * `bank cpu` is forced first: the perf tools leave the monitor on
    `bank ram`, under which the byte check reads RAM and matches nothing.
  * The call sites and entry come from src/vm_rom.lbl + src/vm_rom.bin of the
    build you are tracing; trace a cart built from the same tree.
  * --count opcode / refill count `_vm_cache_opcode` entries and the $031C
    global-script window reload stub per script run.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import socket, re, sys, time, argparse, collections
import os
REPO = str(ROOT)

def bank17():
    lbl = {}
    for l in open(os.path.join(REPO, 'src', 'vm_rom.lbl')):
        p = l.split()
        if len(p) == 3 and p[0] == 'al':
            lbl[p[2].lstrip('.')] = int(p[1].split(':')[-1], 16)
    b = open(os.path.join(REPO, 'src', 'vm_rom.bin'), 'rb').read()
    e = lbl['_vm_run_one_slot']
    pat = bytes([0x20, e & 0xFF, e >> 8])
    sites = [0x8000 + i for i in range(len(b) - 2) if b[i:i + 3] == pat]
    co = lbl['_vm_cache_opcode']
    return e, sites, (co, b[co - 0x8000:co - 0x8000 + 3])


ENTRY, CALLS, _CO = bank17()
COUNTS = {}                        # addr -> (name, first bytes) for per-script hit counts
SID_TABLE = 0x1688
ROOM = 0xCEE6
PAL_HZ = 985248

ap = argparse.ArgumentParser()
ap.add_argument('--seconds', type=float, default=20)
ap.add_argument('--port', type=int, default=6510)
ap.add_argument('--walk', type=int, nargs=2, default=None)
ap.add_argument('--prof', default=None)
ap.add_argument('--count', action='append', default=[], choices=['opcode', 'refill'])
a = ap.parse_args()

if 'opcode' in a.count:
    COUNTS[_CO[0]] = ('opcode', _CO[1])
if 'refill' in a.count:
    COUNTS[0x031C] = ('refill', bytes([0xA5, 0xF9, 0x8D]))   # rom/romcall_asm.s refill_data
s = socket.create_connection(('127.0.0.1', a.port))
s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
buf = b''

def read_prompt(tmo=30):
    global buf
    s.settimeout(tmo)
    while True:
        m = re.search(rb'\(C:\$[0-9a-f]{4}\) $', buf)
        if m:
            out = buf[:m.end()].decode('latin1')
            buf = buf[m.end():]
            return out
        buf += s.recv(65536)

def cmd(c):
    s.sendall((c + '\n').encode())
    return read_prompt()

cmd('')                                  # sync to a prompt (CPU halted)
cmd('del')
cmd('bank cpu')
for c in CALLS:
    cmd(f'break exec {c:04x}')
    cmd(f'break exec {c + 3:04x}')
for ad in COUNTS:
    cmd(f'break exec {ad:04x}')
jsr = bytes([0x20, ENTRY & 0xFF, ENTRY >> 8])
if a.walk:
    x, y = a.walk
    cmd('bank ram')
    for c in (f'> 0278 {x & 0xff:02x}', f'> 0279 {x >> 8:02x}', f'> 027a {y:02x}', '> 0277 2a', '> 00c6 01'):
        cmd(c)
    cmd('bank cpu')
if a.prof:
    cmd('prof on')

def stopwatch(regs):
    # VICE `r`: "  ADDR A  X  Y  SP 00 01 NV-BDIZC LIN CYC  STOPWATCH"
    ln = [l for l in regs.splitlines() if re.match(r'\.;[0-9a-f]{4}', l.strip())]
    p = ln[-1].split()
    return int(p[-1]), int(p[1], 16), int(p[0].lstrip('.;'), 16)

cyc = collections.Counter()          # exclusive cycles per (room, sid)
cnt = collections.Counter()          # (key, name) -> hits while that script ran
svc = collections.Counter()
stack = []                           # [(key, start_sw, child_cycles)]
t0 = None
last = None
s.sendall(b'x\n')
while True:
    out = read_prompt(tmo=120)
    try:
        sw, A, pc = stopwatch(cmd('r'))
    except IndexError:
        sw, A, pc = stopwatch(cmd('r'))
    if t0 is None:
        t0 = sw
    last = sw
    if sw - t0 > a.seconds * PAL_HZ:
        break
    hits = globals().get('hits', 0) + 1; globals()['hits'] = hits
    if pc in COUNTS and stack:
        nm, hb = COUNTS[pc]
        mm = cmd(f'm {pc:04x} {pc + len(hb) - 1:04x}')
        hx = re.findall(r'>C:[0-9a-f]{4}((?:\s+[0-9a-f]{2})+)', mm)
        if hx and bytes(int(x, 16) for x in hx[0].split()[:len(hb)]) == hb:
            cnt[(stack[-1][0], nm)] += 1
        s.sendall(b'x\n')
        continue
    callsite = pc in CALLS
    retsite = (pc - 3) in CALLS
    if callsite or retsite:
        site = pc if callsite else pc - 3
        m = cmd(f'm {site:04x} {site + 2:04x}')
        hx = re.findall(r'>C:[0-9a-f]{4}\s+((?:[0-9a-f]{2}\s+){3})', m)
        ok = hx and bytes(int(x, 16) for x in hx[0].split()) == jsr
        globals()['okh'] = globals().get('okh', 0) + (1 if ok else 0)
        if ok and callsite:
            sid = cmd(f'm {SID_TABLE + A:04x} {SID_TABLE + A:04x}')
            room = cmd(f'm {ROOM:04x} {ROOM:04x}')
            g = lambda t: int(re.findall(r'>C:[0-9a-f]{4}\s+([0-9a-f]{2})', t)[0], 16)
            stack.append([(g(room), g(sid), A), sw, 0])
        elif ok and retsite and stack:
            key, st, child = stack.pop()
            tot = sw - st
            cyc[key] += tot - child
            svc[key] += 1
            if stack:
                stack[-1][2] += tot
    s.sendall(b'x\n')

cmd('del')
if a.prof:
    cmd('prof off')
    open(a.prof, 'w').write(cmd('prof graph 0 depth 30'))
s.sendall(b'x\n')
span = last - t0
print(f'stops {globals().get("hits",0)}, bank-17 hits {globals().get("okh",0)}')
print(f'traced {span:,} cycles = {span / PAL_HZ:.1f} emulated s')
tot = sum(cyc.values())
print(f'inside scripts (vm_run_one_slot, exclusive): {100 * tot / span:.1f}% of all time')
def kind(sid):
    return 'verb/obj' if sid == 0 else ('inv-obj' if sid == 0xFF else ('SC_%03d' % sid if sid < 200 else 'LS_%03d' % sid))
agg = collections.Counter(); agn = collections.Counter(); slots = collections.defaultdict(set)
for (room, sid, slot), c in cyc.items():
    agg[(room, sid)] += c; agn[(room, sid)] += svc[(room, sid, slot)]; slots[(room, sid)].add(slot)
print(f'{"script":10s} {"room":>4s} {"% all":>6s} {"services":>8s} {"cyc/svc":>8s}  slots')
for (room, sid), c in agg.most_common(25):
    n = agn[(room, sid)]
    print(f'{kind(sid):10s} {room:4d} {100 * c / span:6.2f} {n:8d} {c // max(n, 1):8d}  {sorted(slots[(room, sid)])}')

if COUNTS:
    print('per-script counts (per service):')
    for (key, nm), n in sorted(cnt.items(), key=lambda t: -t[1]):
        room, sid, slot = key
        k2 = (room, sid)
        nsv = agn.get(k2, 0) or 1
        print(f'  {kind(sid):8s} {nm:12s} {n:7d}  = {n / nsv:7.1f} per service')
