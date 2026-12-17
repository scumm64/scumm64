#!/usr/bin/env python3
"""Print the room directories a game's build needs, one per line
(data/<game>/rooms/room_NNN_<suffix>), so the room recipes can create them
in a fresh tree instead of iterating whatever dirs already exist
(docs/archive/plan_vanilla_and_recipes.md M1 item 2).

The list is every room dir named in game.json carts[].rooms[].dir, plus
game.json "extra_room_dirs" (rooms some script references although no cart
packs them), plus any room dir already on disk.

  python3 tools/lib/room_dirs.py [--game G] [--missing]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402


def room_dirs(game):
    gp = GamePaths(game)
    g = json.loads((gp.base / "game.json").read_text())
    names = {r["dir"] for c in g.get("carts", []) for r in c.get("rooms", []) if r.get("dir")}
    names |= set(g.get("extra_room_dirs", {}).get("dirs", []))
    if gp.rooms.exists():
        names |= {p.name for p in gp.rooms.iterdir() if p.is_dir() and p.name.startswith("room_")}
    return [gp.rooms / n for n in sorted(names)]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("--missing", action="store_true", help="only dirs that do not exist yet")
    args = ap.parse_args()
    root = ROOT
    for d in room_dirs(args.game):
        if args.missing and d.exists():
            continue
        print(d.relative_to(root) if d.is_absolute() and root in d.parents else d)


if __name__ == "__main__":
    main()
