#!/usr/bin/env python3
"""
Frame-level enumeration of a SCUMM costume, through the REAL sprite pipeline.

`gen_animation_catalog.py` costs sprite rows in bulk: whole costume, decimated
1-in-4.  Frame-level curation needs finer truth — "keep these 9 poses, drop the
other 180" — and that only works if the cost model is honest about two things:

  1. A kept frame costs exactly 128 B, because that is what
     `render_costume.emit_actor_sprite` emits (upper 64 + lower 64).
  2. Two frames that QUANTIZE THE SAME cost ONCE.  At 12x42 with three colours,
     distinct SCUMM cels routinely collapse to identical C64 sprite cells (a
     head-turn that only moves 1 source px; the pad frames at the end of a
     short cycle; two facings of a symmetric figure).  Charging per frame the
     curator clicks would overstate the budget, sometimes by a lot.

So this module runs every (anim, step) through the same calls the baker uses —
render_anim -> scale_figure_to_cell -> quantize_codes -> pack_two_cells — and
hashes the resulting 128 bytes.  Cost of a kept set = 128 * distinct hashes.

The per-costume scale comes from `costume_cell_scale` (stand poses), NOT
per-frame fit, matching the shipped pool blobs — a per-frame scale would make
the figure pulse and would also change the hashes.

Cache: build/curate/frames/co<NNN>-<sig>.json, keyed by costume file digest +
colour choice, so the GUI's second visit to a costume is instant.

CLI:
    python3 tools/graphics/anim_frames.py --costume CO_044
    python3 tools/graphics/anim_frames.py --costume CO_044 --json -
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import render_costume as rc                                    # noqa: E402
from game_paths import GamePaths, add_game_arg                 # noqa: E402

SPRITE_FRAME_BYTES = 128

# Chore groups.  SCUMM indexes anims as chore*4 + dir, dir 0=W 1=E 2=S 3=N
# (render_costume._facing_mirror).  The named chores are the ones the SCUMM64
# toolchain already relies on.
CHORE_NAMES = {0: 'init', 1: 'stand', 2: 'walk', 4: 'talk'}
FACINGS = ['W', 'E', 'S', 'N']


def chore_group(anim):
    chore = anim // 4
    return CHORE_NAMES.get(chore, f'chore{chore}')


def costume_number(path):
    stem = Path(path).stem                      # CO_044
    digits = ''.join(ch for ch in stem if ch.isdigit())
    return int(digits) if digits else -1


def find_costume(name, game=None):
    """Locate a CO_XXX.dmp under the active game's unpacked/ (any disk/LF)."""
    if os.path.sep in str(name) or str(name).endswith('.dmp'):
        p = Path(name)
        if p.exists():
            return p
    return GamePaths(game).find_costume_file(name)


def resolve_mirror(costume, game=None, override=None, header_mirror=None):
    """Decide the X-flip for EVERY frame of a costume, one place for all callers.

    SCUMM takes the mirror from the ACTOR'S FACING, not the anim index
    (ScummVM costume.cpp:1123).  Our renderers infer it from `anim % 4`, which
    is only the facing for the standard directional chores; an actor pinned by a
    244..251 direction command and then driven with gesture anims renders every
    anim ≡ 0 (mod 4) flipped the wrong way.

    Precedence: explicit override -> the facing the scripts pin -> per-anim
    inference (returns None, the legacy behaviour).
    Returns (mirror_or_None, why).
    """
    if override is not None and override != 'auto':
        try:
            d = int(override)
        except (TypeError, ValueError):
            return None, 'bad facing override, using per-anim inference'
        hm = bool(header_mirror)
        return ((d != 0) or hm), f'curated override: facing oldDir {d}'
    try:
        import costume_placements
        f = costume_placements.scripted_facing(costume, game)
    except Exception:
        f = None
    if f:
        hm = bool(header_mirror)
        return (((f['olddir'] != 0) or hm),
                f"scripted facing oldDir {f['olddir']} ({f['source']})")
    return None, 'no scripted facing; inferred per anim (anim % 4)'


SCUMM_FLIP = 'scumm'


def flip_for(c, anim, mirror):
    """Resolve a mirror argument for one anim.  SCUMM_FLIP is ScummVM's own
    rule (ClassicCostumeRenderer: `_mirror = oldDir != 0 || header`, and a
    FALSE _mirror is what draws the cel flipped, scaleXStep -1): the stored
    cels are drawn as-is for every facing but West, which is flipped.
    render_costume's per-anim default (mirror=None, _facing_mirror) flips the
    OTHER way round — all but West.  The stand/walk grids (emit_npc_pool_blob,
    build_crt's ego bake) render with scumm_facing_render since 2026-11-03;
    before, they hid the wrong default for E/W by reading the other facing's
    anim (W/E share cels) and mirrored every S/N row.  Anything else passes
    through."""
    if mirror == SCUMM_FLIP:
        return (anim % 4 == 0) and not c.mirror
    return mirror


