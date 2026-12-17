#!/usr/bin/env python3
"""Import a hand-edited room view into a recipe (docs/archive/plan_vanilla_and_recipes.md M7).

  python3 tools/graphics/import_view.py 33 edited.png            # check, then install
  python3 tools/graphics/import_view.py 33 edited.png --check    # report only
  python3 tools/graphics/import_view.py 33 edited.png --fix fixed.png   # write the nearest legal image

Start from `make GAME=<game> export SLOT=room/<id>/view`, which writes the view
the build currently uses.  The image is checked against what the C64 can show,
exactly as build_room.py will encode it:

  - size: the same as the view it replaces (full-resolution pixels, 2 per
    multicolour "fat" pixel, height = the room's view height);
  - fat pixels: each horizontal pixel pair is one colour (a C64 multicolour
    pixel is 2 wide);
  - colours: each pixel is checked as the nearest of the 16 C64 colours,
    and installed with its own RGB (png2prg does the final matching);
  - cells: every 8x8 cell (4x8 fat pixels) holds at most 3 colours besides
    the room's background ($D021, shared by the whole room: room.json
    "bgcolor", else black, which wide rooms are pinned to).

A failing image is rejected with the list of offending cells and, per cell,
the nearest legal fix (keep the background and the 3 most-used colours,
remap the rest to the nearest survivor); --fix writes that image.  A passing
image (fat pixels taken from their left half) is installed as data/<game>/recipes/<top recipe>/assets/rooms/<room dir>/view.png,
which build_room.py uses in place of the converter's view.  Run `make` next.

Object images are separate: an object drawn over the background shows its own
baked cells, so an edit under an object's rectangle is hidden while it shows.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import sys
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, add_game_arg  # noqa: E402
from build_room import _C64_PALETTE, _nearest_c64  # noqa: E402


def room_dir_for(gp, room):
    hits = sorted(gp.rooms.glob(f"room_{int(room):03d}_*"))
    hits = [h for h in hits if h.is_dir()]
    if not hits:
        sys.exit(f"import_view: no room directory for room {room} under {gp.rooms}")
    return hits[0]


def view_asset_rel(room_dir):
    return f"assets/rooms/{room_dir.name}/view.png"


def current_view(gp, room_dir):
    """The view the build uses now: the recipe asset, else the converter's."""
    asset = gp.recipe_file(view_asset_rel(room_dir))
    return asset if asset.exists() else room_dir / "view.png"


def room_background(room_dir):
    """The C64 colour every cell may use for free ($D021)."""
    try:
        bg = json.loads((room_dir / "room.json").read_text()).get("bgcolor")
    except (OSError, ValueError):
        bg = None
    return bg if isinstance(bg, int) else (None if bg == "auto" else 0)


def to_c64(img):
    """(W, H, grid of C64 colour numbers, grid of the pixels' own RGB,
    off-palette pixel count).  The numbers are for checking the C64 rules
    only: the image is installed with its own RGB values, because png2prg
    matches colours against its own palettes, and a re-coloured pixel could
    land on a different C64 colour than the art meant."""
    rgb = img.convert("RGB")
    W, H = rgb.size
    px = rgb.load()
    cache, off = {}, 0
    grid = [[0] * W for _ in range(H)]
    rgbs = [[None] * W for _ in range(H)]
    for y in range(H):
        for x in range(W):
            c = px[x, y]
            if c not in cache:
                cache[c] = _nearest_c64(c)
            n = cache[c]
            if _C64_PALETTE[n] != c:
                off += 1
            grid[y][x] = n
            rgbs[y][x] = c
    return W, H, grid, rgbs, off


