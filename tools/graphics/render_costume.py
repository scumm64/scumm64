#!/usr/bin/env python3
"""
SCUMM v4 (Monkey Island 1 EGA) costume renderer for SCUMM64.

Unlike tools/convert/re/decode_costume.py (which brute-force-scans for cel headers and
fails on wide figures), this follows the ACTUAL ScummVM ClassicCostumeLoader /
ClassicCostumeRenderer walk:

  loadCostume:           header at file+0 (ScummPacker .dmp keeps the 4-byte
                         size prefix, so _baseptr == file start for field access)
    _numAnim   = file[6]
    _format    = file[7] & 0x7F          (0x58 = codec1, 16 colours)
    _mirror    = file[7] & 0x80
    _palette   = file[8 .. 8+16]
    ptr        = file + 8 + numColors(=16) = file+24
    _frameOffsets = ptr+2   = file+26     (indexed by LIMB:  + limb*2)
    _dataOffsets  = ptr+34  = file+58     (indexed by ANIM:  + anim*2)
    _animCmds  = file + u16(ptr)          (= file+0x86 for CO_059)

  costumeDecodeData(anim): r = baseptr + u16(_dataOffsets + anim*2); if 0 -> none
    mask = u16(r); r += 2                  (active-limb bitmask, MSB = limb 0)
    for i in 0..15 (test mask bit 15 first, then shift left):
        if active: j = u16(r); r += 2; extra = r[0]; r += 1
            cmd = _animCmds[j]
            0x7A -> unstop limb; 0x79 -> stop limb;
            else -> curpos[i] = start[i] = j; end = j + (extra & 0x7F);
                    loop flag = extra & 0x80

  drawLimb(limb): i = curpos[limb] & 0x7FFF
    frameptr = baseptr + u16(_frameOffsets + limb*2)
    code = _animCmds[i] & 0x7F;  if code == 0x7B -> nothing to draw
    _srcPtr = baseptr + u16(frameptr + code*2)
    CostumeInfo @ _srcPtr: width,height,relX,relY,moveX,moveY (6x int16 LE)
    xmoveCur = _xMove + relX ; ymoveCur = _yMove + relY
    _xMove += moveX ; _yMove -= moveY
    pixels (codec1 RLE) start at _srcPtr+12, COLUMN-MAJOR.

Codec1 RLE byte: (colour<<4)|run ; run==0 -> next byte is the run length.
Colour index 0 is transparent. Otherwise palette[idx] -> EGA index -> RGB.

This module exposes:
  load_costume(path) -> Costume
  render_anim(costume, anim) -> Figure (RGBA-ish: 2D EGA-index grid, -1 = transparent)
and a CLI that dumps a contact sheet of all anims (to identify the stand frame)
or renders one anim to a PNG.

Multicolor C64 sprite emission is added in a later step once the stand frame /
facing is confirmed visually.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
import argparse
from pathlib import Path
from dataclasses import dataclass, field
from typing import List, Optional


def _load_shared_inks():
    """The two inks every multicolour sprite shares ($D025/$D026): game.json
    "sprite_shared_inks" [bit-pair 01, bit-pair 11], default black + white.
    game.c reads the same key through gen_game_limits (GAME_SPR_MC0/MC1)."""
    try:
        sys.path.insert(0, str(TOOLS))
        from game_paths import GamePaths
        v = GamePaths().manifest().get('sprite_shared_inks', [0, 1])
        return int(v[0]), int(v[1])
    except Exception:
        return 0, 1


SHARED_MC0, SHARED_MC1 = _load_shared_inks()

EGA_PALETTE = [
    (0x00, 0x00, 0x00), (0x00, 0x00, 0xAA), (0x00, 0xAA, 0x00), (0x00, 0xAA, 0xAA),
    (0xAA, 0x00, 0x00), (0xAA, 0x00, 0xAA), (0xAA, 0x55, 0x00), (0xAA, 0xAA, 0xAA),
    (0x55, 0x55, 0x55), (0x55, 0x55, 0xFF), (0x55, 0xFF, 0x55), (0x55, 0xFF, 0xFF),
    (0xFF, 0x55, 0x55), (0xFF, 0x55, 0xFF), (0xFF, 0xFF, 0x55), (0xFF, 0xFF, 0xFF),
]

CODE_NOTHING = 0x7B   # drawLimb: code == 0x7B means "nothing to draw"
CMD_STOP     = 0x79
CMD_UNSTOP   = 0x7A


_OLD256 = None


def _old256() -> bool:
    """ScummVM GF_OLD256 (Zak FM-Towns, game.json graphics "towns256")."""
    global _OLD256
    if _OLD256 is None:
        try:
            from game_paths import GamePaths
            _OLD256 = GamePaths().manifest().get('graphics') == 'towns256'
        except Exception:
            _OLD256 = False
    return _OLD256


def u16(d, o):
    return d[o] | (d[o + 1] << 8)


def s16(d, o):
    return struct.unpack_from('<h', d, o)[0]


@dataclass
class Costume:
    data: bytes
    num_anim: int                 # anims 0..num_anim-1 (header byte + 1)
    fmt: int
    mirror: bool
    palette: List[int]            # 16 entries: costume-colour -> EGA index
    frame_offsets_base: int       # file+26, indexed by limb*2
    data_offsets_base: int        # file+58, indexed by anim*2
    anim_cmds_base: int           # file + u16(file+24)
    anchor_drop: int = 0          # cell rows kept below the origin (cell_anchor_drop)
    cid: Optional[int] = None     # costume number (CO_NNN), keys sprite_retouch.json


_ANCHOR_DROPS = None


def _cell_anchor_drops():
    """actor_config.json "cell_anchor_drop": {costume id: rows}.  A costume
    whose figure hangs BELOW its origin (CO_056, room 72's floating key: the
    hot-spot is the top of the ring) loses everything under the origin, because
    the cell pins the origin on its bottom row (CELL_ANCHOR_Y).  `rows` raises
    the origin that far inside the cell so the figure fits; the sprite is then
    drawn that much too high, which the game's DATA corrects: a source patch
    places the actor that many rows lower (room72-floating-key: putActor y
    60 -> 69).  The two numbers must agree.  The costumes listed in
    "cell_anchor_drop_engine" (one id or a list) are instead lowered by the
    engine (npc_dy.s scans a table gen_game_limits generates): Loom's CO_004
    and CO_007, placed and walked from too many scripts to patch.  The
    curation GUI sets the rows ("cell anchor" card, /api/anchor_drop)."""
    global _ANCHOR_DROPS
    if _ANCHOR_DROPS is None:
        _ANCHOR_DROPS = {}
        try:
            import json
            sys.path.insert(0, str(TOOLS))
            from game_paths import GamePaths
            p = GamePaths().base / 'actor_config.json'
            raw = json.loads(p.read_text()).get('cell_anchor_drop', {})
            _ANCHOR_DROPS = {int(k): int(v) for k, v in raw.items()
                             if not str(k).startswith('_')}
        except Exception:
            pass
    return _ANCHOR_DROPS


_CELL_SHRINK = None


def _cell_shrink():
    """actor_config.json "cell_shrink": {costume id: percent}.  Poetic licence
    for a costume too wide for the 12-px sprite cell (Loom's CO_007 messenger,
    52 SCUMM px wide): instead of clipping its sides at the world scale, the
    whole costume is drawn smaller.  `percent` scales the usual height-bound
    cell scale; 0 picks the largest scale at which every frame fits the cell
    whole (costume_fit_scale).  Set from the curation GUI ("cell anchor" card,
    /api/cell_shrink)."""
    global _CELL_SHRINK
    if _CELL_SHRINK is None:
        _CELL_SHRINK = {}
        try:
            import json
            sys.path.insert(0, str(TOOLS))
            from game_paths import GamePaths
            p = GamePaths().base / 'actor_config.json'
            raw = json.loads(p.read_text()).get('cell_shrink', {})
            _CELL_SHRINK = {int(k): int(v) for k, v in raw.items()
                            if not str(k).startswith('_')}
        except Exception:
            pass
    return _CELL_SHRINK


def _costume_id_of(path):
    stem = Path(str(path)).stem                 # CO_056
    if stem.startswith('CO_') and stem[3:].isdigit():
        return int(stem[3:])
    return None


def load_costume(path) -> Costume:
    d = open(path, 'rb').read()
    if d[4:6] != b'CO':
        raise ValueError(f"{path}: bad magic {d[4:6]!r}")
    # The header byte is the LAST anim index, not a count: ScummVM's
    # costumeDecodeData rejects only `anim > _numAnim`, and the data-offset
    # table carries numAnim+1 entries.  Reading it as a count dropped every
    # costume's final anim (CO_076's smoke loop is anim 26 = chore 6 facing 2).
    num_anim = d[6] + 1
    fmt_byte = d[7]
    fmt = fmt_byte & 0x7F
    mirror = (fmt_byte & 0x80) != 0
    # codec1: 0x58 = 16 colours, 0x59 = 32 (ScummVM ClassicCostumeLoader).  The
    # format only sizes the palette and the RLE byte (see decode_rle_col_major).
    if fmt not in (0x58, 0x59):
        raise ValueError(f"{path}: only codec1 0x58/0x59 supported, got 0x{fmt:02x}")
    num_colors = 32 if fmt == 0x59 else 16
    palette = list(d[8:8 + num_colors])
    ptr = 8 + num_colors                      # file+24
    anim_cmds_base = u16(d, ptr) + 0          # baseptr(=file) + offset
    return Costume(
        data=d, num_anim=num_anim, fmt=fmt, mirror=mirror, palette=palette,
        frame_offsets_base=ptr + 2,           # file+26
        data_offsets_base=ptr + 34,           # file+58
        anim_cmds_base=anim_cmds_base,
        anchor_drop=_cell_anchor_drops().get(_costume_id_of(path), 0),
        cid=_costume_id_of(path),
    )


@dataclass
class LimbState:
    curpos: int = 0xFFFF
    start: int = 0
    end: int = 0
    stopped: bool = False
    active: bool = False


def decode_anim(c: Costume, anim: int) -> List[LimbState]:
    """Faithful costumeDecodeData: returns per-limb (0..15) state for one anim."""
    d = c.data
    limbs = [LimbState() for _ in range(16)]
    if anim < 0 or anim >= c.num_anim:
        return limbs
    off = u16(d, c.data_offsets_base + anim * 2)
    if off == 0:
        return limbs                          # r == baseptr -> nothing
    r = off                                   # baseptr is file start
    mask = u16(d, r); r += 2
    i = 0
    # iterate testing MSB (bit15 = limb 0) first, shifting left each step
    while mask & 0xFFFF:
        if mask & 0x8000:
            j = u16(d, r); r += 2
            if j == 0xFFFF:
                limbs[i].curpos = 0xFFFF
                limbs[i].start = 0
            else:
                extra = d[r]; r += 1
                cmd = d[c.anim_cmds_base + j]
                if cmd == CMD_UNSTOP:
                    limbs[i].stopped = False
                elif cmd == CMD_STOP:
                    limbs[i].stopped = True
                else:
                    limbs[i].curpos = j
                    limbs[i].start = j
                    limbs[i].end = j + (extra & 0x7F)
                    if extra & 0x80:
                        limbs[i].curpos |= 0x8000
                    limbs[i].active = True
        i += 1
        mask = (mask << 1) & 0xFFFF
    return limbs


@dataclass
class Cel:
    width: int
    height: int
    rel_x: int
    rel_y: int
    move_x: int
    move_y: int
    px: List[List[int]]           # [y][x] costume-colour index (0 = transparent)


def decode_rle_col_major(d: bytes, start: int, w: int, h: int,
                         color_shift: int = 4) -> List[List[int]]:
    """One RLE byte = colour << color_shift | run (0 = run in the next byte):
    shift 4 for a 16-colour costume, 3 for a 32-colour one (costume.cpp _shr)."""
    px = [[0] * w for _ in range(h)]
    pos = start
    x = y = 0
    n = len(d)
    while x < w and pos < n:
        b = d[pos]; pos += 1
        color = b >> color_shift
        run = b & ((1 << color_shift) - 1)
        if run == 0:
            if pos >= n:
                break
            run = d[pos]; pos += 1
        for _ in range(run):
            if y < h and x < w:
                px[y][x] = color
            y += 1
            if y >= h:
                y = 0
                x += 1
    return px


def get_limb_cel(c: Costume, limb: int, curpos: int) -> Optional[Cel]:
    """Faithful drawLimb cel fetch (no on-screen blit)."""
    d = c.data
    i = curpos & 0x7FFF
    code = d[c.anim_cmds_base + i] & 0x7F
    while code == 0x78 and _old256():
        # Costume sound command (v < 6): ScummVM's increaseAnim steps past it
        # to the next code in the same tick, so it is never drawn.
        i += 1
        code = d[c.anim_cmds_base + i] & 0x7F
    if code == CODE_NOTHING:
        return None
    frameptr = u16(d, c.frame_offsets_base + limb * 2)   # baseptr + ...
    srcptr = u16(d, frameptr + code * 2)                 # baseptr + ...
    w = u16(d, srcptr)
    h = u16(d, srcptr + 2)
    rel_x = s16(d, srcptr + 4)
    rel_y = s16(d, srcptr + 6)
    move_x = s16(d, srcptr + 8)
    move_y = s16(d, srcptr + 10)
    if w <= 0 or h <= 0 or w > 320 or h > 200:
        return None
    px = decode_rle_col_major(d, srcptr + 12, w, h,
                              3 if c.fmt == 0x59 else 4)
    return Cel(w, h, rel_x, rel_y, move_x, move_y, px)


@dataclass
class Figure:
    # grid of EGA colour indices, -1 = transparent. origin (feet) at (ox, oy).
    w: int
    h: int
    ox: int
    oy: int
    grid: List[List[int]]
    anchor_drop: int = 0          # Costume.anchor_drop of the costume drawn


def _facing_mirror(anim: int, costume_mirror: bool) -> bool:
    """The LEGACY per-anim default of render_anim (mirror=None): X-flip every
    facing except West.  That is ScummVM's `_mirror` flag read the wrong way
    round -- ClassicCostumeRenderer::setFacing sets _mirror = (oldDir != 0) ||
    header flag, and drawLimb's scaleXStep = _mirror ? +1 : -1, so a TRUE
    _mirror draws the cel AS STORED and only West (on a costume without the
    header flag) is flipped.  anim = oldDir + frame*4, oldDir 0=W,1=E,2=S,3=N.
    Kept for callers that curated against it (anim_frames.resolve_mirror,
    planted figures); the stand/walk grids use scumm_facing_render instead
    (the S/N rows of every pooled costume had been mirrored).
    """
    return (anim % 4 != 0) or costume_mirror


# SCUMM64 facing code (0=E, 1=W, 2=S, 3=N: game/facing_delta.s, the sprite rows'
# order) -> SCUMM oldDir (0=W, 1=E, 2=S, 3=N, an anim's low two bits).
OLDDIR_OF_FACING = (1, 0, 2, 3)
FACING_OF_OLDDIR = (1, 0, 2, 3)      # the inverse (the map is its own inverse)


def scumm_facing_render(c: 'Costume', facing: int):
    """(oldDir, mirror) to render the stand/walk/talk anims of SCUMM64 `facing`
    exactly as ScummVM draws them (ClassicCostumeRenderer::setFacing +
    drawLimb): the stored cels for E/S/N, flipped for W unless the costume
    header carries its own West cels (mirror flag)."""
    od = OLDDIR_OF_FACING[facing]
    return od, (od == 0 and not c.mirror)


def render_anim(c: Costume, anim: int, pad: int = 8,
                mirror: Optional[bool] = None, step: int = 0) -> Optional[Figure]:
    """Composite one anim's frame into a Figure.

    Coordinates follow drawLimb: cel drawn at (xMove+relX, yMove+relY) relative
    to the actor origin (feet); xMove/yMove accumulate across limbs.  `step`
    advances each active limb's curpos within its [start..end] loop (clamped),
    so step 0..N-1 walk through a cycle's frames.  When `mirror` is None it is
    derived from the facing (West un-flipped, E/S/N flipped) per ScummVM.
    """
    if mirror is None:
        mirror = _facing_mirror(anim, c.mirror)
    limbs = decode_anim(c, anim)
    if step:
        for l in limbs:
            if l.active and l.curpos != 0xFFFF:
                l.curpos = min((l.curpos & 0x7FFF) + step, l.end)
    return _composite_limbs(c, limbs, mirror, pad)


def _composite_limbs(c: Costume, limbs, mirror, pad: int = 8) -> Optional[Figure]:
    """Composite a list of 16 LimbStates into a Figure (origin at the feet)."""
    cels = []
    x_move = y_move = 0
    for limb in range(16):
        st = limbs[limb]
        if not st.active or st.curpos == 0xFFFF or st.stopped:
            continue
        cel = get_limb_cel(c, limb, st.curpos)
        if cel is None:
            continue                          # ScummVM advances move only on a cel
        cx = x_move + cel.rel_x
        cy = y_move + cel.rel_y
        x_move += cel.move_x
        y_move -= cel.move_y
        cels.append((cx, cy, cel))
    if not cels:
        return None
    minx = min(cx for cx, cy, cel in cels)
    miny = min(cy for cx, cy, cel in cels)
    maxx = max(cx + cel.width for cx, cy, cel in cels)
    maxy = max(cy + cel.height for cx, cy, cel in cels)
    W = (maxx - minx) + 2 * pad
    H = (maxy - miny) + 2 * pad
    grid = [[-1] * W for _ in range(H)]
    for cx, cy, cel in cels:
        bx = cx - minx + pad
        by = cy - miny + pad
        for y in range(cel.height):
            for x in range(cel.width):
                ci = cel.px[y][x]
                if ci == 0:
                    continue                  # transparent
                ega = c.palette[ci] if ci < len(c.palette) else ci
                gy, gx = by + y, bx + x
                if 0 <= gy < H and 0 <= gx < W:
                    grid[gy][gx] = ega
    ox = -minx + pad
    oy = -miny + pad
    if mirror:
        grid = [row[::-1] for row in grid]    # X-flip the whole figure
        ox = (W - 1) - ox
    return Figure(W, H, ox, oy, grid, c.anchor_drop)


def render_talk_frame(c: Costume, body_anim: int, head_anim: int, head_step: int,
                      mirror: Optional[bool] = None) -> Optional[Figure]:
    """Composite a talking figure: the body limbs from `body_anim` (a stand
    pose) but the head limb (limb 1) taken from `head_anim` (a talk anim) at
    `head_step`.  This mirrors SCUMM talk, where only the head limb cycles
    (mouth) while the body stays put."""
    if mirror is None:
        mirror = _facing_mirror(body_anim, c.mirror)
    limbs = decode_anim(c, body_anim)
    head = decode_anim(c, head_anim)
    h = head[1]
    if h.active and h.curpos != 0xFFFF:
        limbs[1] = LimbState(curpos=min((h.curpos & 0x7FFF) + head_step, h.end),
                             start=h.start, end=h.end, active=True, stopped=False)
    return _composite_limbs(c, limbs, mirror, pad=8)


def limb_state_after(c: Costume, anims) -> List[LimbState]:
    """The 16 limb states after playing `anims` = [(anim, step), ...] in order,
    the way SCUMM's costumeDecodeData leaves them: each anim REPLACES only the
    limbs its mask names (at `step` into that limb's loop, clamped to its end)
    and every other limb keeps what the earlier anims set.  A talk anim that
    activates only the head limb therefore yields the previous body with a
    talking head — the general rule render_talk_frame hardcoded for limb 1."""
    limbs = [LimbState() for _ in range(16)]
    for anim, step in anims:
        for i, l in enumerate(decode_anim(c, anim)):
            if not l.active:
                continue
            if l.curpos != 0xFFFF and step:
                l = LimbState(curpos=min((l.curpos & 0x7FFF) + step, l.end),
                              start=l.start, end=l.end, stopped=l.stopped,
                              active=True)
            limbs[i] = l
    return limbs


def render_limb_state(c: Costume, anims, mirror: Optional[bool] = None,
                      pad: int = 8) -> Optional[Figure]:
    """Composite the figure SCUMM would show after playing `anims` =
    [(anim, step), ...] in order (limb_state_after).  With one (anim, step)
    this is render_anim(c, anim, step=step).  `mirror` None derives the
    X-flip from the FIRST anim's facing, like render_anim."""
    if not anims:
        return None
    if mirror is None:
        mirror = _facing_mirror(anims[0][0], c.mirror)
    return _composite_limbs(c, limb_state_after(c, anims), mirror, pad)


def anim_play_once(c: Costume, anim: int) -> bool:
    """True when EVERY active limb of `anim` is flagged play-once (costume
    `extra & 0x80`, bit 15 of LimbState.curpos): ScummVM increaseAnim then
    stops at `end` and holds instead of wrapping to `start`.  A costume with
    no active limb is not play-once."""
    limbs = [l for l in decode_anim(c, anim) if l.active and l.curpos != 0xFFFF]
    return bool(limbs) and all(l.curpos & 0x8000 for l in limbs)


def overlay_figures(figs, mirror: bool = False) -> Optional[Figure]:
    """Overlay several already-rendered Figures aligned by their feet/origin
    into one, later figures drawn ON TOP (the `layers: [body, head]` order the
    planted backend uses).  `mirror` X-flips the WHOLE composite exactly once,
    at the end — the single application §2.2 of plan_sprite_limb_fidelity wants.

    Shared geometry for the sprite curation path (render_composite) and the
    planted composite (gen_actor_patches.composite_layers), so the two backends
    can never disagree on how layers stack.  Returns None if nothing draws.
    """
    figs = [f for f in figs if f is not None]
    if not figs:
        return None
    minx = min(-f.ox for f in figs)
    miny = min(-f.oy for f in figs)
    maxx = max(f.w - f.ox for f in figs)
    maxy = max(f.h - f.oy for f in figs)
    W, H = maxx - minx, maxy - miny
    grid = [[-1] * W for _ in range(H)]
    for f in figs:
        ox, oy = -f.ox - minx, -f.oy - miny
        for y in range(f.h):
            row = f.grid[y]
            for x in range(f.w):
                v = row[x]
                if v >= 0:
                    grid[oy + y][ox + x] = v
    cox, coy = -minx, -miny                      # the shared origin (feet)
    if mirror:
        grid = [r[::-1] for r in grid]
        cox = (W - 1) - cox
    return Figure(W, H, cox, coy, grid, max(f.anchor_drop for f in figs))


def render_composite(c: Costume, anims, step: int = 0,
                     mirror: Optional[bool] = None, pad: int = 8) -> Optional[Figure]:
    """Render several of a costume's anims at the same `step` and overlay them
    by their feet/origin (later anims on top) into one Figure.

    This is the sprite-path answer to SCUMM limb persistence: a curated
    body-only pose keeps its previously-set head by naming both anims as layers.
    `anims` is [base, ...overlays] (the `frames_keep` "a+b:step" order).

    Mirror is applied ONCE, to the whole composite (each layer is rendered
    unflipped): with a single anim this is byte-identical to render_anim, which
    is the plan's regression gate.  When `mirror` is None it is derived from the
    FIRST (base) anim's facing, matching render_anim's default.
    """
    if not anims:
        return None
    if mirror is None:
        mirror = _facing_mirror(anims[0], c.mirror)
    figs = [render_anim(c, a, pad=pad, mirror=False, step=step) for a in anims]
    return overlay_figures(figs, mirror)


# ---------------------------------------------------------------------------
# Rendering helpers (PNG via PIL) — for visual identification of the stand frame
# ---------------------------------------------------------------------------
def figure_to_rgb(fig: Figure, scale: int = 4, bg=(255, 0, 255)):
    from PIL import Image
    img = Image.new('RGB', (fig.w, fig.h), bg)
    px = img.load()
    for y in range(fig.h):
        for x in range(fig.w):
            ega = fig.grid[y][x]
            px[x, y] = bg if ega < 0 else EGA_PALETTE[ega]
    if scale != 1:
        img = img.resize((fig.w * scale, fig.h * scale), Image.NEAREST)
    return img


def contact_sheet(c: Costume, out_path, scale: int = 3, cols: int = 7):
    from PIL import Image, ImageDraw
    tiles = []
    for a in range(c.num_anim):
        fig = render_anim(c, a)
        tiles.append((a, fig))
    cell_w = max((f.w for _, f in tiles if f), default=24) + 6
    cell_h = max((f.h for _, f in tiles if f), default=42) + 14
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * cell_w * scale, rows * cell_h * scale), (40, 40, 40))
    draw = ImageDraw.Draw(sheet)
    for idx, (a, fig) in enumerate(tiles):
        col = idx % cols
        row = idx // cols
        bx = col * cell_w * scale
        by = row * cell_h * scale
        label = f"a{a}"
        if fig is None:
            draw.text((bx + 2, by + 2), label + " (none)", fill=(160, 160, 160))
            continue
        sub = figure_to_rgb(fig, scale=scale, bg=(20, 20, 20))
        sheet.paste(sub, (bx + 2, by + 12 * 1))
        draw.text((bx + 2, by + 1), label + f" {fig.w}x{fig.h}", fill=(220, 220, 120))
    sheet.save(out_path)
    print(f"contact sheet -> {out_path} ({len(tiles)} anims)")


