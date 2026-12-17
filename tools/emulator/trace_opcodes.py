#!/usr/bin/env python3
"""
VM Opcode Tracer — captures every SCUMM64 VM opcode via VICE text-mode remote monitor.
Outputs JSONL format compatible with the ScummVM-side tracer for diff analysis.

Prerequisites:
  1. Build with trace writes in vm_step_impl (writes to $3F83-$3F87)
  2. Start VICE with remote monitor enabled:
       vice-jz.x64 -remotemonitor -remotemonitoraddress 127.0.0.1:6502 scumm64game.crt

Usage:
  python3 tools/emulator/trace_opcodes.py -o trace.jsonl [--duration 30] [--room 28]
  python3 tools/emulator/trace_opcodes.py -o trace.jsonl --scripts 200 201  # filter by script
  python3 tools/emulator/trace_opcodes.py -o trace.jsonl --slots 3 4        # filter by slot
  python3 tools/emulator/trace_opcodes.py -o trace.jsonl --exclude-scripts 200 201  # hide idle loops
  python3 tools/emulator/trace_opcodes.py -o trace.jsonl --vars              # add global-var writes

Trace region $3F83-$3F87 (5 bytes, written in order by vm_step_impl):
  $3F83: slot number (0-7)
  $3F84: script_id
  $3F85: PC high byte
  $3F86: PC low byte
  $3F87: opcode byte (last write = trace trigger)

Uses VICE 'watch store' on $3F87 to break on each opcode, reads the 5-byte
trace region via 'm' command, then resumes with 'x'.

--vars mode (no cart change): snapshots the globals array at $CC20 (256 x 16-bit)
on every break, diffs against the previous snapshot, and attaches the changed
slots to the PREVIOUS event's record as vars=[{rw:"w",var:N,val:V},...]. The
break fires *before* the opcode executes, so the diff between break N and N+1
is what opcode N did. The very first record is emitted without vars (no prior
shadow to diff against). Reads are not captured — would require operand decoding.

  Caveats:
    - Roughly doubles per-break VICE I/O. Use on focused scenarios, not full
      playthroughs.
    - Filtered-out records (--scripts / --slots / --exclude-scripts) still
      consume their break to update the shadow, so the diff stays correct.
    - Locals (per-slot, varying base addr) and bit-vars ($1D20+) are not
      captured yet. Same snapshot-diff pattern would extend cleanly.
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

# Build opcode name table from the single source of truth (opcodes.py)
sys.path.insert(0, os.path.join(str(TOOLS), 'convert/scumm2mi64'))
import opcodes as _op

OPCODE_NAMES = {}
for _name in dir(_op):
    if _name.startswith('OP_'):
        _val = getattr(_op, _name)
        if isinstance(_val, int):
            OPCODE_NAMES[_val] = _name[3:]  # Strip "OP_" prefix

# Regex to parse VICE 'm' (memory dump) output: ">C:3f83  xx xx xx xx  xx ..."
RE_MEM = re.compile(r'>C:3f83\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})\s+([\da-f]{2})', re.I)
# Regex to detect a watch/break hit: "#N (Stop on  store 3f87)"
RE_BREAK = re.compile(r'Stop on\s+store\s+3[Ff]87', re.I)
# Regex to parse one line of a multi-line 'm' dump: ">C:xxxx  XX XX ..."
RE_MEM_LINE = re.compile(r'>C:([\da-f]{4})\s+((?:[\da-f]{2}\s+){1,16})', re.I)

# Globals array layout (must match vm_fetch.s)
GLOBALS_BASE = 0xCC20
GLOBALS_COUNT = 256          # 256 x 16-bit
GLOBALS_BYTES = GLOBALS_COUNT * 2


def read_memory(sock, addr, length):
    """Read `length` bytes starting at `addr` via VICE 'm' command. Returns bytes."""
    end = addr + length - 1
    send_cmd(sock, f'm {addr:04X} {end:04X}')
    resp = recv_until_prompt(sock, 2.0)
    # Pre-allocate a sparse dict keyed by addr; some VICE versions emit lines
    # out of order or with gaps, so we reassemble by address rather than concat.
    chunks = {}
    for m in RE_MEM_LINE.finditer(resp):
        line_addr = int(m.group(1), 16)
        bs = bytes(int(b, 16) for b in m.group(2).split())
        chunks[line_addr] = bs
    out = bytearray(length)
    have = 0
    cur = addr
    while cur <= end:
        bs = chunks.get(cur)
        if bs is None:
            return None  # gap — caller should retry or skip
        take = min(len(bs), end - cur + 1)
        out[cur - addr:cur - addr + take] = bs[:take]
        have += take
        cur += take
    return bytes(out) if have == length else None


def diff_globals(prev, cur):
    """Return list of {rw, var, val} records for every global that changed.
    Values are decoded as signed int16 to match ScummVM's tracer convention."""
    if prev is None or cur is None or len(prev) != len(cur):
        return []
    out = []
    for i in range(GLOBALS_COUNT):
        a, b = prev[i*2:i*2+2], cur[i*2:i*2+2]
        if a != b:
            v = b[0] | (b[1] << 8)
            if v >= 0x8000:
                v -= 0x10000
            out.append({"rw": "w", "var": i, "val": v})
    return out


