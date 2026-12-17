#!/usr/bin/env python3
"""
Bake a room's entry-script RoomColor palette into its background art.

SCUMM v4's RoomColor(a, b) shows every EGA colour-b pixel as colour a until
the next room load (see gen_room_color_variants.py).  SCUMM64 has no runtime
palette for the bitmap and the converter drops the opcode, so a room whose
entry script recolours ITSELF (not an alias branch) shows its raw palette.
When one of the script's palettes is the only one worth keeping on the C64,
game.json "room_color_bake" names it, and both art paths apply it:

    "room_color_bake": {
      "33": {"remap": {"10": 9, ...}, "draw": [439], "_why": "..."}
    }

  remap  EGA b -> a, applied to the bare BM and to every object image, as
         the shadow palette recolours everything on screen
  draw   objects composited into the background (after the remap): the
         state the chosen branch setState's to, so the runtime draw is a
         no-op whichever branch the script takes

convert_room.py bakes the view through baked_bm_ppm(); gen_object_patches.py
bakes the clean background and each object through bake_background() and
remap_pixels(), so object patches diff against the same baked room.
Actors are not recoloured (the original shadow palette did recolour them).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import sys
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "convert/re"))

from game_paths import GamePaths                              # noqa: E402


def bake_config(room):
    """{"remap": {b: a}, "draw": [obj ids]} for `room`, or None."""
    cfg = GamePaths().manifest().get("room_color_bake", {}).get(str(int(room)))
    if not cfg:
        return None
    return {"remap": {int(b): int(a) for b, a in cfg.get("remap", {}).items()},
            "draw": [int(o) for o in cfg.get("draw", [])]}


def remap_pixels(px, remap):
    """A copy of a 2D list of EGA indices with `remap` applied."""
    return [[remap.get(c, c) for c in row] for row in px]


def bake_background(bg, ro_dir, cfg):
    """`bg` (2D EGA indices, the bare BM) with the remap applied and the
    `draw` objects composited in, remapped too."""
    from gen_object_patches import iter_room_objects, composite, object_pixels
    out = remap_pixels(bg, cfg["remap"])
    want = set(cfg["draw"])
    found = set()
    for oid, _name, x, y, w_strips, height, oi in iter_room_objects(ro_dir):
        if oid not in want:
            continue
        px = object_pixels(oi, w_strips, height)
        if px is None:
            raise SystemExit(f"room_color_bake: obj {oid} image does not decode")
        out = composite(out, remap_pixels(px, cfg["remap"]), x * 8, y * 8)
        found.add(oid)
    if found != want:
        raise SystemExit(f"room_color_bake: no image for obj(s) {sorted(want - found)}")
    return out


def baked_bm_ppm(room, bm_ppm, tmpdir):
    """Path of the BM to convert: `bm_ppm` itself, or a baked copy in
    `tmpdir` when game.json asks for one."""
    cfg = bake_config(room)
    if cfg is None:
        return bm_ppm
    from gen_object_patches import ega_indices_from_ppm, ega_to_png
    bg, w, h = ega_indices_from_ppm(bm_ppm)
    out = Path(tmpdir) / f"BM_baked_{int(room):03d}.png"
    ega_to_png(bake_background(bg, Path(bm_ppm).parent, cfg), w, h, out)
    return out
