#!/usr/bin/env python3
"""
Suggest composite LAYERS for a
curated sprite frame.

SCUMM costumes are 16 persistent limbs; an anim only touches the limbs it names,
so a body-only pose leaves a previously-set head limb standing and the sprite
path — which decodes one anim in isolation — renders the body headless (§1.1).
The fix is to composite the head anim as a layer ("body+head:step").  This module
decides WHICH anim to offer as that layer, defaulting the GUI's per-anim layer
control (Slice C) so the curator rarely types a layer id by hand.

Design (§2.1): "prefer deriving over declaring", and "a wrong auto-composite is
worse than none, so when the walk is ambiguous, suggest nothing and say why."
So the suggestion is CONSERVATIVE — it only fires when the costume's own limb
structure makes the answer unambiguous:

  * the curated anim must be a BODY pose (it activates the costume's main/body
    limb) that is MISSING a limb some other same-facing anim provides;
  * that missing limb must be served by a PURE OVERLAY anim (one that activates
    the missing limb WITHOUT the body limb — a genuine head/prop the game sets
    once and leaves standing), and all such overlay anims must render the SAME
    cell (identical pose ⇒ not really a choice).

Anything else — a missing limb with no clean overlay (CO_014's limb 1, which
only ever appears fused to the body), or two overlays that render differently
(a real branch the static walk can't resolve) — yields NO suggestion, with a
`reason` the GUI can show.

The room-script IR (costume_placements) is used only as corroborating EVIDENCE
(does an actor wearing this costume actually run both a headless body pose and
the overlay?), never to override the intrinsic verdict, because the animate()
argument→costume-anim mapping is not 1:1 and a mis-derivation would be exactly
the "wrong auto-composite" the plan warns against.

CLI:
    python3 tools/curation/layer_suggest.py --costume CO_033
    python3 tools/curation/layer_suggest.py --costume CO_033 --anim 8
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import sys
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import render_costume as rc                                    # noqa: E402
import anim_frames as af                                      # noqa: E402
from game_paths import add_game_arg                           # noqa: E402


def active_limbs(c, anim):
    """The limbs anim activates (drawable), as a sorted list."""
    limbs = rc.decode_anim(c, anim)
    return [i for i, l in enumerate(limbs)
            if l.active and l.curpos != 0xFFFF]


def _limb_height(c, anim, limb):
    """Rendered height of one limb of an anim, 0 if it draws nothing.  Used to
    find the costume's main/body limb (the tallest)."""
    limbs = rc.decode_anim(c, anim)
    for i, l in enumerate(limbs):
        if i != limb:
            l.active = False
    fig = rc._composite_limbs(c, limbs, False)
    if fig is None:
        return 0
    minr, maxr, _, _ = rc._content_bbox(fig)
    return 0 if maxr < 0 else (maxr - minr + 1)


def body_limb(c):
    """The costume's main/body limb: the one with the greatest rendered height
    across all anims.  The head/props are short overlays; the torso-through-legs
    limb is tall, so height picks it out without naming a game-specific index."""
    best, best_h = None, -1
    for a in range(c.num_anim):
        for L in active_limbs(c, a):
            h = _limb_height(c, a, L)
            if h > best_h:
                best_h, best = h, L
    return best


def _overlay_cell(c, anim, mc0, mc1, spr, scale):
    """The packed 128 B cell an overlay anim renders to (step 0), for comparing
    whether two candidate overlays are the SAME pose."""
    return af.render_fid_frame(c, f'{anim}:0', mc0, mc1, spr, scale)