def check(grid, W, H, bg):
    """(pair_errors, bad_cells, fixed_grid).  bad_cells: [(cx, cy, colours,
    fix)] in 4x8 fat-pixel cell coordinates; fix = {dropped colour: kept}."""
    pair_errors = sum(1 for y in range(H) for x in range(0, W - 1, 2)
                      if grid[y][x] != grid[y][x + 1])
    fixed = [[row[x - (x % 2)] for x in range(W)] for row in grid]
    if bg is None:          # "auto": the background that the most cells accept
        counts = {}
        for row in fixed:
            for c in row:
                counts[c] = counts.get(c, 0) + 1
        def rejects(b):
            return sum(1 for cy in range(H // 8) for cx in range(W // 8)
                       if len({fixed[cy * 8 + y][cx * 8 + x] for y in range(8)
                               for x in range(8)} - {b}) > 3)
        bg = min(counts, key=lambda b: (rejects(b), -counts[b]))
    bad = []
    for cy in range(H // 8):
        for cx in range(W // 8):
            counts = {}
            for y in range(8):
                for x in range(8):
                    c = fixed[cy * 8 + y][cx * 8 + x]
                    counts[c] = counts.get(c, 0) + 1
            others = sorted((c for c in counts if c != bg), key=lambda c: (-counts[c], c))
            if len(others) <= 3:
                continue
            keep = set(others[:3]) | {bg}
            fix = {d: min(keep, key=lambda k: sum((a - b) ** 2 for a, b in
                                                  zip(_C64_PALETTE[d], _C64_PALETTE[k])))
                   for d in others[3:]}
            for y in range(8):
                for x in range(8):
                    c = fixed[cy * 8 + y][cx * 8 + x]
                    if c in fix:
                        fixed[cy * 8 + y][cx * 8 + x] = fix[c]
            bad.append((cx * 4, cy * 8, sorted(counts), fix))
    return pair_errors, bad, fixed, bg


def apply_to_rgb(grid, fixed, rgbs, W, H):
    """The image to install: fat pixels from their left half, and each pixel
    a fix re-coloured takes the RGB of a pixel in its cell that already has
    the colour it was moved to (the C64 palette's own value if none does)."""
    out = [[rgbs[y][x - (x % 2)] for x in range(W)] for y in range(H)]
    for cy in range(H // 8):
        for cx in range(W // 8):
            rep = {}
            for y in range(8):
                for x in range(8):
                    yy, xx = cy * 8 + y, cx * 8 + x
                    if fixed[yy][xx] == grid[yy][xx - (xx % 2)]:
                        rep.setdefault(fixed[yy][xx], out[yy][xx])
            for y in range(8):
                for x in range(8):
                    yy, xx = cy * 8 + y, cx * 8 + x
                    if fixed[yy][xx] != grid[yy][xx - (xx % 2)]:
                        out[yy][xx] = rep.get(fixed[yy][xx], _C64_PALETTE[fixed[yy][xx]])
    return out


def write_png(rgb_rows, W, H, path, like=None):
    """Write RGB rows; as a palette image when there are at most 256 colours
    (the converter writes palette PNGs too)."""
    cols = sorted({c for row in rgb_rows for c in row})
    path.parent.mkdir(parents=True, exist_ok=True)
    if len(cols) <= 256:
        idx = {c: i for i, c in enumerate(cols)}
        img = Image.new("P", (W, H))
        flat = [v for c in cols for v in c]
        img.putpalette(flat + [0] * (768 - len(flat)))
        img.putdata([idx[c] for row in rgb_rows for c in row])
    else:
        img = Image.new("RGB", (W, H))
        img.putdata([c for row in rgb_rows for c in row])
    img.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_game_arg(ap)
    ap.add_argument("room", type=int)
    ap.add_argument("png")
    ap.add_argument("--check", action="store_true", help="report only")
    ap.add_argument("--fix", metavar="OUT", help="write the nearest legal image to OUT")
    args = ap.parse_args()
    gp = GamePaths(getattr(args, "game", None))
    room_dir = room_dir_for(gp, args.room)
    ref = Image.open(current_view(gp, room_dir))
    img = Image.open(args.png)
    if img.size != ref.size:
        sys.exit(f"import_view: {args.png} is {img.size[0]}x{img.size[1]}; room "
                 f"{args.room}'s view is {ref.size[0]}x{ref.size[1]} (start from "
                 f"make export SLOT=room/{args.room}/view)")
    W, H, grid, rgbs, off = to_c64(img)
    bg = room_background(room_dir)
    pairs, bad, fixed, bg = check(grid, W, H, bg)
    print(f"room {args.room} ({room_dir.name}): {W}x{H}, background C64 colour {bg}")
    if off:
        print(f"  {off} pixel(s) not exactly the reference C64 RGB: checked as the "
              f"nearest C64 colour, installed as they are")
    if pairs:
        print(f"  {pairs} fat pixel(s) with two different halves: the left half wins")
    if bad:
        print(f"  REJECTED: {len(bad)} cell(s) use more than 3 colours besides the "
              f"background (cell = 4x8 fat pixels; x in fat pixels, y in rows):")
        for x, y, cols, fix in bad[:60]:
            moves = ", ".join(f"{d}->{k}" for d, k in sorted(fix.items()))
            print(f"    cell at x={x} y={y}: colours {cols}; nearest fix: {moves}")
        if len(bad) > 60:
            print(f"    ... and {len(bad) - 60} more")
    if args.fix:
        write_png(apply_to_rgb(grid, fixed, rgbs, W, H), W, H, Path(args.fix))
        print(f"  nearest legal image -> {args.fix}")
    if bad:
        sys.exit(1)
    if args.check:
        print("  OK (not installed: --check)")
        return
    dest = gp.recipe_write_path(view_asset_rel(room_dir))
    write_png(apply_to_rgb(grid, [[row[x - (x % 2)] for x in range(W)] for row in grid],
                           rgbs, W, H), W, H, dest)
    print(f"  installed -> {dest}\n  next: cd src && make GAME={gp.game}")


if __name__ == "__main__":
    main()