def sprite_mirror(costume=None, game=None):
    """The X-flip of a curated SPRITE-POOL frame: always per anim, by SCUMM's
    rule (returns SCUMM_FLIP; see flip_for).

    A costume anim IS chore*4 + oldDir (costume.cpp:1023), and since M5 the
    pool's CX rows are keyed by (chore, facing): the cart plays the row of the
    actor's facing, so each curated frame must face the way its own anim does
    (flip_for: SCUMM_FLIP).  A costume-wide flip (resolve_mirror)
    turned some of a costume's facings the wrong way round against its own
    stand pose (the room-51 purple brother talked facing west and stood
    facing east).  resolve_mirror stays for PLANTED figures, which are baked
    at one facing."""
    return SCUMM_FLIP, ('per anim, as SCUMM draws it: the costume\'s cels '
                        'as stored for E/S/N, flipped for W (anim % 4 == 0); '
                        'sprite rows are played per facing')


def parse_fid(fid):
    """Parse a curated frame id into (anims, step).

        "12:3"    -> ([12], 3)          anim 12, step 3          (unchanged)
        "12+5:3"  -> ([12, 5], 3)       anim 12 with anim 5 composited ON TOP

    The `+`-joined form is a layer list in the planted `layers: [body, head]`
    order (base first, overlays after), giving a curated sprite frame the same
    limb-persistence composite the planted backend already does.  Returns None
    if malformed."""
    try:
        anims_s, step_s = str(fid).split(':')
        anims = [int(a) for a in anims_s.split('+')]
    except (ValueError, AttributeError):
        return None
    if not anims:
        return None
    return anims, int(step_s)


def fid_anims(fid):
    """The anim(s) a fid names, or [] if malformed (for filtering/costing)."""
    p = parse_fid(fid)
    return p[0] if p else []


def render_fid_frame(c, fid, mc0, mc1, spr, scale, mirror=None, shift=0,
                     retouch=True):
    """Render a curated frame id (single "a:step" or composite "a+b:step") to
    128 packed sprite bytes, or None when it draws nothing.

    `shift` (SCUMM px, a catalog row's `frame_shift`) moves the costume origin
    that far right before the cell is cut.  The cell only reaches ~13 px either
    side of the origin, and a climb's cels travel further (CO_079 chore 9: up
    to +36): the frame is baked shifted back into the cell and the script puts
    the actor that far along instead (patches.json, room 18).

    Single-anim ids go through render_anim verbatim (byte-identical to the
    pre-layer path — the regression gate); composites go through
    render_costume.render_composite (overlay by origin, one mirror)."""
    parsed = parse_fid(fid)
    if parsed is None:
        return None
    anims, step = parsed
    try:
        mirror = flip_for(c, anims[0], mirror)
        if len(anims) == 1:
            fig = rc.render_anim(c, anims[0], step=step, mirror=mirror)
        else:
            fig = rc.render_composite(c, anims, step=step, mirror=mirror)
        if fig is not None and shift:
            fig.ox += shift
        packed = (rc._figure_to_frame(c, fig, mc0, mc1, spr, scale, retouch)
                  if fig is not None else None)
    except Exception:
        return None
    if packed is None or not any(packed):
        return None
    return bytes(packed)


_completion_cache = {}
BODY_FRAGMENT_MAX = 0.6        # stand_completion: body-only anim / stand height


def _ink_height(c, anim):
    """Rows of `anim`'s step-0 render that hold any pixel (0 if it draws none)."""
    try:
        f = rc.render_anim(c, anim, step=0)
    except Exception:
        return 0
    if f is None:
        return 0
    ys = [y for y, row in enumerate(f.grid) if any(v >= 0 for v in row)]
    return ys[-1] - ys[0] + 1 if ys else 0