# ---------------------------------------------------------------------------
# Multicolor C64 sprite emission
# ---------------------------------------------------------------------------
# Pepto C64 palette (RGB), index = C64 colour number 0..15.
C64_PALETTE = [
    (0x00, 0x00, 0x00), (0xFF, 0xFF, 0xFF), (0x81, 0x33, 0x38), (0x7C, 0xBE, 0xF7),
    (0x8B, 0x3F, 0x99), (0x6D, 0xAA, 0x2C), (0x37, 0x46, 0x9F), (0xED, 0xF1, 0x71),
    (0xAA, 0x5C, 0x3D), (0x6B, 0x44, 0x23), (0xC4, 0x66, 0x66), (0x59, 0x59, 0x59),
    (0x7F, 0x7F, 0x7F), (0xA8, 0xE6, 0x1D), (0x7E, 0x6F, 0xDD), (0xB2, 0xB2, 0xB2),
]

# SCUMM64 actor sprite cell: 12 multicolor px wide x 42 tall (2 stacked 21-row cells).
SPR_W = 12
SPR_H = 42


def _content_bbox(fig: Figure):
    """Tight bounding box of non-transparent pixels: (minr, maxr, minc, maxc)."""
    minr = minc = 1 << 30
    maxr = maxc = -1
    for y in range(fig.h):
        row = fig.grid[y]
        for x in range(fig.w):
            if row[x] >= 0:
                if y < minr: minr = y
                if y > maxr: maxr = y
                if x < minc: minc = x
                if x > maxc: maxc = x
    return minr, maxr, minc, maxc


