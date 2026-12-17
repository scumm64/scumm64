#!/usr/bin/env python3
"""
Room-colour object variants for metaroom pseudo-rooms.

SCUMM v4's roomOps RoomColor(a, b) (ScummVM o5_roomOps case 4, GF_SMALL_HEADER:
`_shadowPalette[b] = a`) shows every on-screen pixel of EGA colour b as colour
a until the next room load (startScene resets the shadow palette).  SCUMM64 has no
runtime palette for the bitmap, so the remap is baked instead: when a host
room's ENTRY script sets constant remaps inside an `if (VAR_ROOM == alias)`
branch, every object that branch draws whose image contains a remapped colour
gets a recoloured copy, emitted as a per-alias sidecar

    rooms/<host dir>/<host dir>.objimg.alias<N>      (room byte = N)

(deliberately NOT *.objimg: every tool that globs a room's sidecar must not
pick a variant up as the room's own objects)

build_crt.py packs those blobs and gives the alias its OWN object-image index
row (the parent's entries, with these objects swapped for their variants)
instead of the {alias, $FF, parent} redirect — no engine code, no script change.

MI1: forest pseudo-room 215 draws the plants (obj 659) with RoomColor(14,4)
and RoomColor(6,5): red flowers show yellow (the trail the yellow petal
points at) and magenta brown.  Remaps inside `if (VAR_VIDEOMODE == 4)` are
CGA-only and skipped, as the EGA interpreter never runs them.

Out of scope (reported, not baked): remaps outside alias branches (a plain
room's own palette — MI1 room 33's entry, SC_152), a remap that touches the
room BACKGROUND (that would need a recoloured view), and actors (the original
recolours them too).

Each variant goes through gen_object_patches' exact pipeline (composite on the
bare BM, retropixels -> png2prg, diff vs the clean room), and only the variant
objects are re-quantised, so the room's own sidecar never churns (png2prg is
not deterministic).

Usage:  python3 tools/graphics/gen_room_color_variants.py [--game mi1-ega] [-v]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "convert/re"))

from game_paths import GamePaths, add_game_arg               # noqa: E402

LINE = re.compile(r'\[[0-9A-F]+\] \(..\)(\s*)(.*)')
BRANCH = re.compile(r'(?:\} else )?if \(VAR_ROOM == (\d+)\)')
ROOMCOLOR = re.compile(r'RoomColor\((\d+),(\d+)\)')
DRAWOBJ = re.compile(r'drawObject\((\d+),(\d+),(\d+)\)')


def alias_remaps(en_dmp, aliases):
    """{alias: {"remap": {b: a}, "objs": [obj ids drawn]}} for every alias
    branch of a host room's entry script that sets a constant, EGA-live
    RoomColor.  Structure comes from descumm's indentation."""
    out = subprocess.run(['descumm', '-4', str(en_dmp)], capture_output=True,
                         text=True).stdout.splitlines()
    res = {}
    branch = None            # (alias, indent of the branch header)
    guard = []               # (indent, is_cga) of open ifs inside the branch
    for ln in out:
        m = LINE.match(ln)
        if not m:
            continue
        ind, txt = len(m.group(1)), m.group(2)
        b = BRANCH.match(txt)
        if b:
            alias = int(b.group(1))
            branch = (alias, ind) if alias in aliases else None
            guard = []
            continue
        if branch is None:
            continue
        if ind <= branch[1]:                     # left the branch body
            branch = None
            continue
        while guard and guard[-1][0] >= ind:
            guard.pop()
        if txt.startswith('if (') or txt.startswith('} else'):
            guard.append((ind, 'VAR_VIDEOMODE == 4' in txt))
            continue
        if any(g[1] for g in guard):
            continue
        e = res.setdefault(branch[0], {'remap': {}, 'objs': []})
        rc = ROOMCOLOR.search(txt)
        if rc:
            e['remap'][int(rc.group(2))] = int(rc.group(1))
        d = DRAWOBJ.search(txt)
        if d:
            e['objs'].append(int(d.group(1)))
    return {a: e for a, e in res.items() if e['remap']}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    add_game_arg(ap)
    ap.add_argument('-v', '--verbose', action='store_true')
    args = ap.parse_args()

    gp = GamePaths(args.game)
    import os
    os.environ['SCUMM64_GAME'] = os.environ['MI64_GAME'] = gp.game
    import gen_object_patches as gop                         # noqa: E402

    pseudo = json.loads(gp.pseudorooms.read_text()) if gp.pseudorooms.exists() else {}
    wrote = 0
    for host, aliases in sorted(pseudo.items(), key=lambda kv: int(kv[0])):
        host = int(host)
        ro = gop.find_room_dir(host)
        rdirs = sorted(gp.rooms.glob(f'room_{host:03d}_*'))
        if ro is None or not rdirs or not (ro / 'scripts' / 'EN.dmp').exists():
            continue
        rdir = rdirs[0]
        for old in rdir.glob(f'{rdir.name}.objimg.alias*'):
            old.unlink()                          # regenerated from scratch
        plan = alias_remaps(ro / 'scripts' / 'EN.dmp', set(aliases))
        if not plan:
            continue
        bg, W, H = gop.ega_indices_from_ppm(ro / 'BM.ppm')
        colorspace, forced_bg, palette = gop.room_quant_settings(host, W)
        objs = {oid: rest for oid, *rest in gop.iter_room_objects(ro)}
        with tempfile.TemporaryDirectory() as td, gop.room_quant(host, W):
            tmp = Path(td)
            clean, _ = gop.quantize_and_encode(bg, W, H, W, tmp, 'clean', forced_bg,
                                               colorspace, palette)
            for alias, e in sorted(plan.items()):
                remap = e['remap']
                if any(c in remap for row in bg for c in row):
                    print(f"room {host} -> {alias}: RoomColor {remap} recolours the "
                          f"BACKGROUND too — needs a view variant, not baked")
                    continue
                records = []
                for oid in dict.fromkeys(e['objs']):          # draw order, unique
                    if oid not in objs:
                        continue
                    name, x, y, w_strips, height, oi = objs[oid]
                    px = gop.object_pixels(oi, w_strips, height)
                    if px is None or not any(c in remap for row in px for c in row):
                        continue                  # no remapped colour: shared blob
                    px = [[remap.get(c, c) for c in row] for row in px]
                    ox, oy = gop.bake_x(x * 8, w_strips * 8, W), y * 8
                    comp = gop.composite(bg, px, ox, oy)
                    chunks, _ = gop.quantize_and_encode(comp, W, H, W, tmp,
                                                        f'v{alias}_{oid}', forced_bg,
                                                        colorspace, palette)
                    col0, row0 = ox // 8, oy // 8
                    col1, row1 = col0 + w_strips - 1, (oy + height - 1) // 8
                    cells = gop.diff_object(clean, chunks, col0, row0, col1, row1)
                    records.append({'obj_id': oid, 'col0': col0, 'row0': row0,
                                    'cols': w_strips, 'rows': row1 - row0 + 1,
                                    'cells': cells})
                    print(f"room {host} -> pseudo-room {alias}: obj {oid} ({name}) "
                          f"recoloured {remap} — {len(cells)} cells")
                if not records:
                    continue
                sidecar = gop.build_sidecar(alias, records)
                gop.verify_sidecar(alias, records, sidecar)
                out = rdir / f'{rdir.name}.objimg.alias{alias}'
                out.write_bytes(sidecar)
                wrote += 1
                if args.verbose:
                    print(f"  wrote {out.relative_to(gp.root)} ({len(sidecar)} B)")
    print(f"{wrote} alias variant sidecar(s)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
