#!/usr/bin/env python3
"""Check that everything a build needs is installed and in place, and say
how to fix what is missing (docs/archive/plan_vanilla_and_recipes.md M1 item 8).

`make` runs it once per game before generating anything (stamp
src/.prereqs.<game>.ok); `make GAME=<game> check-prereqs` runs it on demand.

  python3 tools/build/check_prereqs.py --game mi1-ega
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = ROOT


def check(game):
    rows = []      # (ok, what, fix)

    def runs(path):
        """True when the file executes here: a binary built for another
        platform (say a Linux one on macOS) exists but cannot run."""
        try:
            subprocess.run([str(path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False

    def cmd(name, fix, path=None):
        found = (Path(path).is_file() and os.access(path, os.X_OK) and runs(path)) if path else shutil.which(name)
        rows.append((bool(found), name if not path else str(Path(path).relative_to(ROOT)), fix))

    for c in ("cl65", "ca65", "ld65"):
        cmd(c, "install cc65 (e.g. apt install cc65)")
    cmd("descumm", "install the ScummVM tools (descumm; e.g. apt install scummvm-tools)")
    cmd("convert", "install ImageMagick (apt install imagemagick)")
    for mod, fix in (("PIL", "pip install pillow"), ("numpy", "pip install numpy"),
                     ("py65", "pip install py65")):  # py65: tools/audio/sid2stream.py (make derived, sfx)
        rows.append((importlib.util.find_spec(mod) is not None, f"python: {mod}", fix))
    cmd("retropixels", "cd tools && npm install (retropixels is a local npm install)",
        path=ROOT / "tools" / "node_modules" / ".bin" / "retropixels")
    cmd("png2prg", "bash tools/third_party/png2prg_build/build.sh", path=ROOT / "tools" / "third_party/png2prg")
    cmd("zx02", "make builds it from tools/third_party/zx02_src (needs a C compiler); by hand: bash tools/third_party/zx02_build/build.sh",
        path=ROOT / "tools" / "third_party/zx02")

    base = ROOT / "data" / game
    if not base.is_dir():
        rows.append((False, f"data/{game}/", f"unknown game {game!r}: no data/{game}/"))
        return rows
    for f in ("game.json", "patches.json"):
        rows.append(((base / f).is_file(), f"data/{game}/{f}",
                     f"restore it: git checkout data/{game}/{f}"))
    unpacked = base / "unpacked"
    if not (unpacked.is_dir() and any(unpacked.glob("DISK*"))):
        src = None
        gj = base / "game.json"
        if gj.is_file():
            ex = json.loads(gj.read_text()).get("extract", {})
            src = ex.get("source_hint")
        rows.append((False, f"data/{game}/unpacked/",
                     f"extract your original game files: make GAME={game} unpack "
                     f"(UNPACK_ARGS='--src DIR'; expects {src or 'the original files'})"))
    else:
        rows.append((True, f"data/{game}/unpacked/", ""))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("-q", "--quiet", action="store_true", help="print only problems")
    args = ap.parse_args()
    rows = check(args.game)
    bad = [r for r in rows if not r[0]]
    for ok, what, fix in rows:
        if ok and not args.quiet:
            print(f"  ok       {what}")
        elif not ok:
            print(f"  MISSING  {what}: {fix}")
    if bad:
        print(f"check_prereqs: {len(bad)} missing for {args.game}; fix the above, then make again.")
        sys.exit(1)
    if not args.quiet:
        print(f"check_prereqs: all {len(rows)} prerequisites present for {args.game}")


if __name__ == "__main__":
    main()