def stand_completion(c, anim):
    """The stand anim a lone `anim` is drawn over on the cart, or None.

    SCUMM limbs persist (costumeDecodeData touches only the limbs an anim
    names).  An anim that touches only SOME of the limbs the standing figure
    is made of, and not its body limb — a talk anim moving only the head
    (CO_033 anims 16-22), CO_054's chore-8 head (anims 32/33) — is drawn over
    the body the actor already had.  Rendered alone it is a floating head,
    which is never what the game shows, so the sprite pool draws it over the
    stand pose of its facing (anim 4 + oldDir, the pool's own stand frame,
    emit_npc_pool_blob).  An anim that touches the body limb and NOTHING else
    is the same case from the other side: it swaps the body under limbs the
    stand set and nobody reset (CO_015, the seated voodoo lady: anims 34/38
    move only her lap, limb 4, under the stand's head/torso/arms).  Alone it
    is a lap; over the stand it is her.  Anything else is left alone: body
    poses that touch other limbs but lack a head (which head they keep is a
    curation choice, made with explicit "a+b" layers), and anims on limbs the
    stand pose does not use (CO_035's walk limb 4 vs its whole-figure stand
    limb 3)."""
    stand = 4 + anim % 4
    if anim == stand:
        return None
    key = (id(c), anim)
    hit = _completion_cache.get(key)
    if hit is not None and hit[0] is c:
        return hit[1]
    import layer_suggest as ls
    bkey = (id(c), 'body')
    if bkey not in _completion_cache or _completion_cache[bkey][0] is not c:
        _completion_cache[bkey] = (c, ls.body_limb(c))
    body = _completion_cache[bkey][1]

    def touched(a):                      # limbs an anim draws OR hides
        try:
            return {i for i, l in enumerate(rc.decode_anim(c, a)) if l.active}
        except Exception:
            return set()
    mine, base = touched(anim), touched(stand)
    # Body-only is completed only when it is a FRAGMENT of the figure: a walker's
    # body-only walk frame is the whole figure on its own (CO_025/033/054 walk
    # anims are 42-53 px tall against 43-53 px stands, and CO_054's shortest is
    # 72%), and drawing the stand under it would stack two bodies.  CO_015's lap
    # is 22 px under a 44 px stand.
    body_only = mine == {body} and \
        _ink_height(c, anim) <= BODY_FRAGMENT_MAX * _ink_height(c, stand)
    out = None if (body is None or (body in mine and not body_only) or not mine
                   or not mine < base) else stand
    _completion_cache[key] = (c, out)
    return out


def baked_fid(c, fid):
    """The fid the sprite pool actually renders for curated `fid`: a single
    "anim:step" that stand_completion() completes becomes "stand+anim:step";
    everything else is returned unchanged."""
    p = parse_fid(fid)
    if p is None or len(p[0]) != 1:
        return fid
    (anim,), step = p
    stand = stand_completion(c, anim)
    return fid if stand is None else f'{stand}+{anim}:{step}'


def completed_anims(enum):
    """{anim: stand anim} for every anim of an enumeration that the sprite pool
    draws over its stand pose (stand_completion) — what the grid marks and the
    previews composite."""
    c = _enum_costume(enum)
    out = {}
    for a in enum['anims']:
        s = stand_completion(c, a['anim'])
        if s is not None:
            out[a['anim']] = s
    return out


def fid_sort_key(fid):
    """Deterministic ordering of a chore's kept fids: by step, then by the
    layer list (plain before composite, shorter before longer).  bake_plan and
    pool_blob MUST order a chore's frames identically or their CX rows drift —
    so both call this ONE key."""
    p = parse_fid(fid)
    if p is None:
        return (1 << 30, [])
    anims, step = p
    return (step, len(anims), anims)


_costume_cache = {}


def _enum_costume(enum):
    """The loaded costume of an enumeration, one object per file version (so
    stand_completion's per-costume cache hits across calls)."""
    p = enum['path']
    try:
        mt = os.path.getmtime(p)
    except OSError:
        mt = None
    hit = _costume_cache.get(p)
    if hit is None or hit[0] != mt:
        hit = (mt, rc.load_costume(p))
        _costume_cache[p] = hit
    return hit[1]


def _enum_render_ctx(enum):
    """Costume + colours + scale + mirror to render composite fids on demand.
    Single fids resolve from the cached enumeration; a `+`-composite (a
    curator-layered frame, or a stand completion) is not in it, so it is
    rendered here."""
    return (_enum_costume(enum), enum['mc0'], enum['mc1'],
            enum['spr'], enum.get('scale'), enum.get('mirror'))


