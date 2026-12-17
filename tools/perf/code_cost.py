#!/usr/bin/env python3
"""Per-function byte cost for a cc65 C file — the tool that found 1,385 B of
duplicated compare code in Bank 17.

WHY THIS EXISTS.  Nothing else in the toolchain reports cost below file
granularity.  `game.map` gives per-.o segment sizes, so a single 8.8 KB
function (vm_rom.c's _vm_step_impl) or a 10.6 KB file (game.c) reads as one
opaque blob and a kilobyte of duplication inside it is invisible.  A 16 KB bank
with no per-item accounting will hide that indefinitely.

METHOD: compile with `cc65 -g` (emits `.dbg line` records), assemble with
`ca65 -g -l` (listing with addresses), then sum the listing's offset deltas
between consecutive `.dbg line` records to get bytes-per-C-line.  Lines are
then folded into the enclosing C function.  Costs are per SEGMENT, because a
file's bytes can land in CODE (MAIN's budget), HICODE/RODATA/DATA (HITAIL's)
or BSS (HIRAM's), and those are separate budgets.

ACCURACY CAVEAT: `-g` can perturb codegen slightly, and the figures are from a
standalone compile rather than the linked build, so treat them as a RANKING,
not as exact linked sizes.  Cross-check a candidate against `game.map`'s
per-.o segment totals before acting on it.  Ranking is what you want anyway:
the point is to find the whales.

Usage:
    python3 tools/perf/code_cost.py src/game/game.c
    python3 tools/perf/code_cost.py src/vm/vm_rom.c --flags=-Oi   # note the `=`: argparse
    python3 tools/perf/code_cost.py src/game/game.c --lines   # per-line, not folded
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import collections
import os
import re
import subprocess
import sys
import tempfile

SRC = os.path.join(str(ROOT), "src")
INC = ["-I", "game", "-I", "gfx", "-I", "rom", "-I", "util", "-I", "vm"]


def build_listing(cfile, flags, tmp):
    base = os.path.basename(cfile).replace(".c", "")
    s = os.path.join(tmp, base + ".s")
    lst = os.path.join(tmp, base + ".lst")
    obj = os.path.join(tmp, base + ".o")
    cc = ["cc65", "-g", "-t", "c64"] + flags + INC + ["-o", s, cfile]
    r = subprocess.run(cc, cwd=SRC, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"cc65 failed:\n{r.stdout}\n{r.stderr}")
    r = subprocess.run(["ca65", "-g", "-I", "game", "-I", "vm", "-l", lst,
                        "-o", obj, s], cwd=SRC, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"ca65 failed:\n{r.stdout}\n{r.stderr}")
    return lst


def parse(lst, cname):
    """Returns {(segment, line): bytes}, by COUNTING EMITTED BYTES.

    Do not go back to differencing the address column: ca65 listings put the
    include/macro nesting DEPTH in the second column, and macro *definitions*
    all sit at offset 000000r, so the deltas accumulate garbage.  That version
    reported 44,608 B for game.c, whose linked CODE is 10,638 -- 4x over.
    Counting the hex bytes column is immune to the offset resets.

    Listing layout:  <6-hex offset>r <depth>  <hex bytes>  <TAB> <source>
    A byte token is two hex digits OR `rr`, which marks a byte whose value is
    a relocation the linker fills in -- still a byte, so it must be counted.
    """
    cost = collections.Counter()
    cur_line = None
    cur_seg = "CODE"
    # Layout:  <6-hex offset>[r] <depth>  <byte field>   <source>
    # The source column is reached by SPACES for a top-level directive and by a
    # TAB after an instruction's bytes, so do NOT split on the tab: that puts
    # `.segment` in the prefix and every segment switch is missed (the symptom
    # was game.c reporting 100% CODE while the linked .o has CODE+HICODE+LOWCODE).
    # Instead consume the byte field token-wise: a byte is two hex digits or
    # `rr` (a relocation the linker fills in — still a byte).
    head = re.compile(r'^([0-9A-Fa-f]{6})r?\s+(\d+)\s\s(.*)$')
    bytes_then_src = re.compile(
        r'^((?:(?:[0-9A-F]{2}|rr) )*(?:[0-9A-F]{2}|rr)?)\s*(.*)$')
    for raw in open(lst):
        m = head.match(raw.rstrip("\n"))
        if not m:
            continue
        bm = bytes_then_src.match(m.group(3))
        bytefield, src = bm.group(1), bm.group(2)
        sg = re.search(r'\.segment\s+"([^"]+)"', src)
        if sg:
            cur_seg = sg.group(1)
            continue
        d = re.search(r'\.dbg\s+line, "([^"]*)", (\d+)', src)
        if d:
            # only attribute lines of the file under test, not its headers
            cur_line = (int(d.group(2))
                        if os.path.basename(d.group(1)) == cname else None)
            continue
        nb = len(re.findall(r'(?:[0-9A-F]{2}|rr)', bytefield))
        if nb and cur_line is not None:
            cost[(cur_seg, cur_line)] += nb
    return cost


def map_check(rel):
    """Linked per-segment sizes for this .o from game.map, for a sanity gate."""
    mp = os.path.join(SRC, "game.map")
    if not os.path.exists(mp):
        return {}
    want = os.path.basename(rel).replace(".c", ".o")
    out, cur = {}, None
    for line in open(mp):
        if line.startswith("Segment list:"):
            break
        m = re.match(r'^(\S+\.o):', line)
        if m:
            cur = m.group(1)
            continue
        m = re.match(r'\s+(\S+)\s+Offs=\S+\s+Size=([0-9A-F]+)', line)
        if m and cur == want:
            out[m.group(1)] = int(m.group(2), 16)
    return out


def functions(path):
    """[(start_line, end_line, name)] from a crude but adequate C scan."""
    lines = open(path).read().split("\n")
    heads = []
    for i, l in enumerate(lines):
        # a definition starts at column 0, has a '(' and is not a ';' decl
        if re.match(r'^[A-Za-z_][A-Za-z0-9_ \*]*\**\s*[A-Za-z_][A-Za-z0-9_]*\s*\(', l) \
           and ";" not in l and not l.startswith("#"):
            heads.append((i + 1, re.sub(r'\s*\(.*', '', l).split()[-1].lstrip("*")))
    out = []
    for k, (ln, nm) in enumerate(heads):
        end = heads[k + 1][0] - 1 if k + 1 < len(heads) else len(lines)
        out.append((ln, end, nm))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cfile")
    ap.add_argument("--flags", default="-O")
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--lines", action="store_true", help="per-line, not folded")
    a = ap.parse_args()

    path = a.cfile if os.path.isabs(a.cfile) else os.path.abspath(a.cfile)
    rel = os.path.relpath(path, SRC)
    cname = os.path.basename(path)

    with tempfile.TemporaryDirectory() as tmp:
        lst = build_listing(rel, a.flags.split(), tmp)
        cost = parse(lst, cname)

    by_seg = collections.Counter()
    for (seg, _ln), n in cost.items():
        by_seg[seg] += n
    total = sum(by_seg.values())
    print(f"{rel}  ({a.flags})   {total} B attributed")
    print("  per segment: " + "  ".join(f"{s}={n}" for s, n in by_seg.most_common()))
    linked = map_check(rel)
    if linked:
        print("  linked (game.map): " + "  ".join(f"{s}={n}" for s, n in
                                                  sorted(linked.items())))
        CODEY = ("CODE", "HICODE", "LOWCODE")
        c_mine = sum(by_seg.get(k, 0) for k in CODEY)
        c_link = sum(linked.get(k, 0) for k in CODEY)
        if c_link:
            skew = 100.0 * (c_mine - c_link) / c_link
            tag = "OK" if abs(skew) < 12 else "*** SKEWED — do not trust ***"
            print(f"  code segments {c_mine} vs linked {c_link}: {skew:+.1f}% "
                  f"[{tag}]   (-g perturbs codegen; standalone != linked)")
    print()

    if a.lines:
        for (seg, ln), n in sorted(cost.items(), key=lambda kv: -kv[1])[:a.top]:
            print(f"  {n:6d} B  {seg:8s} line {ln}")
        return 0

    funcs = functions(path)
    rows = []
    for ln, end, nm in funcs:
        per = collections.Counter()
        for (seg, l), n in cost.items():
            if ln <= l <= end:
                per[seg] += n
        if sum(per.values()):
            rows.append((sum(per.values()), ln, end, nm, dict(per)))
    rows.sort(reverse=True)
    print(f"  {'bytes':>7s}  {'lines':>11s}  function / segments")
    for n, ln, end, nm, per in rows[:a.top]:
        segs = " ".join(f"{s}={v}" for s, v in sorted(per.items()))
        print(f"  {n:7d}  {ln:5d}-{end:<5d}  {nm}   [{segs}]")
    acct = sum(r[0] for r in rows)
    print(f"\n  {len(rows)} functions carry {acct} B; {total-acct} B outside any "
          f"(file-scope data, inter-function padding)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