# Nominal full-body adult-character height (Guybrush) in SCUMM costume pixels.
# A character at least this tall fills the 42-px sprite cell; a shorter costume
# renders proportionally (never magnified past this reference).  Measured from
# the ego costume CO_001 stand (~47 px); used as the upscale cap so genuinely
# short/partial costumes (a waist-up torso, a tears overlay) don't blow up to
# full cell height.
REF_FIGURE_HEIGHT = 47.0


def costume_cell_scale(costume_path):
    """One scale factor for ALL of a costume's frames, derived from its STAND
    poses (anims 4-7).  `s = SPR_H / max(content_height, REF_FIGURE_HEIGHT)`:

    - HEIGHT-BOUND for normal/tall characters: a full-body character fills the
      whole 42-px cell so every NPC stands at the ego's (Guybrush's) world scale.
      A *fit-preserving-aspect* `min(SPR_H/gh, SPR_W/gw)` was tried to
      render the wide cook complete, but it made fat characters short — the cook
      came out ~32 px, a midget beside Guybrush.  Height-bound lets an over-wide
      pose clip at the 12-px width instead (the belly/arms lose a pixel or two —
      far less jarring than half height).

    - CAPPED at the reference so a SHORT costume (a waist-up torso like CO_037, a
      tiny overlay like the tears CO_042) is NOT upscaled to 42 px; it renders at
      the reference scale, i.e. proportionally shorter, matching SCUMM's
      consistent actor authoring.

    - SINGLE per-costume scale (min over the stands, reused by every frame): a
      per-frame fit scale makes the figure pulse during a walk cycle (legs spread
      → frame widens → scale shrinks → figure shrinks/unshrinks — the
      ego shrink regression).  Walk frames reuse this constant, so SIZE is fixed
      (spread legs just clip slightly at the cell edge)."""
    c = load_costume(costume_path)
    best = None
    for a in range(4, 8):
        if a >= c.num_anim:
            continue
        f = render_anim(c, a)
        if not f:
            continue
        minr, maxr, minc, maxc = _content_bbox(f)
        if maxr < 0:
            continue
        gh = float(maxr - minr + 1)
        s = SPR_H / max(gh, REF_FIGURE_HEIGHT)   # fill cell height, cap upscaling
        best = s if best is None else min(best, s)
    best = best or 1.0
    pct = _cell_shrink().get(_costume_id_of(costume_path))
    if pct is None:
        return best
    if pct > 0:
        return best * pct / 100.0
    return min(best, costume_fit_scale(c))