def fid_hash(enum, fid, by_id=None, ctx=None):
    """Hash of the packed cell a fid renders to, keyed the same way
    enumerate_costume keys its `distinct` map (sha1[:12] of the 128 B cell).

    A single "a:step" fid resolves from the cached enum (no render); a composite
    "a+b:step" renders on demand through the shared render_fid_frame, so its hash
    matches pool_blob's emitter byte-for-byte.  Returns None for blank/malformed.
    """
    p = parse_fid(fid)
    if p is None:
        return None
    if ctx is None and len(p[0]) == 1:
        # Cheap path: no completion possible without loading the costume, so
        # the caller's ctx (from _keep_ctx) decides; None means "plain only".
        if by_id is None:
            by_id = hashes_by_id(enum)
        return by_id.get(fid)
    if ctx is None:
        ctx = _enum_render_ctx(enum)
    c, mc0, mc1, spr, scale, mirror = ctx
    fid = baked_fid(c, fid)                   # what the pool blob renders
    if len(parse_fid(fid)[0]) == 1:
        if by_id is None:
            by_id = hashes_by_id(enum)
        return by_id.get(fid)
    # Identity hash: the frame as converted, before any pixel retouch.
    packed = render_fid_frame(c, fid, mc0, mc1, spr, scale, mirror=mirror,
                              retouch=False)
    return hashlib.sha1(packed).hexdigest()[:12] if packed else None


def _keep_ctx(enum, frames_keep):
    """Build a render ctx once iff any kept fid renders as a composite — a
    curator layer or a stand completion (baked_fid) — else None."""
    if not frames_keep:
        return None
    if any(len(fid_anims(f)) > 1 for f in frames_keep):
        return _enum_render_ctx(enum)
    done = completed_anims(enum)
    if any(fid_anims(f)[0] in done for f in frames_keep if fid_anims(f)):
        return _enum_render_ctx(enum)
    return None


# Bump when the decoder's OUTPUT changes for unchanged costume bytes, so the
# on-disk enumeration cache below cannot serve a stale anim list.
# v2: render_costume reads the header as the last anim index (+1 anim).
# v3: CIELAB ink matching (2026-11-14; it changed every hash without a
#     bump) and the per-half ink fields (spr_hi/spr_lo, per-frame `seam`).
ENUM_VERSION = 3


def _sig(path, mc0, mc1, spr, mirror=None):
    d = hashlib.sha1(Path(path).read_bytes()).hexdigest()[:10]
    m = 'a' if mirror is None else ('s' if mirror == SCUMM_FLIP else
                                    ('1' if mirror else '0'))
    if isinstance(spr, (list, tuple)):          # per-half pair: "u.l", x = auto
        spr = '.'.join('x' if v is None else str(v) for v in spr)
    # A raised cell origin (cell_anchor_drop) changes every cell: without it
    # in the key, the GUI kept showing the cut-off frames after a change.
    drop = rc._cell_anchor_drops().get(costume_number(path), 0)
    shrink = rc._cell_shrink().get(costume_number(path))   # cell_shrink too
    return (f'{d}-{mc0}{mc1}{"x" if spr is None else spr}-m{m}-v{ENUM_VERSION}'
            + (f'-d{drop}' if drop else '')
            + ('' if shrink is None else f'-s{shrink}'))


def _cache_path(path, mc0, mc1, spr, game=None, mirror=None):
    root = GamePaths(game).root / 'build' / 'curate' / 'frames'
    co = costume_number(path)
    return root / f'co{co:03d}-{_sig(path, mc0, mc1, spr, mirror)}.json'


