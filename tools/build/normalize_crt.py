#!/usr/bin/env python3
"""
Normalize a dense build_crt.py .crt into the form an EasyFlash programmer
(and apparently real hardware) accepts: drop CHIP packets whose data is
entirely 0xFF, and rewrite bank 0 ROMH's load address from $E000 to $A000
so the programmer recognizes it as ROMH.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import struct, sys

def normalize(in_path, out_path):
    with open(in_path, 'rb') as f:
        crt = f.read()
    header = crt[:64]
    out = bytearray(header)
    off = 64
    kept = dropped = remapped = 0
    while off < len(crt):
        if crt[off:off+4] != b'CHIP':
            print(f"  warning: non-CHIP at offset 0x{off:x}, stopping")
            break
        pkt_len = struct.unpack('>I', crt[off+4:off+8])[0]
        bank    = struct.unpack('>H', crt[off+10:off+12])[0]
        load    = struct.unpack('>H', crt[off+12:off+14])[0]
        data_sz = struct.unpack('>H', crt[off+14:off+16])[0]
        data    = crt[off+16:off+pkt_len]
        # Drop all-0xFF packets (no-op flash writes).
        if all(b == 0xFF for b in data):
            dropped += 1
            off += pkt_len
            continue
        new_load = load
        if bank == 0 and load == 0xE000:
            new_load = 0xA000
            remapped += 1
        new_pkt = bytearray(crt[off:off+16])
        struct.pack_into('>H', new_pkt, 12, new_load)
        out += bytes(new_pkt) + data
        kept += 1
        off += pkt_len
    with open(out_path, 'wb') as f:
        f.write(out)
    return kept, dropped, remapped, len(out)

if __name__ == '__main__':
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} input.crt output.crt", file=sys.stderr)
        sys.exit(2)
    kept, dropped, remapped, sz = normalize(sys.argv[1], sys.argv[2])
    print(f"kept={kept} dropped={dropped} bank0_ROMH_remapped={remapped} size={sz}")