def costume_fit_scale(c):
    """The largest scale at which EVERY frame of costume `c` lands whole in the
    12x42 cell, origin-anchored as scale_figure_to_cell places it (column
    CELL_ANCHOR_X, row CELL_ANCHOR_Y less the costume's cell_anchor_drop).
    X is in SCUMM px, which the cell halves (EGA pixel pairs)."""
    anchor_y = CELL_ANCHOR_Y - c.anchor_drop
    fit = None
    for a in range(c.num_anim):
        try:
            f = render_anim(c, a)
        except Exception:
            continue
        if not f:
            continue
        minr, maxr, minc, maxc = _content_bbox(f)
        if maxr < 0:
            continue
        lims = []
        if f.ox - minc > 0:                    # left of the origin: 6 columns
            lims.append(CELL_ANCHOR_X * 2 / (f.ox - minc))
        if maxc - f.ox > 0:                    # right of it: 5 columns
            lims.append((SPR_W - 1 - CELL_ANCHOR_X) * 2 / (maxc - f.ox))
        if f.oy - minr > 0:                    # above the origin
            lims.append(anchor_y / (f.oy - minr))
        if maxr - f.oy > 0:                    # below it (cell_anchor_drop rows)
            lims.append(max(SPR_H - 1 - anchor_y, 0.0) / (maxr - f.oy))
        for v in lims:
            fit = v if fit is None else min(fit, v)
    return fit or 1.0