def enumerate_costume(costume, mc0=rc.SHARED_MC0, mc1=rc.SHARED_MC1, spr=None, game=None,
                      use_cache=True, mirror=None):
    """Every (anim, step) of a costume, packed and hashed.

    Returns a dict with `anims` (per-anim frame lists) and `distinct` (hash ->
    {count, first}).  `blank` frames draw nothing and are never charged.
    """
    path = find_costume(costume, game)
    if path is None:
        raise FileNotFoundError(f'costume {costume!r} not found under '
                                f'{GamePaths(game).unpacked}')

    spr = rc.norm_spr(spr)
    cache = _cache_path(path, mc0, mc1, spr, game, mirror)
    if use_cache and cache.exists():
        return json.loads(cache.read_text())

    def _auto():
        try:
            return rc.pick_actor_sprite_color(str(path), mc0, mc1)
        except Exception:
            return 10                                 # render_costume's fallback
    # `spr` is one ink, or an (upper, lower) pair for the per-half fourth ink
    # (render_costume.spr_halves); either half may be None = the auto pick.
    if spr is None:
        spr = _auto()
    elif isinstance(spr, tuple):
        spr = rc.norm_spr(tuple(_auto() if v is None else v for v in spr))
    paired = isinstance(spr, tuple)
    try:
        scale = rc.costume_cell_scale(str(path))
    except Exception:
        scale = 1.0
    c = rc.load_costume(str(path))

    anims, distinct = [], {}
    for a in range(c.num_anim):
        try:
            cyc = rc.anim_cycle_len(c, a)
        except Exception:
            continue
        if cyc <= 0:
            continue
        frames = []
        for k in range(cyc):
            # A handful of costumes (CO_035, CO_043) carry cels whose limb data
            # walks off the end of the .dmp for some steps.  ScummVM never hits
            # those (the scripts don't drive those chores); treat them as blank
            # rather than failing the whole costume, and record why.
            try:
                fig = rc.render_anim(c, a, step=k, mirror=flip_for(c, a, mirror))
                cell = rc.scale_figure_to_cell(fig, scale) if fig is not None else None
                packed = (rc.pack_two_cells(rc.quantize_codes(cell, mc0, mc1, spr))
                          if cell is not None else None)
            except Exception as exc:
                frames.append({'step': k, 'hash': None, 'blank': True,
                               'error': type(exc).__name__})
                continue
            if packed is None or not any(packed):
                frames.append({'step': k, 'hash': None, 'blank': True})
                continue
            h = hashlib.sha1(packed).hexdigest()[:12]
            fid = f'{a}:{k}'
            rec = distinct.setdefault(h, {'count': 0, 'first': fid})
            rec['count'] += 1
            fr = {'step': k, 'hash': h, 'blank': False}
            if paired:
                fr['seam'] = rc.seam_pixels(cell, mc0, mc1, spr)
            frames.append(fr)
        if not frames:
            continue
        anims.append({
            'anim': a,
            'cycle': cyc,
            'group': chore_group(a),
            'facing': FACINGS[a % 4],
            'frames': frames,
        })

    out = {
        'costume': costume_number(path),
        'path': str(path),
        'num_anim': c.num_anim,
        'mc0': mc0, 'mc1': mc1, 'spr': spr,
        'spr_hi': rc.spr_halves(spr)[0], 'spr_lo': rc.spr_halves(spr)[1],
        'mirror': mirror,
        'header_mirror': bool(c.mirror),
        'scale': scale,
        'frame_bytes': SPRITE_FRAME_BYTES,
        'anims': anims,
        'distinct': distinct,
        'distinct_count': len(distinct),
        'total_frames': sum(len(a['frames']) for a in anims),
        'full_bytes': len(distinct) * SPRITE_FRAME_BYTES,
    }
    if use_cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(out))
    return out


def hashes_by_id(enum):
    return {f"{a['anim']}:{f['step']}": f['hash']
            for a in enum['anims'] for f in a['frames']}


def pool_hashes(enum, walk_frames=6):
    """The packed cells a POOLED costume already ships, so curating them costs
    nothing extra.  Mirrors render_costume.emit_npc_pool_blob's layout exactly:
    per facing d, the stand pose (anim 4+d, step 0) then `walk_frames` steps of
    the walk cycle (anim 8+d), truncated to what the cycle actually has.

    Charging a flat POOL_FRAME_BYTES (as the bulk accountant does) is only an
    approximation — it assumes all 28 pool slots hold distinct cells, and it
    can't tell whether the frames the curator picked are the pooled ones.  This
    set can."""
    by_anim = {a['anim']: a for a in enum['anims']}
    out = set()
    sc = rc.pool_stand_chore(enum.get('costume') if isinstance(enum.get('costume'), int) else None)
    for d in range(4):
        stand = by_anim.get(sc * 4 + d)
        if stand and stand['frames']:
            out.add(stand['frames'][0]['hash'])
        walk = by_anim.get(8 + d)
        if walk:
            for f in walk['frames'][:walk_frames]:
                out.add(f['hash'])
    out.discard(None)
    return out


def keep_cost(enum, frames_keep, free_hashes=None):
    """Bytes for a kept set of "anim:step" ids — 128 B per DISTINCT packed
    frame, so duplicate poses are charged once.  Frames whose cell is already
    on the cart (`free_hashes`, e.g. pool_hashes) are charged nothing.
    Unknown/blank ids cost 0.  Returns (bytes, charged, free)."""
    by_id = hashes_by_id(enum)
    ctx = _keep_ctx(enum, frames_keep)
    hashes = {fid_hash(enum, fid, by_id, ctx) for fid in frames_keep}
    hashes.discard(None)
    free = hashes & (free_hashes or set())
    charged = hashes - free
    return len(charged) * SPRITE_FRAME_BYTES, len(charged), len(free)


