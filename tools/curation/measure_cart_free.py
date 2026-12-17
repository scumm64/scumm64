#!/usr/bin/env python3
"""Free-space measurement for the animation catalog.

Reports the TWO numbers the plan asks for:

  (a) full-cart $FF scan  — every 8 KB half-bank (ROML $8000, ROMH $A000/$E000)
      of the assembled .crt, counting total $FF bytes and the trailing-$FF run.
      This is the UPPER bound (coincidental $FF inside assets is counted too),
      but per-half whole/near-whole free tells us what the packers IGNORE.

  (b) whole / near-whole free half-banks — the 8 KB halves the room packer never
      harvests (gscript tails, system-bank tails, empty ROMH sides). These are
      the real space unlock for animation payloads.

The packer-MANAGED leftover (space above each room bank's high-water that objimg
did not consume) is reported separately by build_crt.py itself. This script is
the complementary full-cart view.

If a freemap sidecar (<cart>.freemap.json, written by build_crt.py) is found
next to the cart, section (c) reconciles the two accountings: per half-bank,
trailing-$FF free in the assembled cart vs. what the packer's own free map
still has available ("leftover"). The difference is space that is free on the
cart but INVISIBLE to the pool — what a free-bank packer could still claim.

Usage:  python3 tools/curation/measure_cart_free.py [path/to/cart.crt]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json, os, sys, struct

HALF = 0x2000            # 8 KB half-bank


def parse_chips(data):
    """Yield (bank, load_addr, image_bytes) for each CHIP packet in a .crt."""
    assert data[:16] == b'C64 CARTRIDGE   ', "not an EasyFlash .crt"
    hdr_len = struct.unpack('>I', data[16:20])[0]
    off = hdr_len
    while off < len(data):
        if data[off:off + 4] != b'CHIP':
            break
        pkt_len = struct.unpack('>I', data[off + 4:off + 8])[0]
        bank = struct.unpack('>H', data[off + 10:off + 12])[0]
        load = struct.unpack('>H', data[off + 12:off + 14])[0]
        size = struct.unpack('>H', data[off + 14:off + 16])[0]
        img = data[off + 16:off + 16 + size]
        yield bank, load, img
        off += pkt_len


def trailing_ff(b):
    n = 0
    for x in reversed(b):
        if x != 0xFF:
            break
        n += 1
    return n


def main():
    path = sys.argv[1] if len(sys.argv) > 1 else 'src/scumm64game.crt'
    data = open(path, 'rb').read()

    # bank -> {'roml':img, 'romh':img}
    banks = {}
    for bank, load, img in parse_chips(data):
        side = 'roml' if load < 0xA000 else 'romh'
        banks.setdefault(bank, {})[side] = img

    total_ff = 0
    total_trail = 0
    whole_free = []          # (bank, side) fully $FF
    near_free = []           # (bank, side, free_bytes) >= 7.5 KB trailing
    per_bank = []

    for bank in sorted(banks):
        for side in ('roml', 'romh'):
            img = banks[bank].get(side)
            if img is None:
                # Missing half = absent CHIP = effectively free 8 KB
                whole_free.append((bank, side + '(absent)'))
                total_ff += HALF
                total_trail += HALF
                continue
            ff = img.count(0xFF)
            tr = trailing_ff(img)
            total_ff += ff
            total_trail += tr
            if ff == len(img):
                whole_free.append((bank, side))
            elif tr >= HALF * 15 // 16:      # >= 7680 B trailing free
                near_free.append((bank, side, tr))
            per_bank.append((bank, side, ff, tr, len(img)))

    print(f"Cart: {path}")
    print(f"Banks present: {len(banks)}  (halves scanned)\n")

    print("=== (a) FULL-CART $FF SCAN (upper bound) ===")
    print(f"  total $FF bytes ...... {total_ff:>8} B  ({total_ff/1024:6.1f} KB)")
    print(f"  total trailing-$FF ... {total_trail:>8} B  ({total_trail/1024:6.1f} KB)"
          f"   <- contiguous tails, the honest reclaimable")
    print()

    print("=== (b) WHOLE / NEAR-WHOLE FREE HALF-BANKS (packers ignore) ===")
    wf = len(whole_free) * HALF
    print(f"  whole-free halves: {len(whole_free)}  = {wf} B ({wf/1024:.1f} KB)")
    for bank, side in whole_free:
        print(f"    bank {bank:>2} {side}")
    if near_free:
        nf = sum(t for *_x, t in near_free)
        print(f"  near-whole (>=7.5 KB tail): {len(near_free)} = {nf} B ({nf/1024:.1f} KB)")
        for bank, side, tr in near_free:
            print(f"    bank {bank:>2} {side}  trailing {tr} B ({tr/1024:.1f} KB)")
    print()

    # Banks with a meaningful mid-size free tail (1..7.5 KB) — fragmented headroom
    frag = [(b, s, tr) for (b, s, ff, tr, ln) in per_bank if HALF // 8 <= tr < HALF * 15 // 16]
    if frag:
        ft = sum(t for *_x, t in frag)
        print(f"=== fragmented tails (1..7.5 KB trailing free): {len(frag)} halves, "
              f"{ft} B ({ft/1024:.1f} KB) ===")
        for bank, side, tr in sorted(frag, key=lambda x: -x[2]):
            print(f"    bank {bank:>2} {side}  trailing {tr:>5} B ({tr/1024:.1f} KB)")

    reconcile(path, banks)


def reconcile(crt_path, banks, min_report=256):
    """(c) Diff the $FF scan against the packer's own free map (sidecar).

    Per half-bank: trailing-$FF free in the final cart minus the pool's
    remaining ("leftover") gap bytes there = free space the pool cannot see.
    Uses trailing-$FF (not total $FF) so coincidental $FF inside assets is
    never reported; managed halves therefore reconcile to ~0 and unmanaged
    free halves surface at their full size.
    """
    sidecar = crt_path.rsplit('.', 1)[0] + '.freemap.json'
    print()
    if not os.path.exists(sidecar):
        print(f"=== (c) POOL RECONCILIATION: no sidecar ({sidecar}) — rebuild "
              f"the cart with a build_crt.py that writes it ===")
        return
    fm = json.load(open(sidecar))

    # Pool leftover per (bank, side); gap offsets are combined-16K
    # (ROML 0..8191, ROMH 8192..16383).
    leftover = {}
    for bank, off, length in fm['leftover']:
        side = 'roml' if off < HALF else 'romh'
        leftover[(bank, side)] = leftover.get((bank, side), 0) + length

    rows = []
    for bank in sorted(banks):
        for side in ('roml', 'romh'):
            img = banks[bank].get(side)
            scan_free = HALF if img is None else trailing_ff(img)
            pool_free = leftover.get((bank, side), 0)
            invisible = scan_free - pool_free
            if invisible >= min_report:
                rows.append((bank, side, scan_free, pool_free, invisible))

    tot_inv = sum(r[4] for r in rows)
    tot_left = sum(leftover.values())
    print(f"=== (c) POOL RECONCILIATION ($FF scan vs {os.path.basename(sidecar)}) ===")
    print(f"  pool leftover (packer's own map) . {tot_left:>7} B ({tot_left/1024:5.1f} KB)")
    print(f"  free but INVISIBLE to the pool ... {tot_inv:>7} B ({tot_inv/1024:5.1f} KB)"
          f"   <- the packer work order")
    if rows:
        print(f"  {'bank':>6} {'side':<5} {'scan-free':>9} {'pool-sees':>9} {'invisible':>9}")
        for bank, side, sf, pf, inv in sorted(rows, key=lambda r: -r[4]):
            print(f"  {bank:>6} {side:<5} {sf:>9} {pf:>9} {inv:>9}")
    # Sanity: pool leftover the scan does NOT confirm free (should be ~0;
    # nonzero means the sidecar is stale vs this .crt).
    stale = sum(max(0, pf - (HALF if banks.get(b, {}).get(s) is None
                             else trailing_ff(banks[b].get(s) or b'')))
                for (b, s), pf in leftover.items())
    if stale:
        print(f"  !! {stale} B of pool leftover not confirmed free by the scan — "
              f"sidecar stale? (rebuild, or mid-bank gaps below the $FF tail)")


if __name__ == '__main__':
    main()