# Cell anchor: the runtime pins the sprite cell so that its CENTRE column sits
# on actor_x (the runtime subtracts ACTOR_HALF_W=6 before game_to_sprite_x) and its
# BOTTOM row sits on actor_y (ACTOR_FOOT_Y=41 with the 42-row cell).  The
# renderer must therefore place the costume ORIGIN (the actor's feet hot-spot,
# fig.ox/oy — SCUMM's per-cel rel_x/rel_y anchor) at exactly that cell point,
# NOT the content bounding box.  bbox anchoring (centre-X / bottom-Y) discarded
# the costume's own asymmetry and put every character a costume-and-facing-
# dependent few pixels off its scripted position (the storekeeper, the lookout,
# the troll...).  These two constants MUST move together with the runtime's
# ACTOR_HALF_W / ACTOR_FOOT_Y (src/game/ ego_sprite.s, npc_sprites.s,
# npc_masks.s, vm_queries.s, fs_hover.s).
CELL_ANCHOR_X = 6.0        # game px from cell left  == actor_x
CELL_ANCHOR_Y = 41.0       # cell row                == actor_y (feet line)


def scale_figure_to_cell(fig: Figure, fixed_scale=None):
    """Map a SCUMM figure into a 12x42 grid of EGA indices (-1 = transparent).

    `fixed_scale` (from costume_cell_scale) is the per-costume scale shared by
    ALL frames so the figure does not change size across a walk/talk cycle.  When
    None (single-frame / standalone uses), the scale is height-bound from this
    frame's own content bbox.  SCUMM 320-wide -> SCUMM64 160-wide halves X.  Every
    character is height-bound to fill the full 42-row cell (so all NPCs match the
    ego's world scale); a figure wider than the 12-px cell clips at the edges
    (a fat character loses a pixel or two of belly/arm — see costume_cell_scale).

    ORIGIN-ANCHORED: the costume origin (fig.ox/oy = the feet hot-spot SCUMM
    anchors each cel to via rel_x/rel_y) lands at (CELL_ANCHOR_X, CELL_ANCHOR_Y),
    matching where the engine pins the cell on (actor_x, actor_y).  This keeps
    every costume's on-screen placement faithful to the original interpreter and
    keeps walk/talk frames mutually aligned (bbox anchoring re-centred each
    frame, jittering asymmetric cycles).  Content that extends further than the
    cell allows past the origin clips at the cell edge, same tradeoff class as
    the width clip above.
    """
    cell = [[-1] * SPR_W for _ in range(SPR_H)]
    anchor_y = CELL_ANCHOR_Y - getattr(fig, 'anchor_drop', 0)   # see _cell_anchor_drops
    minr, maxr, minc, maxc = _content_bbox(fig)
    if maxr < 0:
        return cell
    gh = float(maxr - minr + 1)            # content height (SCUMM px)
    if fixed_scale is not None:
        s = fixed_scale
    else:
        s = SPR_H / max(gh, REF_FIGURE_HEIGHT)  # fill cell height, cap upscaling
                                                # (see costume_cell_scale); width clips
    # Dest-driven inverse map over the whole cell: cell px (dx,dy) samples the
    # source px at origin + offset/scale (X offset in game px -> *2 to SCUMM px,
    # keeping the EGA every-other-column sampling parity locked to the origin).
    for dy in range(SPR_H):
        sy = fig.oy + int(round((dy - anchor_y) / s))
        if not (0 <= sy < fig.h):
            continue
        for dx in range(SPR_W):
            sx = fig.ox + int(round((dx - CELL_ANCHOR_X) / s)) * 2
            if 0 <= sx < fig.w:
                cell[dy][dx] = fig.grid[sy][sx]
    return cell


_LAB_CACHE = {}


def _lab(rgb):
    """sRGB (0-255) -> CIELAB (D65), memoised per colour."""
    lab = _LAB_CACHE.get(rgb)
    if lab is None:
        def lin(u):
            u /= 255.0
            return ((u + 0.055) / 1.055) ** 2.4 if u > 0.04045 else u / 12.92
        r, g, b = (lin(v) for v in rgb)
        x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883
        f = lambda t: t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116  # noqa: E731
        fx, fy, fz = f(x), f(y), f(z)
        lab = _LAB_CACHE[rgb] = (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))
    return lab


def _nearest_c64(ega_idx, choices):
    """Map an EGA colour index to the nearest of the given C64 colour numbers.

    Nearest PERCEPTUALLY (CIELAB distance), not by plain RGB distance.  RGB
    distance misjudges the sprite inks badly: with black/white/light-red it
    sent EGA green to black, light grey to dark grey or light red, and
    cyan/yellow to light red -- 26% of every shipped sprite pixel landed on a
    different ink than the eye would pick (Guybrush's white shirt baked as
    pink stripes).  Audit: docs/plans/plan_sprite_budget_fourth_colour.md.
    """
    el = _lab(EGA_PALETTE[ega_idx])
    best, bestd = choices[0], None
    for c in choices:
        cl = _lab(C64_PALETTE[c])
        d = (el[0] - cl[0]) ** 2 + (el[1] - cl[1]) ** 2 + (el[2] - cl[2]) ** 2
        if bestd is None or d < bestd:
            bestd, best = d, c
    return best


def spr_halves(spr):
    """(upper, lower) per-sprite inks of an actor cell.

    `spr` is one C64 colour (both stacked sprites share it, as every shipped
    actor does today) or an (upper, lower) pair: the per-half fourth ink of
    docs/plans/plan_sprite_budget_fourth_colour.md section 1 -- rows 0-20 are the
    upper hardware sprite, rows 21-41 the lower one, each with its own $D027+n.
    """
    if isinstance(spr, (list, tuple)):
        return spr[0], spr[1]
    return spr, spr


def norm_spr(spr):
    """A pair whose halves agree is just one ink: return it as an int, so
    caches, hashes and the catalog never tell two names for one bake apart."""
    if isinstance(spr, (list, tuple)):
        u, l = spr
        return u if u == l else (u, l)
    return spr


def resolve_spr(spr, costume_path, mc0=SHARED_MC0, mc1=SHARED_MC1):
    """Resolve an ink request to real colours: None (or a pair's None upper)
    is the auto pick, pick_actor_sprite_color (10 if it fails).  A pair whose
    halves agree collapses to one int (norm_spr)."""
    def auto():
        try:
            return pick_actor_sprite_color(costume_path, mc0, mc1)
        except Exception:
            return 10
    if spr is None:
        return auto()
    if isinstance(spr, (list, tuple)):
        return norm_spr(tuple(auto() if v is None else int(v) for v in spr))
    return spr


def quantize_codes(cell, mc0, mc1, spr):
    """cell (EGA idx / -1) -> 12x42 of 2-bit codes (0=transp,1=mc0,3=mc1,2=spr).

    `spr` may be an (upper, lower) pair (spr_halves): code 2 then means the
    upper ink on rows 0-20 and the lower ink on rows 21-41."""
    out = [[0] * SPR_W for _ in range(SPR_H)]
    for half, ink in enumerate(spr_halves(spr)):
        code_for = {mc0: 1, mc1: 3, ink: 2}
        choices = [mc0, mc1, ink]
        for y in range(half * SPLIT_ROW, SPR_H if half else SPLIT_ROW):
            for x in range(SPR_W):
                ega = cell[y][x]
                if ega < 0:
                    out[y][x] = 0
                    continue
                out[y][x] = code_for[_nearest_c64(ega, choices)]
    return out


