#!/usr/bin/env python3
"""Validate a SCUMM64 seam savegame (a cart hand-off, slot 0).

The cart-1 seam (MI1: the part-1 dock, room 83; Loom: SC_70 in the meadow,
room 24) auto-saves to slot 0.  Under VICE's -trapdevice8, the KERNAL IEC
traps write the file to the host filesystem in the emulator's CWD as a raw
`mi64.sav0`, rather than into the attached .d64, so this reads the raw file
directly and checks the header: magic MI64, a save version, and the room
byte.  Header offsets 0-9 (magic, version, room, ego x lo/hi, ego y, flags)
are the same in every version.

The version is per game (game/saveload.s SAV_VERSION: 10 with the object-
state bitset, else 9 + the game's extra regions; MI1 is 10, Loom 9 on
2026-11-16), so it is not pinned here unless --version is given.  Until
2026-11-16 this accepted only versions 3/4 and failed every current save.

Usage: check_seam_save.py [path-to-mi64.sav0] [expected-room] [--version N]
Defaults: ./mi64.sav0, room 83 (MI1's seam).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import sys

# Oldest header this layout describes (v3) up to a generous ceiling: a byte
# outside this range is not a save version but a corrupt or foreign file.
MIN_VERSION, MAX_VERSION = 3, 31

ap = argparse.ArgumentParser(description="Validate a SCUMM64 seam save (slot 0).")
ap.add_argument("path", nargs="?", default="mi64.sav0")
ap.add_argument("room", nargs="?", type=int, default=83,
                help="room the seam saves in (MI1 83, Loom 24)")
ap.add_argument("--version", type=int, default=None,
                help="require exactly this SAV_VERSION (the build's own)")
args = ap.parse_args()

try:
    data = open(args.path, "rb").read()
except OSError as e:
    print(f"FAIL: cannot open {args.path}: {e}")
    sys.exit(1)

if len(data) < 12:
    print(f"FAIL: {args.path} too short ({len(data)} B)")
    sys.exit(1)

magic, ver, room = data[:4], data[4], data[5]
ego_x, ego_y, flags = data[6] | (data[7] << 8), data[8], data[9]
print(f"size={len(data)} magic={magic!r} ver={ver} room={room} "
      f"ego=({ego_x},{ego_y}) flags={flags}")

problems = []
if magic != b"MI64":
    problems.append("magic is not MI64")
if args.version is not None:
    if ver != args.version:
        problems.append(f"version {ver}, want {args.version}")
elif not MIN_VERSION <= ver <= MAX_VERSION:
    problems.append(f"version {ver} outside {MIN_VERSION}..{MAX_VERSION}")
if room != args.room:
    problems.append(f"room {room}, want {args.room}")

print("VALID SEAM SAVE" if not problems else "FAIL: " + "; ".join(problems))
sys.exit(0 if not problems else 1)
