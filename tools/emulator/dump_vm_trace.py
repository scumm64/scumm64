#!/usr/bin/env python3
"""Dump the one-shot VM opcode trace ring from a running SCUMM64 cart.

Companion to src/vm/vm_trace.s, which is compiled only by `make VMTRACE=1`.
The ring records every opcode a filtered VM slot executes after a room
change, so a script's actual control flow can be read off directly instead
of inferred from watchpoints.

  # build an instrumented cart, run it, reach the room, then:
  python3 tools/emulator/dump_vm_trace.py --port 6511

Each line shows where the opcode STARTED, what it was, and where the PC went
next.  A `-> JUMP` marker flags any transition that is not simply
start+length, which is what makes a mis-taken branch obvious at a glance:

  #041  $0073  LDI 8              -> $0076
  #042  $0076  GT                 -> $0077   ev=[00 08] sp=1
  #043  $0077  JZ $00C6           -> $00C6   -> JUMP taken

Read a compare's OPERANDS off the PRECEDING record's ev=[...] (the two
pushes that fed it) and its VERDICT off its own ev[0]; the following jump's
destination says what the VM did with that verdict.

Layout notes: the ring ($F800-$F9FF) is RAM under the KERNAL, so reading it
needs `bank ram` -- without it the monitor hands back KERNAL ROM that decodes
as plausible garbage.  The one state byte lives apart from the ring, in
EasyFlash cart RAM at $DFEF, and reading THAT needs `bank default` (and a
`bank ram` left over from a previous read makes $DFxx come back as $FF -- see
memory/feedback_vice_monitor_bank_is_sticky).  See src/vm/vmtrace.inc.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import os
import sys

sys.path.insert(0, str(TOOLS))

from vice_monitor import TextVICEMonitor

try:
    from disasm_mi64 import OPCODES
except ImportError:  # pragma: no cover - disassembler is in the same dir
    OPCODES = {}

RING_BASE = 0xF800
RECSIZE = 8
MAXREC = 64

VMTRACE_INDEX = 0xDFEF   # next record, or 0xFF = disarmed/full


def op_name(op):
    entry = OPCODES.get(op)
    return entry[0] if entry else "OP_%02X" % op


def op_size(op):
    entry = OPCODES.get(op)
    return entry[1] if entry else None


def decode(raw, limit):
    """Decode up to *limit* trace records."""
    out = []
    for i in range(min(limit, len(raw) // RECSIZE)):
        r = raw[i * RECSIZE:(i + 1) * RECSIZE]
        out.append({
            "op": r[0],
            "pc_next": r[1] | (r[2] << 8),
            "slot": r[3],
            "depth": r[4],
            "ev0": r[5],
            "idx": r[6],
            "ev1": r[7],
        })
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=6502)
    ap.add_argument("--arm", action="store_true",
                    help="re-arm the ring (reset pointer, set armed) and exit")
    ap.add_argument("--slot", type=int, default=None,
                    help="show only records from this VM slot")
    ap.add_argument("--max", type=int, default=256, help="max records to show")
    ap.add_argument("--raw", action="store_true", help="also print record bytes")
    args = ap.parse_args()

    m = TextVICEMonitor(port=args.port)
    if not m.connect():
        sys.exit("could not connect to the VICE monitor on port %d" % args.port)
    try:
        # $DFEF is EasyFlash cart RAM, reachable only under `bank default`.
        m._command("bank default")

        if args.arm:
            m.write_memory(VMTRACE_INDEX, bytes([0]))
            print("armed: trace index reset to 0")
            return

        idx = m.read_memory(VMTRACE_INDEX, VMTRACE_INDEX)[0]
        if idx == 0xFF:
            print("ring is FULL/disarmed -- showing all %d records" % MAXREC)
            nrec = MAXREC
        else:
            nrec = idx
            print("armed, %d records so far" % nrec)
        if nrec == 0:
            print("nothing captured. Is this an instrumented build "
                  "(make VMTRACE=1), and has a room change happened since boot?")
            return

        # The ring is under the KERNAL; without `bank ram` this reads ROM.
        m._command("bank ram")
        raw = m.read_memory(RING_BASE, RING_BASE + nrec * RECSIZE - 1)
        recs = decode(raw, min(nrec, args.max))

        prev_next = None
        for i, r in enumerate(recs):
            if args.slot is not None and r["slot"] != args.slot:
                prev_next = r["pc_next"]
                continue
            start = prev_next
            size = op_size(r["op"])
            marker = ""
            if start is not None and size is not None:
                if r["pc_next"] != (start + size) & 0xFFFF:
                    marker = "   -> JUMP taken"
            start_s = "$%04X" % start if start is not None else "  ?  "
            line = "#%03d  %s  %-18s -> $%04X   ev=[%d %d] idx=%d sp=%d sl=%d%s" % (
                i, start_s, op_name(r["op"]), r["pc_next"],
                r["ev0"], r["ev1"], r["idx"], r["depth"], r["slot"], marker)
            if args.raw:
                line += "  |" + " ".join(
                    "%02X" % b for b in raw[i * RECSIZE:(i + 1) * RECSIZE])
            print(line)
            prev_next = r["pc_next"]
    finally:
        m.resume()
        m.disconnect()


if __name__ == "__main__":
    main()
