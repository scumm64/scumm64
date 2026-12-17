#!/usr/bin/env python3
"""Dump the orphan-slot lifecycle ring from a running SCUMM64 cart.

Companion to game/orphan_trace_main.s (the emitter) and the three hooks in
vm/vm_slot_helpers.s, all compiled only by `make ORPHANTRACE=1`.  The ring
records the whole life of every VM slot after a room change so the origin of
room 77's unkillable `SCRIPT_ID_TABLE == 0` instances can be read off rather
than guessed at.

  cd src && make GAME=mi1-ega ORPHANTRACE=1
  # run it, do the repro, quit touching it, THEN:
  python3 tools/emulator/dump_orphan_trace.py --port 6511

Run the repro with NO monitor connection open: VICE halts the machine for as
long as one is (memory/feedback_vice_monitor_halts_while_connected), so a
poller does not observe the game, it stops it.  One short session at the end
is the whole point of a fill-and-stop ring.

VERDICT.  With --analyse (the default) every LIVE0 record -- a slot caught
running with no script id, which is what makes an instance unkillable -- is
classified by what last happened to that slot:

  prior ALLOC, id 0     allocated id-less.  Mechanism (A): a caller staged
                        INIT_SCRIPT_ID = 0.  The ALLOC record's ret= names
                        the vm_rom.c call site, which is the answer.
                        NOTE this is also the LEGITIMATE shape for a room-
                        object verb script and for the recursive-start path
                        that stages 0 and stamps the real id afterwards; a
                        LIVE0 means that stamp did not happen.

  prior ALLOC, id != 0  id stripped while live.  Mechanism (B) with no
                        intervening death recorded: the slot was allocated
                        WITH an id and lost it without ever reading dead to
                        the per-frame scan.

  prior STRIP           resurrected after a strip.  Mechanism (B) classic:
                        the slot read dead (so the cleanup zeroed its id),
                        then its STATE came back -- restore_slot_4_7_region
                        is the standing suspect.  The STRIP record carries
                        the id it used to have.

  prior SLOTSTOP/STOPSCR  resurrected after a clean stop.  The slot was
                        properly halted and its STATE came back anyway.

In every case but the first, the record pair names the id that was lost --
which is what `STOP_SCRIPT n` then fails to match forever after.

Layout notes: the ring ($F800-$F9FF) is RAM under the KERNAL, so reading it
needs `bank ram` -- without it the monitor hands back KERNAL ROM that decodes
as plausible garbage.  The one state byte lives apart from the ring, in
EasyFlash cart RAM at $DFEF, and reading THAT needs `bank default` (and a
`bank ram` left over from a previous read makes $DFxx come back as $FF -- see
memory/feedback_vice_monitor_bank_is_sticky).  See vm/orphantrace.inc.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import os
import sys

sys.path.insert(0, str(TOOLS))

from vice_monitor import TextVICEMonitor

RING_BASE = 0xF800
RECSIZE = 8
MAXREC = 64

ORPHANTRACE_INDEX = 0xDFEF   # next record, or 0xFF = disarmed/full

# Must match vm/orphantrace.inc.  Bit 7 set = raised from Bank 17, so +6/+7
# is a return address rather than the slot's STATE byte.
EVENTS = {
    0x81: "ALLOC",
    0x83: "SLOTSTOP",
    0x84: "STOPSCR",
    0x02: "STRIP",
    0x05: "LIVE0",
}
VM_ORIGIN = 0x80


def load_labels(path):
    """Parse a cc65 VICE label file into a sorted [(addr, name)] list."""
    out = []
    try:
        with open(path) as fh:
            for line in fh:
                parts = line.split()
                # `al 00B6E9 .some_symbol`
                if len(parts) >= 3 and parts[0] == "al":
                    try:
                        out.append((int(parts[1], 16), parts[2].lstrip(".")))
                    except ValueError:
                        pass
    except OSError:
        return []
    out.sort()
    return out


def resolve(labels, addr):
    """Nearest preceding symbol, as `name+off`."""
    if not labels:
        return ""
    lo, hi = 0, len(labels)
    while lo < hi:
        mid = (lo + hi) // 2
        if labels[mid][0] <= addr:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return ""
    base, name = labels[lo - 1]
    off = addr - base
    # vm_rom.lbl carries only EXPORTED symbols, and vm_rom.c compiles to one
    # long run of static functions between them, so the gaps are large.  A
    # tight cap here silently blanks the most interesting field on the record
    # that matters most; 8 KB names the enclosing exported routine instead.
    if off > 0x2000:
        return ""
    return name if off == 0 else "%s+%d" % (name, off)


def decode(raw, limit):
    out = []
    for i in range(min(limit, len(raw) // RECSIZE)):
        r = raw[i * RECSIZE:(i + 1) * RECSIZE]
        out.append({
            "type": r[0],
            "slot": r[1],
            "id":   r[2],
            "pc":   r[3] | (r[4] << 8),
            "bank": r[5],
            "aux":  r[6] | (r[7] << 8),   # ret addr, or STATE in the low byte
            "raw":  r,
        })
    return out


def analyse(recs):
    """Classify every LIVE0 record by what last happened to that slot.

    A slot running with no id is what makes an instance unkillable, but it is
    not by itself a defect -- object verb scripts run that way on purpose.
    What the classification turns on is whether anything ASKED for an id-less
    slot, or whether a slot that had an id lost it.  See the module docstring.
    """
    STRUCTURAL = ("ALLOC", "SLOTSTOP", "STOPSCR", "STRIP")
    last = {}          # slot -> (index, record) of its last structural event
    findings = []
    for i, r in enumerate(recs):
        name = EVENTS.get(r["type"])
        if name in STRUCTURAL:
            last[r["slot"]] = (i, r)
        elif name == "LIVE0":
            prev = last.get(r["slot"])
            if prev is None:
                verdict, lost = "unknown (no prior event in ring)", None
            else:
                pname = EVENTS.get(prev[1]["type"])
                pid = prev[1]["id"]
                if pname == "ALLOC" and pid == 0:
                    verdict, lost = "allocated id-less", None
                elif pname == "ALLOC":
                    verdict, lost = "id stripped WHILE LIVE", pid
                elif pname == "STRIP":
                    verdict, lost = "RESURRECTED after strip", pid
                else:
                    verdict, lost = "RESURRECTED after a clean stop", pid
            findings.append((i, r, verdict, lost, prev))
    return findings


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=6502)
    ap.add_argument("--arm", action="store_true",
                    help="re-arm the ring (reset pointer) and exit")
    ap.add_argument("--slot", type=int, default=None,
                    help="show only records for this VM slot")
    ap.add_argument("--max", type=int, default=MAXREC,
                    help="max records to show")
    ap.add_argument("--labels", default=None,
                    help="vm_rom.lbl to resolve ret= addresses "
                         "(default: src/vm_rom.lbl next to this tool)")
    ap.add_argument("--raw", action="store_true", help="also print record bytes")
    ap.add_argument("--no-analyse", dest="analyse", action="store_false",
                    help="skip the LIVE0 verdict section")
    args = ap.parse_args()

    lbl = args.labels
    if lbl is None:
        lbl = os.path.join(str(TOOLS),
                           "..", "src", "vm_rom.lbl")
    labels = load_labels(lbl)

    m = TextVICEMonitor(port=args.port)
    if not m.connect():
        sys.exit("could not connect to the VICE monitor on port %d" % args.port)
    try:
        # $DFEF is EasyFlash cart RAM, reachable only under `bank default`.
        m._command("bank default")

        if args.arm:
            m.write_memory(ORPHANTRACE_INDEX, bytes([0]))
            print("armed: ring index reset to 0")
            return

        idx = m.read_memory(ORPHANTRACE_INDEX, ORPHANTRACE_INDEX)[0]
        if idx == 0xFF:
            print("ring is FULL/disarmed -- showing all %d records" % MAXREC)
            nrec = MAXREC
        else:
            nrec = idx
            print("armed, %d records so far" % nrec)
        if nrec == 0:
            print("nothing captured. Is this an instrumented build "
                  "(make ORPHANTRACE=1), and has a room change happened "
                  "since boot?")
            return

        # The ring is under the KERNAL; without `bank ram` this reads ROM.
        m._command("bank ram")
        raw = m.read_memory(RING_BASE, RING_BASE + nrec * RECSIZE - 1)
        recs = decode(raw, nrec)
    finally:
        m.resume()
        m.disconnect()

    print()
    print("  #   event     slot  id   PC     bank  detail")
    for i, r in enumerate(recs[:args.max]):
        if args.slot is not None and r["slot"] != args.slot:
            continue
        name = EVENTS.get(r["type"], "?%02X" % r["type"])
        if r["type"] & VM_ORIGIN:
            sym = resolve(labels, r["aux"])
            detail = "ret=$%04X %s" % (r["aux"], sym)
        else:
            detail = "state=%d" % (r["aux"] & 0xFF)
        line = "%4d  %-9s %2d   %3d  $%04X  %3d   %s" % (
            i, name, r["slot"], r["id"], r["pc"], r["bank"], detail)
        if args.raw:
            line += "  |" + " ".join("%02X" % b for b in r["raw"])
        print(line)

    if not args.analyse:
        return
    findings = analyse(recs)
    print()
    print("=== LIVE0 verdicts (slots caught running with no script id) ===")
    if not findings:
        print("none -- no slot ran id-less in this window.")
        return
    for i, r, verdict, lost, prev in findings:
        print("#%-4d slot %2d  PC $%04X bank %3d  ->  %s%s"
              % (i, r["slot"], r["pc"], r["bank"], verdict,
                 "" if lost is None else "  (lost id %d)" % lost))
        if prev is None:
            print("        no prior event for this slot in the ring -- "
                  "re-arm closer to the repro")
            continue
        pi, pr = prev
        pname = EVENTS.get(pr["type"], "?%02X" % pr["type"])
        detail = ""
        if pr["type"] & VM_ORIGIN:
            detail = "ret=$%04X %s" % (pr["aux"], resolve(labels, pr["aux"]))
        print("        prior #%-4d %-9s id=%-3d PC $%04X  %s"
              % (pi, pname, pr["id"], pr["pc"], detail))
    print()
    print("'allocated id-less' is mechanism (A): the prior ALLOC's ret= is the "
          "call site that\nasked for a slot with no id.  Everything else is "
          "mechanism (B): a slot that HAD an id\nlost it, and the lost id is "
          "the one STOP_SCRIPT can never match again.")


if __name__ == "__main__":
    main()