def suggest_layers(costume, anim, game=None, mc0=rc.SHARED_MC0, mc1=rc.SHARED_MC1, spr=None):
    """Suggest a composite layer set for one (costume, anim), or none.

    Returns a dict:
      costume, anim, dir      : ints
      active                  : limbs `anim` activates
      missing                 : limbs some same-facing anim has that `anim` lacks
      layers                  : [anim, *overlay_anims]  OR  None (no suggestion)
      fid                     : the "a+b:step" id form of `layers` (step 0) or None
      reason                  : human string (why suggested / why not)
      choices                 : candidate overlay anims when the pick is
                                ambiguous (the curator chooses), else []
      evidence                : IR corroboration string ('' if none)
    """
    path = af.find_costume(costume, game)
    if path is None:
        raise FileNotFoundError(f'costume {costume!r} not found')
    path = str(path)
    c = rc.load_costume(path)
    co = af.costume_number(path)
    d = anim % 4
    out = {'costume': co, 'anim': anim, 'dir': d, 'active': active_limbs(c, anim),
           'missing': [], 'layers': None, 'fid': None, 'reason': '', 'evidence': '',
           'choices': []}

    la = set(out['active'])
    if not la:
        out['reason'] = 'anim draws nothing'
        return out
    bl = body_limb(c)
    if bl not in la:
        out['reason'] = f'not a body pose (limb {bl} absent); overlays persist ' \
                        f'onto BODY poses, nothing to complete here'
        return out

    # Union of limbs across this facing = the fullest figure the game shows at
    # this direction.  Missing = what `anim` omits that some sibling provides.
    same_dir = [a for a in range(c.num_anim) if a % 4 == d]
    full = set()
    for a in same_dir:
        full |= set(active_limbs(c, a))
    missing = sorted(full - la)
    out['missing'] = missing
    if not missing:
        out['reason'] = 'anim already activates every limb seen at this facing'
        return out

    if spr is None:
        try:
            spr = rc.pick_actor_sprite_color(path, mc0, mc1)
        except Exception:
            spr = 10
    try:
        scale = rc.costume_cell_scale(path)
    except Exception:
        scale = 1.0

    # For each missing limb, the PURE overlay anims (no body limb) at this facing
    # that provide it, deduplicated by rendered cell (identical pose == 1 choice).
    chosen = []
    for L in missing:
        cands = [a for a in same_dir
                 if a != anim and L in active_limbs(c, a)
                 and bl not in active_limbs(c, a)]
        by_cell = {}
        for a in cands:
            cell = _overlay_cell(c, a, mc0, mc1, spr, scale)
            if cell is None:
                continue
            by_cell.setdefault(cell, a)          # lowest anim per distinct cell
        if not by_cell:
            out['reason'] = (f'limb {L} has no clean overlay anim at facing {d} '
                             f'(it only appears fused to the body) — cannot '
                             f'complete without guessing')
            return out
        if len(by_cell) > 1:
            amb = sorted(by_cell.values())
            out['reason'] = (f'limb {L} has {len(by_cell)} distinct overlay poses '
                             f'(anims {amb}) at facing {d} — ambiguous, the static '
                             f'walk cannot pick one')
            out['choices'] = amb         # the curator picks one (GUI layer menu)
            return out
        chosen.append(next(iter(by_cell.values())))

    overlays = sorted(set(chosen))
    out['layers'] = [anim] + overlays
    out['fid'] = '+'.join(str(x) for x in out['layers']) + ':0'
    out['reason'] = (f'body pose missing limb(s) {missing}; composite overlay '
                     f'anim(s) {overlays} (facing {d})')
    out['evidence'] = _ir_evidence(co, anim, overlays, game)
    return out


def _ir_evidence(costume, anim, overlays, game=None):
    """Corroborate (never override) with the room-script IR: does an actor
    wearing this costume actually get animated in a room, i.e. is this a live
    persistence case?  Returns a short string, '' if the IR is silent."""
    try:
        import costume_placements as cp
        pls = cp.for_costume(costume, game)
    except Exception:
        return ''
    rooms = sorted({p['room'] for p in pls if p.get('room') is not None})
    if not rooms:
        return ''
    return f"worn by actor(s) in room(s) {rooms}"


def suggest_all(costume, game=None):
    """Every anim of a costume with a suggestion (or a reason it has none)."""
    path = af.find_costume(costume, game)
    if path is None:
        raise FileNotFoundError(f'costume {costume!r} not found')
    c = rc.load_costume(str(path))
    return [suggest_layers(costume, a, game) for a in range(c.num_anim)
            if active_limbs(c, a)]


def test_suggest_layers(game=None):
    """Slice B acceptance gate (plan_sprite_limb_fidelity §3):

      * a real headless body pose suggests its matching-facing head overlay
        (CO_033 anims 8..15 -> body + head-only anim, body-less, same dir);
      * a costume where the missing limb is fused to the body (CO_014 anim 10)
        or has >1 distinct overlay pose (CO_014 anim 26) suggests NOTHING.

    Returns a list of failure strings ([] == pass)."""
    fails = []

    for anim in range(8, 16):                # CO_033 headless body poses
        s = suggest_layers(33, anim, game)
        if s['layers'] is None:
            fails.append(f'CO_033 anim {anim}: expected a head-layer suggestion, '
                         f'got none ({s["reason"]})')
            continue
        overlays = s['layers'][1:]
        c = rc.load_costume(str(af.find_costume(33, game)))
        bl = body_limb(c)
        for o in overlays:
            oa = active_limbs(c, o)
            if o % 4 != anim % 4:
                fails.append(f'CO_033 anim {anim}: overlay {o} wrong facing')
            if bl in oa:
                fails.append(f'CO_033 anim {anim}: overlay {o} is not body-less')

    for anim, why in ((10, 'fused'), (26, 'ambiguous')):   # CO_014 no-suggest
        s = suggest_layers(14, anim, game)
        if s['layers'] is not None:
            fails.append(f'CO_014 anim {anim}: expected NO suggestion ({why}), '
                         f'got {s["fid"]}')
    return fails


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    add_game_arg(ap)
    ap.add_argument('--costume', required=True, help='CO_033, 33, or a .dmp path')
    ap.add_argument('--anim', type=int, default=None,
                    help='one anim; omit to scan the whole costume')
    args = ap.parse_args()
    if args.anim is not None:
        s = suggest_layers(args.costume, args.anim, game=args.game)
        tag = f"-> {s['fid']}" if s['fid'] else '-> (none)'
        print(f"CO_{s['costume']:03d} anim {s['anim']} (dir {s['dir']}) "
              f"active={s['active']} missing={s['missing']} {tag}")
        print(f"   {s['reason']}")
        if s['evidence']:
            print(f"   evidence: {s['evidence']}")
        return 0
    for s in suggest_all(args.costume, game=args.game):
        tag = s['fid'] if s['fid'] else '(none)'
        print(f"  anim {s['anim']:2d} (dir {s['dir']}) active={s['active']} "
              f"missing={s['missing']:} -> {tag}")
        if not s['fid']:
            print(f"       {s['reason']}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
