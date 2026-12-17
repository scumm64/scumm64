#!/usr/bin/env python3
"""Measure the sprite-frame byte cost of converting MI1 Part-1 costume animations,
WITHOUT baking anything into the cart.

A hardware sprite frame is a fixed 128 B (2 stacked cells of 63 B, 12x42 px, 4
colours).  So the sprite cost of an animation = (number of frames) * 128 B,
independent of pixel content.  This script counts frames per anim per costume
straight from the parsed COST structure (no rendering — fast) and reports:

  * ALL anims of ALL costumes           — the theoretical maximum
  * stand+walk+talk only (the pool set) — the minimal renderable set
  * the subset currently pooled         — what ships today

Bitmap (objimg) cost is NOT measured here — it is per-placement (a costume frame
composited onto a specific room background, then cell-diffed), so it must be
measured per scene with gen_actor_patches/gen_object_patches.  See the doc.

Usage:  python3 tools/curation/measure_anim_budget.py [--game G] [--csv out.csv]

--csv writes the table gen_animation_catalog.py reads (part1_anim_budget.csv,
one row per unpacked costume, CSV_COLUMNS): the DISTINCT rendered frames, not
the per-anim sums printed above, which over-count.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import sys, os, glob, json, collections, argparse

sys.path.insert(0, os.path.join(str(TOOLS)))
import render_costume as rc
from pathlib import Path
from game_paths import GamePaths, add_game_arg

_GP = GamePaths()
SPRITE_FRAME_BYTES = 128
CSV_COLUMNS = ('costume', 'ega_raw_bytes', 'num_anims',
               'c64_distinct_frames', 'c64_sprite_bytes')
POOLED_TODAY = {2, 13, 21, 23, 26, 27, 28, 31, 32, 33, 37, 42, 75, 77, 95}


def part1_costume_refs(ir_root=None):
    """Every costume id referenced by an actorOps Costume sub-op anywhere in the
    converted Part-1 scripts, mapped to the actors that wear it."""
    ir_root = ir_root or str(_GP.ir_dir)
    ref = set()
    co_actor = collections.defaultdict(set)
    for f in glob.glob(os.path.join(ir_root, '**', '*.json'), recursive=True):
        try:
            d = json.load(open(f))
        except Exception:
            continue

        def w(o):
            if isinstance(o, dict):
                if o.get('op') == 'actor_ops':
                    a = o.get('actor', {})
                    av = a.get('value') if isinstance(a, dict) else a
                    for s in o.get('ops', []):
                        if isinstance(s, dict) and 'Costume' in s:
                            try:
                                c = int(s['Costume'])
                                ref.add(c)
                                if isinstance(av, int):
                                    co_actor[c].add(av)
                            except (ValueError, TypeError):
                                pass
                for v in o.values():
                    w(v)
            elif isinstance(o, list):
                for v in o:
                    w(v)
        w(d)
    return ref, co_actor


def costume_paths(unpacked=None):
    files = ([Path(p) for p in glob.glob(os.path.join(unpacked, 'DISK*/LE/LF_*/CO_*.dmp'))]
             if unpacked else _GP.costume_files())
    out = {}
    for p in map(str, files):
        cid = int(os.path.basename(p)[3:6])
        out.setdefault(cid, p)
    return out


def frames_in_anim(c, anim):
    """Frame count of one anim = the longest active-limb cycle (end-start+1).
    WARNING: summing this across all anims OVER-COUNTS ~2-3x (costumes reuse cels
    across anims; loops repeat). Use distinct_frames() for the real baked cost."""
    try:
        limbs = rc.decode_anim(c, anim)
    except Exception:
        return 0
    best = 0
    for l in limbs:
        if getattr(l, 'active', False) and getattr(l, 'curpos', 0xFFFF) != 0xFFFF:
            n = (l.end - (l.start & 0x7FFF)) + 1
            best = max(best, n)
    return best


def distinct_frames(c):
    """REAL baked sprite-frame count: render every (anim, step) composite, hash
    its pixels, count distinct (dedups cel/loop reuse). Slower; slightly
    over-counts where figure padding differs -> upper bound. 128 B per frame."""
    import hashlib
    seen = set()
    for a in range(c.num_anim):
        f = frames_in_anim(c, a)
        for s in range(max(f, 1)):
            try:
                fig = rc.render_anim(c, a, step=s)
            except Exception:
                fig = None
            if fig is None:
                continue
            px = getattr(fig, 'pixels', None) or getattr(fig, 'grid', None) or fig
            seen.add(hashlib.md5(repr(px).encode()).hexdigest())
    return len(seen)


def budget_rows(paths):
    """CSV_COLUMNS rows, most expensive costume first.  A costume that does not
    parse is skipped with a message (Loom's index has stale entries)."""
    out = []
    for cid, p in sorted(paths.items()):
        try:
            c = rc.load_costume(p)
        except Exception as e:
            print(f"  CO_{cid:03d} skipped: {e}")
            continue
        n = distinct_frames(c)
        out.append((cid, os.path.getsize(p), c.num_anim, n, n * SPRITE_FRAME_BYTES))
    return sorted(out, key=lambda r: (-r[4], r[0]))


def main():
    global _GP
    ap = argparse.ArgumentParser()
    add_game_arg(ap)
    ap.add_argument('--csv', help='write the per-costume table the catalog reads here')
    args = ap.parse_args()
    _GP = GamePaths(args.game)

    ref, co_actor = part1_costume_refs()
    paths = costume_paths()

    rows = []  # (cid, num_anim, all_frames, pool_frames, is_p1)
    for cid, p in sorted(paths.items()):
        try:
            c = rc.load_costume(p)
        except Exception:
            rows.append((cid, -1, -1, -1, cid in ref))
            continue
        all_f = sum(frames_in_anim(c, a) for a in range(c.num_anim))
        pool_f = 0
        for base, cap in ((4, 1), (8, 6), (16, 2)):   # stand / walk / talk groups
            for d in range(4):
                a = base + d
                if a < c.num_anim:
                    pool_f += min(frames_in_anim(c, a), cap)
        rows.append((cid, c.num_anim, all_f, pool_f, cid in ref))

    def kb(frames):
        return frames * SPRITE_FRAME_BYTES / 1024.0

    all_p1 = [r for r in rows if r[4] and r[2] > 0]
    print(f"Part-1 costumes referenced: {len(all_p1)} / {len(rows)} total\n")
    print("SPRITE cost (128 B/frame) to convert, Part-1 referenced costumes:")
    print(f"  EVERY anim of every costume : {kb(sum(r[2] for r in all_p1)):8.1f} KB")
    print(f"  stand+walk+talk (pool set)  : {kb(sum(r[3] for r in all_p1)):8.1f} KB")
    print(f"  the 15 currently pooled     : "
          f"{kb(sum(r[3] for r in rows if r[0] in POOLED_TODAY and r[3] > 0)):8.1f} KB")
    print(f"  reclaimable headroom today  :     ~35.0 KB  (cart 64/64 full)\n")

    print("Top 20 by full sprite cost (cid #anims allframes poolframes P1 actors):")
    for cid, na, af, pf, p1 in sorted(rows, key=lambda r: -(r[2] if r[2] > 0 else 0))[:20]:
        print(f"  CO_{cid:03d} a={na:3} all={af:4} pool={pf:3} "
              f"{kb(af):6.1f}KB {'P1' if p1 else '- '} actors={sorted(co_actor.get(cid, []))[:6]}")

    if args.csv:
        with open(args.csv, 'w') as fh:
            fh.write(','.join(CSV_COLUMNS) + '\n')
            for r in budget_rows(paths):
                fh.write(','.join(map(str, r)) + '\n')
        print(f"\nfull table -> {args.csv}")


if __name__ == '__main__':
    main()