# ------------------------------------------------------- bake-accurate cost --
# `keep_cost` above prices a kept set the way the CART IDEALLY holds it: one copy
# of every distinct cell, and nothing at all for cells the stand/walk pool
# already ships.  The v3 frame-directory emitter (docs/plan_pool_frame_directory)
# ACHIEVES that ideal for the PIXELS: every physical frame is stored once
# (global dedup) and a curated pose that quantizes onto a pooled cell points at
# the existing slot through the directory rather than re-appending — so
# keep_cost, once a ~2-2.7x UNDER-estimate against the old v2 layout, is now the
# accurate byte cost.
#
# The directory itself keeps ONE logical entry per within-chore-distinct step
# (that is how the runtime addresses `CX first + pos`), so the CX row count and
# the directory length still follow the within-chore accounting below; only the
# per-frame PIXEL cost is now the globally-deduplicated, pool-credited number.
# `test_bake_cost_matches_emitter()` pins bake_plan to tools/graphics/pool_blob's v3
# emitter, from the cached enumeration and without re-rendering.

POOL_FRAMES = 28                       # 4 dirs x (1 stand + 6 walk); v1 layout
V1_BLOB_SIZE = POOL_FRAMES * SPRITE_FRAME_BYTES        # 3584
FD_HEADER_BYTES = SPRITE_FRAME_BYTES   # v3 directory header pads to one slot
BANK_HALF = 8192                       # a blob is packed whole into one bank


def render_class_filter(game=None):
    """(costume, anim) -> True when the chore renders as a SPRITE.

    Mirrors build_crt._load_curated_sprite_keep: unclassified is SPRITE, an
    anim entry wins over the costume default.  Chores classified for the bitmap
    backend are dropped by the build, so charging for them would overstate."""
    import json
    try:
        cfg = json.load(open(GamePaths(game).actor_config))
    except Exception:
        return lambda co, anim: True
    table = cfg.get('render_classes', {}).get('costumes', {})

    def ok(co, anim):
        e = table.get(str(co))
        if not e:
            return True
        ae = (e.get('anims') or {}).get(str(anim))
        cls = (ae or {}).get('class', e.get('default_class', 'SPRITE'))
        return cls == 'SPRITE'
    return ok


def chore_only_costumes(game=None):
    """Costumes the build emits as chore-only props (no stand/walk grid).
    Declared in actor_config's `chore_only_costumes`, read by
    build_crt.render_npc_costume_pool."""
    import json
    try:
        cfg = json.load(open(GamePaths(game).actor_config))
    except Exception:
        return set()
    return {int(c) for c in (cfg.get('chore_only_costumes') or [])}


