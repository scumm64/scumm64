#!/usr/bin/env python3
"""Export a slot's current value in its external format (docs/archive/plan_vanilla_and_recipes.md M7).

  make GAME=mi1-ega export SLOT=room/33/view      # -> build/<game>/export/room033_view.png
  make GAME=mi1-ega export SLOT=room/33/objimg    # -> a contact sheet of the room's object images
  make GAME=mi1-ega export SLOT=font/panel        # -> the panel font (ui_font.txt text format)

The value exported is the one the build resolves now (the recipe stack's
asset or decision, else the converter default), so an artist can start from
it in any editor.  A view comes back with tools/graphics/import_view.py; the font is
edited as text and placed in a recipe as ui_font.txt.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, add_game_arg  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_game_arg(ap)
    ap.add_argument("slot", help="room/<id>/view | room/<id>/objimg | font/panel")
    ap.add_argument("--out", help="output file (default: build/<game>/export/...)")
    args = ap.parse_args()
    gp = GamePaths(getattr(args, "game", None))
    outdir = gp.root / "build" / gp.game / "export"
    outdir.mkdir(parents=True, exist_ok=True)
    parts = args.slot.strip("/").split("/")
    if parts[0] == "room" and len(parts) == 3:
        import import_view as iv
        room_dir = iv.room_dir_for(gp, parts[1])
        rid = int(parts[1])
        if parts[2] == "view":
            src = iv.current_view(gp, room_dir)
            out = Path(args.out or outdir / f"room{rid:03d}_view.png")
            shutil.copyfile(src, out)
            print(f"{args.slot}: {src} -> {out}")
            return
        if parts[2] == "objimg":
            side = room_dir / f"{room_dir.name}.objimg"
            if not side.exists():
                sys.exit(f"export: room {rid} has no object images ({side.name})")
            out = Path(args.out or outdir / f"room{rid:03d}_objimg.png")
            with tempfile.TemporaryDirectory() as t:
                (Path(t) / room_dir.name).mkdir()
                shutil.copyfile(side, Path(t) / room_dir.name / side.name)
                r = subprocess.run([sys.executable, str(gp.root / "tools" / "graphics/objimg_contact_sheet.py"),
                                    "--rooms-dir", t, "--limit", "100000", "--out", str(out)],
                                   capture_output=True, text=True)
            if r.returncode:
                sys.exit(r.stderr[-2000:])
            print(f"{args.slot}: {side.name} -> {out} (contact sheet; export only)")
            return
    if parts == ["font", "panel"]:
        src = gp.ui_font_path()
        if src is None or not src.exists():
            sys.exit("export: this game has no panel font (game.json ui_font), or "
                     "the default has not been drafted yet (make derived)")
        out = Path(args.out or outdir / "ui_font.txt")
        shutil.copyfile(src, out)
        print(f"{args.slot}: {src} -> {out}")
        return
    sys.exit(f"export: unknown slot {args.slot!r} (room/<id>/view, room/<id>/objimg, font/panel)")


if __name__ == "__main__":
    main()