SPLIT_ROW = 21          # first row of the lower hardware sprite (pack_two_cells)


def seam_pixels(cell, mc0, mc1, spr):
    """Where a per-half ink pair cuts a colour in two at the sprite split.

    A seam is one EGA area drawn in two C64 colours across rows 20/21: an arm
    or a coat that crosses the split takes the upper ink above it and the lower
    ink below.  Counted as the row-21 pixels that touch the same EGA colour on
    row 20 (straight or diagonal) while the two halves map it differently --
    the length of the visible cut.  0 for a single ink."""
    up, lo = spr_halves(spr)
    if up == lo:
        return 0
    m = {}

    def differs(e):
        if e not in m:
            m[e] = (_nearest_c64(e, [mc0, mc1, up]) != _nearest_c64(e, [mc0, mc1, lo]))
        return m[e]
    n = 0
    a, b = cell[SPLIT_ROW - 1], cell[SPLIT_ROW]
    for x in range(SPR_W):
        e = b[x]
        if e >= 0 and differs(e) and any(a[ox] == e for ox in (x - 1, x, x + 1)
                                         if 0 <= ox < SPR_W):
            n += 1
    return n


def pack_two_cells(codes):
    """12x42 codes -> 128 bytes: upper cell (rows 0-20) then lower (rows 21-41).

    Each cell = 21 rows x 3 bytes (4 px/byte, code << (6 - (px%4)*2)) + 1 pad.
    """
    out = bytearray()
    for cell_top in (0, 21):
        for r in range(21):
            row = cell_top + r
            for b in range(3):
                v = 0
                for p in range(4):
                    x = b * 4 + p
                    code = codes[row][x] if row < SPR_H else 0
                    v |= (code & 3) << (6 - p * 2)
                out.append(v)
        out.append(0)  # pad to 64
    return bytes(out)


def codes_preview(codes, mc0, mc1, spr, scale=6, bg=(255, 0, 255)):
    """Render 12x42 codes as a C64-coloured PNG (multicolor px are 2:1 wide)."""
    from PIL import Image
    up, lo = spr_halves(spr)
    colmaps = [{0: bg, 1: C64_PALETTE[mc0], 3: C64_PALETTE[mc1], 2: C64_PALETTE[ink]}
               for ink in (up, lo)]
    img = Image.new('RGB', (SPR_W * 2, SPR_H))   # 2:1 px aspect like the C64
    px = img.load()
    for y in range(SPR_H):
        colmap = colmaps[y >= SPLIT_ROW]
        for x in range(SPR_W):
            c = colmap[codes[y][x]]
            px[x * 2, y] = c
            px[x * 2 + 1, y] = c
    return img.resize((SPR_W * 2 * scale, SPR_H * scale), Image.NEAREST)


def anim_cycle_len(c: Costume, anim: int) -> int:
    """Number of distinct cels in an anim's loop (max over its active limbs)."""
    limbs = decode_anim(c, anim)
    n = 0
    for l in limbs:
        if l.active and l.curpos != 0xFFFF:
            n = max(n, l.end - (l.curpos & 0x7FFF) + 1)
    return n


def _figure_to_frame(c, fig, mc0, mc1, spr, scale=None, retouch=True):
    """The 128 B the cart ships for one figure.  `retouch` applies the
    curator's pixel edits (sprite_retouch.json); identity hashing (the curation
    GUI's frame ids, anim_frames.fid_hash) passes False."""
    if fig is None:
        return None
    codes = quantize_codes(scale_figure_to_cell(fig, scale), mc0, mc1, spr)
    if retouch:
        codes = retouch_codes(codes, getattr(c, 'cid', None))
    return pack_two_cells(codes)


# --- Pixel retouch (docs/sprite_retouch.md) ---------------------------------
# A curator's hand edits to individual converted frames, kept in the recipe
# file sprite_retouch.json:
#   {"costumes": {"<cid>": {"<hash>": {"rows": [42 strings of 12 chars],
#                                      "fids": ["4:0", ...], "inks": [...]}}}}
# <hash> is frame_hash() of the frame AS CONVERTED (quantize_codes, no edits):
# the same id anim_frames.enumerate_costume gives it, so one edit follows the
# frame wherever it is baked (pool stand/walk, a curated chore, the ego set).
# Each `rows` character is one cell pixel: '.' keeps the converted pixel,
# '0'-'3' overrides it with a 2-bit code (0 transparent, 1 mc0, 2 the sprite's
# own ink, 3 mc1): roles, not colours, so it is exactly what the C64 stores.
# Rows 0-20 are the upper hardware sprite, 21-41 the lower one.
# A change upstream of the codes (inks, cell scale, anchor) changes the hash
# and the edit stops applying; the GUI lists it as detached, with `fids` to
# re-attach it.  Applied in _figure_to_frame, the one place every
# render_costume frame is packed; tall_sprites (Zak) and the limb compositor
# pack their own cells and are not covered.
_RETOUCH = None


def frame_hash(packed):
    """sha1[:12] of a packed 128 B frame: the curation GUI's frame id."""
    import hashlib
    return hashlib.sha1(packed).hexdigest()[:12]


def retouch_path():
    sys.path.insert(0, str(TOOLS))
    from game_paths import GamePaths
    return GamePaths().recipe_file('sprite_retouch.json')


def _retouches():
    """{cid: {hash: [(x, y, code), ...]}} from the active recipe stack."""
    global _RETOUCH
    if _RETOUCH is None:
        _RETOUCH = {}
        try:
            import json
            p = retouch_path()
            raw = json.loads(p.read_text()).get('costumes', {}) if p.exists() else {}
        except Exception as exc:
            raise ValueError(f'sprite_retouch.json unreadable: {exc}')
        for k, frames in raw.items():
            if str(k).startswith('_'):
                continue
            tab = _RETOUCH.setdefault(int(k), {})
            for h, e in frames.items():
                if str(h).startswith('_'):
                    continue
                tab[h] = rows_to_px(e.get('rows') or [])
    return _RETOUCH


_POOL_STAND = None


def pool_stand_chore(cid):
    """The chore whose anim (chore*4 + oldDir) is a costume's standing frame
    in the NPC pool's stand/walk grid: actor_overrides.json `pool_stand_chore`
    {"<cid>": chore}, default 1 (the init chore, anims 4-7: MI1's convention).
    SCUMM stands an actor in its StandAnim chore, which Loom's scripts set per
    actor: CO_120's chore 1 draws only the body limb and its chore 3 (the
    ghost's StandAnim) adds the head, so with chore 1 the standing ghost
    showed headless (room 34)."""
    global _POOL_STAND
    if _POOL_STAND is None:
        _POOL_STAND = {}
        try:
            import json
            sys.path.insert(0, str(TOOLS))
            from game_paths import GamePaths
            p = GamePaths().recipe_file('actor_overrides.json')
            raw = json.loads(p.read_text()).get('pool_stand_chore', {}) if p.exists() else {}
            _POOL_STAND = {int(k): int(v) for k, v in raw.items() if not str(k).startswith('_')}
        except Exception as exc:
            raise ValueError(f'actor_overrides.json pool_stand_chore unreadable: {exc}')
    return _POOL_STAND.get(int(cid), 1) if cid is not None else 1


def reload_retouches():
    global _RETOUCH
    _RETOUCH = None


def rows_to_px(rows):
    """sprite_retouch.json `rows` -> [(x, y, code)] (only the '0'-'3' cells)."""
    return [(x, y, int(ch)) for y, row in enumerate(rows)
            for x, ch in enumerate(row) if ch in '0123']


