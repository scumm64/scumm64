#!/usr/bin/env python3
"""Audit the converted corpus for eval-stack depth at the arithmetic/logic opcodes.

WHY: six of the ten opcodes at 0x20-0x29 have incomplete STACK_PTR coverage and
silently write no result past a certain eval-stack depth.  The break points
differ per opcode:

    OP_LE OP_GE OP_AND OP_OR  specialise after-decrement depths 1,2,3 and have
                              NO generic fallback -> break at ENTRY depth >= 5
    OP_NOT (unary, no pop)    specialises depths 1,2,3,4, no fallback -> >= 5
    OP_NEG (unary, no pop)    specialises depths 1,2,3,  no fallback -> >= 4
    OP_EQ OP_NE OP_LT OP_GT   have a vm_binop_read fallback -> correct at any depth

The eval stack is 8 x 16-bit at $40AC (rom/romcall.h), so depths 5..8 are
representable and the defect is reachable by construction, not only via the
stale-SP route the OP_EQ comment describes.  This answers whether the converted
corpus actually gets there.

METHOD -- successor test, not simulation.  An operator leaves exactly one value
on the stack.  If the very next instruction drains it (JZ, JNZ, STG, STL, ...),
the operator's result WAS the whole expression, so the operator ran at the
bottom of a statement-level expression: entry depth 2 for a binary op, 1 for a
unary one.  An operator at entry depth >= 5 is by definition nested under two or
more other operators, so its result is consumed by another OPERATOR, never by a
drain.  Classifying each site by its successor therefore decides the question
with no per-opcode stack model at all.

    site followed by a drain      -> entry depth 2 (binary) / 1 (unary): SAFE
    site followed by an operator  -> nested: needs inspection

WHY NOT SIMULATE: a first version of this script tracked depth with a per-opcode
net-effect table and was abandoned as unsound.  Many handlers pop CONDITIONALLY
on the opcode variant or sub-op (`_vm_op_setstate` pops only for the var form;
the four putActorInRoom forms share one handler that decodes at run time which
operands are variables), so a static per-opcode net effect does not exist.  That
version reported OP_LE reaching depth 8 -- pure artefact: it had GETDIST as
push-1 when `_vm_handle_getdist` pops 2 and pushes 1 (net -1), which inflated
depth by 2 per iteration of room 3's LS_200 wait loop.  If you reintroduce a
simulation, reintroduce its validation gate with it (depth never negative, <= 8
slots, 0 at every terminal).

DECODING -- and a CORRECTION to what an earlier version of this comment said.
It claimed `scumm2mi64.util.instruction_size` "returns 1 for the variable-length
sub-op opcodes".  That is wrong and unfair to a correct API.  The truth:

  * WAIT (0xAE), LOADSTR_LIT (0x7B), VERB_OPS (0x7A) and LDTAB (0xA6) are
    decoded EXPLICITLY inside instruction_size from their operands.
  * ACTOROPS (0x13) and CLASSOFIS (0x70) are genuinely absent from
    OPCODE_SIZES -- but they are covered by the PER-POSITION override, the
    `_collision_sizes` map that every scripts.json carries (room 87 records
    0x13 at offsets 9, 20, 24, 40 with sizes 3, 4, 5, 5).  The converter emits
    those sizes, and adjust_message_ids passes them.

So the real trap is a CALLER error, not an API defect: call it as
`util.instruction_size(code, pc, data["_collision_sizes"])`.  Omitting the
third argument makes every ACTOROPS decode as 1 byte, the walk desyncs at the
first one and then reads operand bytes as opcodes -- which produced 621 bogus
"depth went negative" findings on the first run of this script (room_001_beach
$003F ACTOROPS_COSTUME is 4 bytes, not 1).

This script uses disasm_mi64.Disassembler.decode_one instead, which needs no
such argument because it decodes all the variable-length forms itself; passing
the override to util.instruction_size would work equally well.

Usage:  python3 tools/checks/audit_eval_depth.py [--game mi1-ega] [-v]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import collections
import glob
import json
import os
import sys

sys.path.insert(0, str(TOOLS))
from disasm_mi64 import OPCODES, Disassembler                     # noqa: E402

NAME = {v: n for v, (n, _s, _f) in OPCODES.items()}

# Opcodes with no generic fallback -> name: entry depth at which they break.
BROKEN = {"LE": 5, "GE": 5, "AND": 5, "OR": 5, "NOT": 5, "NEG": 4}
SAFE = {"EQ", "NE", "LT", "GT"}
AUDITED = set(BROKEN) | SAFE

# Instructions that consume exactly the one value an operator left behind.
DRAIN = {"JZ", "JNZ", "STG", "STL", "STG_INDEXED", "STA_INDEXED", "STBITVAR_V",
         "DROP"}
# Block enders: stop the linear walk.
STOPS = {"STOP", "JMP", "CHAIN_LOCAL", "CHAIN_GLOBAL"}


def decode_stream(dis, code, starts, limit=None):
    """Linear decode from each script start. Returns {offset: (name, size)}."""
    stream = {}
    end = limit if limit is not None else len(code)
    for s in sorted(set(starts)):
        pc = s
        while pc < end:
            if pc in stream:
                break                       # already walked from here
            try:
                nm, _h, sz, _x = dis.decode_one(pc)
            except Exception:                                    # noqa: BLE001
                break
            if sz <= 0:
                break
            name = NAME.get(code[pc], nm)
            stream[pc] = (name, sz)
            if name in STOPS:
                break
            pc += sz
    return stream


def room_sources(root):
    out = []
    for p in (sorted(glob.glob(os.path.join(root, "rooms", "*", "scripts.json")))
              + sorted(glob.glob(os.path.join(root, "orphan", "*", "scripts.json")))):
        try:
            d = json.load(open(p))
        except Exception:                                        # noqa: BLE001
            continue
        code = d.get("bytecode")
        if not code:
            continue
        starts = [d[k] for k in ("entry_script", "exit_script")
                  if isinstance(d.get(k), int)]
        starts += [e["offset"] for e in (d.get("object_scripts") or [])
                   if isinstance(e, dict) and "offset" in e]
        starts += [e["offset"] for e in (d.get("local_scripts") or [])
                   if isinstance(e, dict) and "offset" in e]
        dis = Disassembler(code, d.get("messages") or [],
                           d.get("_collision_sizes") or {})
        out.append((os.path.basename(os.path.dirname(p)), code, dis, starts, None))
    return out


def global_sources(root):
    """Global scripts from the SHIPPED blob + its per-script index."""
    idx_p = os.path.join(root, "global_scripts", "index.json")
    bin_p = os.path.join(root, "global_scripts", "global_scripts.bin")
    if not (os.path.exists(idx_p) and os.path.exists(bin_p)):
        return []
    idx = json.load(open(idx_p))
    blob = list(open(bin_p, "rb").read())
    # index.json's `offset` is WITHIN-BANK, not a file offset: the blob is the
    # 8 gscript banks concatenated starting at BANK_GSCRIPT (34, rom/romcall.h),
    # so file offset = (bank - 34) * 16384 + offset.  Using the raw offset makes
    # 161 of 170 scripts decode as garbage -- an `OR` as a script's first
    # instruction is the tell.  Validated by GSCRIPT_BASE_BANK below: with the
    # correct base every one of the 170 scripts decodes cleanly to a terminator.
    base = min(e["bank"] for e in idx.values() if isinstance(e.get("bank"), int))
    out = []
    for num, e in sorted(idx.items(), key=lambda kv: int(kv[0])):
        off, n, bank = e.get("offset"), e.get("bytecode_size"), e.get("bank")
        if not all(isinstance(v, int) for v in (off, n, bank)):
            continue
        fo = (bank - base) * 0x4000 + off
        code = blob[fo:fo + n]
        if len(code) != n:
            continue
        out.append((f"SC_{int(num):03d}", code, Disassembler(code, [], {}),
                    [0], len(code)))
    return out


def decode_is_clean(dis, code):
    """True if a linear decode from 0 lands exactly on the end, on a terminator.

    Validation gate: a mis-sliced or mis-decoded script almost never does.  Used
    to prove the global-script slicing above (170/170 clean with the right bank
    base, 9/170 with the wrong one).
    """
    pc = 0
    while pc < len(code):
        try:
            nm, _h, sz, _x = dis.decode_one(pc)
        except Exception:                                        # noqa: BLE001
            return False
        if sz <= 0:
            return False
        name = NAME.get(code[pc], nm)
        if pc + sz == len(code):
            return name in STOPS
        pc += sz
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    root = os.path.join(str(ROOT),
                        "data", a.game)
    srcs = room_sources(root) + global_sources(root)
    if not srcs:
        print(f"no converted scripts found under data/{a.game}")
        return 2

    # --- validation gate: every self-contained script must decode cleanly ---
    unclean = [s[0] for s in srcs if s[0].startswith("SC_")
               and not decode_is_clean(s[2], s[1])]
    if unclean:
        print(f"*** {len(unclean)} global script(s) do NOT decode cleanly to a "
              f"terminator - slicing or decoder is wrong, verdict untrustworthy:")
        print(f"      {', '.join(unclean[:20])}")
        print()
    else:
        print("  decode validation: OK (every global script decodes cleanly to "
              "a terminator)\n")

    sites = []
    for label, code, dis, starts, limit in srcs:
        stream = decode_stream(dis, code, starts, limit)
        for pc, (n, sz) in stream.items():
            if n in AUDITED:
                nxt = stream.get(pc + sz)
                sites.append((label, pc, n, nxt[0] if nxt else "<end>"))

    nglob = sum(1 for s in srcs if s[0].startswith("SC_"))
    print(f"{a.game}: {len(srcs)-nglob} room/orphan blobs + {nglob} global "
          f"scripts; {len(sites)} audited opcode sites\n")

    succ = collections.Counter()
    for _label, _pc, n, nn in sites:
        succ[(n, nn)] += 1
    tot = collections.Counter()
    for (n, _nn), c in succ.items():
        tot[n] += c

    print(f"  {'op':5s} {'sites':>6s} {'drained':>8s} {'breaks@':>8s}  non-drain successors")
    nested = []
    for n in sorted(AUDITED, key=lambda x: (x not in BROKEN, x)):
        if not tot[n]:
            print(f"  {n:5s} {0:6d} {'-':>8s} {str(BROKEN.get(n,'-')):>8s}  (absent from corpus)")
            continue
        rows = [(c, nn) for (m, nn), c in succ.items() if m == n]
        drained = sum(c for c, nn in rows if nn in DRAIN)
        other = sorted(((nn, c) for c, nn in rows if nn not in DRAIN),
                       key=lambda t: -t[1])
        mark = "  <<< NESTED, INSPECT" if (other and n in BROKEN) else ""
        print(f"  {n:5s} {tot[n]:6d} {drained:8d} {str(BROKEN.get(n,'-')):>8s}  {other}{mark}")
        if n in BROKEN and other:
            nested += [s for s in sites if s[2] == n and s[3] not in DRAIN]

    print()
    if nested:
        print(f"*** {len(nested)} site(s) of a fallback-less opcode are nested "
              f"under another operator - each needs its depth checked by hand:")
        for label, pc, n, nn in sorted(nested)[:40]:
            print(f"      {label} @{pc} (${pc:04X}) {n} -> {nn}")
        return 1

    print(f"  VERDICT: every site of every fallback-less opcode "
          f"({', '.join(sorted(BROKEN))}) is")
    print("  immediately drained, i.e. runs at the bottom of a statement-level")
    print("  expression (entry depth 2 binary / 1 unary). The defect is LATENT in")
    print("  this corpus: not reachable through expression nesting the converter")
    print("  emits, only through a stale slot SP.")

    if a.verbose:
        print("\n  all sites of the fallback-less opcodes:")
        for label, pc, n, nn in sorted(sites):
            if n in BROKEN:
                print(f"      {label:28s} @{pc:5d} (${pc:04X})  {n:4s} -> {nn}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
