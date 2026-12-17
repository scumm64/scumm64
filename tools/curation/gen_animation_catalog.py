#!/usr/bin/env python3
"""Animation-catalog emitter.

Builds `data/animation_catalog.json` — one row per candidate Part-1
animation across the three render backends — from the mining sources:

  object  — tools/graphics/anim_object_recon.py (setState ambient loops + cutscene
            sequences; frame objects, image status, triggers)
  planted — data/actor_animations.json (the hand-authored kind-0/kind-1
            planted-bitmap anims: dogs, meat, low-fibre pirate, ego throw),
            with their synthetic objimg bytes MEASURED from the sidecars
  sprite  — data/part1_anim_budget.csv (per-costume frame counts / bytes)
            x data/actor_config.json (which costumes the NPC pool ships)

Then deep-merges `data/animation_overrides.json` (same pattern as
actor_overrides.json: hand fixes survive re-mines; an override may adjust
any field of a generated row by id, or add a wholly manual row), stamps
`src_hash` provenance on every generated row (an override carrying
`expect_src_hash` marks the row `stale` when the mined source changed),
and runs the budget accountant against the measured free pool.

Cost model (§5 of the plan; the budget must be honest):
  object  — incremental cost 0: the frame images are the room's own
            .objimg blobs, in the cart whether or not the loop runs.
            Missing frames are listed in `gaps` (unpriced until baked).
  planted — rows for SHIPPED anims carry cost 0 (already packed) with the
            measured bytes in `baked_bytes`; NEW candidates must get a
            `--measure-only` bake before include=true (accountant refuses
            include=true planted rows with cost_bytes null).
  sprite  — full anim set = c64_sprite_bytes (128 B/frame); default rows
            apply the budget doc's 1-in-4 decimation and subtract the
            28-frame stand+walk blob (3584 B) already shipped for pooled
            costumes. include=false by default (Phase 4).

Usage:
  python3 tools/curation/gen_animation_catalog.py            # write + report
  python3 tools/curation/gen_animation_catalog.py --dry-run  # report only

Budget default is the 2026-07-03 measured packer-usable pool leftover
(197,120 B safe free minus 135,962 B objimg placed = 61,158 B — see the
plan §8 "Animation budget after Slice B"). Planted-bitmap frames and
sprite-pool growth COMPETE for this same pool; the separate 8 KB bank-3
ROML half needs the Phase-4 free-bank packer and is reported but not
budgeted. Re-measure (build_crt.py's "safe free space" line and
tools/curation/measure_cart_free.py) after any cart-growing change and pass
--budget-bytes.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import csv
import hashlib
import json
import os
import sys

_TOOLS = str(TOOLS)
if _TOOLS not in sys.path:
    sys.path.insert(0, _TOOLS)
import anim_object_recon                                   # noqa: E402
from game_paths import GamePaths, add_game_arg             # noqa: E402

_ROOT = os.path.dirname(_TOOLS)
DEFAULT_BUDGET = 193_651 - 138_080      # 55,571 B — re-pinned 2026-08-04 after the
                                        # frame-directory reclaim (build_crt "safe
                                        # free space" minus objimg placed; the pool
                                        # shed 10,496 B, but a month of new object
                                        # images left less net free than 2026-07-04).
                                        # PINNED DEFAULT ONLY — the curation GUI
                                        # grounds its meter in the live freemap
                                        # sidecar (curate.py /api/freemap).
POOL_FRAME_BYTES = 28 * 128             # stand+walk blob already shipped
                                        # per pooled costume (emit_npc_pool_blob)


def _hash(obj):
    return hashlib.sha1(
        json.dumps(obj, sort_keys=True).encode()).hexdigest()[:12]


# ------------------------------------------------------------ object rows --
def object_rows(recon_rooms=None):
    rows = []
    rooms = recon_rooms if recon_rooms is not None \
        else anim_object_recon.mine_rooms()
    for rd, rr in rooms.items():
        per_span = {}
        for a in rr.anims:
            i = per_span.get(a.span, 0)
            per_span[a.span] = i + 1
            objs = a.visible_objs()
            baked = gaps = empty = 0
            gap_ids, empty_ids = [], []
            for o in objs:
                st, cells, size = rr.img_status(o)
                if st == 'missing':
                    gaps += 1
                    gap_ids.append(o)
                elif st == 'empty':
                    empty += 1
                    empty_ids.append(o)
                else:
                    baked += size
            klass = {'loop': 'ambient-loop', 'oneshot': 'cutscene-seq',
                     'poll': 'scene-state'}[a.kind]
            src = {'room': rr.room_id, 'span': a.span, 'objs': objs,
                   'delays': a.delays, 'var_delays': a.var_delays,
                   'yields': a.yields, 'instance_args': a.instance_args,
                   'setstate_var': a.setstate_var}
            row = {
                'id': f"r{rr.room_id:02d}.{a.span}.{i}",
                'room': rr.room_id, 'backend': 'object',
                'objs': objs, 'frames': len(objs),
                'class': klass,
                'cost_bytes': 0, 'baked_bytes': baked,
                'gaps': gap_ids, 'empty_diffs': empty_ids,
                # ambient loops are the §6 non-negotiable; cutscene
                # sequences are free (images ship regardless); scene-state
                # polls are not animations at all
                'include': klass != 'scene-state',
                'reason': {'ambient-loop': 'heuristic: ambient loop, ~free',
                           'cutscene-seq': 'heuristic: state seq, ~free',
                           'scene-state': 'heuristic: poll/scene-state'}[klass],
                'trigger': ('entry' if a.entry_reachable else
                            'verb' if a.span.startswith('OC_') else
                            'global' if a.global_starters else 'local'),
                'source': sorted(set(a.started_from + a.global_starters))
                          or [a.span],
                'src_hash': _hash(src),
            }
            if a.undecoded_var:
                row['needs_review'] = (f"{a.undecoded_var} dynamic setState "
                                       "not decoded — objs incomplete")
            if len(set(v for v in a.instance_args if v)) > 1:
                row['multi_instance'] = sorted(
                    set(v for v in a.instance_args if v))
            rows.append(row)
    return rows


# ----------------------------------------------------------- planted rows --
def planted_rows(recon_rooms=None, game=None):
    """One row per actor_animations.json entry; synthetic objimg bytes
    measured from the room sidecars (via the recon's image tables)."""
    path = GamePaths(game).actor_animations
    # Absent = no planted animations (a vanilla build has no recipe;
    # docs/archive/plan_vanilla_and_recipes.md M1 item 6).
    entries = json.load(open(path)).get('animations', []) if os.path.exists(path) else []
    rooms = recon_rooms if recon_rooms is not None \
        else anim_object_recon.mine_rooms()
    by_id = {}                       # room_id -> images dict
    for rr in rooms.values():
        by_id[rr.room_id] = rr.images

    def _costume_of(e):
        import gen_actor_patches as gap
        co_path = gap.find_costume(f"CO_{int(e['costume']):03d}")
        return gap.load_costume(co_path) if co_path else None

    rows = []
    for e in entries:
        room, actor = e['room'], e['actor']
        images = by_id.get(room, {})
        obj_ids, chores = [], []
        if 'sequences' in e:
            import planted_sequences as ps
            kind = 'sequences'
            seqs = ps.resolve_sequences(e, _costume_of(e))
            objs = ps.frame_objs(e, seqs)
            chores = [s['chore'] for s in seqs if s['chore'] != ps.REST_CHORE]
            # an as_rest alias maps onto the rest run's ids: count each once
            obj_ids = list(dict.fromkeys(objs.values()))
        elif 'chore_map' in e:
            kind, base = 'chore', e['chore_map']['base_obj_id']
            chores = [c['chore'] for c in e['chore_map']['chores']]
            obj_ids = [base + c for c in chores]
        else:
            kind = 'gated'
            for cyc in (e.get('cycles') or {}).values():
                if isinstance(cyc, dict) and 'base_obj_id' in cyc:
                    obj_ids += [cyc['base_obj_id'] + i
                                for i in range(cyc.get('frames', 1))]
        baked = sum(images.get(o, (0, 0))[1] for o in obj_ids)
        src = {k: v for k, v in e.items() if not k.startswith('_')}
        rows.append({
            'id': f"r{room:02d}.actor{actor}.{kind}",
            'room': room, 'backend': 'planted',
            'actor': actor, 'costume': e.get('costume'),
            'chores': chores, 'objs': obj_ids, 'frames': len(obj_ids),
            'class': 'ego-gag' if actor == 1 else
                     ('ambient-loop' if kind == 'gated' else 'idle'),
            'sequences': ({s['name']: {'obj': s['obj'], 'frames': s['frames'],
                                       'tick': s['tick'], 'mode': s['mode'],
                                       'overlay': s['overlay'],
                                       # measured from the sidecar, per sequence
                                       # (an as_rest alias owns no frames: 0)
                                       'baked_bytes': 0 if s['alias'] else sum(
                                           images.get(objs[(i, k)], (0, 0))[1]
                                           for k in range(s['frames']))}
                               for i, s in enumerate(seqs)}
                          if kind == 'sequences' else None),
            'cost_bytes': 0, 'baked_bytes': baked,
            'include': True, 'reason': 'shipped (actor_animations.json)',
            'source': ['data/actor_animations.json'],
            'src_hash': _hash(src),
        })
    return rows


# ------------------------------------------------------------ sprite rows --
def sprite_rows(game=None):
    gp = GamePaths(game)
    cfg = json.load(open(gp.actor_config))
    # MUST match build_crt.render_npc_costume_pool's `ids`, which unions the
    # `costumes` LIST. Reading the scalar `costume` instead saw 1 pooled costume
    # where the build pools 15 — so 14 costumes were denied their pool credit,
    # and (once frames_keep landed) would have been wrongly reported as unable
    # to bake. The list is the set the cart actually ships blobs for.
    pooled = set()
    for rm in cfg.get('rooms', {}).values():
        for a in rm.get('actors', {}).values():
            if a.get('role') != 'sprite':
                continue
            for co in (a.get('costumes') or []):
                pooled.add(int(co))
            if a.get('costume') is not None:
                pooled.add(int(a['costume']))
    # ...and, like the build, the chore-only props and the ego's other
    # costumes (room 48's pole-climbing CO_035 was reported "NOT in the NPC
    # sprite pool" while the cart baked it).
    pooled |= {int(c) for c in cfg.get('chore_only_costumes', [])}
    pooled |= {int(c) for c in cfg.get('ego', {}).get('pool_costumes', [])}
    ego = cfg.get('ego', {}).get('costume')

    rows = []
    with open(gp.anim_budget_csv) as f:
        for rec in csv.DictReader(f):
            co = int(rec['costume'])
            frames = int(rec['c64_distinct_frames'])
            full = int(rec['c64_sprite_bytes'])
            cost = full // 4                       # 1-in-4 decimation (§5)
            if co in pooled:
                cost = max(0, cost - POOL_FRAME_BYTES)
            if co == ego:
                # the ego region (bank-3 $AC00) ships the same 28-frame
                # stand+walk layout as a pool blob
                cost = max(0, cost - POOL_FRAME_BYTES)
            src = dict(rec)
            rows.append({
                'id': f"co{co:03d}.sprite",
                'backend': 'sprite', 'costume': co,
                'frames': frames, 'frame_cut': 4,
                'class': 'ego-gag' if co == ego else 'idle',
                'cost_bytes': cost, 'full_bytes': full,
                'pooled': co in pooled,
                'ego': co == ego,
                'include': False,
                'reason': 'phase-4: sprite NPC anims deferred',
                'source': ['data/part1_anim_budget.csv'],
                'src_hash': _hash(src),
            })
    return rows


# -------------------------------------------------------------- overrides --
def apply_overrides(rows, game=None):
    path = GamePaths(game).animation_overrides
    if not os.path.exists(path):
        return rows, {}
    ov = json.load(open(path))
    ov = {k: v for k, v in ov.items() if not k.startswith('_')}
    by_id = {r['id']: r for r in rows}
    applied = {}
    for oid, patch in ov.items():
        row = by_id.get(oid)
        if row is None:
            row = {'id': oid, 'include': False, 'manual': True}
            rows.append(row)
            by_id[oid] = row
        expect = patch.get('expect_src_hash')
        if expect and expect != row.get('src_hash'):
            row['stale'] = (f"src_hash {row.get('src_hash')} != override's "
                            f"expected {expect} — re-review this override")
        for k, v in patch.items():
            if k in ('expect_src_hash',) or k.startswith('_'):
                continue
            row[k] = v
        row['overridden'] = True
        applied[oid] = patch
    return rows, applied


def recompute_object_images(rows, recon_rooms):
    """Re-derive baked_bytes/gaps/empty_diffs for object rows whose `objs`
    an override replaced (e.g. the hand-decoded bar grid) — the generated
    image stats belong to the pre-override object set."""
    images = {rr.room_id: rr for rr in recon_rooms.values()}
    for r in rows:
        if r.get('backend') != 'object' or not r.get('overridden'):
            continue
        rr = images.get(r.get('room'))
        if rr is None or 'objs' not in r:
            continue
        baked, gap_ids, empty_ids = 0, [], []
        for o in r['objs']:
            st, cells, size = rr.img_status(o)
            if st == 'missing':
                gap_ids.append(o)
            elif st == 'empty':
                empty_ids.append(o)
            else:
                baked += size
        r['baked_bytes'] = baked
        r['gaps'] = gap_ids
        r['empty_diffs'] = empty_ids
        r['frames'] = len(r['objs'])
    return rows


# -------------------------------------------------------- frame-level cost --
def apply_frame_keeps(rows, game=None):
    """Re-cost sprite rows that carry an explicit `frames_keep` list.

    The bulk model (full_bytes // 4, minus a flat pool credit) prices a whole
    costume at the standard 1-in-4 decimation.  Once the curator has picked
    individual poses in the curation GUI, the row instead costs 128 B per
    DISTINCT packed sprite cell in the kept set, with cells the NPC pool blob
    already ships charged at zero — see tools/graphics/anim_frames.py for why identity
    has to be measured on the packed 12x42 cell rather than the source figure.
    """
    import anim_frames                                        # lazy: ~0.3 s/costume
    class_ok = anim_frames.render_class_filter(game)
    props = anim_frames.chore_only_costumes(game)
    for r in rows:
        keep = r.get('frames_keep')
        if r.get('backend') != 'sprite' or not keep:
            continue
        if r.get('costume') is None:
            r['cost_bytes'] = None
            r['needs_review'] = 'frames_keep set but no costume on the row'
            continue
        try:
            mirror, _why = anim_frames.sprite_mirror(r['costume'], game)
            # `spr` (the per-sprite colour) re-quantizes every frame, so the
            # cost must be priced against the CURATOR'S colour, not the auto pick.
            enum = anim_frames.enumerate_costume(r['costume'], game=game,
                                                 mirror=mirror,
                                                 spr=(r.get('spr') if r.get('spr_lo') is None
                                                      else (r.get('spr'), r['spr_lo'])))
        except Exception as exc:
            r['cost_bytes'] = None
            r['needs_review'] = f"frames_keep set but costume unreadable: {exc}"
            continue
        # Price what the BUILD will actually append, not the theoretical
        # minimum: the Phase 4 emitter's CX rows address a chore as a
        # contiguous run, so it dedups within a chore only and re-appends
        # curated poses that alias pooled stand/walk cells. keep_cost's ideal
        # number understated the cart by ~2-2.7x. See anim_frames.bake_plan
        # (pinned to tools/graphics/pool_blob by test_bake_cost_matches_emitter).
        plan = anim_frames.bake_plan(enum, keep, class_ok,
                                     chore_only=r.get('costume') in props)
        free = anim_frames.pool_hashes(enum) if (r.get('pooled')
                                                or r.get('ego')) else set()
        ideal, charged, freed = anim_frames.keep_cost(enum, keep, free)

        r['cost_bytes'] = plan['cost_bytes']
        r['frames'] = len(keep)
        r['frames_appended'] = plan['appended']
        r['frames_deduped'] = plan['deduped_in_chore']
        r['frames_charged'] = charged          # ideal-model figures, kept for
        r['frames_free'] = freed               # the "what this could cost" hint
        r['ideal_bytes'] = ideal
        r['blob_bytes'] = plan['blob_bytes']
        r['blob_ceiling'] = plan['blob_ceiling']
        r['headroom_frames'] = plan['headroom_frames']
        r['dropped_class'] = plan['dropped_class']
        r['costing'] = 'frame-level (bake)'

        notes = []
        # The build only visits the costumes it pools (role:sprite actors,
        # chore_only_costumes, ego.pool_costumes — render_npc_costume_pool),
        # then looks the curation up. A curated non-pooled costume bakes
        # NOTHING, silently.
        if not r.get('pooled'):
            notes.append(
                f"costume {r['costume']} is NOT in the NPC sprite pool "
                "(no actor_config role:sprite entry, nor ego.pool_costumes "
                "for a costume the ego wears) — the build will emit nothing "
                "for these frames")
        if plan['over_ceiling']:
            notes.append(
                f"curated blob {plan['blob_bytes']} B exceeds the "
                f"{plan['blob_ceiling']} B one-bank-half ceiling by "
                f"{plan['over_ceiling']} B — this is a HARD BUILD ERROR")
        if plan['index_overflow']:
            notes.append('curated frame index exceeds u8 (max 227 frames)')
        if plan['dropped_class']:
            notes.append(
                f"{len(plan['dropped_class'])} frame(s) are in a non-SPRITE "
                "render class and will be dropped by the build")
        if notes:
            r['needs_review'] = '; '.join(notes)
    return rows


# ------------------------------------------------------------- accountant --
def account(rows, budget):
    by_backend = {}
    problems = []
    for r in rows:
        if not r.get('include'):
            continue
        c = r.get('cost_bytes')
        if c is None:
            problems.append(f"  include=true with UNMEASURED cost: {r['id']} "
                            "(planted rows need a --measure-only bake first)")
            c = 0
        # manual rows (unknown ids from the overrides file) may not name a
        # backend at all — bucket them rather than KeyError the whole report.
        b = r.get('backend') or 'unset'
        by_backend[b] = by_backend.get(b, 0) + c
    total = sum(by_backend.values())
    lines = ["-- budget accountant --"]
    for b in sorted(by_backend):
        lines.append(f"  {b:<8} included cost: {by_backend[b]:6d} B")
    verdict = (f"OK, {budget - total} B left" if total <= budget
               else f"OVERFLOW by {total - budget} B")
    lines.append(f"  TOTAL {total} B  vs pool {budget} B  -> {verdict}")
    lines.append("  (planted frames + sprite growth COMPETE for this one "
                 "pool; +8 KB bank-3 ROML needs the free-bank packer)")
    if total > budget:
        ranked = sorted((r for r in rows
                         if r.get('include') and r.get('cost_bytes')),
                        key=lambda r: -r['cost_bytes'])
        lines.append("  cut candidates (cost desc): "
                     + ", ".join(f"{r['id']}={r['cost_bytes']}B"
                                 for r in ranked[:8]))
    return problems, lines, total


def build_catalog(game=None, recon=None):
    """Mine + merge overrides -> (rows, applied).  Importable so the curation
    GUI (tools/curation/curate.py) reads exactly what the emitter would write."""
    if recon is None:
        recon = anim_object_recon.mine_rooms()
    rows = object_rows(recon)
    rows += planted_rows(recon, game=game)
    rows += sprite_rows(game=game)
    rows, applied = apply_overrides(rows, game=game)
    rows = recompute_object_images(rows, recon)
    rows = apply_frame_keeps(rows, game=game)
    rows.sort(key=lambda r: (r.get('room', 999), r['id']))
    return rows, applied


DISPLAY_FIELDS = ('rooms', 'who')     # curate.py's list annotations, not data


def write_catalog(path, rows, total, stack=None):
    """The one writer of animation_catalog.json (this emitter and curate.py's
    save both call it), so either produces the same file from the same
    decisions.  No budget in the file: it is the last build's free pool, a
    report figure (this tool's accountant, the GUI's meter) that nothing in the
    build reads, and storing it made the catalog depend on the previous build
    (plan_vanilla_and_recipes.md M4)."""
    out = {
        '_comment': ("GENERATED by tools/curation/gen_animation_catalog.py (and by "
                     "tools/curation/curate.py on save, through the same writer) — do "
                     "not hand-edit; put hand fixes in "
                     "data/<game>/animation_overrides.json (deep-merged by row "
                     "id, survives re-mines)."),
        # The recipe stack these decisions came from; build_crt refuses a
        # catalog whose stack differs from the build's (GamePaths.recipe_stack).
        '_stack': stack,
        'included_cost_bytes': total,
        'rows': [{k: v for k, v in r.items() if k not in DISPLAY_FIELDS}
                 for r in rows],
    }
    with open(path, 'w') as f:
        json.dump(out, f, indent=1)
        f.write('\n')


def main():
    ap = argparse.ArgumentParser()
    add_game_arg(ap)
    ap.add_argument('--budget-bytes', type=int, default=DEFAULT_BUDGET)
    ap.add_argument('--out', default=None)
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()
    gp = GamePaths(args.game)
    if args.out is None:
        args.out = str(gp.animation_catalog)

    rows, applied = build_catalog(game=args.game)

    problems, lines, total = account(rows, args.budget_bytes)

    n_inc = sum(1 for r in rows if r.get('include'))
    print(f"catalog: {len(rows)} rows "
          f"({sum(1 for r in rows if r.get('backend') == 'object')} object, "
          f"{sum(1 for r in rows if r.get('backend') == 'planted')} planted, "
          f"{sum(1 for r in rows if r.get('backend') == 'sprite')} sprite); "
          f"{n_inc} included; {len(applied)} overrides applied")
    for r in rows:
        for key, tag in (('stale', 'STALE'), ('needs_review', 'REVIEW')):
            if r.get(key):
                print(f"  {tag}: {r['id']}: {r[key]}")
    gaps = [(r['id'], r['gaps']) for r in rows if r.get('gaps')]
    if gaps:
        print("  bake gaps: " + "; ".join(f"{i} objs {g}" for i, g in gaps))
    print("\n".join(lines))
    for p in problems:
        print(p)

    if not args.dry_run:
        write_catalog(args.out, rows, total, gp.recipe_stack())
        print(f"wrote {os.path.relpath(args.out, _ROOT)}")
    if problems:
        sys.exit(1)


if __name__ == '__main__':
    main()
