"""Bytecode-reader factory keyed on the active game's SCUMM dialect.

Every tool that decodes SCUMM bytecode goes through make_reader() instead of
constructing ScummV5Reader with a hardcoded version: the dialect is a game
fact (game.json "scumm_version"), and a hardcoded version=4 silently decodes
a v3 game through v4 paths (Loom EGA: 216 desynced segments).

The reader itself is layered like ScummVM — v5 base, v4 overrides, v3
overrides on top (tools/convert/re/scumm_disasm.py, class docstring).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import contextlib
import functools
import io
import struct
import sys
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

_TOOLS = TOOLS
for _p in (_TOOLS, _TOOLS / "convert/re"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from game_paths import GamePaths, default_game  # noqa: E402
from scumm_disasm import ScummV5Reader  # noqa: E402
from source_patches import dmp_bytes  # noqa: E402


@functools.lru_cache(maxsize=None)
def _version_of(game: str) -> int:
    return int(GamePaths(game).manifest()["scumm_version"])


@functools.lru_cache(maxsize=None)
def _dialect_of(game: str) -> frozenset:
    """The reader flags game.json "dialect" turns on (keys whose value is
    true; see ScummV5Reader.DIALECT_FLAGS).  Other keys (descumm_flags,
    _note) are not reader flags."""
    d = GamePaths(game).manifest().get("dialect", {})
    return frozenset(k for k, v in d.items()
                     if v is True and k in ScummV5Reader.DIALECT_FLAGS)


def dialect(game: str = None) -> frozenset:
    """Reader dialect flags of `game` (default: the active game)."""
    return _dialect_of(game or default_game())


def descumm_flags(game: str = None) -> List[str]:
    """Extra descumm flags for `game` (game.json dialect.descumm_flags,
    e.g. Indy3's -n): what a cross-check against descumm must pass."""
    d = GamePaths(game or default_game()).manifest().get("dialect", {})
    return list(d.get("descumm_flags", []))


def scumm_version(game: str = None) -> int:
    """SCUMM version of `game` (default: the active game, $SCUMM64_GAME)."""
    return _version_of(game or default_game())


def make_reader(data: bytes, game: str = None) -> ScummV5Reader:
    """A ScummV5Reader over `data` speaking `game`'s dialect."""
    return ScummV5Reader(data, version=scumm_version(game),
                         dialect=dialect(game))


def disasm(data: bytes, game: str = None) -> List[Dict]:
    """Structured instruction list for `data` in `game`'s dialect."""
    return make_reader(data, game).disasm_all()


def _survey_disasm(data: bytes) -> List[Dict]:
    """disasm() for whole-corpus surveys: the reader's per-string warnings
    (meant for the script being converted) would otherwise repeat for the
    whole game in every process that runs a survey."""
    with contextlib.redirect_stderr(io.StringIO()):
        return disasm(data)


# --- whole-corpus walk ---------------------------------------------------------
# Moved here from scumm2mi64/script_scan.py (which re-exports it) so tools that
# must not import the converter package can share ONE OC-table walker.

def oc_verb_table(data: bytes) -> List[Tuple[int, int]]:
    """[(verb_id, handler_offset)] from an OC.dmp's event table.
    Mirrors oc.convert_oc_binary's table walk (keep in sync)."""
    if len(data) < 19 or data[4:6] != b'OC':
        return []
    name_offset = data[18]
    out = []
    ptr = 19
    while ptr < name_offset and ptr < len(data) - 2:
        if data[ptr] == 0:
            break
        out.append((data[ptr], struct.unpack('<H', data[ptr + 1:ptr + 3])[0]))
        ptr += 3
    return out


def oc_handlers(data: bytes) -> List[Tuple[int, bytes]]:
    """Parse an OC.dmp verb table; return [(handler_offset, handler_bytes)].
    Yields ALL handlers regardless of verb-id remapping — a usage scan must
    not skip handlers the converter happens to drop."""
    uniq = sorted({off for _verb, off in oc_verb_table(data)})
    out = []
    for i, off in enumerate(uniq):
        end = uniq[i + 1] if i + 1 < len(uniq) else len(data)
        if 0 < off < len(data) and end > off:
            out.append((off, data[off:end]))
    return out


def reachable(insts: List[Dict]) -> List[Dict]:
    """The instructions reachable from offset 0 (fallthrough + every jump /
    conditional 'target'; 'stop' and unconditional 'jump' end a run, except
    the jump right after beginOverride, which ScummVM steps over).

    A script resource can end with bytes no path executes — Loom room 55's
    exit script is startSound + stopObjectCode followed by unrelated room
    data that decodes as junk (Var[1956], Bit[23057]).  Footprint scans that
    must not see junk filter through this.  Conservative: chainScript and
    other implicit ends still fall through."""
    by_off = {ins['offset']: k for k, ins in enumerate(insts)}
    seen = set()
    work = [0]
    while work:
        k = by_off.get(work.pop())
        while k is not None and k < len(insts) and k not in seen:
            seen.add(k)
            ins = insts[k]
            if isinstance(ins.get('target'), int):
                work.append(ins['target'])
            if ins.get('type') == 'stop':
                break
            # beginOverride skips the jump that follows it (the jump only
            # runs when the cutscene is skipped), so it does not end the run.
            if ins.get('type') == 'jump' and not (
                    k and insts[k - 1].get('type') == 'begin_override'):
                break
            k += 1
    return [insts[k] for k in sorted(seen)]


def iter_all_scripts(unpacked_dir: Optional[Path] = None,
                     ) -> Iterator[Tuple[str, Tuple, List[Dict]]]:
    """Yield (kind, key, insts) for every script in the unpacked game data.

    kind/key:
      ('SC', script_num)                    — global script
      ('ROOM', room_num, name)              — EN/EX/LS_NNN
      ('OC', room_num, scumm_obj_id, off)   — one OC verb handler

    The same room/script can ship on several disks; all copies are yielded
    (facts extracted from duplicates are identical, and set/dict accumulation
    is duplicate-tolerant). Iteration order is sorted-path deterministic.
    Scripts that fail to disassemble are reported on stderr and skipped —
    callers needing hard guarantees should check scan reports for failures.
    """
    root = Path(unpacked_dir) if unpacked_dir else GamePaths().unpacked
    failures = []

    for sc in sorted(root.glob('DISK*/LE/LF_*/SC_*.dmp')):
        num = int(sc.stem.split('_')[1])
        data = dmp_bytes(sc)
        # SC blocks have a plain 6-byte header (only LS carries the extra
        # script-number byte).  This read data[7:] until 2026-10-02, so
        # every global script was scanned starting mid-instruction.
        if len(data) <= 6:
            continue
        try:
            yield ('SC', (num,), _survey_disasm(data[6:]))
        except Exception as e:  # noqa: BLE001 — survey scan, report+continue
            failures.append((str(sc), repr(e)))

    for dmp in sorted(root.glob('DISK*/LE/LF_*/RO/scripts/*.dmp')):
        room = int(dmp.parts[-4].split('_')[1])
        data = dmp_bytes(dmp)
        magic = data[4:6] if len(data) >= 6 else b''
        hdr = 6 if magic in (b'EN', b'EX') else 7
        if len(data) <= hdr:
            continue
        try:
            yield ('ROOM', (room, dmp.stem), _survey_disasm(data[hdr:]))
        except Exception as e:  # noqa: BLE001
            failures.append((str(dmp), repr(e)))

    for oc in sorted(root.glob('DISK*/LE/LF_*/RO/objects/*/OC.dmp')):
        room = int(oc.parts[-5].split('_')[1])
        try:
            scumm_id = int(oc.parent.name.split('_')[0])
        except ValueError:
            continue
        data = dmp_bytes(oc)
        for off, hb in oc_handlers(data):
            try:
                yield ('OC', (room, scumm_id, off), _survey_disasm(hb))
            except Exception as e:  # noqa: BLE001
                failures.append((f"{oc}@{off:#x}", repr(e)))

    if failures:
        print(f"script_scan: WARNING — {len(failures)} script(s) failed to "
              f"disassemble (facts from them are MISSING):", file=sys.stderr)
        for path, err in failures[:20]:
            print(f"  {path}: {err}", file=sys.stderr)
