#!/usr/bin/env python3
"""
Watch every write to:
  $CF60  — VM_PENDING_ROOM (the room-change request)
  $1CD1  — actor_room[1]   (ego's _room mirror)

For each write, dump the current opcode trace ($3F83-$3F87) so we know
exactly which slot/script/PC/opcode caused it, and the value that just
got written.  Writes both events to JSONL.

This is much faster than per-opcode watchpoints — only a handful of fires
per pirate-scene playthrough — so it doesn't slow the emulator perceptibly.

Prerequisites:
  vice-jz.x64 -remotemonitor -remotemonitoraddress 127.0.0.1:6510 scumm64game.crt

Usage:
  python3 tools/emulator/watch_room_writes.py -o /tmp/rwrites.jsonl
  # ... in VICE: trigger pirate, dialogue, "Sorry to bother you" ...
  # Ctrl+C to stop tracing, then:
  python3 tools/emulator/watch_room_writes.py --analyze /tmp/rwrites.jsonl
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

sys.path.insert(0, os.path.join(str(TOOLS), 'convert/scumm2mi64'))
import opcodes as _op
OPCODE_NAMES = {getattr(_op, n): n[3:] for n in dir(_op)
                if n.startswith('OP_') and isinstance(getattr(_op, n), int)}

# Match VICE's stop message for either watchpoint.  VICE prints the address
# in lowercase hex without leading zeros: "store 1cd1" or "store cf60".
RE_STOP = re.compile(r'Stop on\s+store\s+([0-9a-f]+)', re.I)
RE_TRACE = re.compile(
    r'>C:3f83\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})',
    re.I)
RE_VAL = re.compile(r'>C:[0-9a-f]+\s+([\da-f]{2})', re.I)


def send(sock, cmd):
    sock.sendall(cmd.encode() + b'\n')


def recv_until_prompt(sock, timeout=1.5):
    sock.settimeout(timeout)
    buf = b''
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            data = sock.recv(8192)
            if not data:
                break
            buf += data
            if b'(C:$' in buf[-(len(data) + 32):]:
                break
        except socket.timeout:
            break
    return buf.decode('latin-1', errors='replace')


def capture(args):
    out = open(args.output, 'w') if args.output else sys.stdout
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect((args.host, args.port))
    send(sock, '')
    recv_until_prompt(sock)
    send(sock, 'del')
    recv_until_prompt(sock)
    send(sock, 'watch store CF60')
    print(recv_until_prompt(sock).strip(), file=sys.stderr)
    send(sock, 'watch store 1CD1')
    print(recv_until_prompt(sock).strip(), file=sys.stderr)
    send(sock, 'x')
    print("Watching VM_PENDING_ROOM ($CF60) and actor_room[1] ($1CD1) writes."
          " Trigger pirate scene now. Ctrl+C to stop.", file=sys.stderr)

    seq = 0
    start = time.time()
    try:
        while True:
            if args.duration and (time.time() - start) > args.duration:
                break
            resp = recv_until_prompt(sock, 2.0)
            if not resp:
                continue
            stop = RE_STOP.search(resp)
            if not stop:
                continue
            addr = int(stop.group(1), 16)
            # Read opcode trace + the new value at the watched address
            send(sock, 'm 3F83 3F87')
            trc = recv_until_prompt(sock)
            send(sock, f'm {addr:04X} {addr:04X}')
            val = recv_until_prompt(sock)
            # Also read the "other" watched address so we have both cells visible
            other = 0xCF60 if addr == 0x1CD1 else 0x1CD1
            send(sock, f'm {other:04X} {other:04X}')
            other_val = recv_until_prompt(sock)
            send(sock, f'm 1CD0 1CD0')
            cur_val = recv_until_prompt(sock)
            send(sock, 'x')

            mt = RE_TRACE.search(trc)
            mv = RE_VAL.search(val)
            mo = RE_VAL.search(other_val)
            mc = RE_VAL.search(cur_val)
            if not mt or not mv:
                continue
            slot = int(mt.group(1), 16)
            script_id = int(mt.group(2), 16)
            pc = (int(mt.group(3), 16) << 8) | int(mt.group(4), 16)
            opcode = int(mt.group(5), 16)
            new_val = int(mv.group(1), 16)
            other_v = int(mo.group(1), 16) if mo else None
            cur_rm = int(mc.group(1), 16) if mc else None
            seq += 1
            rec = {
                'seq': seq,
                't': round(time.time() - start, 3),
                'addr': f"${addr:04X}",
                'name': ('VM_PENDING_ROOM' if addr == 0xCF60 else 'actor_room[1]'),
                'new': new_val,
                'cur_rm': cur_rm,
                ('actor_room[1]_after' if addr == 0xCF60 else 'pend_room_after'): other_v,
                'by_slot': slot,
                'by_script': script_id,
                'by_pc': pc,
                'by_op': f"0x{opcode:02X}",
                'by_op_name': OPCODE_NAMES.get(opcode, f"???_0x{opcode:02X}"),
            }
            print(json.dumps(rec), file=out)
            out.flush()
    except KeyboardInterrupt:
        pass
    elapsed = time.time() - start
    print(f"\nCaptured {seq} writes in {elapsed:.1f}s", file=sys.stderr)
    sock.close()
    if args.output:
        out.close()


def analyze(path):
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            after = r.get('actor_room[1]_after', r.get('pend_room_after'))
            print(f"#{r['seq']:3d} t={r['t']:6.1f}s  {r['name']:18s} <- ${r['new']:02X} "
                  f"(cur=${r.get('cur_rm', 0) or 0:02X}, other=${after or 0:02X})"
                  f"  by SC_{r['by_script']:03d} slot{r['by_slot']} PC=${r['by_pc']:04X}"
                  f" {r['by_op']} {r['by_op_name']}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('-o', '--output')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=6510)
    p.add_argument('--duration', type=int, default=0)
    p.add_argument('--analyze', metavar='JSONL')
    args = p.parse_args()
    if args.analyze:
        analyze(args.analyze)
    else:
        capture(args)


if __name__ == '__main__':
    main()
