#!/usr/bin/env python3
"""
General-purpose SCUMM64 memory inspector via VICE remote monitor.

Reads a YAML/JSON-style trace config that describes named groups of memory
fields (counters, bytes, words, addresses, tables) and pretty-prints the
current values.  Add new groups by editing tools/emulator/mi64_trace.cfg — no need
to touch this script.

Default config: tools/emulator/mi64_trace.cfg
Default VICE host:port: 127.0.0.1:6510

Usage:
  python3 tools/emulator/mi64_trace.py                 # dump all groups
  python3 tools/emulator/mi64_trace.py group_name ...  # dump only named groups
  python3 tools/emulator/mi64_trace.py --raw           # show raw bytes per group
  python3 tools/emulator/mi64_trace.py --zero NAME     # zero a group's bytes (then resume)
  python3 tools/emulator/mi64_trace.py --config PATH   # use a different cfg file
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import re
import socket
import sys
import time
from pathlib import Path

DEFAULT_CFG = TOOLS / 'emulator/mi64_trace.cfg'
HOST_DEFAULT, PORT_DEFAULT = '127.0.0.1', 6510


# ---------------------------------------------------------------------------
# VICE monitor I/O — single persistent connection (avoids the CLOSE_WAIT
# socket-leak on VICE's side that bites repeated short connections).
# ---------------------------------------------------------------------------
class Vice:
    PROMPT = re.compile(rb'\(C:\$[0-9a-fA-F]+\)\s*$', re.M)

    def __init__(self, host, port):
        self.s = socket.socket()
        self.s.settimeout(3.0)
        self.s.connect((host, port))
        # Wake the monitor with a blank line and drain any banner.
        self.cmd('')

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        finally:
            self.s.close()

    def cmd(self, line, settle=0.20, timeout=1.0):
        self.s.sendall(line.encode() + b'\n')
        time.sleep(settle)
        self.s.setblocking(False)
        buf = b''
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                d = self.s.recv(8192)
                if not d:
                    break
                buf += d
                if self.PROMPT.search(buf):
                    break
            except BlockingIOError:
                time.sleep(0.04)
        self.s.setblocking(True)
        return buf.decode('latin-1', 'replace')

    def read_bytes(self, start, end):
        """Read raw bytes [start..end] inclusive."""
        resp = self.cmd(f'm {start:04X} {end:04X}')
        n_expected = (end - start) + 1
        out = []
        for line in resp.splitlines():
            ls = line.lstrip().lstrip('>')
            if not ls.startswith('C:'):
                continue
            parts = ls.split(None, 1)
            if len(parts) < 2:
                continue
            line_bytes = []
            for tok in parts[1].split():
                if len(tok) == 2 and all(c in '0123456789abcdefABCDEF' for c in tok):
                    line_bytes.append(int(tok, 16))
                    if len(line_bytes) == 16:
                        break
                elif line_bytes:
                    break
            out.extend(line_bytes)
            if len(out) >= n_expected:
                break
        return out[:n_expected]

    def write_bytes(self, start, values):
        """Write a list of bytes starting at `start`."""
        if not values:
            return
        hexes = ' '.join(f'{b:02X}' for b in values)
        self.cmd(f'>{start:04X} {hexes}')


# ---------------------------------------------------------------------------
# Config: a list of "groups", each a list of field dicts.
#
# Field types:
#   byte    — single u8 (decimal + hex)
#   word    — little-endian u16 (LSB at addr, MSB at addr+1)
#   addr    — little-endian u16, formatted as $XXXX
#   table   — array of u8s; size = end - addr + 1
#   ascii   — bytes interpreted as ASCII (NUL-terminated)
#
# Example field: {"addr": "$3F73", "type": "byte", "label": "fire_count"}
# ---------------------------------------------------------------------------
def parse_addr(s):
    s = str(s).strip()
    if s.startswith('$'):
        return int(s[1:], 16)
    if s.startswith('0x') or s.startswith('0X'):
        return int(s, 16)
    return int(s)


def field_extent(field):
    """Return (start, end) inclusive byte range for one field."""
    a = parse_addr(field['addr'])
    t = field.get('type', 'byte')
    if t == 'byte' or t == 'ascii':
        return (a, a)
    if t == 'word' or t == 'addr':
        return (a, a + 1)
    if t == 'table':
        end = parse_addr(field['end'])
        return (a, end)
    raise ValueError(f"unknown field type: {t}")


def group_extent(group):
    """Tightest single read-range that covers every field in the group."""
    starts, ends = [], []
    for f in group['fields']:
        s, e = field_extent(f)
        starts.append(s)
        ends.append(e)
    return (min(starts), max(ends))


def format_field(field, group_start, raw):
    """Render one field given the group's raw byte buffer (relative to group_start)."""
    a = parse_addr(field['addr'])
    off = a - group_start
    t = field.get('type', 'byte')
    label = field.get('label', '')
    width = field.get('width', 22)

    def b(i):
        return raw[off + i] if 0 <= off + i < len(raw) else None

    if t == 'byte':
        v = b(0)
        if v is None:
            return f"  {label:<{width}} = (out of range)"
        suffix = field.get('decode')
        extra = ''
        if suffix == 'script_id':
            extra = f"  (SC_{v:03d})" if v else "  (none)"
        return f"  {label:<{width}} = ${v:02X}  ({v}){extra}"
    if t == 'word':
        lo, hi = b(0), b(1)
        if lo is None or hi is None:
            return f"  {label:<{width}} = (out of range)"
        v = lo | (hi << 8)
        return f"  {label:<{width}} = {v}  (${v:04X})"
    if t == 'addr':
        lo, hi = b(0), b(1)
        if lo is None or hi is None:
            return f"  {label:<{width}} = (out of range)"
        return f"  {label:<{width}} = ${(hi << 8) | lo:04X}"
    if t == 'table':
        end = parse_addr(field['end'])
        n = end - a + 1
        vals = [b(i) for i in range(n)]
        if any(v is None for v in vals):
            return f"  {label:<{width}} = (out of range)"
        cell = field.get('cell', 'byte')
        parts = []
        per_row = field.get('per_row', 8)
        for i, v in enumerate(vals):
            if cell == 'script_id':
                parts.append(f"[{i}]={'-' if v == 0 else f'SC_{v:03d}':>6s}")
            else:
                parts.append(f"[{i}]={v:3d}")
        rows = []
        for i in range(0, len(parts), per_row):
            rows.append('  ' + '  '.join(parts[i:i + per_row]))
        return f"  {label}:\n" + '\n'.join(rows)
    if t == 'ascii':
        # Read until NUL or end of group buffer.
        out = []
        i = 0
        while off + i < len(raw):
            v = raw[off + i]
            if v == 0:
                break
            out.append(chr(v) if 32 <= v < 127 else '.')
            i += 1
        return f"  {label:<{width}} = '{''.join(out)}'"
    return f"  {label}: ?"