def px_to_rows(px, w=None, h=None):
    """[(x, y, code)] -> `rows` ('.' where the converted pixel stays)."""
    w, h = w or SPR_W, h or SPR_H
    grid = [['.'] * w for _ in range(h)]
    for x, y, v in px:
        if 0 <= y < h and 0 <= x < w:
            grid[y][x] = str(int(v) & 3)
    return [''.join(r) for r in grid]


def apply_px(codes, px):
    """codes with `px` [(x, y, code)] written over a copy."""
    out = [row[:] for row in codes]
    for x, y, v in px:
        if 0 <= y < len(out) and 0 <= x < len(out[y]):
            out[y][x] = v
    return out


def retouch_codes(codes, cid):
    """The curator's edit of this frame, if one is keyed to it (else `codes`)."""
    if cid is None:
        return codes
    tab = _retouches().get(int(cid))
    if not tab:
        return codes
    px = tab.get(frame_hash(pack_two_cells(codes)))
    return apply_px(codes, px) if px else codes


def emit_actor_sprite(costume_path, anim, mc0, mc1, spr, scale=None, mirror=None):
    """Render one costume frame to 128 multicolor sprite bytes (upper64+lower64).

    `scale` (from costume_cell_scale) keeps every frame of a costume the same
    size; None = per-frame fit.  Returns None if the anim has nothing to draw.
    `mirror` as render_anim's (None = the legacy per-anim default).
    Does NOT require PIL.  Used by build_crt.py to generate actor sprites at
    build time from the user-provided (unshipped) costume data.
    """
    c = load_costume(costume_path)
    return _figure_to_frame(c, render_anim(c, anim, mirror=mirror), mc0, mc1, spr, scale)


def pick_talk_steps(c: Costume, facing: int, scale=None):
    """Pick the two talk-head cycle steps whose 12x42 sprite cells differ most,
    so the 2-frame talk cycle shows the most visible mouth motion at low res.
    body anim = stand (4+facing), head anim = talk (16+facing)."""
    body, head = 4 + facing, 16 + facing
    n = max(1, anim_cycle_len(c, head))
    cells = []
    for k in range(n):
        fig = render_talk_frame(c, body, head, k)
        if fig is not None:
            cells.append((k, scale_figure_to_cell(fig, scale)))
    if len(cells) < 2:
        return (0, 0)

    def diff(a, b):
        return sum(1 for y in range(SPR_H) for x in range(SPR_W) if a[y][x] != b[y][x])
    best = (cells[0][0], cells[-1][0], -1)
    for i in range(len(cells)):
        for j in range(i + 1, len(cells)):
            d = diff(cells[i][1], cells[j][1])
            if d > best[2]:
                best = (cells[i][0], cells[j][0], d)
    return best[0], best[1]


def emit_actor_talk_frame(costume_path, facing, head_step, mc0, mc1, spr, scale=None):
    """Render a talking frame (stand body + talk head at head_step) for SCUMM64
    `facing` (0=E,1=W,2=S,3=N) to 128 multicolor sprite bytes, drawn as SCUMM
    draws that facing (scumm_facing_render)."""
    c = load_costume(costume_path)
    od, mir = scumm_facing_render(c, facing)
    fig = render_talk_frame(c, 4 + od, 16 + od, head_step, mirror=mir)
    return _figure_to_frame(c, fig, mc0, mc1, spr, scale)


def emit_actor_talk_pair(costume_path, facing, mc0, mc1, spr, scale=None):
    """Render the 2 most-distinct talk frames (closed/open) for SCUMM64 `facing`
    (0=E,1=W,2=S,3=N), drawn as SCUMM draws that facing."""
    c = load_costume(costume_path)
    od, mir = scumm_facing_render(c, facing)
    a, b = pick_talk_steps(c, od, scale)
    fa = _figure_to_frame(c, render_talk_frame(c, 4 + od, 16 + od, a, mirror=mir), mc0, mc1, spr, scale)
    fb = _figure_to_frame(c, render_talk_frame(c, 4 + od, 16 + od, b, mirror=mir), mc0, mc1, spr, scale)
    return fa, fb


def pick_actor_sprite_color(costume_path, mc0=SHARED_MC0, mc1=SHARED_MC1):
    """Choose the per-sprite colour ($D027) for an NPC costume: the C64 colour
    that, added to the two shared multicolour registers mc0/mc1, gives the
    smallest total perceptual error (CIELAB, as _nearest_c64 judges it) over
    the stand/idle poses (anims 0-7).  Falls back to 10 (skin).

    It used to take the colour MOST pixels were nearest to over the whole
    palette.  That ignores what the shared inks already cover and what the
    chosen ink costs the rest of the figure: the troll's cyan, a blue ink,
    left its brown body and skin black.  Picking by error lands mostly on
    orange (skin tones are ~22% of shipped sprite pixels).  Audit 2026-11-14,
    docs/plans/plan_sprite_budget_fourth_colour.md.  A curated `spr` in the
    animation catalog still overrides this."""
    from collections import Counter
    c = load_costume(costume_path)
    count = Counter()
    for a in range(min(c.num_anim, 8)):          # stand/idle groups
        fig = render_anim(c, a)
        if not fig:
            continue
        for row in fig.grid:
            for ega in row:
                if ega >= 0:
                    count[ega] += 1
    if not count:
        return 10

    def dist(ega, k):
        el, cl = _lab(EGA_PALETTE[ega]), _lab(C64_PALETTE[k])
        return ((el[0] - cl[0]) ** 2 + (el[1] - cl[1]) ** 2 + (el[2] - cl[2]) ** 2) ** 0.5

    def cost(spr):
        return sum(n * min(dist(e, k) for k in (mc0, mc1, spr))
                   for e, n in count.items())
    return min((s for s in range(16) if s not in (mc0, mc1)), key=cost)


_HALF_COUNTS = {}


def _half_counts(costume_path):
    """EGA pixel counts of the stand/idle poses (anims 0-7) as they land in the
    12x42 cell, split at the sprite seam: (upper Counter, lower Counter).
    Same poses pick_actor_sprite_color reads; memoised per costume file."""
    from collections import Counter
    key = str(costume_path)
    if key not in _HALF_COUNTS:
        c = load_costume(costume_path)
        try:
            scale = costume_cell_scale(costume_path)
        except Exception:
            scale = None
        up, lo = Counter(), Counter()
        for a in range(min(c.num_anim, 8)):
            fig = render_anim(c, a)
            if not fig:
                continue
            cell = scale_figure_to_cell(fig, scale)
            for y, row in enumerate(cell):
                for e in row:
                    if e >= 0:
                        (lo if y >= SPLIT_ROW else up)[e] += 1
        _HALF_COUNTS[key] = (up, lo)
    return _HALF_COUNTS[key]


def _lab_dist(ega, k):
    el, cl = _lab(EGA_PALETTE[ega]), _lab(C64_PALETTE[k])
    return ((el[0] - cl[0]) ** 2 + (el[1] - cl[1]) ** 2 + (el[2] - cl[2]) ** 2) ** 0.5


def sprite_ink_error(costume_path, mc0, mc1, spr):
    """Average colour error of a costume's stand/idle poses with these inks:
    CIELAB distance per pixel ABOVE the unavoidable EGA->C64 loss (the
    nearest of all 16 C64 colours), the measure of the 2026-11-14 audit.
    0 = as good as any C64 colour could be; lower is better.  None when the
    poses draw nothing."""
    halves = _half_counts(costume_path)
    tot = n = 0.0
    for count, ink in zip(halves, spr_halves(spr)):
        for e, k in count.items():
            tot += k * (min(_lab_dist(e, c) for c in (mc0, mc1, ink))
                        - min(_lab_dist(e, c) for c in range(16)))
            n += k
    return round(tot / n, 2) if n else None


