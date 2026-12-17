#!/usr/bin/env python3
"""
boot_warp.py — run the original developers' boot-parameter warps on SCUMM64.

SCUMM v4/v5 games start their boot script (global script 1) with one
argument, the interpreter's boot parameter (ScummVM `boot_param`; the DOS
interpreter took it on the command line).  MI1's SC_001 uses it as a debug
warp code: a non-zero value runs a chain of `if (Local[0] == CODE)` blocks
that load rooms, pick up objects and set story flags, then puts the ego in the
room left in Local[0].  The section first checks VAR_DEBUGMODE and QUITS the
game (systemOps(3)) when it is 0.

SCUMM64 always boots script 1 with argument 0.  This tool needs no engine code:
it stops the machine at the moment boot starts script 1 and pokes the two
values in through the VICE monitor —

    Var[20]           the startScript argument staging slot (SC_001's prologue
                      copies it into Local[0] on its first instruction)
    VAR_DEBUGMODE     Var[39] in the v3/v4 variable table

Subcommands
    list              decode script 1's warp section and say, per code, which
                      rooms it loads, where it lands, what it picks up, and on
                      which cart (game.json "carts") it can run
    run --code N      reset a running VICE (or --launch a cart) and boot with N

Usage
    python3 tools/emulator/boot_warp.py list [--cart cart1]
    python3 tools/emulator/boot_warp.py run --code 6767 --port 6511
    python3 tools/emulator/boot_warp.py run --code 6767 --launch build/mi1-ega/cart1.crt

Side effect of VAR_DEBUGMODE = 1 in MI1: every other debug-mode branch reacts
to keypresses (inert in SCUMM64, which routes no keys to scripts) except room 85's
entry script, which sets "map visits" to 10 so roaming pirates appear at once.

Static analysis only covers script 1 itself.  A code that starts or chains
another script (e.g. SC_119, the part-2 transition) is flagged: the rooms THAT
script loads are not checked.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import shutil
import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'convert/re'))

from game_paths import GamePaths                     # noqa: E402

GLOBALS_BASE = 0xCC20
ARG_STAGING_VAR = 20        # SCUMM64 startScript arg 0 (Global[20..24])
VAR_DEBUGMODE = 39          # SCUMM v3/v4 setupScummVars (ScummVM vars.cpp)
VM_GLOBAL_ID_MAX = 255
EGO_VAR = 1                 # VAR_EGO (v3/v4)
EGO_ACTOR = 1               # MI1 sets VAR_EGO = 1 before the warp section
BOOT_SCRIPT = 1
CURRENT_ROOM = 0xCEE6       # romcall.h ACTOR_ROOM_TABLE[0] = current room
SCRIPT_ID_TABLE = 0x1688    # romcall.h: script id per VM slot (16 B)
MAX_OBJECTS = 236           # src/game/objects.h — compact (carryable) ids


# --------------------------------------------------------------------------
# Static analysis
# --------------------------------------------------------------------------

def load_global_script(paths, num):
    from scumm_reader import make_reader
    hits = sorted(paths.unpacked.glob('**/SC_%03d.dmp' % num))
    if not hits:
        return None
    return make_reader(hits[0].read_bytes()[6:]).disasm_all()


def load_boot_script(paths):
    insts = load_global_script(paths, BOOT_SCRIPT)
    if insts is None:
        sys.exit(f'boot_warp: no SC_{BOOT_SCRIPT:03d}.dmp under {paths.unpacked}')
    return insts


def script_rooms(paths, num):
    """Every literal room a global script may load or put the ego in, on any
    branch (conservative: it is a cart-availability check, not a trace)."""
    insts = load_global_script(paths, num) or []
    rooms = set()
    for i in insts:
        if i['type'] in ('load_room', 'load_room_with_ego'):
            v = _lit(i.get('room'))
        elif (i['type'] == 'put_actor_in_room'
              and i.get('actor', {}).get('type') == 'global'
              and i['actor'].get('id') == EGO_VAR):
            v = _lit(i.get('room'))
        else:
            continue
        if v:
            rooms.add(v)
    return rooms


def _lit(v):
    return v.get('value') if isinstance(v, dict) and v.get('type') == 'literal' \
        else None


def _is_local(v, n):
    return isinstance(v, dict) and v.get('type') == 'local' and v.get('id') == n


def find_warp_section(insts):
    """The boot-parameter branch: the first `Local[0] != 0` test.  Returns
    (start_index, end_offset) — the branch body runs until its skip target."""
    for k, i in enumerate(insts):
        if (i['type'] == 'cond_ne' and _is_local(i.get('var'), 0)
                and _lit(i.get('value')) == 0):
            return k, i['target']
    sys.exit('boot_warp: script 1 has no `Local[0] != 0` boot-parameter test')


# The reader's cond_* `target` is the SKIP path: the branch continues when the
# test holds.  lt/gt/le/ge carry SCUMM's swapped operands (isLess(var, val)
# continues when var > val) — same table as ls.py's cond_map.
_HOLDS = {
    'cond_eq': lambda a, b: a == b,
    'cond_ne': lambda a, b: a != b,
    'cond_lt': lambda a, b: a > b,
    'cond_gt': lambda a, b: a < b,
    'cond_le': lambda a, b: a >= b,
    'cond_ge': lambda a, b: a <= b,
}


def _eval_expr(ops, locs):
    st = []
    for o in ops:
        if o['op'] == 'load':
            v = o['val']
            if v.get('type') == 'literal':
                st.append(v['value'])
            elif v.get('type') == 'local' and v.get('id') in locs:
                st.append(locs[v['id']])
            else:
                return None
        elif o['op'] in ('add', 'sub', 'mul') and len(st) >= 2:
            b, a = st.pop(), st.pop()
            st.append(a + b if o['op'] == 'add' else
                      a - b if o['op'] == 'sub' else a * b)
        else:
            return None
    return st[0] if len(st) == 1 else None


def simulate(insts, start, end_off, code):
    """Run the warp section for one code.  Locals are tracked exactly, as
    are VAR_EGO, VAR_DEBUGMODE (1) and getObjectOwner of anything the warp
    itself picked up (everything else reads as not owned, as at boot).  A test
    on any other unknown value is assumed to hold (recorded in `assumed`)."""
    by_off = {i['offset']: k for k, i in enumerate(insts)}
    locs = {0: code, 1: 0}
    globs = {EGO_VAR: EGO_ACTOR, VAR_DEBUGMODE: 1}
    picked = set()

    def operand(v):
        if not isinstance(v, dict):
            return None
        if v.get('type') == 'literal':
            return v['value']
        if v.get('type') == 'local':
            return locs.get(v.get('id'))
        if v.get('type') == 'global':
            return globs.get(v.get('id'))
        return None

    r = {'code': code, 'rooms': [], 'objects': [], 'scripts': [],
         'assumed': [], 'quits': False, 'final': None, 'chained': None}
    k = start + 1                      # past the `Local[0] != 0` test itself
    steps = 0
    while k < len(insts) and insts[k]['offset'] < end_off and steps < 5000:
        steps += 1
        i = insts[k]
        t = i['type']
        nxt = k + 1
        if t in _HOLDS:
            a, b = operand(i.get("var")), operand(i.get("value"))
            if a is None or b is None:
                r['assumed'].append(i['offset'])
            elif not _HOLDS[t](a, b):
                nxt = by_off.get(i['target'], len(insts))
        elif t in ('cond_zero', 'cond_not_zero'):
            a = operand(i.get('var'))
            if a is None:
                r['assumed'].append(i['offset'])
            elif (a == 0) != (t == 'cond_zero'):
                nxt = by_off.get(i['target'], len(insts))
        elif t == 'jump':
            nxt = by_off.get(i['target'], len(insts))
        elif t == 'move' and i['result'].get('type') == 'local':
            val = _lit(i['value'])
            if val is None and i['value'].get('type') == 'local':
                val = locs.get(i['value']['id'])
            locs[i['result']['id']] = val
        elif t == 'expression' and i['result'].get('type') == 'local':
            locs[i['result']['id']] = _eval_expr(i['ops'], locs)
        elif t == 'increment' and i.get('var', i.get('result', {})).get('type') == 'local':
            lid = i.get('var', i.get('result'))['id']
            if locs.get(lid) is not None:
                locs[lid] += 1
        elif t == 'load_room':
            r['rooms'].append(_lit(i['room']))
        elif t in ('pickup_object', 'pickup_object2'):
            r['objects'].append(_lit(i['obj']))
            picked.add(_lit(i['obj']))
        elif t == 'get_object_owner' and i.get('result', {}).get('type') == 'global':
            o = _lit(i.get('obj'))
            globs[i['result']['id']] = (EGO_ACTOR if o in picked else 0) \
                if o is not None else None
        elif t == 'start_script':
            r['scripts'].append(_lit(i['script']))
        elif t == 'chain_script':
            r['scripts'].append(_lit(i['script']))
            r['chained'] = _lit(i['script'])
            break                      # script 1 is replaced: no final put
        elif t == 'system_ops':
            r['quits'] = True
        k = nxt
    r['final'] = locs.get(0)
    return r


def warp_codes(insts, start, end_off):
    codes = []
    for i in insts[start + 1:]:
        if i['offset'] >= end_off:
            break
        if (i['type'] == 'cond_eq' and _is_local(i.get('var'), 0)
                and _lit(i.get('value')) not in (None, 0)):
            if i['value']['value'] not in codes:
                codes.append(i['value']['value'])
    return codes


def cart_rooms(paths):
    """{cart_id: set(room ids)}, with pseudo-rooms (e.g. the forest's
    201..220) counted as present wherever their resource room is."""
    carts = paths.manifest().get('carts', [])
    pseudo = {}
    if paths.pseudorooms.exists():
        for real, aliases in json.load(open(paths.pseudorooms)).items():
            for a in aliases:
                pseudo[int(a)] = int(real)
    out = {}
    for c in carts:
        rooms = {r['scumm_id'] for r in c.get('rooms', [])}
        rooms |= {a for a, real in pseudo.items() if real in rooms}
        out[c['id']] = rooms
    return out


def compact_ids(paths):
    defs = json.load(open(paths.object_defs))
    return {o['scumm_id']: o['id'] for o in defs if 'scumm_id' in o}


def analyse(paths, insts, start, end_off, code, carts, ids):
    """Static verdict for one code: where it lands, the rooms it needs, what
    it picks up, and which carts hold every one of those rooms."""
    r = simulate(insts, start, end_off, code)
    need = [x for x in r['rooms'] if x is not None]
    final = r['final']
    notes = []
    lands = None
    if r['chained'] is not None:
        notes.append(f'hands over to SC {r["chained"]}')
        lands = f'SC {r["chained"]}'
    elif final is None or not (0 < final <= VM_GLOBAL_ID_MAX):
        notes.append(f'final put into room {final} is invalid')
    else:
        need.append(final)
        lands = final
    for sc in r['scripts']:
        if sc is not None and sc < 200:
            need.extend(sorted(script_rooms(paths, sc)))
    if any(x is None for x in r['rooms']):
        notes.append('loads a computed room')
    for o in r['objects']:
        cid = ids.get(o)
        if cid is None or cid >= MAX_OBJECTS:
            notes.append(f'obj {o} not carryable in SCUMM64')
    if r['scripts']:
        notes.append('starts SC ' + ','.join(map(str, r['scripts']))
                     + ' (their literal rooms included)')
    if r['assumed']:
        notes.append(f'{len(r["assumed"])} test(s) on unknown state '
                     'assumed true')
    if r['quits']:
        notes.append('reaches systemOps (quits)')
    need = sorted(set(need), key=need.index)
    ok = [c for c, rooms in carts.items() if set(need) <= rooms]
    return {'code': code, 'lands': lands, 'rooms': need,
            'objects': r['objects'], 'carts': ok, 'notes': notes}


def _context(cart=None):
    paths = GamePaths()
    insts = load_boot_script(paths)
    start, end_off = find_warp_section(insts)
    carts = cart_rooms(paths)
    if cart:
        if cart not in carts:
            sys.exit(f'boot_warp: no cart {cart!r} in game.json '
                     f'({", ".join(carts)})')
        carts = {cart: carts[cart]}
    return paths, insts, start, end_off, carts, compact_ids(paths)


def _print_verdict(v):
    print(f'  {v["code"]:5d}  lands {v["lands"] or "?"}  rooms {v["rooms"]}  '
          f'objects {v["objects"] or "-"}')
    print(f'         runs on: {", ".join(v["carts"]) if v["carts"] else "NO cart"}'
          + (f'   [{"; ".join(v["notes"])}]' if v['notes'] else ''))


def cmd_list(args):
    paths, insts, start, end_off, carts, ids = _context(args.cart)
    print(f'Script {BOOT_SCRIPT} warp codes (boot parameter), '
          f'section ${insts[start]["offset"]:04X}-${end_off:04X}:\n')
    for code in warp_codes(insts, start, end_off):
        v = analyse(paths, insts, start, end_off, code, carts, ids)
        if args.runnable and not v['carts']:
            continue
        _print_verdict(v)
    print('\n  Codes above 900 that match no block become forest pseudo-room '
          'code-900+200 (the `> 900` rule).')


# --------------------------------------------------------------------------
# Runtime
# --------------------------------------------------------------------------

def _mon(port, command, wait=0.6):
    """One monitor command per connection.  VICE's remote monitor drops or
    mangles commands pipelined on one connection, and halts the machine while
    a connection is open; closing it resumes (except at a checkpoint hit)."""
    import socket
    s = socket.create_connection(('127.0.0.1', port), timeout=3)
    s.sendall(command.encode() + b'\n')
    out, t0 = b'', time.time()
    s.settimeout(0.2)
    while time.time() - t0 < wait:
        try:
            chunk = s.recv(4096)
            if not chunk:
                break
            out += chunk
        except socket.timeout:
            pass
    s.close()
    return out.decode(errors='replace')


def _peek16(port, addr):
    import re
    out = _mon(port, f'm {addr:04x} {addr + 1:04x}')
    m = re.search(r'>C:%04x\s+([0-9a-f]{2})\s+([0-9a-f]{2})' % addr, out)
    return int(m.group(1), 16) | (int(m.group(2), 16) << 8) if m else None


def cmd_run(args):
    """Poke the boot parameter the moment script 1 is given a VM slot.

    The hook is a WATCHPOINT on the script-id table (romcall.h
    SCRIPT_ID_TABLE, plain RAM): allocating script 1's slot stores id 1 there
    before its first instruction -- the prologue that copies Var[20] into
    Local[0] -- runs.  The pokes are checkpoint COMMANDS, so they happen
    inside VICE at that exact instruction; no polling race, no label file.
    (An exec breakpoint on the start routine does not work: it lives in
    $8000-$BFFF, where VM-bank ROM code runs at the same addresses.)"""
    if not (0 < args.code < 0x10000):
        sys.exit('boot_warp: --code must be 1..65535')
    paths, insts, start, end_off, carts, ids = _context(args.cart)
    v = analyse(paths, insts, start, end_off, args.code, carts, ids)
    _print_verdict(v)
    if args.cart and not v['carts'] and not args.force:
        sys.exit(f'boot_warp: code {args.code} needs rooms {args.cart} does '
                 'not have (see above); --force to run it anyway')
    proc = None
    if args.launch:
        proc = subprocess.Popen(
            [args.vice, '+easyflashcrtwrite', '-drive8type', '0',
             '+drive8truedrive', '-remotemonitor', '-remotemonitoraddress',
             f'ip4://127.0.0.1:{args.port}']
            + (['-warp'] if args.warp else []) + [args.launch],
            env=__import__('vice_env').display_env('boot_warp'),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while True:                          # wait for the monitor socket
        try:
            _mon(args.port, '', 0.1)
            break
        except OSError:
            if time.time() - t0 > 30:
                sys.exit(f'boot_warp: no VICE monitor on port {args.port}')
            time.sleep(0.5)

    arg_addr = GLOBALS_BASE + 2 * ARG_STAGING_VAR
    dbg_addr = GLOBALS_BASE + 2 * VAR_DEBUGMODE
    pokes = [f'> {arg_addr:04x} {args.code & 0xFF:02x} {args.code >> 8:02x}',
             f'> {dbg_addr:04x} 01 00']
    ours = []
    for poke in pokes:
        out = _mon(args.port, f'watch store ${SCRIPT_ID_TABLE:04x} '
                              f'${SCRIPT_ID_TABLE + 15:04x} '
                              f'if a == ${BOOT_SCRIPT:02x}')
        try:
            n = int(out.split('WATCH:')[1].split()[0])
        except (IndexError, ValueError):
            sys.exit(f'boot_warp: could not set a watchpoint: {out!r}')
        _mon(args.port, f'command {n} "{poke}"')
        ours.append(n)

    def cleanup():
        for n in ours:
            _mon(args.port, f'delete {n}')
        _mon(args.port, 'x')

    # Hard reset (a soft 'reset 0' was seen to jam the EasyFlash boot at
    # $8111).  No 'x' after it: an 'x' landing just after the checkpoint hit
    # would resume past it before we have looked.
    _mon(args.port, 'reset 1')
    print(f'watchpoints {ours} on the script-id table; booting...')

    # Success = both pokes visible: Var[20] == code AND VAR_DEBUGMODE == 1.
    # With no 'x' after the reset, the checkpoint hit stays halted, so Var[20]
    # (every startScript's arg slot, rewritten as soon as the machine runs on)
    # still holds the code when we look.  Stale pre-reset RAM cannot match
    # both: scripts rewrite Var[20] constantly.
    t0 = time.time()
    while not (_peek16(args.port, arg_addr) == args.code
               and _peek16(args.port, dbg_addr) == 1):
        if time.time() - t0 > args.timeout:
            cleanup()
            sys.exit('boot_warp: script 1 never started (timeout)')
        time.sleep(0.3)
    cleanup()                    # also resumes from the checkpoint halt
    print(f'script 1 started with boot parameter {args.code}, VAR_DEBUGMODE=1')

    last = None                  # report where the warp lands
    t0 = time.time()
    while time.time() - t0 < args.settle:
        time.sleep(1.5)
        out = _mon(args.port, f'm {CURRENT_ROOM:04x} {CURRENT_ROOM:04x}')
        _mon(args.port, 'x')
        import re
        m = re.search(r'>C:%04x\s+([0-9a-f]{2})' % CURRENT_ROOM, out)
        room = int(m.group(1), 16) if m else None
        if room != last:
            print(f'  {time.time() - t0:4.1f}s  room {room}')
            last = room
    if proc:
        print(f'VICE left running (pid {proc.pid}, monitor port {args.port})')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('list', help='decode and cart-check the warp codes')
    p.add_argument('--cart', help='only this game.json cart id')
    p.add_argument('--runnable', action='store_true',
                   help='hide codes no listed cart can run')
    p.set_defaults(func=cmd_list)
    p = sub.add_parser('run', help='boot a VICE session with a warp code')
    p.add_argument('--code', type=int, required=True)
    p.add_argument('--cart', help='game.json cart id of the running cart: '
                   'refuse codes it cannot run')
    p.add_argument('--force', action='store_true',
                   help='run even if the static check says the cart cannot')
    p.add_argument('--port', type=int, default=6510)
    p.add_argument('--launch', metavar='CRT',
                   help='start a new x64sc with this cart instead of resetting')
    p.add_argument('--vice', default=(os.environ.get("VICE") or shutil.which("x64sc") or "x64sc"))
    p.add_argument('--warp', action='store_true', help='with --launch: -warp')
    p.add_argument('--timeout', type=float, default=60)
    p.add_argument('--settle', type=float, default=20,
                   help='seconds to watch room changes after the warp')
    p.set_defaults(func=cmd_run)
    args = ap.parse_args()
    args.func(args)


if __name__ == '__main__':
    main()