# ---------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('groups', nargs='*', help='Group names to show (default: all)')
    p.add_argument('--config', default=str(DEFAULT_CFG))
    p.add_argument('--host', default=HOST_DEFAULT)
    p.add_argument('--port', type=int, default=PORT_DEFAULT)
    p.add_argument('--raw', action='store_true', help='Also dump raw bytes')
    p.add_argument('--zero', metavar='GROUP', action='append', default=[],
                   help='Zero out the bytes of named group(s) and exit')
    args = p.parse_args()

    with open(args.config) as f:
        cfg = json.load(f)
    groups_by_name = {g['name']: g for g in cfg['groups']}

    try:
        v = Vice(args.host, args.port)
    except (TimeoutError, ConnectionRefusedError) as e:
        print(f"Cannot connect to VICE at {args.host}:{args.port} — {e}",
              file=sys.stderr)
        print("(If repeated reads timeout: VICE's monitor leaks CLOSE_WAIT "
              "sockets — restart VICE to clear them.)", file=sys.stderr)
        sys.exit(1)

    if args.zero:
        for name in args.zero:
            g = groups_by_name.get(name)
            if not g:
                print(f"Unknown group: {name}", file=sys.stderr)
                continue
            s, e = group_extent(g)
            v.write_bytes(s, [0] * ((e - s) + 1))
            print(f"Zeroed {name} (${s:04X}-${e:04X})", file=sys.stderr)
        v.cmd('x')
        v.close()
        return

    selected = args.groups or [g['name'] for g in cfg['groups']]
    for name in selected:
        g = groups_by_name.get(name)
        if not g:
            print(f"Unknown group: {name}", file=sys.stderr)
            continue
        s, e = group_extent(g)
        raw = v.read_bytes(s, e)
        if g.get('description'):
            print(f"\n=== {g['name']} (${s:04X}-${e:04X})  {g['description']} ===")
        else:
            print(f"\n=== {g['name']} (${s:04X}-${e:04X}) ===")
        if args.raw:
            print(f"  raw: {' '.join(f'{b:02X}' for b in raw)}")
        for f in g['fields']:
            print(format_field(f, s, raw))

    v.cmd('x')
    v.close()


if __name__ == '__main__':
    main()