def send_cmd(sock, cmd):
    """Send a command and return all response data."""
    sock.sendall(cmd.encode() + b'\n')


def recv_until_prompt(sock, timeout=2.0):
    """Read from socket until we see '(C:$' prompt or timeout."""
    sock.settimeout(timeout)
    buf = b''
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            data = sock.recv(8192)
            if not data:
                break
            buf += data
            # VICE prompt looks like "(C:$xxxx) "
            if b'(C:$' in buf[-(len(data) + 20):]:
                break
        except socket.timeout:
            break
    return buf.decode('latin-1')


def main():
    parser = argparse.ArgumentParser(description='Trace SCUMM64 VM opcodes via VICE text monitor (JSONL output)')
    parser.add_argument('-o', '--output', help='Output file (default: stdout)')
    parser.add_argument('--host', default='127.0.0.1', help='VICE host')
    parser.add_argument('--port', type=int, default=6502, help='VICE remote monitor port')
    parser.add_argument('--duration', type=int, default=30, help='Trace duration in seconds')
    parser.add_argument('--room', type=int, default=0, help='Room number (metadata for output)')
    parser.add_argument('--scripts', type=int, nargs='+', metavar='ID',
                        help='Only trace these script IDs')
    parser.add_argument('--exclude-scripts', type=int, nargs='+', metavar='ID',
                        help='Exclude these script IDs from trace')
    parser.add_argument('--slots', type=int, nargs='+', metavar='N',
                        help='Only trace these slot numbers')
    parser.add_argument('--vars', action='store_true',
                        help='Snapshot globals each break and attach per-opcode '
                             'write deltas as vars=[...]. Roughly doubles per-break '
                             'I/O; use on focused scenarios.')
    args = parser.parse_args()

    script_filter = set(args.scripts) if args.scripts else None
    script_exclude = set(args.exclude_scripts) if args.exclude_scripts else None
    slot_filter = set(args.slots) if args.slots else None

    out = open(args.output, 'w') if args.output else sys.stdout

    print(f"Connecting to VICE at {args.host}:{args.port}...", file=sys.stderr)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.connect((args.host, args.port))
    except ConnectionRefusedError:
        print("Cannot connect. Start VICE with:", file=sys.stderr)
        print(f"  vice-jz.x64 -remotemonitor -remotemonitoraddress 127.0.0.1:{args.port} scumm64game.crt",
              file=sys.stderr)
        sys.exit(1)

    print("Connected.", file=sys.stderr)

    # Wake up VICE monitor and drain prompt
    send_cmd(sock, '')
    recv_until_prompt(sock, 1.0)

    # Delete any old watchpoints
    send_cmd(sock, 'del')
    recv_until_prompt(sock, 1.0)

    # Set watch on store to $3F87 (opcode trigger byte — written last)
    send_cmd(sock, 'watch store 3F87')
    resp = recv_until_prompt(sock, 1.0)
    print(f"Watch set: {resp.strip()}", file=sys.stderr)

    # Resume execution
    send_cmd(sock, 'x')

    filters = []
    if script_filter:
        filters.append(f"scripts={sorted(script_filter)}")
    if script_exclude:
        filters.append(f"exclude={sorted(script_exclude)}")
    if slot_filter:
        filters.append(f"slots={sorted(slot_filter)}")
    filter_str = f" Filters: {', '.join(filters)}." if filters else ""
    print(f"Tracing for {args.duration}s.{filter_str} Press Ctrl+C to stop early.", file=sys.stderr)

    start_time = time.time()
    seq = 0
    count = 0
    filtered = 0
    shadow = None       # Last globals snapshot (bytes) — diffed on next break
    pending = None      # Last emitted-eligible record awaiting var attribution
    var_read_fails = 0

    def emit(rec):
        print(json.dumps(rec), file=out)
        out.flush()

    try:
        while time.time() - start_time < args.duration:
            # Wait for watch break (VICE sends stop message)
            resp = recv_until_prompt(sock, 2.0)
            if not resp:
                continue

            if not RE_BREAK.search(resp):
                # Not a watch hit — might be timeout or other output
                continue

            # Read the 5-byte trace region
            send_cmd(sock, 'm 3F83 3F87')
            mem_resp = recv_until_prompt(sock, 1.0)

            m = RE_MEM.search(mem_resp)
            if not m:
                # Couldn't parse memory — resume and try again
                send_cmd(sock, 'x')
                continue

            slot = int(m.group(1), 16)
            script_id = int(m.group(2), 16)
            pc_hi = int(m.group(3), 16)
            pc_lo = int(m.group(4), 16)
            opcode = int(m.group(5), 16)

            seq += 1

            # --- vars: snapshot globals and attach diff to PENDING (= the
            # record whose opcode just finished). Done before the resume so
            # the read still reflects post-opcode state. The shadow is
            # maintained whether or not the current break passes filters,
            # otherwise filtered-out write-opcodes would silently corrupt
            # later diffs.
            if args.vars:
                cur_globals = read_memory(sock, GLOBALS_BASE, GLOBALS_BYTES)
                if cur_globals is None:
                    var_read_fails += 1
                else:
                    if pending is not None and shadow is not None:
                        diffs = diff_globals(shadow, cur_globals)
                        if diffs:
                            pending["vars"] = diffs
                    shadow = cur_globals

            # Emit pending now that vars (if any) have been attached.
            if pending is not None:
                emit(pending)
                count += 1
                pending = None

            # Apply filters
            skip = False
            if slot_filter and slot not in slot_filter:
                skip = True
            if script_filter and script_id not in script_filter:
                skip = True
            if script_exclude and script_id in script_exclude:
                skip = True

            if skip:
                filtered += 1
            else:
                vm_pc = (pc_hi << 8) | pc_lo
                name = OPCODE_NAMES.get(opcode, f"???_0x{opcode:02X}")

                record = {
                    "seq": seq,
                    "room": args.room,
                    "slot": slot,
                    "script": script_id,
                    "pc": vm_pc,
                    "op": f"0x{opcode:02X}",
                    "name": name,
                }
                if args.vars:
                    # Hold for next iteration to attach what THIS opcode writes.
                    pending = record
                else:
                    emit(record)
                    count += 1

            # Resume execution
            send_cmd(sock, 'x')

    except KeyboardInterrupt:
        pass

    # Flush any unattributed pending record (final opcode of the trace; we
    # never saw the break that would tell us what it wrote).
    if pending is not None:
        emit(pending)
        count += 1

    elapsed = time.time() - start_time
    msg = f"\nTraced {count} opcodes in {elapsed:.1f}s (seq={seq})"
    if filtered:
        msg += f", {filtered} filtered out"
    if args.vars and var_read_fails:
        msg += f", {var_read_fails} globals reads failed"
    print(msg, file=sys.stderr)

    sock.close()
    if args.output:
        out.close()


if __name__ == '__main__':
    main()