def pick_actor_sprite_pair(costume_path, mc0=SHARED_MC0, mc1=SHARED_MC1):
    """The per-half fourth ink's auto pick: the (upper, lower) inks that each
    minimise their own half's error, as pick_actor_sprite_color does for the
    whole figure.  Comes back as one int when the halves agree, or when the
    pair saves less than PAIR_MIN_GAIN over the best single ink: a fourth ink
    that buys nothing is only a seam risk."""
    best = []
    for count in _half_counts(costume_path):
        if not count:
            best.append(None)
            continue
        best.append(min((s for s in range(16) if s not in (mc0, mc1)),
                        key=lambda s: sum(k * min(_lab_dist(e, c) for c in (mc0, mc1, s))
                                          for e, k in count.items())))
    if None in best:
        b = [x for x in best if x is not None]
        return b[0] if b else 10
    pair = norm_spr(tuple(best))
    if isinstance(pair, tuple):
        # Only worth a seam when it buys something: compare with the best ONE
        # ink on the same cell counts.
        single = min((s for s in range(16) if s not in (mc0, mc1)),
                     key=lambda s: sprite_ink_error(costume_path, mc0, mc1, s))
        if (sprite_ink_error(costume_path, mc0, mc1, single)
                - sprite_ink_error(costume_path, mc0, mc1, pair)) < PAIR_MIN_GAIN:
            return single
    return pair


PAIR_MIN_GAIN = 0.5     # error per pixel a second ink must save to be auto-picked


def emit_npc_pool_blob(costume_path, mc0=SHARED_MC0, mc1=SHARED_MC1, spr=None, walk_frames=6,
                       scale=None, walk_layers=None):
    """Render one NPC costume's stand+walk frame set as a flat blob for the
    costume pool: for each direction d in 0..3, frame 0 = stand (anim 4+d), then
    `walk_frames` walk frames (anim 8+d), 128 B each (upper64+lower64).  Layout
    matches the ego region so load_costume_frame can index it as
    (d*(1+walk_frames) + f)*128.  Returns (blob_bytes, spr) or (None, spr) if a
    frame can't be rendered.  Walk is padded/truncated to exactly walk_frames.

    `walk_layers` {walk anim: [overlay anims]} draws those anims (at step 0)
    over every step of that walk: SCUMM limb persistence, for a walk that moves
    only the body and keeps the head the stand set (Loom CO_130's West walk,
    anim 8, has no head limb; curated "8+16:k").  pool_blob.walk_layers_of
    derives it from the curated kept set, so walking shows the same figure as
    the curated chore-2 frames.  None = unchanged (byte-identical)."""
    spr = resolve_spr(spr, costume_path, mc0, mc1)
    import tall_sprites
    if tall_sprites.enabled():
        if scale is not None:
            raise SystemExit(f'{costume_path}: tall_sprites costumes cannot be '
                             f'baked at a smaller scale (tall figures share one world scale)')
        return tall_sprites.pool_grid(costume_path, mc0, mc1, spr, walk_frames), spr
    if scale is None:
        scale = costume_cell_scale(costume_path)  # one scale for all frames (no pulse)
    frames = []
    c = load_costume(costume_path)
    for d in range(4):
        # Row d is SCUMM64 facing d; render its SCUMM anim with SCUMM's flip
        # (scumm_facing_render).  The old default flipped all but West and
        # hid that for E/W by reading the W anim for the E row (and vice
        # versa; W/E share their cels), but mirrored every S/N row -- the
        # crack's top-down CO_079 climbed north-WEST.
        od, mir = scumm_facing_render(c, d)
        stand_chore = pool_stand_chore(getattr(c, 'cid', None))
        stand = emit_actor_sprite(costume_path, stand_chore * 4 + od, mc0, mc1, spr, scale,
                                  mirror=mir)
        if stand is None:
            # No stand for this facing — fall back to the East stand so the
            # blob stays well-formed (some costumes only define a subset).
            stand = emit_actor_sprite(costume_path, 5, mc0, mc1, spr, scale, mirror=False)
        if stand is None:
            # The init chore (anims 4-7) is blank, so take SCUMM's real stand
            # chore (chore 3 = anims 12-15) instead: the necklace's outline
            # Guybrush, CO_051, whose init cels are empty.  Tried
            # last so every costume that rendered before stays byte-identical.
            stand = emit_actor_sprite(costume_path, 12 + od, mc0, mc1, spr, scale, mirror=mir)
        if stand is None:
            return None, spr
        overlays = (walk_layers or {}).get(8 + od)
        if overlays:
            walk = []
            for k in range(max(1, anim_cycle_len(c, 8 + od))):
                figs = [render_anim(c, 8 + od, mirror=False, step=k)] + \
                       [render_anim(c, a, mirror=False, step=0) for a in overlays]
                fr = _figure_to_frame(c, overlay_figures(figs, mir), mc0, mc1, spr, scale)
                if fr is not None:
                    walk.append(fr)
        else:
            walk = emit_actor_frame_set(costume_path, 8 + od, mc0, mc1, spr, scale, mirror=mir)
        if not walk:
            # Costume has no walk cycle at the standard 8-11 slots (e.g. the
            # cook, CO_037) — show the stand frame for all walk frames so the
            # costume still renders (just no leg animation).
            walk = [stand]
        dwalk = (walk + [walk[-1]] * walk_frames)[:walk_frames]
        frames.append(stand)
        frames.extend(dwalk)
    return b''.join(frames), spr


def emit_actor_frame_set(costume_path, anim, mc0, mc1, spr, scale=None,
                         mirror=None):
    """Render every cel of an anim's cycle to 128-byte frames.

    Returns a list of frames (one per cycle step).  Used to pack a walk cycle.
    Pass `scale` (costume_cell_scale) so the whole cycle stays one size.
    `mirror` as render_anim's (None = the legacy per-anim default).
    """
    c = load_costume(costume_path)
    n = max(1, anim_cycle_len(c, anim))
    out = []
    for k in range(n):
        fr = _figure_to_frame(c, render_anim(c, anim, step=k, mirror=mirror),
                              mc0, mc1, spr, scale)
        if fr is not None:
            out.append(fr)
    return out


def main():
    ap = argparse.ArgumentParser(description='SCUMM v4 costume renderer (SCUMM64)')
    ap.add_argument('costume', help='CO_XXX.dmp')
    ap.add_argument('--anim', type=int, help='render a single anim index to PNG')
    ap.add_argument('--sheet', action='store_true', help='contact sheet of all anims')
    ap.add_argument('-o', '--output', help='output PNG path')
    ap.add_argument('--scale', type=int, default=4)
    args = ap.parse_args()

    c = load_costume(args.costume)
    print(f"{Path(args.costume).name}: num_anim={c.num_anim} fmt=0x{c.fmt:02x} "
          f"mirror={c.mirror} animCmds@{c.anim_cmds_base} palette={c.palette}")

    if args.sheet:
        out = args.output or (Path(args.costume).stem + '_anims.png')
        contact_sheet(c, out, scale=args.scale)
        return
    if args.anim is not None:
        fig = render_anim(c, args.anim)
        if fig is None:
            print(f"anim {args.anim}: nothing drawn")
            return
        out = args.output or (Path(args.costume).stem + f'_a{args.anim}.png')
        figure_to_rgb(fig, scale=args.scale).save(out)
        print(f"anim {args.anim}: {fig.w}x{fig.h} feet@({fig.ox},{fig.oy}) -> {out}")
        return
    ap.error("specify --anim N or --sheet")


if __name__ == '__main__':
    main()
