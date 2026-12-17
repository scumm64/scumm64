#!/usr/bin/env python3
"""Pseudo-room scenery baked into a view and a z-plane per pseudo-room.

MI2's Dinky jungle has three host rooms (96..98) and thirteen pseudo-rooms
(140..151, 155).  Each pseudo-room's branch of the host's entry script loads
library objects from rooms 99..102 (`loadFlObject`) and stamps them on the
background (`drawObject(obj, setXY(x, y))`): trees, ferns and rocks, so one
host bitmap becomes several different screens.  Many of those images have a
z-plane (Guybrush walks behind the trees).

SCUMM64 cannot import an object at run time, and one object drawn at a
different place in every pseudo-room is not an object it can place either.
The picture each branch stamps is fixed, though (tools/unpack/extract_fl_objects.py
collects only the draws a branch always runs), so this tool bakes it:

    rooms/<host dir>/view.alias<N>.png      the host's BM with the scenery
                                            on top, in draw order, converted
                                            like the host's view.png
    rooms/<host dir>/zplane.alias<N>.png    the host's z-plane with each
                                            object's ZP01 applied the way
                                            ScummVM's Gdi::decodeMask does

    rooms/<host dir>/<host dir>.objimg.alias<N>
                                            the host's own object images
                                            (gen_object_patches.py --alias),
                                            baked over the scenery so a drawn
                                            or erased object shows the trees
                                            around it, not the bare room

build_room.py turns the PNGs into <dir>.view.alias<N>.zx2 / .mask.alias<N>.bin,
and build_crt.py gives the pseudo-room its own room-table row (its own view
and mask, the host's bundle: scripts, objects, walkboxes) and its own
object-image index row (merge_objimg_alias_rows).  The scripts'
`loadFlObject` and these `drawObject`s stay no-ops (the objects are not in
any room's objects.json).

Cost on the Finale (2026-11-21): 13 views about 78 KB, masks 6 KB, room 97's
seven object-image rows about 86 KB (every host object in every pseudo-room;
trimming to the objects a pseudo-room can show is the obvious saving).

The z-plane rule (Gdi::decodeMask, dbAllowMaskOr, plane 1): an object
without a ZP01 leaves the mask alone; otherwise each of its strips replaces
the mask there, or ORs into it when the strip is a transparent one; a strip
with no z data clears the mask, unless transparent.

Usage: python3 tools/graphics/fl_alias_views.py [-v]          (game from $SCUMM64_GAME)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "convert/re"))

from game_paths import GamePaths  # noqa: E402


def object_zplane(oi_path, w_px, height):
    """(per-strip transparent flags, ZP01 rows or None) of an OI.dmp's
    image 1.  Rows hold one byte per strip, bit 7 leftmost."""
    import unpack_v5 as U
    d = oi_path.read_bytes()
    for tag, o, sz in U.blocks(d, 8, len(d)):      # blk('OI', obj u16 + OBIM)
        if not tag.startswith("IM") or tag == "IMHD" or int(tag[2:], 16) != 1:
            continue
        kids = U.children(d, o, sz)
        so, ss = kids["SMAP"]
        smap = d[so:so + ss]
        ns = w_px // 8
        transp = [U.draw_strip(smap, U.struct.unpack_from('<I', smap, 8 + 4 * i)[0],
                               height)[1] for i in range(ns)]
        zp = kids.get("ZP01")
        return transp, (U.decode_zplane(d, zp, ns, height) if zp else None)
    raise SystemExit(f"fl_alias_views: {oi_path}: no IM01")


def load_zplane(path, w, h):
    """The host's plane-1 mask as rows of bools (True = masked)."""
    if not path.exists():
        return [[False] * w for _ in range(h)]
    im = Image.open(path).convert("1")
    px = im.load()
    return [[px[x, y] == 0 for x in range(w)] for y in range(h)]


def save_zplane(rows, path):
    h, w = len(rows), len(rows[0])
    im = Image.new("1", (w, h))
    im.putdata([0 if v else 255 for r in rows for v in r])
    im.save(path)


def apply_object_zplane(mask, ox, oy, transp, zp, height):
    if zp is None:
        return
    H, W = len(mask), len(mask[0])
    for s, tr in enumerate(transp):
        for j in range(height):
            y = oy + j
            if not 0 <= y < H:
                continue
            b = zp[j][s]
            for bit in range(8):
                x = ox + s * 8 + bit
                if not 0 <= x < W:
                    continue
                on = bool((b >> (7 - bit)) & 1)
                mask[y][x] = (mask[y][x] or on) if tr else on


