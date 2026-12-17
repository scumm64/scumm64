# Mini-plan: walk-to-actor/object for actors without a sprite slot

**Status:** planned, not started (2026-11-12). Follows the room 25 cannibal
work (the cannibals planted as a group).

## Where things stand

The main loop's walk-to-object drain (`game/main_loop.s`, walkobj) and
`walk_start_ws` (`game/npc_walk.s`) handle a walker that holds no NPC sprite slot
(a planted actor, or a third actor in a 2-slot room) like this:

| request | slotless walker | ScummVM |
|---|---|---|
| `walkActorTo` | lands at once (`apos_put`) | `startWalkActor` |
| `walkActorToActor`, dist 1..254 | lands at once, dist applied, **no box snap** | lands, adjusted into a box |
| `walkActorToActor`, dist 0 / 255 | **dropped** | lands |
| `walkActorToObject` | **dropped** | lands |

Three things in that table are wrong or fragile:

1. **The snap skip came from a misdiagnosis.**  It was added when the three
   cannibals all ended at (58,140).  The real cause was `_walkobj_apply_dist`
   keeping the dist in `tmp1`, which `apos_xy` → `apos_mask` clobbers (every
   dist became 255).  The bad dist put them at x 1, and the snap only moved
   that point into the nearest box.  With the dist fixed, the skip is
   probably unneeded.  It is also a ScummVM divergence: `startWalkActor`
   adjusts the target into a box for an actor in the room.
2. **"Has a staged dist" is used as the marker for walkActorToActor.**
   `land = !(PEEK(VM_WALKOBJ_DIST) & 0x80)` works only because the converter
   stages dist 1..254 (`ls.py`, `_emit_walk_dist`).  A walkActorToActor with
   dist 0 or 255 (SC_002's GIVE, SC_043) looks like walkActorToObject.
3. **Slotless walkActorToObject is dropped.**  Landing it was tried and made
   the cart-2 chain's banana-to-monkey gives fail
   (`part_3_getting_to_the_big_monkey` events 346/349) while a control
   build passed (game.c `walk_start_actor` comment).  The cause was never
   found.

## Steps

1. **Drop the snap exception.**  Every walker gets `rom_walk_adjust_pos`
   again (one condition in the drain).  Rebuild cart 2 and check in VICE
   that SC_103's walk back still lands on the return lineup
   ((238,140) (219,140) (208,140) game px).  If a snapped point moves off a
   spot, move the spot (actor_animations.json); don't skip the snap.
2. **Rebuild cart 2 for the VICE check:** DEBUG_RNG=1 DEBUG_STEP=1, the
   same build as the room 25 checks.
3. **Run the cart 1/2/3 replays** (the step-1 build and the room 25
   cannibal changes: slotless walkActorToActor landing, one-frame once-runs ending).
   Compare each failure against a HEAD~1 control build from its own scratch
   tree (a replay A/B needs its own tree).
4. **Land every slotless walk-to, as ScummVM does.**
   - a. Reproduce the banana regression: land slotless walkActorToObject
     and run `part_3_getting_to_the_big_monkey` to events 346/349.  Find
     which actor walks slotless there (the monkey? a third actor in room 21
     or 4?).  Find what the landing changes: a getDist reach gate measured
     against the landed position, or a script that polls the walk.
   - b. Fix that cause in the engine, not by a per-room exception.
   - c. Then remove the `land` flag: `walk_start_ws` with `ws_land` = 1 for
     every walk-to, and remove the dist-as-marker test.  dist 0/255 and
     walkActorToObject land like the rest.
   - d. Run the replays again; update `docs/known_limitations.md` if a
     divergence remains.

## Files

- `src/game/main_loop.s`: walk-to-object drain (walkobj)
- `src/game/npc_walk.s`: `walk_start_ws`
- `src/game/face_actor.s`: `_walkobj_apply_dist`
- `src/game/actor_pos.s`: `apos_put`, `apos_xy`
- `tools/convert/scumm2mi64/ls.py`: walkActorToActor / OP_WALKDIST emit
