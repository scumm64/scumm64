#!/usr/bin/env python3
"""Reader-parity regression test: tools/convert/re/scumm_disasm.py vs descumm.

Disassembles every script of the active game (global SC, room EN/EX/LS,
every OC verb handler) with the in-repo reader the converter uses, and with
descumm, and compares instruction START OFFSETS.  A reader that reads the
wrong number of operand bytes for any opcode/sub-op desyncs: from that point
its offsets stop matching descumm's.  That is exactly the failure class the
OPCODE_SIZES invariant in CONTRIBUTING.md warns about, one layer down — and it is
silent in the converter (wrong bytes get decoded as opcodes).

Offset parity does NOT catch an opcode decoded with the right length but the
wrong meaning (0x70 lights was read as isSoundRunning for years).  Those need
a name-by-name review against ScummVM's opcode table.

Usage:
    python3 tools/checks/check_reader_parity.py            # active game ($SCUMM64_GAME)
    python3 tools/checks/check_reader_parity.py --game mi1-ega -v
    python3 tools/checks/check_reader_parity.py --max-desync N   # exit 1 if > N

Exit status: 0 if desynced segments <= --max-desync (default 0), else 1.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import contextlib
import io
import os
import re
import struct
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "convert/re"))

from game_paths import GamePaths  # noqa: E402
from scumm_reader import (descumm_flags, make_reader, oc_handlers,  # noqa: E402
                          scumm_version)

from toolpath import DESCUMM  # noqa: E402
_OFF_RE = re.compile(r"^\s*\[([0-9A-F]{4})\]", re.M)


def _segments(unpacked: Path):
    """Yield (label, dmp_path, code_start, seg_start, seg_end) per segment.

    Offsets are positions in the .dmp file.  code_start is where descumm's
    [0000] sits for SC/EN/EX/LS (after the block header); OC offsets are
    already file-relative in descumm's output.
    """
    for p in sorted(unpacked.glob("DISK*/LE/LF_*/SC_*.dmp")):
        d = p.read_bytes()
        if len(d) > 6:
            yield (f"{p.parent.name}/{p.stem}", p, 6, 6, len(d))
    for p in sorted(unpacked.glob("DISK*/LE/LF_*/RO/scripts/*.dmp")):
        d = p.read_bytes()
        hdr = 6 if d[4:6] in (b"EN", b"EX") else 7
        if len(d) > hdr:
            yield (f"{p.parents[2].name}/{p.stem}", p, hdr, hdr, len(d))
    for p in sorted(unpacked.glob("DISK*/LE/LF_*/RO/objects/*/OC.dmp")):
        d = p.read_bytes()
        for off, hb in oc_handlers(d):
            yield (f"{p.parents[3].name}/{p.parent.name}@{off:04X}",
                   p, 0, off, off + len(hb))


def _descumm(args):
    path, version, extra = args
    r = subprocess.run([DESCUMM, f"-{version}", *extra, "-o", "-i", "-e",
                        "-f", "-w", "-b", str(path)],
                       capture_output=True, text=True, errors="replace")
    return [int(m.group(1), 16) for m in _OFF_RE.finditer(r.stdout)]


def _descumm_v5_segment(args):
    """descumm -5 offsets for ONE segment's bytes.

    The unpacked .dmp files carry the v4 small header (u32 LE size + 2-char
    tag), which descumm -5 rejects ("Unknown script type!") without printing
    a single offset -- so until 2026-12-04 every v5 comparison ran against an
    empty list and passed (Indy4's 19 real desyncs went unseen).  A v5 script
    is a big-endian block: wrap the code in an 'SCRP' header and descumm's
    [0000] is the segment's first byte.  OC handlers go the same way, one
    handler at a time (their v5 OBCD container is gone from the tree)."""
    data, extra, tmpdir, i = args
    f = Path(tmpdir) / f"{i}.scrp"
    f.write_bytes(b"SCRP" + struct.pack(">I", len(data) + 8) + data)
    r = subprocess.run([DESCUMM, "-5", *extra, "-o", "-i", "-e", "-f", "-w",
                        "-b", str(f)],
                       capture_output=True, text=True, errors="replace")
    return [int(m.group(1), 16) for m in _OFF_RE.finditer(r.stdout)]


def _descumm_v3_height_bug(version, inst):
    """descumm -3 decodes print sub-op 6 as v5's operand-less SO_LEFT, but
    in v3 it is SO_HEIGHT with one word (script_v5.cpp:3524).  The reader
    is right; descumm loses sync two bytes later.  Tolerate exactly that:
    the desync must follow a print whose decode contains a height part."""
    return (version == 3 and inst.get("type") in ("print", "print_ego")
            and any(p.get("sub") == "height" for p in inst.get("parts", ())))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=None)
    ap.add_argument("--max-desync", type=int, default=0)
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()

    gp = GamePaths(a.game)
    version = scumm_version(gp.game)
    segs = list(_segments(gp.unpacked))
    files = sorted({s[1] for s in segs})
    cache = {p: p.read_bytes() for p in files}
    extra = descumm_flags(gp.game)
    with ThreadPoolExecutor(os.cpu_count() or 4) as ex:
        if version >= 5:
            with tempfile.TemporaryDirectory() as td:
                seg_ds = list(ex.map(_descumm_v5_segment, [
                    (cache[p][s0:s1], extra, td, i)
                    for i, (_, p, _c, s0, s1) in enumerate(segs)]))
        else:
            ds = dict(zip(files, ex.map(_descumm,
                                        [(f, version, extra) for f in files])))

    desync, known, causes, n_inst, empty = [], [], Counter(), 0, []
    for k, (label, path, code0, s0, s1) in enumerate(segs):
        data = cache[path]
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):  # reader chatter
            insts = make_reader(data[s0:s1], gp.game).disasm_all()
        n_inst += len(insts)
        mine = {s0 - code0 + i["offset"] for i in insts}
        if version >= 5:
            theirs = [s0 - code0 + o for o in seg_ds[k] if o < s1 - s0]
        else:
            theirs = [o for o in ds[path] if s0 - code0 <= o < s1 - code0]
        if not theirs and s1 > s0:
            empty.append(label)      # descumm read nothing: no comparison
            continue
        missing = sorted(set(theirs) - mine)
        if missing:
            first = missing[0]
            prev = [i for i in insts if s0 - code0 + i["offset"] < first]
            cause = (f"{prev[-1]['opcode']:02X} {prev[-1].get('type')}"
                     if prev else "start")
            row = (label, first, len(missing), len(theirs), cause)
            if prev and _descumm_v3_height_bug(version, prev[-1]):
                known.append(row)
                continue
            causes[cause] += 1
            desync.append(row)

    print(f"reader parity ({gp.game}, v{version}): {len(segs)} segments, "
          f"{n_inst} instructions, {len(desync)} desynced segments")
    if empty:
        # A segment descumm printed no offsets for was never compared.  That
        # is how the v5 check passed vacuously; it must fail, not pass.
        print(f"  {len(empty)} segments NOT COMPARED: descumm printed no "
              f"offsets (e.g. {', '.join(empty[:3])})")
    if known:
        print(f"  ({len(known)} more segments desync only because descumm -3 "
              f"reads print SO_HEIGHT without its word operand; not counted)")
    for c, n in causes.most_common():
        print(f"  {n:4d} x after {c}")
    if a.verbose:
        for d in desync + known:
            print(f"    {d[0]}: first miss @{d[1]:04X} "
                  f"({d[2]}/{d[3]} descumm offsets unmatched), after {d[4]}")
    return 0 if len(desync) <= a.max_desync and not empty else 1


if __name__ == "__main__":
    sys.exit(main())