def compose(host, draws, with_mask=True):
    """(EGA indices, plane-1 mask rows or None, W, H) of `host`'s background
    with `draws` [(obj, lib_room, x_cell, y_cell)] stamped in order."""
    import gen_object_patches as gop
    ro = gop.find_room_dir(host)
    comp, W, H = gop.ega_indices_from_ppm(ro / "BM.ppm")
    mask = load_zplane(ro / "zplane.png", W, H) if with_mask else None
    for obj, lib, x, y in draws:
        lib_ro = gop.find_room_dir(lib)
        dirs = sorted((lib_ro / "objects").glob(f"{obj:04d}_*"))
        if not dirs:
            raise SystemExit(f"FL object {obj}: not in library room {lib}")
        _, _, w_strips, height, _ = gop.read_object_header(dirs[0] / "OBHD.xml")
        oi = dirs[0] / "OI.dmp"
        px = gop.object_pixels(oi, w_strips, height)
        px = gop.mask_transparent(px, gop.fl_transparency(
            oi, 1, w_strips * 8, height, gop.room_transparent(lib_ro)))
        comp = gop.composite(comp, px, x * 8, y * 8)
        if mask is not None:
            transp, zp = object_zplane(oi, w_strips * 8, height)
            apply_object_zplane(mask, x * 8, y * 8, transp, zp, height)
    return comp, mask, W, H


def alias_host(alias):
    """(host, draws) of a pseudo-room with baked scenery, or None."""
    import extract_fl_objects
    for host, aliases in extract_fl_objects.scenery().items():
        if alias in aliases:
            return host, aliases[alias]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--room", type=int, help="only this host room")
    args = ap.parse_args()

    gp = GamePaths()
    os.environ["SCUMM64_GAME"] = os.environ["MI64_GAME"] = gp.game
    import extract_fl_objects
    import gen_object_patches as gop
    import bg_curation
    from convert_room import convert_view_image

    plan = extract_fl_objects.scenery()
    wrote = 0
    jobs = []
    for host, aliases in sorted(plan.items()):
        if args.room is not None and host != args.room:
            continue
        rdirs = sorted(gp.rooms.glob(f"room_{host:03d}_*"))
        ro = gop.find_room_dir(host)
        if not rdirs or ro is None:
            print(f"room {host}: not converted, {len(aliases)} pseudo-room(s) skipped")
            continue
        rdir = rdirs[0]
        for old in (list(rdir.glob("view.alias*.png")) + list(rdir.glob("zplane.alias*.png"))
                    + list(rdir.glob(f"{rdir.name}.objimg.alias*"))):
            old.unlink()
        quant = bg_curation.room_settings(host)
        for alias, draws in sorted(aliases.items()):
            jobs.append((host, rdir, alias, draws, quant))

    def one(job):
        """One pseudo-room: its view, z-plane and object-image variant, each a
        file of its own in the host's dir (the host's old ones are gone)."""
        host, rdir, alias, draws, quant = job
        comp, mask, W, H = compose(host, draws)
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "bm.png"
            gop.ega_to_png(comp, W, H, src)
            convert_view_image(src, rdir / f"view.alias{alias}.png", W,
                               args.verbose,
                               colorspace=None if quant["colorspace"] == "xyz"
                               else quant["colorspace"],
                               palette=quant["palette"], extra=quant)
        save_zplane(mask, rdir / f"zplane.alias{alias}.png")
        # The host's own object images, baked over this scenery: an
        # object drawn here must erase to the trees, not the bare room.
        # build_crt.py gives the pseudo-room a full object-image row.
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run([sys.executable, str(TOOLS / "graphics/gen_object_patches.py"),
                                "--room", str(host), "--alias", str(alias),
                                "--out", td], capture_output=True, text=True)
            if r.returncode:
                raise SystemExit(f"gen_object_patches --alias {alias}: "
                                 f"{r.stdout[-500:]}{r.stderr[-500:]}")
            blob = (Path(td) / f"room{host}.objimg").read_bytes()
        if len(blob) > 4:
            (rdir / f"{rdir.name}.objimg.alias{alias}").write_bytes(blob)
        nz = sum(map(sum, mask))
        return (f"room {host} -> pseudo-room {alias}: {len(draws)} FL objects, "
                f"z-plane {nz} px")

    # Pseudo-rooms in parallel (REGEN_JOBS, default half the CPU cores): the
    # conversions are subprocesses, and each writes only its own files.
    from concurrent.futures import ThreadPoolExecutor
    n = max(1, int(os.environ.get("REGEN_JOBS") or (os.cpu_count() or 2) // 2))
    with ThreadPoolExecutor(max_workers=n) as pool:
        for line in pool.map(one, jobs):
            print(line)
            wrote += 1
    print(f"fl_alias_views: {wrote} pseudo-room view(s)")


if __name__ == "__main__":
    main()
