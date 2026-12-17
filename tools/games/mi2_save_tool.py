#!/usr/bin/env python3
"""MI2 hub-cart save files: show the header, stamp a cart, turn a menu save
into a trip (docs/plans/plan_mi2_hub_carts.md section 9).

A save is MI64.SAV<n> (saveload.s): a 13-byte header, then the save-vector
regions, the first of which is the 256-word global table ($CC20).  Header:

    0-3  "MI64"        4  version        5  room
    6-7  ego x         8  ego y          9  flags: bit 0 ego pos valid,
                                            high nibble = the writing cart
                                            (object_cart_plan index + 1,
                                            0 = written before cart ids)
    10-11 checksum (byte sum of everything after the header)
    12   SAVE_MAP_HASH

Files are read from the host (VICE's file-system device writes them there)
or from a .d64 through VICE's c1541 (--d64 IMG --slot N).

    mi2_save_tool.py show carthandoff_test/mi64.sav5
    mi2_save_tool.py show --d64 saves.d64 --slot 5
    mi2_save_tool.py stamp --cart phatt --d64 saves.d64 --slot 5
    mi2_save_tool.py to-trip --island phatt --d64 saves.d64 --slot 5 --out-slot 9

`stamp` writes the cart nibble into a save made before cart ids, so the boot
menu loads it on that cart only.  `to-trip` is the stopgap of section 9: the
same game as a travel save for an island (slot 9 for Phatt and Booty, 0 for
Scabb), which the cart then resumes at the island's dock, not the saved room.
Every write keeps a .bak of a host file it replaces.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = str(ROOT)
GAME_JSON = os.path.join(ROOT, 'data', 'mi2-dos', 'game.json')
C1541 = os.environ.get('C1541') or shutil.which('c1541') or 'c1541'

HDR = 13
TRIP_VAR = 97            # game.json / patches.json: the trip's destination
# SC_97's argument for each island: the map object its prologue compares
# against (patches.json global_script_appends, SC_97 prologue).
ISLAND_MAP_OBJECT = {'part1': 781, 'booty': 782, 'phatt': 783}
TRIP_SLOT = {'part1': 0, 'phatt': 9, 'booty': 9}


def plan_carts():
    lim = json.load(open(GAME_JSON))['limits']
    plan = lim['object_cart_plan']
    return list(plan['carts']), plan.get('aliases', {})


def cart_name(nibble):
    if nibble == 0:
        return 'none (written before cart ids)'
    carts, _ = plan_carts()
    return carts[nibble - 1] if nibble <= len(carts) else f'unknown ({nibble})'


def cart_index(name):
    carts, aliases = plan_carts()
    name = aliases.get(name, name)
    if name not in carts:
        sys.exit(f'cart {name!r}: not in object_cart_plan.carts {carts}')
    return carts.index(name) + 1


def checksum(b):
    return sum(b[HDR:]) & 0xFFFF


def var(b, n):
    o = HDR + 2 * n
    return b[o] | (b[o + 1] << 8)


def set_var(b, n, v):
    o = HDR + 2 * n
    b[o], b[o + 1] = v & 0xFF, (v >> 8) & 0xFF


def fix_checksum(b):
    s = checksum(b)
    b[10], b[11] = s & 0xFF, s >> 8


def read_save(args):
    if args.d64:
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'save')
            subprocess.run([C1541, args.d64, '-read', f'mi64.sav{args.slot},s', out],
                           check=True, capture_output=True)
            if not os.path.exists(out):
                sys.exit(f'{args.d64}: no mi64.sav{args.slot}')
            return bytearray(open(out, 'rb').read())
    return bytearray(open(args.file, 'rb').read())


def write_save(args, b, slot=None):
    slot = args.slot if slot is None else slot
    if args.d64:
        with tempfile.TemporaryDirectory() as td:
            src = os.path.join(td, 'save')
            open(src, 'wb').write(b)
            subprocess.run([C1541, args.d64, '-delete', f'mi64.sav{slot}'],
                           capture_output=True)
            subprocess.run([C1541, args.d64, '-write', src, f'mi64.sav{slot},s'],
                           check=True, capture_output=True)
        print(f'wrote mi64.sav{slot} into {args.d64}')
        return
    path = args.file if slot == args.slot else os.path.join(
        os.path.dirname(args.file) or '.', f'mi64.sav{slot}')
    if os.path.exists(path):
        shutil.copy2(path, path + '.bak')
    open(path, 'wb').write(b)
    print(f'wrote {path}')


def show(b):
    if b[:4] != b'MI64':
        sys.exit('not a SCUMM64 save')
    ok = checksum(b) == (b[10] | (b[11] << 8))
    print(f'version {b[4]}  room {b[5]}  ego ({b[6] | (b[7] << 8)}, {b[8]})'
          f'  flags ${b[9]:02X}  map hash ${b[12]:02X}')
    print(f'cart: {cart_name(b[9] >> 4)}')
    print(f'checksum ${b[10] | (b[11] << 8):04X} {"ok" if ok else "BAD"}')
    v = var(b, TRIP_VAR)
    isl = [k for k, o in ISLAND_MAP_OBJECT.items() if o == v]
    print(f'Var[{TRIP_VAR}] (trip destination) = {v}'
          + (f' -> {isl[0]}' if isl else ' (no trip)'))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('cmd', choices=['show', 'stamp', 'to-trip'])
    ap.add_argument('file', nargs='?', help='a host save file (mi64.sav<n>)')
    ap.add_argument('--d64', help='read/write the slot inside this disk image')
    ap.add_argument('--slot', type=int, help='slot number (with --d64; or the '
                    'digit of FILE)')
    ap.add_argument('--cart', help='stamp: the cart that should own the save')
    ap.add_argument('--island', choices=sorted(ISLAND_MAP_OBJECT),
                    help='to-trip: the island to arrive at')
    ap.add_argument('--out-slot', type=int,
                    help='to-trip: target slot (default: the island\'s trip slot)')
    args = ap.parse_args()
    if not args.d64 and not args.file:
        ap.error('give a FILE or --d64 IMG --slot N')
    if args.d64 and args.slot is None:
        ap.error('--d64 needs --slot')
    if args.file and args.slot is None:
        args.slot = int(args.file[-1]) if args.file[-1].isdigit() else 0

    b = read_save(args)
    if args.cmd == 'show':
        show(b)
        return
    if args.cmd == 'stamp':
        if not args.cart:
            ap.error('stamp needs --cart')
        b[9] = (b[9] & 0x0F) | (cart_index(args.cart) << 4)
        write_save(args, b)
        show(b)
        return
    if not args.island:
        ap.error('to-trip needs --island')
    set_var(b, TRIP_VAR, ISLAND_MAP_OBJECT[args.island])
    fix_checksum(b)
    out = args.out_slot if args.out_slot is not None else TRIP_SLOT[args.island]
    write_save(args, b, out)
    show(b)


if __name__ == '__main__':
    main()