def bake_plan(enum, frames_keep, class_ok=None, chore_only=False):
    """What the v3 frame-directory emitter will actually produce for this kept
    set.

    PIXEL cost is globally deduplicated with pool credit — every distinct curated
    cell not already in the stand/walk pool costs 128 B once, regardless of how
    many chores or steps reference it (the directory points them all at one
    physical frame).  The CX row count and directory length follow the
    within-chore accounting (one logical entry per within-chore-distinct step),
    since that is how `CX first + pos` addresses playback.

    Returns a dict with the appended physical-frame count, the CX rows, the
    resulting blob size, and the ids dropped (blank, or a non-SPRITE chore)."""
    import pool_blob                          # lazy: pool_blob imports this module
    costume = enum['costume']
    by_id = hashes_by_id(enum)
    ctx = _keep_ctx(enum, frames_keep)
    c = _enum_costume(enum)

    # Group by BASE anim (the layer id's first anim); a composite "a+b:step"
    # belongs to chore of `a`, the pose it completes, and hashes to its rendered
    # composite cell (fid_hash renders it on demand).
    by_anim, dropped_class = {}, []
    for fid in frames_keep:
        p = parse_fid(fid)
        if p is None:
            continue
        base = p[0][0]
        if class_ok is not None and not class_ok(costume, base):
            dropped_class.append(fid)
            continue
        by_anim.setdefault(base, []).append(fid)

    # Directory layout: one LOGICAL entry per within-chore-distinct frame (this
    # is the emitter's dir[] growth and the CX (first, count) run).  `logical`
    # counts entries past the 28-slot stand/walk grid.
    rows, logical, dropped_blank, dedup = [], 0, [], 0
    for anim in sorted(by_anim):
        seen = set()
        first, count = POOL_FRAMES + logical, 0
        for fid in sorted(by_anim[anim], key=fid_sort_key):
            h = fid_hash(enum, fid, by_id, ctx)
            if h is None:                      # blank/errored: never charged
                dropped_blank.append(fid)
                continue
            if h in seen:                      # duplicate WITHIN this chore
                dedup += 1
                continue
            seen.add(h)
            count += 1
        if count:
            info = pool_blob.cx_info(c, anim, count)
            rows.append({'chore': anim // 4, 'facing': anim % 4, 'anim': anim,
                         'first': first, 'count': count, 'info': info,
                         'tick': (info >> pool_blob.CX_TICK_SHIFT) & pool_blob.CX_TICK_MAX,
                         'loop': bool(info & pool_blob.CX_LOOP),
                         'cycle': rc.anim_cycle_len(c, anim)})
            logical += count

    # PIXEL cost: global dedup + pool credit — exactly what the v3 directory
    # stores.  `appended` = distinct curated cells the pool does not already ship.
    #
    # A CHORE-ONLY prop has no stand/walk grid at all, so there is no pool to
    # credit against and no 28 logical slots: crediting one would have priced
    # the room-38 campfire at 0 B (two of its four cells happen to quantize onto
    # stand cells that a prop blob never ships).
    pool = set() if chore_only else pool_hashes(enum)
    curated = {fid_hash(enum, fid, by_id, ctx)
               for fids in by_anim.values() for fid in fids}
    curated.discard(None)
    appended = len(curated - pool)
    dir_len = 0 if chore_only else POOL_FRAMES + logical

    cx_bytes = (4 + 4 * len(rows)) if rows else 0
    # Whole-costume v3 blob: header + (pool distinct + new curated) frames + CX.
    # Per-row callers pass a single animation's keep, so this is that row's blob
    # as if it were the only curation — the build enforces the true total.
    blob = (FD_HEADER_BYTES + (len(pool) + appended) * SPRITE_FRAME_BYTES
            + cx_bytes)
    return {
        'appended': appended,
        'cost_bytes': appended * SPRITE_FRAME_BYTES,
        'rows': rows,
        'cx_bytes': cx_bytes,
        'dir_len': dir_len,
        'n_phys': len(pool) + appended,
        'blob_bytes': blob,
        'blob_ceiling': BANK_HALF,
        'over_ceiling': max(0, blob - BANK_HALF),
        'headroom_frames': max(0, (BANK_HALF - blob)) // SPRITE_FRAME_BYTES,
        'dropped_class': dropped_class,
        'dropped_blank': dropped_blank,
        'deduped_in_chore': dedup,
        'index_overflow': dir_len > 0xFF or (len(pool) + appended) > 0xFF
                          or any(r['first'] > 0xFF for r in rows),
    }


def bake_cost(enum, frames_keep, class_ok=None):
    return bake_plan(enum, frames_keep, class_ok)['cost_bytes']


def test_bake_cost_matches_emitter(costumes=(42, 26, 33, 24, 2), game=None):
    """Pin bake_plan to tools/graphics/pool_blob's v3 emitter — if the emitter's layout
    changes, this is what tells you the GUI's budget went stale.  The v3
    emitter's PHYSICAL frame delta (n_phys with the kept set minus the
    uncurated pool baseline) must equal bake_plan's `appended`, and its CX bytes
    must match."""
    import pool_blob
    bad = []
    for co in costumes:
        enum = enumerate_costume(co, game=game)
        keep = default_keep(enum)
        plan = bake_plan(enum, keep)          # no class filter: match the emitter
        base = pool_blob.build_pool_blob_v3(co, [], game=game)
        curated = pool_blob.build_pool_blob_v3(co, keep, game=game)
        delta = curated['n_phys'] - base['n_phys']
        if delta != plan['appended'] or len(curated['cx']) != plan['cx_bytes']:
            bad.append((co, plan['appended'], delta,
                        plan['cx_bytes'], len(curated['cx'])))
    return bad


