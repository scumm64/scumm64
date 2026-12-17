#!/usr/bin/env python3
"""
Actor-image patch generator (Actor/Costume Phase 2 — animated-bitmap NPCs).

Renders a SCUMM actor's costume frame and bakes it into a room's `.objimg`
sidecar as a SYNTHETIC object (obj_id >= 1000), reusing the object-image
runtime draw/erase machinery untouched.  This is the path for STATIC /
occasionally-moving NPCs that don't warrant a hardware-sprite slot (only 2
exist) — e.g. the SCUMM Bar's "important-looking pirates" (actor 3, costume
CO_024), which LS_204 places at room-28 (440,132) during the conversation.

Pipeline (mirrors tools/graphics/gen_object_patches.py exactly, so the actor patch
quantizes through the same room-view pipeline → full multicolor, NOT the
4-colour sprite budget):

  render_costume.render_anim(CO, anim)      -> Figure (native EGA-index grid)
  composite onto the room BM.ppm at the actor's (x,y) origin (feet)
  quantize_and_encode (retropixels -> png2prg) clean vs composited
  diff_object                               -> changed cells (22 B each)
  merge as a synthetic object into <room>.objimg  (idempotent: replaces any
  prior record with the same synthetic id)

The costume figure is composited at its NATIVE size in the BM.ppm pixel space
(the bar is 640 px wide native; objimg global cols = px//8, 0..79), exactly
where the existing room-object patches live (verified in play, Phase 3).  Actors
and objects share the SCUMM room coordinate space, so the script's putActor
(x,y) maps directly to BM.ppm pixels.  CO_024 is the whole 3-pirate tableau
(~120x75), so it is NOT squeezed into the ego sprite's 12x42 cell.

Runtime trigger lives in src/game/drain_putact.s (the synthetic id is drawn
when actor 3 enters room 28, erased when it leaves).

Usage:
  # Bake the bar's important-looking pirates (defaults below):
  python3 tools/graphics/gen_actor_patches.py --preview /tmp/pirate

  # General form:
  python3 tools/graphics/gen_actor_patches.py --room 28 --costume CO_024 \
      --anim 4 --x 440 --y 132 --obj-id 1500 [--no-mirror] [--preview DIR]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from pathlib import Path

REPO = ROOT
TOOLS = REPO / "tools"
sys.path.insert(0, str(TOOLS))

# Reuse the object-image pipeline verbatim (same quantizer, same encoder, same
# sidecar format the runtime + build_crt already consume).
import gen_object_patches as gop  # noqa: E402
import anim_frames  # noqa: E402
from render_costume import (load_costume, render_anim, _facing_mirror,  # noqa: E402
                            anim_cycle_len, overlay_figures, Figure)
from game_paths import GamePaths, add_game_arg  # noqa: E402

_GP = GamePaths()
UNPACKED = _GP.unpacked
ROOMS_DIR = _GP.rooms

# Defaults: the SCUMM Bar's important-looking pirates (actor 3, CO_024).
DEF_ROOM = 28
DEF_COSTUME = "CO_024"
DEF_ANIM = 4                 # stand-group, un-mirrored (matches the orig tableau)
DEF_X, DEF_Y = 440, 132      # LS_204 putActor(3, 440, 132)
DEF_OBJ_ID = 1500            # synthetic; must match drain_putact.s SYNTH_PIRATE_OBJ


def find_room_base(room):
    """Locate data/rooms/room_NNN_* and return (dir, base_path)."""
    for d in sorted(ROOMS_DIR.glob(f"room_{room:03d}_*")):
        if d.is_dir():
            base = d / d.name
            return d, base
    return None, None


def find_costume(name):
    """Locate a CO_*.dmp under data/unpacked by stem (any disk/LF)."""
    if Path(name).exists():
        return Path(name)
    stem = name[:-4] if name.endswith(".dmp") else name
    return GamePaths().find_costume_file(stem)


def composite_figure(bg, fig, wx, wy, front=()):
    """Paste a costume Figure (EGA indices, -1 transparent) onto a COPY of bg so
    its origin (ox,oy = the actor's feet/hot-spot) lands at world pixel (wx,wy).
    Returns (out, (px0, py0, px1, py1)) — the composited image and the pixel
    bbox actually touched (clamped to bg).

    `front`: (Figure, x, y) of neighbour actors SCUMM draws AFTER this one
    (over_actors, scumm_draw_order) — repainted over the figure, so where a
    neighbour stands in front it hides this actor as in the original.  The
    bbox stays the figure's own: outside it the neighbours are already in bg."""
    out = [row[:] for row in bg]
    H = len(bg)
    W = len(bg[0]) if H else 0
    x0 = wx - fig.ox
    y0 = wy - fig.oy
    tx0 = ty0 = 1 << 30
    tx1 = ty1 = -1
    for j in range(fig.h):
        y = y0 + j
        if y < 0 or y >= H:
            continue
        frow = fig.grid[j]
        for i in range(fig.w):
            c = frow[i]
            if c < 0:
                continue                      # transparent costume pixel
            x = x0 + i
            if 0 <= x < W:
                out[y][x] = c
                if x < tx0: tx0 = x
                if x > tx1: tx1 = x
                if y < ty0: ty0 = y
                if y > ty1: ty1 = y
    if tx1 < 0:
        return out, None
    for nfig, nx, ny in front:
        _paint(out, nfig, nx, ny)
    return out, (tx0, ty0, tx1, ty1)


def _paint(img, fig, wx, wy):
    """Paint a Figure's opaque pixels into `img` in place (no bbox)."""
    H = len(img)
    W = len(img[0]) if H else 0
    x0, y0 = wx - fig.ox, wy - fig.oy
    for j in range(fig.h):
        y = y0 + j
        if 0 <= y < H:
            frow, orow = fig.grid[j], img[y]
            for i in range(fig.w):
                c = frow[i]
                if c >= 0 and 0 <= x0 + i < W:
                    orow[x0 + i] = c


def scumm_draw_order(actors):
    """[(actor, y)] -> actor numbers in the order v4/v5 SCUMM draws them:
    ScummEngine::processActors' non-stable double-loop sort on y, from the
    actor-number order isInCurrentRoom() lists them in (ScummVM actor.cpp;
    "works exactly the way the original engine did" — ties come out as the
    quirk leaves them, so do not replace this with sorted())."""
    lst = sorted(actors)
    n = len(lst)
    for j in range(n):
        for i in range(n):
            if lst[j][1] < lst[i][1]:
                lst[i], lst[j] = lst[j], lst[i]
    return [a for a, _y in lst]


def _find_entry(cfg, room, ref):
    """The actor_animations entry an over_actors item names: same room, its
    `actor`, and — when the room has several rows for that actor (one per
    spot) — the one anchored at its `x`/`y`."""
    rows = [e for e in cfg.get("animations", [])
            if int(e.get("room", -1)) == int(room) and int(e.get("actor", -1)) == int(ref["actor"])]
    if "x" in ref or "y" in ref:
        rows = [e for e in rows if e.get("x") == ref.get("x") and e.get("y") == ref.get("y")]
    if "costume" in ref:        # one actor, a row per costume at one place
        rows = [e for e in rows if int(e.get("costume", -1)) == int(ref["costume"])]
    if len(rows) != 1:
        raise SystemExit(f"over_actors {ref}: {len(rows)} room-{room} entries match "
                         f"(need exactly one; give x and y, and costume)")
    return rows[0]


def neighbour_figures(entry, cfg, ro):
    """over_actors (planted groups):
    the neighbours standing next to this actor, each as (actor, y, Figure, x)
    in its own entry's REST pose (frame 0, its mirror and z-clip), so the bake
    can put them in the background (drawn before this actor) or repaint them
    over it (drawn after).  Without this, figures closer than their width
    each bake over the bare room and erase each other's edges."""
    import planted_sequences as ps
    out = []
    for ref in entry.get("over_actors", ()):
        ref = ref if isinstance(ref, dict) else {"actor": ref}
        ne = _find_entry(cfg, entry["room"], ref)
        nc = load_costume(find_costume(f"CO_{ne['costume']:03d}"))
        seqs = ps.resolve_sequences(ne, nc)
        ri = ps.rest_index(seqs)
        if ri == ps.NO_REST:
            raise SystemExit(f"over_actors {ref}: that entry has no rest pose")
        fig = fatten_figure(ps.frame_figure(nc, seqs[ri]["specs"][0],
                                            _planted_mirror(ne, nc)), ne)
        if fig is not None and entry_zclip(ne):
            fig = zclip_figure(fig, entry_occ(ne, ro), ne["x"], ne["y"])
        if fig is None:
            raise SystemExit(f"over_actors {ref}: its rest pose draws nothing")
        # a rest drawn away from the put spot (`offset`: Loom room 20's
        # workers stand 46 px up the scaffold at Elevation 46) is painted there
        off = ((ne.get("sequences") or {}).get("rest") or {}).get("offset") or (0, 0)
        out.append((int(ne["actor"]), int(ne["y"]) + int(off[1]), fig,
                    int(ne["x"]) + int(off[0])))
    return out


def with_neighbours(bg, entry, cfg, ro):
    """(bg', front): bg with EVERY over_actors neighbour painted in SCUMM's
    draw order — what the screen holds when this figure is not drawn, so it
    is also the erase target — and the neighbours drawn after this actor,
    to repaint over its frames."""
    nb = neighbour_figures(entry, cfg, ro)
    if not nb:
        return bg, ()
    order = scumm_draw_order([(a, y) for a, y, _f, _x in nb]
                             + [(int(entry["actor"]), int(entry["y"]))])
    by = {a: (f, x, y) for a, y, f, x in nb}
    out = [row[:] for row in bg]
    for a in order:
        if a in by:
            _paint(out, *by[a])
    me = order.index(int(entry["actor"]))
    front = tuple(by[a] for a in order[me + 1:])
    print(f"  room {entry['room']} actor {entry['actor']}: over actors "
          f"{[a for a in order if a in by]}, drawn {order} "
          f"({len(front)} in front)")
    return out, front


def compute_record(bg, W, H, costume_path, anim, mirror, x, y, obj_id,
                   clean_chunks, tmp, tag, label):
    """Render one actor frame, composite onto bg, diff vs the (already
    quantized) clean room, and return a sidecar record dict (or None if the
    figure lands off-room / draws nothing)."""
    c = load_costume(costume_path)
    fig = render_anim(c, anim, mirror=mirror)
    if fig is None:
        print(f"  {label}: anim {anim} draws nothing — skipped", file=sys.stderr)
        return None, None
    comp, bbox = composite_figure(bg, fig, x, y)
    if bbox is None:
        print(f"  {label}: lands off-room — skipped", file=sys.stderr)
        return None, None
    px0, py0, px1, py1 = bbox
    col0, row0, col1, row1 = px0 // 8, py0 // 8, px1 // 8, py1 // 8
    comp_chunks, comp_quant = gop.quantize_and_encode(comp, W, H, W, tmp, tag)
    changed = gop.diff_object(clean_chunks, comp_chunks, col0, row0, col1, row1)
    print(f"  {label}: {fig.w}x{fig.h} mirror={mirror} @({x},{y}) "
          f"cells col {col0}..{col1} row {row0}..{row1} → {len(changed)} changed")
    rec = {"obj_id": obj_id, "name": label,
           "col0": col0, "row0": row0,
           "cols": col1 - col0 + 1, "rows": row1 - row0 + 1, "cells": changed}
    return rec, (comp_quant, bbox)


def composite_layers(c, anims, k, n_frames, mirror, explicit_step=None):
    """Overlay several of a costume's anims (each sampled at frame k of an
    n_frames decimation of its own cycle) aligned by their feet/origin into one
    Figure. A FIXED lock-step choreography (all layers advance together) — this
    is what avoids the combinatorial blowup of independently-phased actors when
    pre-baking composites (a design constraint). `mirror` X-flips the whole composite
    to the in-game facing. `explicit_step` (if not None) overrides the decimated
    step for ALL layers — used to bake one specific frame of an animated anim
    (e.g. the throw's windup/release out of CO_046 anim 28). Returns a Figure."""
    figs = []
    for a in anims:
        n = max(1, anim_cycle_len(c, a))
        step = explicit_step if explicit_step is not None else (k * n) // max(1, n_frames)
        f = render_anim(c, a, step=step, mirror=False)   # UNMIRRORED — one flip
        if f is not None:
            figs.append(f)
    # Slice D of plan_sprite_limb_fidelity §2.2: layers render UNMIRRORED and the
    # X-flip is applied EXACTLY ONCE, here, so `mirror` now means the same single
    # operation the sprite path uses (render_costume.overlay_figures, shared).
    # This replaced a double application (each layer was rendered with its own
    # per-anim facing mirror AND the composite flipped again); the entries in
    # actor_animations.json were re-derived to M' = per_anim_flip XOR M so the
    # baked output is byte-identical (a uniform origin-flip commutes with the
    # origin-aligned overlay).  Byte-verified by
    # tools/graphics/test_planted_composite_figures.py.
    return overlay_figures(figs, mirror)


def render_meat_crop(c, anim, step, mirror):
    """Render one frame of a THROW anim (CO_046 anim 28) keeping ONLY the
    projectile blob — the flying meat that separates from the throwing body —
    and blanking the body.  Used for the room-36 meat flight (step 4c): the
    body throw is drawn by ego_throw_tick (chores 6/7); the meat is a SEPARATE
    planted cycle baked here.

    Rather than fight the per-limb xMove accumulation (deactivating the body
    limbs shifts the meat limb), we render the FULL anim-28 frame and crop to
    the meat region: the body is the leftmost contiguous run of occupied
    columns, and everything past the gap that follows it is the flying meat.
    The feet origin (ox,oy) is PRESERVED and the grid is not resized — the body
    columns are just set transparent — so every cropped frame composites at the
    same anchor and the meat traces its native arc (the diff only emits the
    meat cells, since the blanked body matches the clean background).  Mirror is
    applied AFTER the crop (the body/meat split is found in unmirrored space)."""
    f = render_anim(c, anim, step=step, mirror=False)
    if f is None:
        return None
    occ = [any(f.grid[y][x] >= 0 for y in range(f.h)) for x in range(f.w)]
    i = 0
    while i < f.w and not occ[i]:
        i += 1                              # skip leading empty -> body start
    while i < f.w and occ[i]:
        i += 1                              # skip the body run
    while i < f.w and not occ[i]:
        i += 1                              # skip the gap -> meat start
    meat_start = i
    if meat_start >= f.w:
        return None                         # no separate meat blob at this step
    for y in range(f.h):
        row = f.grid[y]
        for x in range(meat_start):
            row[x] = -1                     # blank the body
    grid, ox, oy = f.grid, f.ox, f.oy
    if mirror:
        grid = [r[::-1] for r in grid]
        ox = (f.w - 1) - ox
    return Figure(f.w, f.h, ox, oy, grid)


def load_zplanes(ro):
    """The room's z-planes as one occlusion grid (BM.ppm pixel space, True =
    foreground: an AlwaysClip actor is hidden there), or None without any.
    Black in zplane*.png occludes, as build_room.is_mask_pixel reads it."""
    from PIL import Image
    planes = sorted(Path(ro).glob("zplane*.png"))
    if not planes:
        return None
    occ = None
    for p in planes:
        im = Image.open(p).convert("L")
        w, h = im.size
        px = im.load()
        grid = [[px[i, j] < 128 for i in range(w)] for j in range(h)]
        occ = grid if occ is None else [[a or b for a, b in zip(ra, rb)]
                                        for ra, rb in zip(occ, grid)]
    return occ


def entry_occ(entry, ro):
    """load_zplanes for an entry that clips (entry_zclip), else None, with the
    entry's `zclip_skip` rectangles cleared: [[x0, y0, x1, y1], ...] in BM.ppm
    px (the entry's own x/y space), x1/y1 exclusive.  A z-plane block that the
    original draws this actor in front of although it is AlwaysClip there
    (Loom room 2: the ending's swans cross the crescent's horizon block, which
    only the crescent rises behind).  Opt-in, never derived."""
    occ = load_zplanes(ro) if entry_zclip(entry) else None
    skip = entry.get("zclip_skip")
    if occ is None or not skip:
        return occ
    H, W = len(occ), len(occ[0]) if occ else 0
    for r in skip:
        x0, y0, x1, y1 = (int(v) for v in r)
        for j in range(max(0, y0), min(H, y1)):
            row = occ[j]
            for i in range(max(0, x0), min(W, x1)):
                row[i] = False
    return occ


def load_object_zplanes(ro, obj_ids, occ=None, size=None):
    """`occ` (or an empty room-sized grid, `size` = (W, H)) with the z-planes
    of these room objects added at their positions: a v4 object image (OI) is
    the obj id, the strips, then its z-planes (the strips' first word is the
    offset to them), each in the room z-plane's RLE (decode_zplane).  None
    when nothing covers anything."""
    import struct
    import xml.etree.ElementTree as ET
    import decode_zplane as dz
    if occ is None:
        if size is None:
            return None
        W, H = size
        occ = [[False] * W for _ in range(H)]
    else:
        occ = [list(r) for r in occ]
    H, W = len(occ), len(occ[0])
    for oid in obj_ids:
        dirs = sorted(Path(ro, "objects").glob(f"{int(oid):04d}_*"))
        if not dirs:
            raise SystemExit(f"clip_objects: room has no object {oid}")
        hd = ET.parse(dirs[0] / "OBHD.xml").getroot().find("code")
        ox, oy = int(hd.find("x").text) * 8, int(hd.find("y").text) * 8
        ow, oh = int(hd.find("width").text) * 8, int(hd.find("height").text)
        d = (dirs[0] / "OI.dmp").read_bytes()
        if d[8:12] == b"IMHD":
            raise SystemExit(f"clip_objects: object {oid}'s OI.dmp holds raw v5 "
                             "blocks; its z-planes need a v5 reader")
        zs = 8 + struct.unpack_from("<H", d, 8)[0]
        planes = 0
        while zs + 2 <= len(d):
            size_ = struct.unpack_from("<H", d, zs)[0]
            px = dz.decode_zplane(d, zs, ow, oh)
            if px is None:
                break
            planes += 1
            for j, row in enumerate(px):
                for i, v in enumerate(row):
                    if v and 0 <= oy + j < H and 0 <= ox + i < W:
                        occ[oy + j][ox + i] = True
            zs += 2 + size_
        if not planes:
            raise SystemExit(f"clip_objects: object {oid}'s image has no z-plane")
    return occ


def load_object_rects(ro, obj_ids, occ=None, size=None):
    """`occ` (or an empty room-sized grid) with these room objects' whole
    rectangles added: a sequence's `under_objects` (planted_sequences), the
    objects a script keeps redrawing where the figure reaches."""
    import xml.etree.ElementTree as ET
    if occ is None:
        if size is None:
            return None
        W, H = size
        occ = [[False] * W for _ in range(H)]
    else:
        occ = [list(r) for r in occ]
    H, W = len(occ), len(occ[0])
    for oid in obj_ids:
        dirs = sorted(Path(ro, "objects").glob(f"{int(oid):04d}_*"))
        if not dirs:
            raise SystemExit(f"under_objects: room has no object {oid}")
        hd = ET.parse(dirs[0] / "OBHD.xml").getroot().find("code")
        ox, oy = int(hd.find("x").text) * 8, int(hd.find("y").text) * 8
        ow, oh = int(hd.find("width").text) * 8, int(hd.find("height").text)
        for j in range(max(0, oy), min(H, oy + oh)):
            for i in range(max(0, ox), min(W, ox + ow)):
                occ[j][i] = True
    return occ


def _bake_delta(sq, figs, bg, W, H, x, y, clean_chunks, tmp, obj_ids, room, costume,
                preview_dir=None, front=()):
    """A `delta` run (planted_sequences): frame 0 is a KEY record over every
    cell any frame changes (frame 0's picture there, the clean room where
    frame 0 does not reach), so drawing it resets the run and erasing it
    clears the whole run; frame k >= 1 holds only the cells whose C64 bytes
    differ from frame k-1's, drawn over it in order.  Returns the records."""
    chunks, union = [], set()
    for k, fig in enumerate(figs):
        if fig is None:
            raise SystemExit(f"room {room} {sq['name']} frame {k}: draws nothing "
                             f"(or is wholly behind the z-plane) — drop the frame")
        comp, bbox = composite_figure(bg, fig, x, y, front)
        if bbox is None:
            raise SystemExit(f"room {room} {sq['name']} frame {k}: lands off-room")
        ch, quant = gop.quantize_and_encode(comp, W, H, W, tmp, f"{sq['name']}d{k}")
        if preview_dir:
            # the curation GUI's C64 preview reads these (curate._baked_strips)
            from PIL import Image
            pv = Path(preview_dir); pv.mkdir(parents=True, exist_ok=True)
            Image.open(quant).save(pv / f"room{room}_{sq['name']}_f{k}.png")
        px0, py0, px1, py1 = bbox
        union |= {(cl["col"], cl["row"]) for cl in
                  gop.diff_object(clean_chunks, ch, px0 // 8, py0 // 8,
                                  px1 // 8, py1 // 8)}
        chunks.append(ch)
    if not union:
        raise SystemExit(f"room {room} {sq['name']}: no frame changes the room")
    order = sorted(union)                         # column-major, as diff_object

    def record(oid, k, cells):
        cl = []
        for col, row in cells:
            p = gop.cell_bytes(chunks[k], col, row)
            b = gop.cell_bytes(clean_chunks, col, row)
            cl.append({"col": col, "row": row,
                       "bitmap": list(p[0]), "screen": p[1], "color": p[2],
                       "bg_bitmap": list(b[0]), "bg_screen": b[1], "bg_color": b[2]})
        c0 = min(c for c, _r in cells); r0 = min(r for _c, r in cells)
        return {"obj_id": oid, "name": f"{sq['name']}-CO_{costume:03d}-f{k}",
                "col0": c0, "row0": r0,
                "cols": max(c for c, _r in cells) - c0 + 1,
                "rows": max(r for _c, r in cells) - r0 + 1, "cells": cl}

    recs = [record(obj_ids[0], 0, order)]
    for k in range(1, len(chunks)):
        changed = [cr for cr in order
                   if gop.cell_bytes(chunks[k], *cr) != gop.cell_bytes(chunks[k - 1], *cr)]
        # identical after the C64 conversion: one cell redrawn as it is keeps
        # the record non-empty (the frame still counts for the timing)
        recs.append(record(obj_ids[k], k, changed or order[:1]))
    print(f"  room {room} {sq['name']}: delta run, key {len(order)} cells + "
          f"{[len(r['cells']) for r in recs[1:]]}")
    return recs


def _room_with_objects(bg, obj_ids, ro):
    """The room's EGA pixels `bg` with these room objects' images drawn on,
    in the order given (as the scripts draw them)."""
    pix = bg
    for oid in obj_ids:
        hit = next((o for o in gop.iter_room_objects(Path(ro)) if o[0] == int(oid)), None)
        if hit is None:
            raise SystemExit(f"room has no image object {oid}")
        _oid, _name, ox, oy, w_strips, height, oi = hit
        px = gop.object_pixels(oi, w_strips, height)
        if px is None:
            raise SystemExit(f"object {oid}'s image does not decode")
        pix = gop.composite(pix, px, ox * 8, oy * 8)
    return pix


def _erase_to_objects(recs, obj_ids, bg, W, H, ro, tmp, tag):
    """Rewrite the background half of every cell of these records (all of a
    sequence's frames) as the room with these objects drawn, so erasing
    whichever frame is up when the figure leaves keeps them on screen
    (planted_sequences `erase_to_objects`)."""
    chunks, _ = gop.quantize_and_encode(_room_with_objects(bg, obj_ids, ro),
                                        W, H, W, tmp, tag)
    for rec in recs:
        for cl in rec["cells"]:
            b = gop.cell_bytes(chunks, cl["col"], cl["row"])
            if b is not None:
                cl["bg_bitmap"], cl["bg_screen"], cl["bg_color"] = list(b[0]), b[1], b[2]


def _erase_without(entry, c, records, bg0, cfg, ro, W, H, tmp):
    """Entry-level `erase_without`: over_actors neighbours that the scripts
    always remove BEFORE this actor leaves.  The frames still draw with every
    neighbour in place, but the erase half of the non-overlay frames (what is
    restored when the figure leaves) is the room WITHOUT them, or the
    neighbour that already left would reappear inside this figure's cells
    (Loom room 23: shepherd 3 walks off before shepherd 2, whose erase
    repainted part of him).  Overlay frames keep theirs: the engine erases an
    overlay by redrawing rest frame 0, while the neighbour still stands."""
    import planted_sequences as ps
    gone = {int(a if not isinstance(a, dict) else a["actor"])
            for a in entry["erase_without"]}
    keep = [a for a in entry.get("over_actors", ())
            if int(a if not isinstance(a, dict) else a["actor"]) not in gone]
    unknown = gone - {int(a if not isinstance(a, dict) else a["actor"])
                      for a in entry.get("over_actors", ())}
    if unknown:
        raise SystemExit(f"room {entry['room']} actor {entry['actor']}: "
                         f"erase_without {sorted(unknown)} not in over_actors")
    ebg, _front = with_neighbours(bg0, dict(entry, over_actors=keep), cfg, ro)
    chunks, _ = gop.quantize_and_encode(ebg, W, H, W, tmp, "erasewo")
    seqs = ps.resolve_sequences(entry, c)
    ids = {oid for (i, _k), oid in ps.frame_objs(entry, seqs).items()
           if not seqs[i].get("overlay")}
    n = 0
    for rec in records:
        if rec["obj_id"] not in ids:
            continue
        for cl in rec["cells"]:
            b = gop.cell_bytes(chunks, cl["col"], cl["row"])
            if b is not None:
                cl["bg_bitmap"], cl["bg_screen"], cl["bg_color"] = list(b[0]), b[1], b[2]
                n += 1
    print(f"  room {entry['room']} actor {entry['actor']}: erases without "
          f"actor(s) {sorted(gone)} ({n} cell(s))")


def zclip_figure(fig, occ, wx, wy):
    """`fig` with every pixel the z-planes cover at world (wx, wy) made
    transparent — what ScummVM draws for an AlwaysClip actor (_forceClip:
    masked by every plane) — and every pixel off the room.  None when nothing
    is left."""
    x0, y0 = wx - fig.ox, wy - fig.oy
    H, W = len(occ), len(occ[0]) if occ else 0
    grid = []
    for j, row in enumerate(fig.grid):
        y = y0 + j
        orow = occ[y] if 0 <= y < H else None
        # off the room counts as hidden too: it never shows
        grid.append([c if c >= 0 and orow is not None and 0 <= x0 + i < W
                     and not orow[x0 + i] else -1 for i, c in enumerate(row)])
    if all(c < 0 for r in grid for c in r):
        return None
    return Figure(fig.w, fig.h, fig.ox, fig.oy, grid)


def palette_figure(fig, entry):
    """`fig` with the actor's palette remap applied, when the entry carries
    `"palette": {"<colour>": <EGA colour>, ...}` -- what the scripts' actorOps
    Palette(i, c) does to the actor in the original (Loom SC_085: Rusty's
    close-up, Palette(5,1), so the magenta irises draw dark blue).  Keyed by
    the figure's colour, which equals the costume palette index for the
    identity-palette costumes this is used on.  Opt-in, never derived."""
    remap = entry.get("palette")
    if fig is None or not remap:
        return fig
    from render_costume import Figure
    m = {int(k): int(v) for k, v in remap.items()}
    grid = [[m.get(c, c) if c >= 0 else c for c in row] for row in fig.grid]
    return Figure(fig.w, fig.h, fig.ox, fig.oy, grid)


def fatten_figure(fig, entry):
    """`fig` with every costume pixel also painted on its free left and right
    neighbours, when the entry says `"fatten": true`.  A figure of lone
    1-px dots (Loom room 34's forge sparks, CO_094: ten single yellow pixels)
    does not survive the halving to C64 multicolour pixels: quantization
    averages each dot into the background and every frame bakes to zero
    cells.  Opt-in, never derived.  The entry's `palette` remap is applied
    first (every figure goes through here)."""
    fig = palette_figure(fig, entry)
    if fig is None or not entry.get("fatten"):
        return fig
    from render_costume import Figure
    grid = [row[:] for row in fig.grid]
    for j, row in enumerate(fig.grid):
        for i, c in enumerate(row):
            if c < 0:
                continue
            for n in (i - 1, i + 1):
                if 0 <= n < fig.w and grid[j][n] < 0:
                    grid[j][n] = c
    return Figure(fig.w, fig.h, fig.ox, fig.oy, grid)


def entry_zclip(entry):
    """Does the bake clip this entry's figure to the room's z-planes?  An
    explicit `"zclip": true/false` wins; else yes when the scripts make the
    actor AlwaysClip in that room (costume_placements.actor_clips).  Actors
    without the class (ScummVM masks them by their walkbox's mask) and
    NeverClip ones are drawn whole."""
    if "zclip" in entry:
        return bool(entry["zclip"])
    try:
        import costume_placements as cp
        return cp.actor_clips().get((int(entry["room"]), int(entry["actor"]))) == "always"
    except Exception:
        return False


def record_from_figure(bg, W, H, fig, x, y, obj_id, clean_chunks, tmp, tag, label,
                       front=(), force_cells=()):
    """Composite a ready Figure onto bg at (x,y), quantize through the room
    pipeline, diff vs the clean room, and return a sidecar record (or None).
    `force_cells`: (col, row) cells the record holds even where they equal
    the clean room (group_walk `cover`)."""
    comp, bbox = composite_figure(bg, fig, x, y, front)
    if bbox is None:
        return None, None
    px0, py0, px1, py1 = bbox
    col0, row0, col1, row1 = px0 // 8, py0 // 8, px1 // 8, py1 // 8
    comp_chunks, comp_quant = gop.quantize_and_encode(comp, W, H, W, tmp, tag)
    changed = gop.diff_object(clean_chunks, comp_chunks, col0, row0, col1, row1)
    if force_cells:
        have = {(cl["col"], cl["row"]) for cl in changed}
        for col, row in sorted(set(force_cells) - have):
            p = gop.cell_bytes(comp_chunks, col, row)
            b = gop.cell_bytes(clean_chunks, col, row)
            if p is None or b is None:
                continue
            changed.append({"col": col, "row": row, "bitmap": list(p[0]),
                            "screen": p[1], "color": p[2], "bg_bitmap": list(b[0]),
                            "bg_screen": b[1], "bg_color": b[2]})
        changed.sort(key=lambda cl: (cl["col"], cl["row"]))
        col0 = min(cl["col"] for cl in changed); col1 = max(cl["col"] for cl in changed)
        row0 = min(cl["row"] for cl in changed); row1 = max(cl["row"] for cl in changed)
    rec = {"obj_id": obj_id, "name": label, "col0": col0, "row0": row0,
           "cols": col1 - col0 + 1, "rows": row1 - row0 + 1, "cells": changed}
    return rec, (comp_quant, bbox)


def unify_cycle_cells(recs, clean_chunks):
    """Give every frame of a cycle the SAME cell set — the union of them all.

    A frame swap is otherwise erase-then-draw: the driver blanks the current
    frame and paints the next one, and on a large figure the gap between the
    two blits is long enough to SEE (the room-28 pirates flicker once a
    second).  When every frame carries the same cells, drawing the next frame
    completely covers the previous one, so the engine can swap with a single
    blit and nothing ever blanks (build_crt verifies the cell sets match and
    tells the driver; mismatched sets just keep the old erase-then-draw).

    A cell in the union that this frame doesn't change IS the clean background
    by definition of "changed", so it can be filled in from `clean_chunks`
    exactly — no re-render.  Returns the number of cells added.
    """
    if len(recs) < 2:
        return 0
    col0 = min(r["col0"] for r in recs)
    row0 = min(r["row0"] for r in recs)
    col1 = max(r["col0"] + r["cols"] - 1 for r in recs)
    row1 = max(r["row0"] + r["rows"] - 1 for r in recs)
    union = set()
    for r in recs:
        union |= {(c["col"], c["row"]) for c in r["cells"]}
    added = 0
    for r in recs:
        have = {(c["col"], c["row"]) for c in r["cells"]}
        for col, row in sorted(union - have):
            b = gop.cell_bytes(clean_chunks, col, row)
            if b is None:
                continue                      # off-grid: sets stay unequal
            r["cells"].append({
                "col": col, "row": row,
                "bitmap": list(b[0]), "screen": b[1], "color": b[2],
                "bg_bitmap": list(b[0]), "bg_screen": b[1], "bg_color": b[2],
            })
            added += 1
        r["cells"].sort(key=lambda c: (c["col"], c["row"]))
        r["col0"], r["row0"] = col0, row0
        r["cols"], r["rows"] = col1 - col0 + 1, row1 - row0 + 1
    return added


def _grow_record(rec, cells, chunks):
    """Add (col, row) cells to an objimg record, filled from `chunks` (the
    screen as it is under/with the record), and widen its bbox.  Returns the
    number of cells added (off-grid cells are skipped)."""
    have = {(c["col"], c["row"]) for c in rec["cells"]}
    added = 0
    for col, row in sorted(set(cells) - have):
        b = gop.cell_bytes(chunks, col, row)
        if b is None:
            continue
        rec["cells"].append({
            "col": col, "row": row,
            "bitmap": list(b[0]), "screen": b[1], "color": b[2],
            "bg_bitmap": list(b[0]), "bg_screen": b[1], "bg_color": b[2],
        })
        added += 1
    if added:
        rec["cells"].sort(key=lambda c: (c["col"], c["row"]))
        c0 = min(c["col"] for c in rec["cells"]); c1 = max(c["col"] for c in rec["cells"])
        r0 = min(c["row"] for c in rec["cells"]); r1 = max(c["row"] for c in rec["cells"])
        rec["col0"], rec["row0"] = c0, r0
        rec["cols"], rec["rows"] = c1 - c0 + 1, r1 - r0 + 1
    return added


def _chunks_with_record(clean_chunks, rec):
    """`clean_chunks` with one objimg record's object cells patched in — the
    screen as it is with that object drawn, taken from the SHIPPED bytes (a
    re-quantized render would not be byte-stable, docs/plan_animation_catalog)."""
    chunks = [(bytearray(b), bytearray(sc), bytearray(co)) for b, sc, co in clean_chunks]
    for cell in rec["cells"]:
        col, row = cell["col"], cell["row"]
        ch, lc = col // 40, col % 40
        bo, so = row * 320 + lc * 8, row * 40 + lc
        chunks[ch][0][bo:bo + 8] = bytes(cell["bitmap"])
        chunks[ch][1][so] = cell["screen"]
        chunks[ch][2][so] = cell["color"]
    return [(bytes(b), bytes(sc), bytes(co)) for b, sc, co in chunks]


def _ega_diff_cells(a, b, bbox):
    """The (col, row) cells inside `bbox` (px) where EGA images a and b differ."""
    px0, py0, px1, py1 = bbox
    out = set()
    for y in range(py0, py1 + 1):
        ra, rb = a[y], b[y]
        for x in range(px0, px1 + 1):
            if ra[x] != rb[x]:
                out.add((x // 8, y // 8))
    return out


def _cover_cells(sq, entry, cfg, ro):
    """The cells of the rest frames of the rows a group_walk's `cover` names
    (actor + x/y in the same room) — the figures' pixel footprints."""
    import planted_sequences as ps
    cells = set()
    for ref in sq["cover"]:
        ne = _find_entry(cfg, entry["room"], ref)
        nc = load_costume(find_costume(f"CO_{ne['costume']:03d}"))
        seqs = ps.resolve_sequences(ne, nc)
        ri = ps.rest_index(seqs)
        if ri == ps.NO_REST:
            continue
        f = fatten_figure(ps.frame_figure(nc, seqs[ri]["specs"][0],
                                          _planted_mirror(ne, nc)), ne)
        if f is None:
            continue
        x0, y0 = int(ne["x"]) - f.ox, int(ne["y"]) - f.oy
        for j in range(f.h):
            for i in range(f.w):
                if f.grid[j][i] >= 0:
                    cells.add(((x0 + i) // 8, (y0 + j) // 8))
    return cells


def _blank_record(oid, label, chunks, cell):
    """A frame that draws nothing visible: one cell, its object half equal
    to its background half (planted_sequences `blank`)."""
    col, row = int(cell[0]), int(cell[1])
    b = gop.cell_bytes(chunks, col, row)
    if b is None:
        raise SystemExit(f"  {label}: blank_cell {cell} is outside the room")
    return {"obj_id": oid, "name": label, "col0": col, "row0": row, "cols": 1, "rows": 1,
            "cells": [{"col": col, "row": row, "bitmap": list(b[0]), "screen": b[1],
                       "color": b[2], "bg_bitmap": list(b[0]), "bg_screen": b[1],
                       "bg_color": b[2]}]}


def _bake_v2(entry, c, mirror, bg, W, H, x, y, records, room, tmp, clean_chunks,
             preview_dir=None, stats=None, occ=None, front=(), bare=None,
             cfg_all=None):
    """Bake a v2 `sequences` entry:
    every sequence's frames as consecutive objects from base_obj_id, rest
    first.  An OVERLAY sequence (talk heads) bakes each frame as the diff
    against REST FRAME 0 — composited over the rest pose and diffed against
    the shipped rest record's cells, so the overlay's erase bytes restore the
    rest pose exactly and its cells stay inside the rest frame's.  Returns
    (records, frames baked).  `occ` (load_zplanes): clip every frame to
    the room's z-planes (entry_zclip)."""
    import planted_sequences as ps

    free_anims = {int(a) for a in entry.get("noclip_anims", ())}

    def figure(spec, occ=occ, m=mirror):
        if occ is not None and free_anims and spec[0] == 'fids' \
                and free_anims & set(spec[1]):
            # `noclip_anims`: a `poses` composite of two actors the scripts
            # draw together, one AlwaysClip and one NeverClip (Loom room 39's
            # chimney: actor 10's embers inside the stack, actor 11's plume
            # drawn after it, over the z-plane).  The clipped layers are
            # clipped, the free ones drawn over them whole.
            from render_costume import overlay_figures
            clip = [a for a in spec[1] if a not in free_anims]
            free = [a for a in spec[1] if a in free_anims]
            lo = fatten_figure(ps.frame_figure(c, ('fids', clip, spec[2]), m),
                               entry) if clip else None
            if lo is not None:
                lo = zclip_figure(lo, occ, x, y)
            hi = fatten_figure(ps.frame_figure(c, ('fids', free, spec[2]), m), entry)
            return overlay_figures([lo, hi])
        fig = fatten_figure(ps.frame_figure(c, spec, m), entry)
        if fig is not None and occ is not None:
            fig = zclip_figure(fig, occ, x, y)
        return fig
    ro = gop.find_room_dir(room)
    seqs = ps.resolve_sequences(entry, c)
    objs = ps.frame_objs(entry, seqs)
    rest_i = ps.rest_index(seqs)
    ids = set(objs.values())
    records = [r for r in records if r["obj_id"] not in ids]
    total = 0
    rest_grown = 0
    rest_rec = rest_comp = rest_chunks = None
    for i, sq in enumerate(seqs):
        # A sequence's own `mirror` overrides the row's: a row that faces one
        # way but walks off the other (MI1 room 83's ghost: W stand/talk, its
        # legs walk out E) needs SCUMM's flip per anim (W flipped, E/S/N as
        # stored).  Overlays and as_rest aliases keep the row's.
        raw = entry.get("sequences", {}).get(sq["name"])
        smir = bool(raw["mirror"]) if isinstance(raw, dict) and "mirror" in raw \
            else mirror
        if sq.get("alias"):
            src = "the rest run" if rest_i != ps.NO_REST and \
                sq["obj"] == seqs[rest_i]["obj"] else f"the run at obj {sq['obj']}"
            print(f"  room {room} {sq['name']}: plays {src} (alias)")
            continue
        cyc_recs = []
        nbytes = 0
        if sq["overlay"]:
            if rest_rec is None:
                raise SystemExit(f"room {room} {sq['name']}: overlay needs the "
                                 f"rest frame baked first")
            if rest_comp is None:
                rest_fig = figure(seqs[rest_i]["specs"][0])
                rest_comp, _ = composite_figure(bg, rest_fig, x, y, front)
                rest_chunks = _chunks_with_record(clean_chunks, rest_rec)
        socc = occ
        # `over_objects`: this sequence plays over room objects a script has
        # drawn by then (room 53's chore 7 after the wall broke, object 885),
        # so its frames are baked onto the room WITH them: the figure's
        # surroundings, the unify / delta-key fill and the erase.
        sbg, sclean, sfront = bg, clean_chunks, front
        if sq.get("bare") and bare is not None:
            # group_walk: every member is in the frame, so it goes on the
            # room WITHOUT the over_actors neighbours (they are blank then);
            # a plain sequence marked `bare` plays after they have left
            sbg, sclean, sfront = bare[0], bare[1], ()
        if sq.get("blank"):
            for k in range(sq["frames"]):
                rec = _blank_record(objs[(i, k)], f"{sq['name']}-blank-f{k}",
                                    clean_chunks, sq["specs"][k][1])
                records.append(rec)
                cyc_recs.append(rec)
                nbytes += 22
                total += 1
            print(f"  room {room} {sq['name']}: {sq['frames']} blank frame(s) "
                  f"(objs {sq['obj']}..{sq['obj'] + sq['frames'] - 1}), tick "
                  f"{sq['tick']}, mode {sq['mode']}")
            if stats is not None:
                stats.append({"name": sq["name"], "chore": sq["chore"],
                              "frames": sq["frames"], "bytes": nbytes,
                              "cells": sq["frames"], "grown": 0, "tick": sq["tick"],
                              "mode": sq["mode"], "overlay": False,
                              "objs": [r["obj_id"] for r in cyc_recs]})
            continue
        if sq.get("over_objects"):
            sbg = _room_with_objects(bg, sq["over_objects"], ro)
            sclean, _ = gop.quantize_and_encode(sbg, W, H, W, tmp, f"{sq['name']}ov")
            print(f"  room {room} {sq['name']}: baked over object(s) "
                  f"{sq['over_objects']}")
        if sq.get("clip_objects"):
            socc = load_object_zplanes(ro, sq["clip_objects"], occ, (W, H))
            print(f"  room {room} {sq['name']}: also behind object(s) "
                  f"{sq['clip_objects']}'s z-plane")
        if sq.get("under_objects"):
            socc = load_object_rects(ro, sq["under_objects"], socc, (W, H))
            print(f"  room {room} {sq['name']}: kept out of object(s) "
                  f"{sq['under_objects']}' rectangles")
        if sq.get("delta"):
            figs = [figure(spec, socc, smir) for spec in sq["specs"]]
            cyc_recs = _bake_delta(sq, figs, sbg, W, H, x, y, sclean, tmp,
                                   [objs[(i, k)] for k in range(sq["frames"])],
                                   room, entry["costume"], preview_dir, front)
            records.extend(cyc_recs)
            total += len(cyc_recs)
            nbytes = sum(len(r["cells"]) * 22 for r in cyc_recs)
            if i == rest_i:
                rest_rec = cyc_recs[0]
        for k in range(0 if sq.get("delta") else sq["frames"]):
            fig = figure(sq["specs"][k], socc, smir)
            if fig is None:
                if socc is not None and ps.frame_figure(c, sq["specs"][k], smir):
                    raise SystemExit(f"room {room} {sq['name']} frame {k}: wholly "
                                     f"behind the z-plane — drop the frame")
                raise SystemExit(f"room {room} {sq['name']} frame {k} (anim "
                                 f"{sq['anim']} step {sq['steps'][k]}): draws "
                                 f"nothing — CO_{entry['costume']:03d} has no "
                                 f"picture there; pick another anim or step")
            lbl = f"{sq['name']}-CO_{entry['costume']:03d}-f{k}"
            oid = objs[(i, k)]
            if sq["overlay"]:
                # A limb-persistence frame is the WHOLE figure (the rest
                # pose's limbs, with this anim's replacing theirs), so it goes
                # on the bare room: over the rest pose, every pixel a limb
                # moved AWAY from kept the rest's ink (the room-29 voodoo
                # lady's anim 34 crosses a leg: three legs).  Diffed against
                # the rest composite, those cells now repaint as background.
                # Explicit layer poses and crops stay painted over the rest.
                under = bg if sq["specs"][k][0] == "limbs" else rest_comp
                comp, bbox = composite_figure(under, fig, x, y, front)
                if bbox is None:
                    raise SystemExit(f"  {lbl}: lands off-room")
                cand = _ega_diff_cells(comp, rest_comp, bbox)
                if not cand:
                    raise SystemExit(f"room {room} {sq['name']} frame {k}: identical "
                                     f"to the rest pose — not an overlay frame"
                                     + (" (a chore that shows the rest pose: "
                                        "{\"as_rest\": true})" if sq["frames"] == 1 else ""))
                col0 = min(cc for cc, rr in cand); col1 = max(cc for cc, rr in cand)
                row0 = min(rr for cc, rr in cand); row1 = max(rr for cc, rr in cand)
                comp_chunks, comp_quant = gop.quantize_and_encode(comp, W, H, W, tmp,
                                                                  f"{sq['name']}{k}")
                changed = [cl for cl in gop.diff_object(rest_chunks, comp_chunks,
                                                        col0, row0, col1, row1)
                           if (cl["col"], cl["row"]) in cand]
                rest_cells = {(cl["col"], cl["row"]) for cl in rest_rec["cells"]}
                outside = {(cl["col"], cl["row"]) for cl in changed} - rest_cells
                if outside:
                    # The engine erases an overlay by redrawing rest frame 0,
                    # so the rest record must cover every cell an overlay
                    # draws.  Grow it with those cells as they are with the
                    # rest pose on screen — clean background there, by
                    # definition of the rest's changed cells — so drawing the
                    # rest is unchanged and erasing the overlay restores them
                    # (a poodle jumping above the lying pack, room 36).
                    rest_grown += _grow_record(rest_rec, outside, rest_chunks)
                rec = {"obj_id": oid, "name": lbl, "col0": col0, "row0": row0,
                       "cols": col1 - col0 + 1, "rows": row1 - row0 + 1,
                       "cells": changed}
                extra = (comp_quant, bbox)
            else:
                force = _cover_cells(sq, entry, cfg_all, ro) if k == 0 and sq.get("cover") else ()
                rec, extra = record_from_figure(sbg, W, H, fig, x, y, oid,
                                                sclean, tmp,
                                                f"{sq['name']}{k}", lbl, sfront,
                                                force_cells=force)
                if rec is None:
                    raise SystemExit(f"  {lbl}: lands off-room"
                                     + (" or wholly behind the z-plane — end the "
                                        "glide where it still shows and use mode "
                                        "once_clear" if occ is not None else ""))
            records.append(rec)
            cyc_recs.append(rec)
            nbytes += len(rec["cells"]) * 22
            total += 1
            if i == rest_i and k == 0:
                rest_rec = rec
            if preview_dir and extra:
                from PIL import Image
                pv = Path(preview_dir); pv.mkdir(parents=True, exist_ok=True)
                Image.open(extra[0]).save(pv / f"room{room}_{sq['name']}_f{k}.png")
        if not entry.get("allow_duplicate_frames"):
            seen = {}
            for rec in cyc_recs:
                key = (rec["col0"], rec["row0"], repr(rec["cells"]))
                if key in seen:
                    print(f"  room {room} {sq['name']}: obj {rec['obj_id']} "
                          f"repeats obj {seen[key]} (stored twice)")
                seen[key] = rec["obj_id"]
        grown = unify_cycle_cells(cyc_recs, rest_chunks if sq["overlay"] else sclean) \
            if sq.get("unify", True) and not sq.get("delta") else 0
        nbytes += grown * 22
        if sq.get("erase_to_objects") and cyc_recs:
            _erase_to_objects(cyc_recs, sq["erase_to_objects"], sbg, W, H,
                              ro, tmp, f"{sq['name']}eto")
            print(f"  room {room} {sq['name']}: erases to object(s) "
                  f"{sq['erase_to_objects']}")
        if stats is not None:
            stats.append({"name": sq["name"], "chore": sq["chore"],
                          "frames": sq["frames"], "bytes": nbytes,
                          "cells": sum(len(r["cells"]) for r in cyc_recs),
                          "grown": grown, "tick": sq["tick"], "mode": sq["mode"],
                          "overlay": sq["overlay"],
                          "objs": [rec["obj_id"] for rec in cyc_recs]})
        print(f"  room {room} {sq['name']}: {sq['frames']} frame(s) "
              f"(objs {sq['obj']}..{sq['obj'] + sq['frames'] - 1}"
              + (f", frame 0 on presence obj {objs[(i, 0)]}" if objs[(i, 0)] != sq['obj'] else "")
              + f"), {nbytes} B, tick {sq['tick']}, mode {sq['mode']}"
              + (" overlay" if sq["overlay"] else "")
              + (f" (+{grown} union cells, single-blit swap)" if grown else ""))
    if rest_grown:
        print(f"  room {room} rest: +{rest_grown} background cell(s) so "
              f"redrawing it erases every overlay")
        if stats is not None:
            stats.append({"name": "rest_grown", "grown": rest_grown,
                          "bytes": rest_grown * 22})
    if entry.get("unify_all"):
        tails = ps.delta_tail_objs(seqs)
        all_recs = [r for r in records if r["obj_id"] in ids and r["obj_id"] not in tails]
        grown = unify_cycle_cells(all_recs, clean_chunks)
        print(f"  room {room}: unify_all +{grown} cells")
        if stats is not None:
            stats.append({"name": "unify_all", "grown": grown, "bytes": grown * 22})
    return records, total


def _planted_mirror(entry, c):
    """The X-flip for a planted composite entry (Slice D step 3).

    Precedence: an explicit `mirror` in the entry (a live-verified output) wins;
    otherwise anim_frames.resolve_mirror derives it from facing as the sprite
    pool does (curator `facing` override -> scripted facing -> per-anim).  A None
    from resolve_mirror (no scripted facing) keeps the historical False default.

    CAVEAT (verified in play): resolve_mirror is only a FIRST GUESS for a
    planted composite.  It is reliable for STANDARD directional actors, but a
    hand-authored composite picks SPECIFIC directional anims that already encode
    the facing (e.g. CO_041 body chore 6 faces S, head anim 5 faces E), so a
    facing-derived flip double-counts and comes out wrong — CO_041 and CO_019
    both bake correctly UN-mirrored, the opposite of resolve_mirror's True.  Trust
    the explicit `mirror` for these; verify a bare entry's derived flip in-game."""
    if "mirror" in entry:
        return bool(entry["mirror"])
    import anim_frames
    m, _why = anim_frames.resolve_mirror(entry["costume"],
                                         override=entry.get("facing"),
                                         header_mirror=c.mirror)
    return bool(m) if m is not None else False


def _owned_ids(cfg, room):
    """Every synthetic object id the v2 entries of `room` in `cfg` own."""
    import planted_sequences as ps
    out = set()
    for e in cfg.get("animations", []):
        if int(e.get("room", -1)) != int(room) or not ps.is_v2(e):
            continue
        try:
            co = find_costume(f"CO_{e['costume']:03d}")
            seqs = ps.resolve_sequences(e, load_costume(co) if co else None)
            out |= set(ps.frame_objs(e, seqs).values())
        except Exception:
            pass
    return out


def bake_animations(cfg_path=None, preview_dir=None, only=None, dry_run=False,
                    stats=None, purge=()):
    """Bake every entry in data/actor_animations.json. Each entry is a state
    machine for one actor with one or more named `cycles`; each cycle bakes its
    `frames` as CONSECUTIVE synthetic objects (base_obj_id+k), merged
    idempotently into the room's .objimg. Returns total frames baked.

    `dry_run` (v2 entries only): bake in memory and write nothing — the
    curation GUI prices a draft this way.  `stats` (a list) collects one dict
    per baked v2 sequence (bytes, cells, frames, objs).  `purge`: object ids
    to drop from each baked room's sidecar first — the ids an edited entry
    owned before and no longer emits (a v2 bake only replaces the ids it
    re-emits, so a shrunk entry would otherwise leave orphan frames)."""
    import tempfile
    if cfg_path is None:
        cfg_path = _GP.actor_animations
    cfg = json.loads(Path(cfg_path).read_text())
    # over_actors neighbours resolve against this cfg AND the shipped one: a
    # curation-GUI draft (--entry-json) arrives alone, its neighbours are not.
    ncfg = cfg
    if Path(cfg_path) != Path(_GP.actor_animations) and Path(_GP.actor_animations).exists():
        _key = lambda e: (e.get("room"), e.get("actor"), e.get("x"), e.get("y"))
        _mine = {_key(e) for e in cfg.get("animations", [])}
        ncfg = {"animations": cfg.get("animations", []) + [
            e for e in json.loads(Path(_GP.actor_animations).read_text()).get("animations", [])
            if _key(e) not in _mine]}
    total = 0
    # `only` = "room:actor" — bake JUST that entry.  Baking everything
    # re-renders unrelated rooms, and re-baking is not byte-stable (png2prg
    # nondeterminism), so a single new
    # animation would rewrite the shipped bytes of the dogs and the low-fibre
    # pirate for no reason.
    _only = None
    if only:
        try:
            _r, _a = (int(v) for v in str(only).split(":"))
            _only = (_r, _a)
        except ValueError:
            print(f"  bake_animations: bad --only {only!r}; baking all")
    for entry in cfg.get("animations", []):
        if _only and (int(entry.get("room", -1)),
                      int(entry.get("actor", -1))) != _only:
            continue
        room = entry["room"]
        rdir, base = find_room_base(room)
        ro = gop.find_room_dir(room)
        if base is None or ro is None or not (ro / "BM.ppm").exists():
            print(f"room {room}: missing room dir / BM.ppm — skipped", file=sys.stderr)
            continue
        objimg_path = Path(f"{base}.objimg")
        if not objimg_path.exists():
            print(f"room {room}: no .objimg — skipped", file=sys.stderr)
            continue
        co_path = find_costume(f"CO_{entry['costume']:03d}")
        if co_path is None:
            print(f"  CO_{entry['costume']:03d}: not found — skipped", file=sys.stderr)
            continue
        c = load_costume(co_path)
        # Slice D step 3 (plan_sprite_limb_fidelity §2.2): the X-flip DEFAULTS to
        # anim_frames.resolve_mirror — the SAME single authority the sprite path
        # uses (curator `facing` override -> the facing the scripts pin -> per-anim),
        # so a planted composite and its sprite twin face the same way. An explicit
        # `mirror` in the entry still WINS (it is a live-verified output; dropping
        # it re-derives from facing and may flip the pose — do that per entry after
        # verifying in-game). resolve_mirror returning None (no scripted facing,
        # e.g. CO_046) keeps the historical False default.
        mirror = _planted_mirror(entry, c)
        bg, W, H = gop.ega_indices_from_ppm(ro / "BM.ppm")
        x, y = entry["x"], entry["y"]
        # `anchor_game`: the anchor given in GAME-px — the engine's actor coordinate
        # space (what `actor_x`/`actor_y` read at runtime). The bake composites in
        # BM.ppm PIXEL space, which is W/room_width wider (rooms are horizontally
        # doubled: 320 BM-px vs 160 game-px), so scale by that ratio (Y by H/room_height,
        # usually 1:1). This is the ONLY reliable anchor for a sprite↔bitmap actor whose
        # stop point is pathfinding-resolved — the static object walk-to HINT is moved by
        # walkActorToObject's width/walkbox adjust (e.g. obj-475 hint 140 → actual 94),
        # so it must come from a runtime read (design §8). Static NPCs keep using their
        # putActor anchor directly (already in BM-px); `anchor_game` is opt-in per entry.
        anchor_game = entry.get("anchor_game")
        if anchor_game is not None:
            rj = json.loads((rdir / "room.json").read_text())
            gw, gh = int(rj.get("width", 160)), int(rj.get("height", H))
            x = anchor_game[0] * (W // gw)
            y = anchor_game[1] * (H // gh)
            print(f"  anchor_game {tuple(anchor_game)} game-px → ({x},{y}) BM-px "
                  f"(scale {W}/{gw} x {H}/{gh})", file=sys.stderr)
        room_b, records = gop.parse_sidecar(objimg_path.read_bytes())
        if purge:
            # Never purge an id another entry of this room owns: two rows can
            # share an actor (--only bakes both), and the second bake would
            # otherwise delete the first one's fresh frames.
            keep = _owned_ids(cfg, room)
            gone = [r["obj_id"] for r in records
                    if r["obj_id"] in purge and r["obj_id"] not in keep]
            records = [r for r in records if r["obj_id"] not in gone]
            if gone:
                print(f"  room {room}: purged obj(s) {gone} (no longer in the entry)")
        import planted_sequences as ps
        if ps.is_v2(entry):
            if entry.get("over_actors") and any(
                    sq.get("over_objects") or sq.get("erase_to_objects")
                    for sq in (entry.get("sequences") or {}).values()
                    if isinstance(sq, dict)):
                raise SystemExit(f"room {room} actor {entry['actor']}: over_actors "
                                 f"with over_objects/erase_to_objects is not "
                                 f"supported (objects would paint over the neighbours)")
            # Entry-level `over_objects`: the WHOLE row (rest, overlays, erase)
            # plays over room objects a script drew before the actor arrived
            # and keeps drawn while it stands there (Loom room 19's crystal
            # ball: SC_065 draws the vision image, object 379 or 380, then puts
            # the figures in it).  Painted before the over_actors neighbours,
            # so it combines with them, unlike the per-sequence form.
            if entry.get("over_objects"):
                bg = _room_with_objects(bg, entry["over_objects"], ro)
                print(f"  room {room} actor {entry['actor']}: row baked over "
                      f"object(s) {entry['over_objects']}")
            bg0 = bg
            bg, front = with_neighbours(bg, entry, ncfg, ro)
            with tempfile.TemporaryDirectory() as td, gop.room_quant(room, W):
                tmp = Path(td)
                clean_chunks, _ = gop.quantize_and_encode(bg, W, H, W, tmp, "clean")
                bare = None
                if any(isinstance(sq, dict) and ("group_walk" in sq or sq.get("bare"))
                       for sq in entry["sequences"].values()):
                    bare = (bg0, clean_chunks) if bg0 is bg else \
                        (bg0, gop.quantize_and_encode(bg0, W, H, W, tmp, "bare")[0])
                seq_stats = [] if stats is not None else None
                occ = entry_occ(entry, ro)
                if occ is not None:
                    print(f"  room {room} actor {entry['actor']}: clipped to the "
                          f"room's z-planes (AlwaysClip)")
                records, n = _bake_v2(entry, c, mirror, bg, W, H, x, y, records,
                                      room, tmp, clean_chunks, preview_dir,
                                      stats=seq_stats, occ=occ, front=front,
                                      bare=bare, cfg_all=ncfg)
                if entry.get("erase_without"):
                    _erase_without(entry, c, records, bg0, ncfg, ro, W, H, tmp)
                if stats is not None:
                    stats.append({"room": room, "actor": entry["actor"],
                                  "sequences": seq_stats})
            total += n
            sidecar = gop.build_sidecar(room_b, records)
            gop.verify_sidecar(room_b, records, sidecar)
            if dry_run:
                print(f"room {room}: dry run, {objimg_path.name} not written "
                      f"(would be {len(sidecar)} B)")
                continue
            objimg_path.write_bytes(sidecar)
            print(f"room {room}: wrote {objimg_path.name} ({len(sidecar)} B)")
            continue
        if dry_run:
            print(f"room {room}: --dry-run bakes v2 `sequences` entries only — "
                  f"skipped", file=sys.stderr)
            continue
        # Three entry forms: (1) chore_map (script-driven) bakes one single-frame
        # pose per listed chore at obj base+chore; (2) a "cycles" map (var-gated
        # state machine); (3) legacy single-cycle "layers"/"frames"/"base_obj_id".
        cm = entry.get("chore_map")
        if cm is not None:
            base = cm["base_obj_id"]
            cycles = {}
            for entry_ch in cm["chores"]:
                # bare int -> single-anim pose; {chore, layers} -> composite the
                # listed costume anims (e.g. [body, head] — SCUMM keeps the head
                # limb from a prior animate() across body changes, which a single
                # anim can't capture; compositing approximates it with a fixed head).
                # {chore, anim, frame} -> bake ONE specific frame of an animated
                # anim (the throw's windup/release from CO_046 anim 28); the meat
                # and body are limbs 1+2 of that anim, already composited together.
                if isinstance(entry_ch, dict):
                    ch = int(entry_ch["chore"])
                    if "anim" in entry_ch:
                        layers = [int(entry_ch["anim"])]
                        step = int(entry_ch.get("frame", 0))
                    else:
                        layers = entry_ch.get("layers", [ch])
                        step = None
                else:
                    ch = int(entry_ch)
                    layers = [ch]
                    step = None
                cycles[f"chore{ch}"] = {"layers": layers, "frames": 1, "step": step,
                                        "base_obj_id": base + ch, "tick": 0}
            # Optional looping IDLE (the guard dogs animate while guarding): a
            # multi-frame cycle baked like a kind-0 cycle, played by the engine
            # whenever no action chore is shown.
            idle = entry.get("idle")
            if idle is not None:
                cycles["idle"] = {"layers": idle.get("layers"), "poses": idle.get("poses"),
                                  "frames": idle["frames"],
                                  "step": None, "base_obj_id": idle["base_obj_id"],
                                  "tick": idle.get("tick", 8),
                                  # A presence-gated actor's frame 0 IS the object
                                  # the engine's putActorInRoom hook shows and hides:
                                  # bake the
                                  # resting pose there, not at base+0, so the hook
                                  # and the driver never both draw the same figure.
                                  "frame0_obj": entry.get("presence_obj")}
        else:
            cycles = entry.get("cycles")
            if cycles is None:
                cycles = {"anim": {k: entry[k] for k in ("layers", "frames", "base_obj_id", "tick")}}
        with tempfile.TemporaryDirectory() as td, gop.room_quant(room, W):
            tmp = Path(td)
            clean_chunks, _ = gop.quantize_and_encode(bg, W, H, W, tmp, "clean")
            for cname, cyc in cycles.items():
                nfr = cyc["frames"]
                base_id = cyc["base_obj_id"]
                # frame k -> obj id. Only frame 0 can be redirected (a presence-
                # gated actor's resting pose lives on the hook-owned object).
                f0 = cyc.get("frame0_obj")
                obj_of = (lambda k: base_id + k) if f0 is None else \
                         (lambda k: (int(f0) if k == 0 else base_id + k))
                ids = {obj_of(k) for k in range(nfr)}
                records = [r for r in records if r["obj_id"] not in ids]
                # An "unbaked" cycle (e.g. the meat's invisible guard frame) emits
                # NO objimg records — the engine draws/erases its obj ids as no-ops
                # (an id absent from the OG index is skipped), keeping the actor
                # invisible until its eat cycle fires.  We still purged any stale
                # records for those ids above.
                if cyc.get("unbaked"):
                    print(f"  room {room} {cname}: unbaked "
                          f"(objs {base_id}..{base_id+nfr-1}) — no records")
                    continue
                # A "meat_crop" cycle bakes one cropped projectile frame per
                # listed step of an animated throw anim (CO_046 anim 28).
                mc = cyc.get("meat_crop")
                # `poses`: one curated frame id per frame ("anim:step", or
                # "body+head:step" for a layer composite — anim_frames.parse_fid),
                # exactly what the curator picked in the curation GUI.  `layers`
                # instead DECIMATES those anims' cycles over `frames`, which for
                # a 1-step anim bakes N identical frames (the 27 stills the
                # troll shipped with until M0 of plan_planted_chore_sequences).
                poses = cyc.get("poses")
                if poses is not None:
                    poses = [anim_frames.parse_fid(p) for p in poses]
                    if len(poses) != nfr or any(p is None for p in poses):
                        raise SystemExit(
                            f"room {room} {cname}: `poses` must hold {nfr} valid "
                            f"frame ids (anim[+anim]:step), got {cyc.get('poses')}")
                n_baked = 0
                bytes_total = 0
                cyc_recs = []
                for k in range(nfr):
                    if mc is not None:
                        fig = render_meat_crop(c, int(mc["anim"]),
                                               int(mc["steps"][k]), mirror)
                    elif poses is not None:
                        fig = composite_layers(c, poses[k][0], k, nfr, mirror,
                                               explicit_step=poses[k][1])
                    else:
                        fig = composite_layers(c, cyc["layers"], k, nfr, mirror,
                                               explicit_step=cyc.get("step"))
                    if fig is None:
                        print(f"  {cname} frame {k}: empty — skipped", file=sys.stderr)
                        continue
                    lbl = f"{cname}-CO_{entry['costume']:03d}-f{k}"
                    rec, extra = record_from_figure(bg, W, H, fig, x, y, obj_of(k),
                                                    clean_chunks, tmp, f"{cname}{k}", lbl)
                    if rec is None:
                        print(f"  {lbl}: lands off-room — skipped", file=sys.stderr)
                        continue
                    records.append(rec)
                    cyc_recs.append(rec)
                    n_baked += 1
                    bytes_total += len(rec["cells"]) * 22
                    if preview_dir and extra:
                        from PIL import Image
                        pv = Path(preview_dir); pv.mkdir(parents=True, exist_ok=True)
                        Image.open(extra[0]).save(pv / f"room{room}_{cname}_f{k}.png")
                # Two byte-identical frames in one cycle are a decimation
                # artefact, not an animation: they cost cells and OG index
                # entries and show nothing new.  Refuse them unless the entry
                # asks for a deliberate hold (a ping-pong loop repeating a pose).
                if not cyc.get("allow_duplicate_frames"):
                    seen = {}
                    for rec in cyc_recs:
                        key = (rec["col0"], rec["row0"], repr(rec["cells"]))
                        if key in seen:
                            raise SystemExit(
                                f"room {room} {cname}: obj {rec['obj_id']} is "
                                f"byte-identical to obj {seen[key]} — bake one "
                                f"frame per distinct pose (or set "
                                f"\"allow_duplicate_frames\": true on the cycle)")
                        seen[key] = rec["obj_id"]
                grown = unify_cycle_cells(cyc_recs, clean_chunks)
                bytes_total += grown * 22
                print(f"  room {room} {cname}: {n_baked} frames "
                      f"(objs {sorted(ids)[0]}..{sorted(ids)[-1]}"
                      + (f", frame 0 on presence obj {int(f0)}" if f0 else "")
                      + f"), {bytes_total} B"
                      + (f" (+{grown} union cells, single-blit frame swap)"
                         if grown else ""))
                total += n_baked
        sidecar = gop.build_sidecar(room_b, records)
        gop.verify_sidecar(room_b, records, sidecar)
        objimg_path.write_bytes(sidecar)
        print(f"room {room}: wrote {objimg_path.name} ({len(sidecar)} B)")
    print(f"\nTotal animation frames baked: {total}")
    return total


def bake_room(room, specs, preview_dir=None):
    """Bake a list of synthetic-actor specs into one room's .objimg (idempotent
    on obj_id). spec = dict(costume, anim, mirror, x, y, obj_id, label)."""
    import tempfile
    rdir, base = find_room_base(room)
    if base is None:
        print(f"room {room}: dir not found — skipped", file=sys.stderr); return 0
    objimg_path = Path(f"{base}.objimg")
    ro = gop.find_room_dir(room)
    if not objimg_path.exists() or ro is None or not (ro / "BM.ppm").exists():
        print(f"room {room}: missing .objimg or BM.ppm — skipped", file=sys.stderr)
        return 0
    bg, W, H = gop.ega_indices_from_ppm(ro / "BM.ppm")
    room_b, records = gop.parse_sidecar(objimg_path.read_bytes())
    n = 0
    with tempfile.TemporaryDirectory() as td, gop.room_quant(room, W):
        tmp = Path(td)
        clean_chunks, _ = gop.quantize_and_encode(bg, W, H, W, tmp, "clean")
        for i, s in enumerate(specs):
            co_path = find_costume(f"CO_{s['costume']:03d}")
            if co_path is None:
                print(f"  CO_{s['costume']:03d}: not found — skipped", file=sys.stderr)
                continue
            rec, extra = compute_record(bg, W, H, co_path, s["anim"], s["mirror"],
                                        s["x"], s["y"], s["obj_id"], clean_chunks,
                                        tmp, f"a{i}", s.get("label", f"obj{s['obj_id']}"))
            if rec is None:
                continue
            records = [r for r in records if r["obj_id"] != s["obj_id"]]
            records.append(rec)
            n += 1
            if preview_dir and extra:
                from PIL import Image
                pv = Path(preview_dir); pv.mkdir(parents=True, exist_ok=True)
                Image.open(extra[0]).save(pv / f"room{room}_obj{s['obj_id']}_quant.png")
    sidecar = gop.build_sidecar(room_b, records)
    gop.verify_sidecar(room_b, records, sidecar)
    objimg_path.write_bytes(sidecar)
    print(f"room {room}: wrote {objimg_path.name} ({len(records)} objects, "
          f"{n} synthetic actor(s) baked, {len(sidecar)} B)")
    return n


def bake_from_config(preview_dir=None, rooms=None):
    """Bake every width_forced bitmap actor in data/actor_config.json that has a
    position (only those in `rooms`, when given).  Returns total baked."""
    cfg_path = _GP.actor_config
    cfg = json.loads(cfg_path.read_text())
    by_room = {}
    skipped = []
    for room, rd in cfg.get("rooms", {}).items():
        for actor, e in rd.get("actors", {}).items():
            if not e.get("width_forced"):
                continue
            if "x" not in e or "y" not in e or "costume" not in e:
                skipped.append((room, actor, "no literal position/costume"))
                continue
            by_room.setdefault(int(room), []).append({
                "costume": e["costume"], "anim": e.get("anim", 4),
                "mirror": bool(e.get("mirror", False)),
                "x": e["x"], "y": e["y"], "obj_id": e["synthetic_obj_id"],
                "label": e.get("name") or f"actor{actor}-CO_{e['costume']:03d}",
            })
    total = 0
    for room in sorted(by_room):
        if rooms is not None and room not in rooms:
            continue
        total += bake_room(room, by_room[room], preview_dir)
    if skipped:
        print(f"\n{len(skipped)} width_forced bitmap(s) skipped (need manual x/y):")
        for room, actor, why in skipped:
            print(f"  room {room} actor {actor}: {why}")
    print(f"\nTotal synthetic actors baked: {total}")
    return total


def main():
    ap = argparse.ArgumentParser(description="Generate actor-image patches (Phase 2)")
    ap.add_argument("--from-config", action="store_true",
                    help="bake every width_forced bitmap in data/actor_config.json")
    ap.add_argument("--animations", action="store_true",
                    help="bake composited frame cycles from data/actor_animations.json")
    ap.add_argument("--room", type=int, default=None,
                    help=f"the room (single bake: default {DEF_ROOM}; with "
                         f"--from-config: only that room's poses)")
    ap.add_argument("--costume", default=DEF_COSTUME, help="CO_XXX or a .dmp path")
    ap.add_argument("--anim", type=int, default=DEF_ANIM)
    ap.add_argument("--step", type=int, default=0,
                    help="frame within the anim's cycle (default 0); a planted "
                         "animation costs each pose separately, so measuring "
                         "only step 0 understates a multi-pose figure")
    ap.add_argument("--x", type=int, default=DEF_X, help="actor X (SCUMM/BM px)")
    ap.add_argument("--y", type=int, default=DEF_Y, help="actor Y (SCUMM/BM px)")
    ap.add_argument("--obj-id", type=int, default=DEF_OBJ_ID,
                    help="synthetic object id (>=1000); must match drain_putact.s")
    ap.add_argument("--mirror", dest="mirror", action="store_true", default=None,
                    help="force X-flip (default: per-anim facing rule)")
    ap.add_argument("--no-mirror", dest="mirror", action="store_false",
                    help="force no X-flip")
    ap.add_argument("--preview", default=None,
                    help="dir for EGA/quant preview PNGs (eyeball before commit)")
    ap.add_argument("--measure-only", action="store_true",
                    help="compute the changed-cell cost (and previews) but do "
                         "NOT write the room .objimg sidecar — the curation "
                         "GUI's cost probe")
    ap.add_argument("--json", default=None,
                    help="write the measurement as JSON to this path (or - "
                         "for stdout); implies machine-readable output")
    ap.add_argument("--only", default=None, metavar="ROOM:ACTOR",
                    help="with --animations, bake only that entry (baking "
                         "all rewrites unrelated rooms; re-bakes are not "
                         "byte-stable)")
    ap.add_argument("--entry-json", default=None, metavar="PATH",
                    help="with --animations, bake the ONE entry in this file "
                         "instead of actor_animations.json (a draft from the "
                         "curation GUI)")
    ap.add_argument("--purge-objs", default=None, metavar="ID,ID,..",
                    help="with --animations, drop these synthetic objects from "
                         "the baked room's sidecar first (ids an edited entry "
                         "no longer owns)")
    ap.add_argument("--dry-run", action="store_true",
                    help="with --animations, bake v2 entries in memory and "
                         "write no sidecar (pair with --json for the "
                         "per-sequence bytes)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if args.animations:
        cfg_path = None
        if args.entry_json:
            import tempfile
            entry = json.loads(Path(args.entry_json).read_text())
            fd, cfg_path = tempfile.mkstemp(suffix=".json")
            os.close(fd)
            Path(cfg_path).write_text(json.dumps({"animations": [entry]}))
        stats = [] if args.json else None
        try:
            bake_animations(cfg_path=cfg_path, preview_dir=args.preview,
                            only=args.only, dry_run=args.dry_run, stats=stats,
                            purge={int(o) for o in args.purge_objs.split(",") if o}
                            if args.purge_objs else ())
        finally:
            if cfg_path:
                os.unlink(cfg_path)
        if args.json:
            blob = json.dumps(stats, indent=1)
            if args.json == "-":
                print(blob)
            else:
                Path(args.json).write_text(blob + "\n")
        return 0

    if args.from_config:
        bake_from_config(args.preview,
                         rooms=None if args.room is None else {args.room})
        return 0
    if args.room is None:
        args.room = DEF_ROOM

    rdir, base = find_room_base(args.room)
    if base is None:
        print(f"error: room {args.room} dir not found under {ROOMS_DIR}", file=sys.stderr)
        return 1
    objimg_path = Path(f"{base}.objimg")
    if not objimg_path.exists() and not args.measure_only:
        # Only the BAKE needs an existing sidecar to merge into.  Measuring
        # composites the costume onto the room BACKGROUND and diffs — it never
        # reads the sidecar, and 35 of the 79 converted rooms have none yet, so
        # requiring one here blocked costing exactly the NEW animations this is
        # for (the swordfight rooms among them).
        print(f"error: {objimg_path} not found (run the object-image gen first)",
              file=sys.stderr)
        return 1

    ro = gop.find_room_dir(args.room)
    if ro is None or not (ro / "BM.ppm").exists():
        print(f"error: BM.ppm for room {args.room} not found under {UNPACKED}",
              file=sys.stderr)
        return 1

    co_path = find_costume(args.costume)
    if co_path is None:
        print(f"error: costume {args.costume} not found under {UNPACKED}",
              file=sys.stderr)
        return 1

    # --- render the costume frame ---
    c = load_costume(co_path)
    fig = render_anim(c, args.anim, mirror=args.mirror, step=args.step)
    if fig is None:
        print(f"error: {co_path.name} anim {args.anim} draws nothing", file=sys.stderr)
        return 1
    mir = args.mirror if args.mirror is not None else _facing_mirror(args.anim, c.mirror)
    print(f"{co_path.name} anim {args.anim}: {fig.w}x{fig.h} origin@({fig.ox},{fig.oy}) "
          f"mirror={mir} -> place at SCUMM ({args.x},{args.y})")

    # --- composite onto the room background ---
    bg, W, H = gop.ega_indices_from_ppm(ro / "BM.ppm")
    comp, bbox = composite_figure(bg, fig, args.x, args.y)
    if bbox is None:
        print("error: figure landed entirely off the room background", file=sys.stderr)
        return 1
    px0, py0, px1, py1 = bbox
    col0, row0 = px0 // 8, py0 // 8
    col1, row1 = px1 // 8, py1 // 8
    print(f"  room {W}x{H}: occupies px ({px0},{py0})..({px1},{py1}) "
          f"= cells col {col0}..{col1} row {row0}..{row1}")

    # --- quantize clean vs composited through the room pipeline, diff ---
    import tempfile
    with tempfile.TemporaryDirectory() as td, gop.room_quant(args.room, W):
        tmp = Path(td)
        clean_chunks, clean_quant = gop.quantize_and_encode(bg, W, H, W, tmp, "clean")
        comp_chunks, comp_quant = gop.quantize_and_encode(comp, W, H, W, tmp, "actor")
        changed = gop.diff_object(clean_chunks, comp_chunks, col0, row0, col1, row1)
        bbox_cells = (col1 - col0 + 1) * (row1 - row0 + 1)
        print(f"  bbox {col1-col0+1}x{row1-row0+1} ({bbox_cells} cells) "
              f"-> {len(changed)} changed cells, {len(changed)*22} B blob")

        synth = {
            "obj_id": args.obj_id, "name": f"actor-{args.costume}",
            "col0": col0, "row0": row0,
            "cols": col1 - col0 + 1, "rows": row1 - row0 + 1,
            "cells": changed,
        }

        measurement = {
            "room": args.room, "costume": args.costume, "anim": args.anim,
            "step": args.step,
            "x": args.x, "y": args.y, "mirror": mir,
            "figure": {"w": fig.w, "h": fig.h, "ox": fig.ox, "oy": fig.oy},
            "px_bbox": [px0, py0, px1, py1],
            "cell_bbox": [col0, row0, col1, row1],
            "bbox_cells": bbox_cells,
            "changed_cells": len(changed),
            "cost_bytes": len(changed) * 22,
        }

        # --- merge into the room's .objimg (idempotent on obj_id) ---
        # Skipped entirely under --measure-only: the cost is already known, and
        # rebuilding the sidecar would drag in unrelated pre-existing records
        # (which can fail their own invariants) for a probe that never writes.
        if not args.measure_only:
            room_b, records = gop.parse_sidecar(objimg_path.read_bytes())
            records = [r for r in records if r["obj_id"] != args.obj_id]
            records.append(synth)
            sidecar = gop.build_sidecar(room_b, records)
            gop.verify_sidecar(room_b, records, sidecar)

        if args.preview:
            pv = Path(args.preview)
            pv.mkdir(parents=True, exist_ok=True)
            from PIL import Image
            gop.ega_to_png(comp, W, H, pv / f"room{args.room}_actor_ega.png")
            Image.open(comp_quant).save(pv / f"room{args.room}_actor_quant.png")
            Image.open(clean_quant).save(pv / f"room{args.room}_clean_quant.png")
            # tight crop around the actor for a quick eyeball
            qi = Image.open(comp_quant).convert("RGB")
            crop = qi.crop((max(0, px0 - 8), max(0, py0 - 8),
                            min(W, px1 + 8), min(H, py1 + 8)))
            crop.save(pv / f"room{args.room}_actor_crop.png")
            measurement["preview_dir"] = str(pv.resolve())
            print(f"  preview -> {pv}/room{args.room}_actor_*.png")

    if args.json:
        blob = json.dumps(measurement, indent=1)
        if args.json == "-":
            print(blob)
        else:
            Path(args.json).write_text(blob + "\n")

    if args.measure_only:
        print(f"measure-only: {measurement['changed_cells']} changed cells, "
              f"{measurement['cost_bytes']} B — sidecar NOT written")
        return 0

    objimg_path.write_bytes(sidecar)
    print(f"Wrote {objimg_path} ({len(records)} objects incl. synthetic "
          f"{args.obj_id}, {len(sidecar)} B)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
