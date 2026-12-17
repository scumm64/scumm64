#!/usr/bin/env python3
"""Re-stamp a v5 savegame's SAVE_MAP_HASH byte for the current build.

The 13th header byte fingerprints the obj_state id-space; `begin_read`
(game/saveload.s) rejects a save whose byte differs from the running build's
SAVE_MAP_HASH with ERR_FORMAT.  That guard exists to stop a save from one
cart's id-space loading against another's and silently scrambling ownership.

It also fires for a change that is actually harmless: GROWING the compact id
space.  `gen_object_defs_wholegame.py` preserves every existing assignment, so
new stateful objects land in free holes and nothing is renumbered — every id
already in the save still means the same object, and the new ones simply
default.  The payload is byte-for-byte compatible; only the fingerprint moved.

This patches that one byte.  The 16-bit checksum covers the payload regions
only (sum_regions in saveload.s), never the header, so nothing else changes.

USE ONLY when the id space grew without renumbering — check the
object_defs.json diff first.  If any existing object's `id` changed, the save
is genuinely incompatible and re-stamping it will corrupt ownership.

Usage:
  restamp_save.py <save> [--hash 0xNN]     # default: read game_limits.h
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import re
import shutil
import sys
from pathlib import Path

REPO = ROOT
sys.path.insert(0, str(TOOLS))
from game_paths import game_limits_h  # noqa: E402
LIMITS = Path(game_limits_h())        # the active game's, not the last build's
# v5..v10 share the header layout (each later version only appended regions
# to the payload), and the checksum never covers the header, so one byte patch
# fits all.  Mirrors saveload.s SAV_VERSION_MIN..SAV_VERSION.
SAV_VERSIONS = (5, 6, 7, 8, 9, 10)
HASH_OFF = 12          # 13th header byte, after the 12-byte base header


def build_hash():
    m = re.search(r"#define\s+SAVE_MAP_HASH\s+(0x[0-9A-Fa-f]+|\d+)",
                  LIMITS.read_text())
    if not m:
        sys.exit(f"SAVE_MAP_HASH not found in {LIMITS} — build first")
    return int(m.group(1), 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("save", type=Path)
    ap.add_argument("--hash", type=lambda v: int(v, 0), default=None,
                    help="target hash (default: SAVE_MAP_HASH from game_limits.h)")
    ap.add_argument("--no-backup", action="store_true")
    args = ap.parse_args()

    want = args.hash if args.hash is not None else build_hash()
    data = bytearray(args.save.read_bytes())

    if len(data) <= HASH_OFF or data[:4] != b"MI64":
        sys.exit(f"{args.save}: not a SCUMM64 save")
    if data[4] not in SAV_VERSIONS:
        sys.exit(f"{args.save}: version {data[4]}, expected one of {SAV_VERSIONS} "
                 f"(older formats have a different region layout — no re-stamp)")

    have = data[HASH_OFF]
    print(f"{args.save}: room {data[5]}, ego ({data[6] | data[7] << 8},{data[8]}), "
          f"map hash 0x{have:02X} -> 0x{want:02X}")
    if have == want:
        print("  already current; nothing to do")
        return 0

    if not args.no_backup:
        bak = args.save.with_suffix(args.save.suffix + ".bak")
        shutil.copy2(args.save, bak)
        print(f"  backup: {bak}")

    data[HASH_OFF] = want
    args.save.write_bytes(data)
    print("  re-stamped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