def test_layer_rendering(costumes=(33, 14, 24, 2, 44, 41), game=None):
    """Slice A acceptance gate (plan_sprite_limb_fidelity §3):

    1. REGRESSION: every single-anim "a:step" id rendered through
       render_fid_frame is byte-identical to the pre-layer render_anim path.
    2. COMPOSITE: render_costume.render_composite reproduces gen_actor_patches
       composite_layers for the same layer pair, in the case the two backends
       must already agree — West-facing anims (anim%4==0) on a costume whose
       header mirror is clear, where neither the per-anim nor the composite flip
       fires (the mirror double-application §2.2 is out of scope until Slice D).

    Returns (single_frames, single_mismatch, comp_checked, comp_mismatch)."""
    import itertools
    from gen_actor_patches import composite_layers

    def figeq(f, g):
        if (f is None) != (g is None):
            return False
        if f is None:
            return True
        return (f.w, f.h, f.ox, f.oy, f.grid) == (g.w, g.h, g.ox, g.oy, g.grid)

    n_single = bad_single = n_comp = bad_comp = 0
    for co in costumes:
        p = find_costume(co, game)
        if p is None:
            continue
        path = str(p)
        c = rc.load_costume(path)
        try:
            scale = rc.costume_cell_scale(path)
            spr = rc.pick_actor_sprite_color(path)
        except Exception:
            continue
        for a in range(c.num_anim):
            try:
                cyc = rc.anim_cycle_len(c, a)
            except Exception:
                continue
            for k in range(max(0, cyc)):
                old = rc._figure_to_frame(c, rc.render_anim(c, a, step=k),
                                          0, 1, spr, scale)
                old = bytes(old) if (old is not None and any(old)) else None
                new = render_fid_frame(c, f'{a}:{k}', 0, 1, spr, scale)
                n_single += 1
                if old != new:
                    bad_single += 1
        if c.mirror:                          # double-flip costume: §2.2 / Slice D
            continue
        west = [a for a in range(c.num_anim)
                if a % 4 == 0 and rc.anim_cycle_len(c, a) > 0]
        for a, b in list(itertools.combinations(west, 2))[:12]:
            for step in (0, 1, 2):
                cl = composite_layers(c, [a, b], 0, 1, False, explicit_step=step)
                cx = rc.render_composite(c, [a, b], step=step, mirror=False)
                n_comp += 1
                if not figeq(cl, cx):
                    bad_comp += 1
    return n_single, bad_single, n_comp, bad_comp


def test_composite_cost_matches_emitter(game=None):
    """§2.3 contract for LAYERED ids: bake_plan's prediction for a kept set that
    includes composite "a+b:step" fids must equal what build_pool_blob_v3
    actually emits (appended physical-frame delta and CX bytes), just as
    test_bake_cost_matches_emitter pins the single-anim case.  Uses CO_033,
    whose headless body poses (anims 8-15) take a real head overlay.

    Returns [] on pass, else a list of mismatch tuples."""
    import pool_blob
    co = 33
    enum = enumerate_costume(co, game=game)
    keep = default_keep(enum) + ['8+16:0', '10+18:2', '12+16:4']
    plan = bake_plan(enum, keep)              # no class filter: match the emitter
    base = pool_blob.build_pool_blob_v3(co, [], game=game)
    curated = pool_blob.build_pool_blob_v3(co, keep, game=game)
    delta = curated['n_phys'] - base['n_phys']
    bad = []
    if delta != plan['appended'] or len(curated['cx']) != plan['cx_bytes']:
        bad.append((co, plan['appended'], delta,
                    plan['cx_bytes'], len(curated['cx'])))
    return bad


def default_keep(enum, cut=4):
    """The catalog's 1-in-4 decimation expressed as an explicit kept set, so a
    row that has never been hand-curated still has something to show."""
    keep = []
    for a in enum['anims']:
        for f in a['frames']:
            if f['blank']:
                continue
            if f['step'] % cut == 0:
                keep.append(f"{a['anim']}:{f['step']}")
    return keep


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    add_game_arg(ap)
    ap.add_argument('--costume', required=True, help='CO_044, 44, or a .dmp path')
    ap.add_argument('--mc0', type=int, default=0)
    ap.add_argument('--mc1', type=int, default=1)
    ap.add_argument('--spr', type=int, default=None)
    ap.add_argument('--no-cache', action='store_true')
    ap.add_argument('--json', default=None, help='write JSON here (- for stdout)')
    args = ap.parse_args()

    enum = enumerate_costume(args.costume, args.mc0, args.mc1, args.spr,
                             game=args.game, use_cache=not args.no_cache)
    if args.json:
        blob = json.dumps(enum, indent=1)
        if args.json == '-':
            print(blob)
        else:
            Path(args.json).write_text(blob + '\n')
        return 0

    print(f"CO_{enum['costume']:03d}  {enum['num_anim']} anims  "
          f"scale={enum['scale']:.3f}  spr={enum['spr']}")
    print(f"  {enum['total_frames']} rendered frames -> "
          f"{enum['distinct_count']} distinct sprite cells "
          f"({enum['full_bytes']} B if all kept)")
    dedup = enum['total_frames'] - enum['distinct_count']
    if dedup:
        print(f"  {dedup} frames quantize onto an existing cell (charged once)")
    by_group = {}
    for a in enum['anims']:
        g = by_group.setdefault(a['group'], [0, 0])
        g[0] += 1
        g[1] += len(a['frames'])
    print("  groups: " + ", ".join(
        f"{g}={v[0]} anims/{v[1]} frames" for g, v in sorted(by_group.items())))
    return 0


if __name__ == '__main__':
    sys.exit(main())
