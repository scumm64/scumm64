#!/usr/bin/env python3
"""
v2 NPC costume-pool blob emitter.

The v1 pool blob (render_costume.emit_npc_pool_blob) is a fixed 3584 B: 4 dirs x
(1 stand + 6 walk) x 128 B, indexed by the runtime as `off + frame*128`.  This
module produces a v2 blob that APPENDS hand-curated chore frames after that
block and describes them with a "CX" header, WITHOUT touching the first 3584 B —
so the shipped stand/walk hot path cannot regress (Slice A acceptance: an empty
kept set returns bytes identical to v1).

Blob layout v2:

    offset 0                : stand+walk block, 4 dirs x 7 frames x 128 B = 3584 B
                              ** BYTE-IDENTICAL to v1 **
    offset 3584             : curated frames, 128 B each, in frame-index order
                              28, 29, ...  (28*128 == 3584, so a curated frame's
                              index k still resolves at off + k*128 — the runtime
                              arithmetic is reused verbatim)
    offset 3584 + n*128     : CX header:
                              'CX' | version u8 (=2) | n_chores u8 |
                              { chore u8, info u8, first u8, count u8 } * n_chores

`first` is a FRAME INDEX (>= 28), `count` frames, laid out contiguously — so the
runtime plays a chore as `first + pos`.  A curated (chore, facing) = one SCUMM
anim (anim = chore*4 + oldDir); the row is keyed by the CHORE a script posts
(`animate(a, chore)`) and `info` (cx_info)
carries the facing, the pacing and the costume's loop flag.  Its kept steps are
appended in step order,
deduplicated within the chore by packed-cell hash (identical pad/near-dup poses
collapse and cost once — the same 128 B/DISTINCT-cell honesty the curation GUI
and tools/graphics/anim_frames.py use).

Cost model note (Slice E): this emitter deduplicates WITHIN a chore only and does
NOT take pool credit for a curated frame that also appears in the stand/walk
block, because the (first, count) contiguous layout requires each chore's frames
to sit together (first >= 28 always).  tools/graphics/anim_frames.keep_cost prices a kept
set with GLOBAL dedup + pool credit, so its estimate is a LOWER bound on the
bytes this emitter appends.  For real gesture chores (poses distinct from
stand/walk) the two agree; the gap only appears when curated frames alias pooled
ones.  build_crt.py prints both so the discrepancy is visible.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import hashlib
import sys
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import render_costume as rc                                      # noqa: E402
import anim_frames                                              # noqa: E402

FRAME_BYTES = 128
POOL_FRAMES = 28                    # 4 dirs x (1 stand + 6 walk); must match v1
V1_BLOB_SIZE = POOL_FRAMES * FRAME_BYTES                        # 3584
CX_MAGIC = b'CX'
CX_VERSION = 2                      # 2: rows keyed by chore, `info` byte (cx_info)
# SCUMM64 facing (0=E,1=W,2=S,3=N, game.c npc0_facing) of a SCUMM oldDir
# (0=W,1=E,2=S,3=N, the anim's low two bits).
FACING_OF_OLDDIR = (1, 0, 2, 3)
CX_LOOP = 0x80                      # info bit 7: the anim loops (else play once, hold)
CX_TICK_SHIFT = 2                   # info bits 2-6: main-loop passes per frame
CX_TICK_MAX = 31

# --- v3 "frame directory" blob ---------------------------------------------------
# A v3 blob replaces the fixed 28-slot grid with a directory: logical frame ->
# physical (deduplicated) frame.  Layout:
#
#   offset 0    : FD header, PADDED to one 128 B frame slot so physical frames
#                 stay 128-B aligned and the runtime's `off + slot*128` survives:
#                 'FD' | ver u8 (=1) | flags u8 | n_phys u8 | dir_len u8 | dir[]
#   offset 128  : physical frames, 128 B each, unique.  Physical slot s (1-based)
#                 sits at offset s*128 — slot 0 IS the header, so a dir/CX entry
#                 of 0 is never a real frame.
#   ...         : CX header (Phase 4), unchanged in shape.
#
# `dir[logical]` = physical slot; the runtime keeps computing the logical index
# (facing*7+anim_frame for stand/walk, CX first+pos for a curated chore) and
# resolves it through the directory.  flags bit0 (CHORE_ONLY) drops the 28-slot
# stand/walk grid: dir_len == 0 and CX `first` indexes physical slots directly.
FD_MAGIC = b'FD'
FD_VERSION = 1
FD_FLAG_CHORE_ONLY = 0x01
FD_HEADER_FIXED = 6                 # 'FD' ver flags n_phys dir_len == 2+1+1+1+1
FD_DIR_OFF = FD_HEADER_FIXED        # dir[] starts here; runtime reads off+6+i


def _frame_hash(packed):
    return hashlib.sha1(packed).hexdigest()[:12]




def cx_info(c, anim, count):
    """The CX row's `info` byte for `count` kept frames of costume anim `anim`.

    bits 0-1  the SCUMM64 facing the anim is drawn for (the runtime prefers the
              row matching the slot's facing, else any row of the chore)
    bits 2-6  passes per frame: one costume step per main-loop pass, as the
              planted player (plan §2 "Pacing"), so a row that keeps k of the
              anim's n steps shows each for ~n/k passes
    bit 7     loop: the costume does NOT flag every active limb play-once
              (ScummVM increaseAnim wraps; else it holds the last step)
    """
    n = rc.anim_cycle_len(c, anim) or 1
    tick = max(1, min(CX_TICK_MAX, round(n / max(1, count))))
    info = FACING_OF_OLDDIR[anim % 4] | (tick << CX_TICK_SHIFT)
    if not rc.anim_play_once(c, anim):
        info |= CX_LOOP
    return info


def walk_layers_of(keep):
    """{walk anim 8..11: [overlay anims]} from curated composites on a walk
    anim ("8+16:0" = West walk with the talk head on top): the stand/walk grid
    (render_costume.emit_npc_pool_blob) that walking reads draws them too.
    None when the kept set layers no walk anim."""
    out = {}
    for fid in keep or ():
        p = anim_frames.parse_fid(fid)
        if p and len(p[0]) > 1 and 8 <= p[0][0] <= 11:
            out.setdefault(p[0][0], p[0][1:])
    return out or None


# The limb completion lives in anim_frames (stand_completion / baked_fid) so the
# curation GUI previews and prices exactly what this emitter renders.
bake_fid = anim_frames.baked_fid


def _cx_header(rows, costume):
    """Serialise (anim, info, first, count) rows; the key is the chore."""
    buf = bytearray(CX_MAGIC)
    buf.append(CX_VERSION)
    buf.append(len(rows))
    for anim, info, first, count in rows:
        assert first <= 0xFF, f'curated frame index {first} exceeds u8 (costume {costume})'
        buf += bytes(((anim // 4) & 0xFF, info, first & 0xFF, count & 0xFF))
    return bytes(buf)


def build_pool_blob(costume, keep, mc0=rc.SHARED_MC0, mc1=rc.SHARED_MC1, spr=None, walk_frames=6,
                    game=None, scale=None, mirror=None, frame_shift=None):
    """Render a v2 pool blob for one costume + a curated kept set.

    `costume` is a CO_XXX name / number / .dmp path (anim_frames.find_costume).
    `keep` is a list of "anim:step" ids (frames_keep from the catalog).
    `scale` overrides the costume's own cell scale (see build_crt's
    `costume_scale_fracs`): pass it when the game's scripts draw this costume at
    an explicit SCUMM actor scale.  None = height-bound cell scale, as always.

    Returns (frame_blob, cx_bytes, spr, added_frames, cx_rel):
      frame_blob   : the v1 3584 B block + appended curated frames (multiple of
                     128).  frame_blob[:3584] is byte-identical to v1.
      cx_bytes     : the serialized CX header, or b'' if no curated chore rows.
      spr          : the per-sprite colour actually used.
      added_frames : number of 128 B frames appended past the v1 block.
      cx_rel       : offset of the CX header WITHIN (frame_blob + cx_bytes), i.e.
                     len(frame_blob); 0 when cx_bytes is empty.

    Returns (None, b'', spr, 0, 0) if the costume's v1 block can't be rendered
    (caller skips it exactly as the v1 path does).
    """
    path = anim_frames.find_costume(costume, game)
    if path is None:
        raise FileNotFoundError(f'costume {costume!r} not found')
    path = str(path)

    spr = rc.resolve_spr(spr, path, mc0, mc1)    # None / (None, lo) = auto upper

    # v1 block — the source of truth for its own bytes AND for pool-frame hashes.
    base, spr = rc.emit_npc_pool_blob(path, mc0, mc1, spr, walk_frames, scale,
                                      walk_layers=walk_layers_of(keep))
    if base is None or len(base) != V1_BLOB_SIZE:
        return None, b'', spr, 0, 0
    if not keep:
        return base, b'', spr, 0, 0

    # Hash the packed cells the v1 block actually ships, so a curated pose that
    # quantizes onto a pooled cell can be recognised (informational — see the
    # cost-model note; the contiguous layout still re-appends it).
    pool_hashes = set()
    for i in range(POOL_FRAMES):
        pool_hashes.add(_frame_hash(base[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]))
    pool_hashes.discard(_frame_hash(b'\x00' * FRAME_BYTES))     # blank pad

    c = rc.load_costume(path)
    if scale is None:
        try:
            scale = rc.costume_cell_scale(path)
        except Exception:
            scale = 1.0

    # Group kept ids by BASE anim (= chore*4 + facing); a composite "a+b:step"
    # belongs to chore of `a`.  Frames render through the shared render_fid_frame.
    by_anim = {}
    for fid in keep:
        p = anim_frames.parse_fid(fid)
        if p is None:
            continue
        by_anim.setdefault(p[0][0], []).append(fid)

    appended = []          # list of 128 B frames, index k -> POOL_FRAMES + pos
    rows = []              # (anim, info, first, count)
    for anim in sorted(by_anim):
        # Keyed by chore = anim // 4 (_cx_header): `animate(a, N)` posts N and
        # SCUMM plays anim N*4 + oldDir (costume.cpp:1023).  An earlier fix keyed
        # rows by the raw anim on the belief that the VM posts anims; it posts
        # chores, so a script's gesture found the wrong row (CO_031 chore 8
        # played walk anim 8).  The room-38 fire's freeze that change
        # addressed was the missing loop flag, now in `info`.
        seen = {}          # hash -> frame index, dedup WITHIN this chore
        first = POOL_FRAMES + len(appended)
        count = 0
        for fid in sorted(by_anim[anim], key=anim_frames.fid_sort_key):
            packed = anim_frames.render_fid_frame(c, bake_fid(c, fid), mc0, mc1,
                                                  spr, scale, mirror=mirror,
                                                  shift=(frame_shift or {}).get(fid, 0))
            if packed is None:
                continue                               # blank frame, never charged
            h = _frame_hash(packed)
            if h in seen:
                continue                               # dup within chore -> collapse
            seen[h] = POOL_FRAMES + len(appended)
            appended.append(packed)
            count += 1
        if count == 0:
            continue                                   # nothing renderable for this chore
        rows.append((anim, cx_info(c, anim, count), first, count))

    frame_blob = base + b''.join(appended)
    if not rows:
        return frame_blob, b'', spr, len(appended), 0
    return frame_blob, _cx_header(rows, costume), spr, len(appended), len(frame_blob)


def build_pool_blob_v3(costume, keep, mc0=rc.SHARED_MC0, mc1=rc.SHARED_MC1, spr=None, walk_frames=6,
                       mirror=None,
                       game=None, chore_only=False, scale=None, frame_shift=None,
                       local_dedup=True):
    """Render a v3 frame-directory pool blob for one costume + curated kept set.

    Returns a dict, or None if the v1 block can't be rendered (caller skips the
    costume exactly as the v1 path does):
      blob    : FD header (padded to 128 B) + deduplicated physical frames.  A
                multiple of 128 B; does NOT include the CX header.
      cx      : the serialized CX header (b'' when no curated chore rows).
      spr     : the per-sprite colour actually used.
      fmt     : 1 (directory) or 2 (chore-only) — recorded in CP's bank bits 6-7.
      n_phys  : number of physical (deduplicated) frames.
      directory : logical index -> physical slot (1-based); [] when chore_only.
      cx_rel  : offset of the CX header within (blob + cx) == len(blob), or 0.
      v1      : the v1 stand/walk block (for the dereference assertion & sizing).

    `scale` overrides the costume's own cell scale (SCUMM actor scale — see
    build_crt's `costume_scale_fracs`); None keeps the height-bound cell scale.

    The directory globally deduplicates: every physical frame is stored once and
    both stand/walk (dir[0..27]) and curated logical slots (dir[28..]) point into
    the same pool.  CHORE_ONLY drops the stand/walk grid (dir_len 0) and lays
    each chore's frames out CONTIGUOUSLY (CX `first`+`count` indexes physical
    slots directly), so within a chore poses dedup but a pose shared across
    chores is stored per-chore.

    `local_dedup=False` keeps every curated frame as its own LOGICAL slot even
    when it repeats an earlier pose of the same chore (storage still dedups
    through the directory).  A reduced scale tier that carries the curated
    frames (build_crt `scale_tier_chores`) needs this: the chore driver plays
    the FULL-size costume's CX rows, and two poses that differ at full size can
    render identically smaller, which would shift every later `first`.
    """
    path = anim_frames.find_costume(costume, game)
    if path is None:
        raise FileNotFoundError(f'costume {costume!r} not found')
    path = str(path)

    spr = rc.resolve_spr(spr, path, mc0, mc1)    # None / (None, lo) = auto upper

    base, spr = rc.emit_npc_pool_blob(path, mc0, mc1, spr, walk_frames, scale,
                                      walk_layers=walk_layers_of(keep))
    # A chore-only prop never reads the stand/walk grid, so a costume that
    # cannot render one (the seated voodoo lady, CO_015: stand anim 6 only, no
    # walk) must not be refused for it — it used to be, and dropped silently.
    if not chore_only and (base is None or len(base) != V1_BLOB_SIZE):
        return None

    phys = []              # phys[s-1] is physical slot s (1-based; slot 0=header)
    slot_of = {}           # hash -> slot, for global dedup (directory mode)

    def intern_global(frame):
        h = _frame_hash(frame)
        s = slot_of.get(h)
        if s is None:
            phys.append(frame)
            s = len(phys)                              # 1-based slot
            slot_of[h] = s
        return s

    directory = []         # logical index -> physical slot
    if not chore_only:
        for i in range(POOL_FRAMES):
            directory.append(intern_global(base[i * FRAME_BYTES:
                                                (i + 1) * FRAME_BYTES]))

    rows = []              # (anim, info, first, count) for the CX header
    if keep:
        c = rc.load_costume(path)
        if scale is None:
            try:
                scale = rc.costume_cell_scale(path)
            except Exception:
                scale = 1.0

        # Group by BASE anim (a composite "a+b:step" belongs to chore of `a`);
        # render each fid through the shared render_fid_frame so a single-anim id
        # is byte-identical to the pre-layer path and a composite overlays its
        # layers (anim_frames.render_composite).
        by_anim = {}
        for fid in keep:
            p = anim_frames.parse_fid(fid)
            if p is None:
                continue
            by_anim.setdefault(p[0][0], []).append(fid)

        for anim in sorted(by_anim):
            seen_local = set()     # within-chore dedup (matches v2 playback)
            # `first` = the index the CX row plays from: a physical slot when
            # chore_only (frames laid out contiguously below), else the first
            # curated LOGICAL index (dir grows contiguously as we append).
            first = (len(phys) + 1) if chore_only else len(directory)
            count = 0
            for fid in sorted(by_anim[anim], key=anim_frames.fid_sort_key):
                packed = anim_frames.render_fid_frame(c, bake_fid(c, fid), mc0,
                                                      mc1, spr, scale,
                                                      mirror=mirror,
                                                      shift=(frame_shift or {}).get(fid, 0))
                if packed is None:
                    continue                           # blank frame, never charged
                h = _frame_hash(packed)
                if local_dedup and h in seen_local:
                    continue                           # identical pose in chore
                seen_local.add(h)
                if chore_only:
                    phys.append(packed)                # per-chore contiguous slot
                else:
                    directory.append(intern_global(packed))
                count += 1
            if count:
                rows.append((anim, cx_info(c, anim, count), first, count))

    n_phys = len(phys)
    assert n_phys <= 0xFF, f'costume {costume}: {n_phys} physical frames exceed u8'
    dir_len = len(directory)
    assert dir_len <= 0xFF, f'costume {costume}: directory {dir_len} exceeds u8'

    flags = FD_FLAG_CHORE_ONLY if chore_only else 0
    hdr = bytearray(FD_MAGIC)
    hdr.append(FD_VERSION)
    hdr.append(flags)
    hdr.append(n_phys)
    hdr.append(dir_len)
    hdr += bytes(directory)
    assert len(hdr) <= FRAME_BYTES, (
        f'costume {costume}: FD header {len(hdr)} B exceeds one frame slot')
    hdr += b'\x00' * (FRAME_BYTES - len(hdr))           # pad to a full frame slot
    blob = bytes(hdr) + b''.join(phys)

    cx = b''
    cx_rel = 0
    if rows:
        cx = _cx_header(rows, costume)
        cx_rel = len(blob)

    return {
        'blob': blob,
        'cx': cx,
        'spr': spr,
        'fmt': 2 if chore_only else 1,
        'n_phys': n_phys,
        'directory': directory,
        'cx_rel': cx_rel,
        'v1': base,
    }


def dereference_v3(v3, logical):
    """The 128 B physical frame a v3 directory blob serves for a logical index —
    exactly what the runtime resolves.  Used by the build-time dereference gate
    to prove dir[i] reproduces v1 slot i.
    """
    slot = v3['directory'][logical]                    # 1-based physical slot
    off = slot * FRAME_BYTES
    return v3['blob'][off:off + FRAME_BYTES]


def _known_hashes(enum, keep):
    """Cell hashes the enumeration knows, plus the bake_fid composites of `keep`."""
    known = set(anim_frames.hashes_by_id(enum).values())
    c = rc.load_costume(enum['path'])
    for fid in keep:
        baked = bake_fid(c, fid)
        if baked != fid:
            known.add(anim_frames.fid_hash(enum, baked))
    return known


def _selftest(costume, game=None):
    """Slice A acceptance: empty keep == v1; a kept set matches anim_frames."""
    path = str(anim_frames.find_costume(costume, game))
    v1, spr = rc.emit_npc_pool_blob(path)
    blob, cx, spr2, added, cx_rel = build_pool_blob(costume, [], game=game)
    assert blob == v1, 'empty keep must reproduce v1 blob'
    assert cx == b'' and added == 0 and cx_rel == 0
    assert spr == spr2
    print(f'CO_{anim_frames.costume_number(path):03d}: empty-keep == v1 '
          f'({len(v1)} B), spr={spr}  OK')

    enum = anim_frames.enumerate_costume(costume, spr=spr, game=game)
    keep = anim_frames.default_keep(enum)
    blob, cx, spr2, added, cx_rel = build_pool_blob(costume, keep, spr=spr, game=game)
    assert blob[:V1_BLOB_SIZE] == v1, 'v1 prefix must survive curation'
    assert len(blob) == V1_BLOB_SIZE + added * FRAME_BYTES
    # every appended frame hashes to a distinct-within-chore packed cell that
    # anim_frames also produced (or to the bake_fid composite of one).
    known = _known_hashes(enum, keep)
    for i in range(added):
        h = _frame_hash(blob[(POOL_FRAMES + i) * FRAME_BYTES:
                             (POOL_FRAMES + i + 1) * FRAME_BYTES])
        assert h in known, f'appended frame {i} hash {h} not in enum'
    print(f'  curated default-keep: {len(keep)} ids -> {added} appended frames, '
          f'CX {len(cx)} B at rel {cx_rel}  OK')

    # --- v3 directory blob --------------------------------------------------------
    v3 = build_pool_blob_v3(costume, [], spr=spr, game=game)
    assert v3 is not None
    # dereference gate: every logical stand/walk slot reproduces v1 byte-for-byte.
    for i in range(POOL_FRAMES):
        assert dereference_v3(v3, i) == v1[i * FRAME_BYTES:(i + 1) * FRAME_BYTES], \
            f'v3 dereference of logical slot {i} != v1'
    n_distinct = len({v1[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]
                      for i in range(POOL_FRAMES)})
    v3_size = len(v3['blob']) + len(v3['cx'])
    assert v3['n_phys'] == n_distinct
    assert len(v3['blob']) == FRAME_BYTES * (1 + n_distinct)
    verdict = 'v3 wins' if v3_size < len(v1) else 'keep v1 (v3 bigger)'
    print(f'  v3 no-keep: {n_distinct} physical, {v3_size} B vs v1 {len(v1)} B '
          f'-> {verdict}, dereference OK')

    # v3 with curation: dereference stand/walk AND the curated logical slots.
    v3k = build_pool_blob_v3(costume, keep, spr=spr, game=game)
    for i in range(POOL_FRAMES):
        assert dereference_v3(v3k, i) == v1[i * FRAME_BYTES:(i + 1) * FRAME_BYTES]
    known = _known_hashes(enum, keep)
    for i in range(POOL_FRAMES, len(v3k['directory'])):
        assert _frame_hash(dereference_v3(v3k, i)) in known, \
            f'v3 curated logical slot {i} not in enum'
    print(f'  v3 curated: {v3k["n_phys"]} physical, dir_len {len(v3k["directory"])}, '
          f'CX {len(v3k["cx"])} B, blob {len(v3k["blob"]) + len(v3k["cx"])} B  OK')


def main():
    import argparse
    from game_paths import add_game_arg
    ap = argparse.ArgumentParser(description='v2 NPC pool blob emitter (selftest)')
    add_game_arg(ap)
    ap.add_argument('--selftest', metavar='CO', help='CO_XXX / number to check')
    args = ap.parse_args()
    if args.selftest:
        _selftest(args.selftest, game=args.game)
        return 0
    ap.print_help()
    return 1


if __name__ == '__main__':
    sys.exit(main())
