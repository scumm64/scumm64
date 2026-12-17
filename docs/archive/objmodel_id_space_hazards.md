# Object-id space hazards left by the whole-game compact map

Status: **done**; the rule is enforced by the converter and the object-def
generator. Kept as the description of the rule, because the rule is not
obvious and is costly to re-derive.

The object-model migration (engine and converter halves) gave every *stateful* SCUMM object a compact SCUMM64 id in
`[20, MAX_OBJECTS)` and left everything else either identity (scumm id >=
MAX_OBJECTS) or pooled (`POOL_BASE + scumm`, POOL_BASE = 40000). Three id
spaces, one game. That is fine for objects a script names by literal — the
converter rewrites the literal — but SCUMM also does **arithmetic on object
ids**, and arithmetic does not survive an arbitrary renumbering.

## The invariant

> Every object-id WALK must map **affinely**: all its ids shifted by the same
> constant, so `Local[0]++` still lands on the next frame.

A walk is the canonical SCUMM frame-animation idiom — step a variable across a
stack of same-rectangle frame objects and `drawObject` it:

```
Local[0] = 151; drawObject(Local[0]); breakHere(); Local[0]++;
unless (Local[0] > 156) goto ...
```

Identity (`k = 0`) and pool (`k = +40000`) are both affine. The compact space
is not — it renumbers arbitrarily. So **no id inside a walked run may be
compacted**, and a run may not straddle `MAX_OBJECTS` (identity above, pool
below is two different `k`).

## How it is enforced

Two halves that must stay in step, and both say so in their comments:

- **`tools/convert/gen_object_defs_wholegame.py`** detects every walk in the game from
  its descumm scan and evicts each walked id from the compact space, so the run
  falls entirely into identity or entirely into the pool. A run that straddles
  `MAX_OBJECTS` is a hard error, not a silently dead animation. It also now
  preserves **every** existing compact assignment (not just the boot-inventory
  ones below 58) — `next_free()` walks upward, so without that an eviction
  would slide every later id down into the hole and renumber ~100 objects,
  invalidating all bytecode, the global scripts and every savegame. With both
  changes a regen is **idempotent** against the committed file, which is what
  makes it safe to re-run when the game is processed from scratch.
- **`tools/convert/scumm2mi64/ls.py`** (`objid_cursor_vars` and friends) remaps the
  literals that seed and bound such a walk. Two of its defaults are wrong for a
  cursor and are overridden: a plain `move var, literal` is normally not
  remapped at all, and a comparison RHS normally suppresses POOL remaps.

Both sides bound the literals to the cursor's **live range**, because SCUMM
reuses `Local[0]` and `Var[100]` as scratch counters — room 11's LS_205 walks
frames 133..137 with `Local[0]` and then runs a plain `Local[0] = 15`
countdown with the same local. A seed that reaches a `setState`/`drawObject`
use before being reassigned anchors the walk; any other literal within
`_WALK_MAX_SPAN` / `OBJID_WALK_SPAN` (**40**) of an anchor belongs to it. The
anchor is also what catches room 30, whose bounds are
`if (Var[224] > 407) Var[224] = 404` — **forward** branches, so a loop-body
test misses them.

The span used to be 32. The Scumm Bar tears its pirate tableau down
with `Local[0] = 335 ... unless (Local[0] > 369)` — a span of **34**, which 32
rejected as "not a frame family". Scumm 368 (`pirate`) was then free to take
compact id 115, so `setState(368,1)` (a literal, remapped to 115) and the
teardown loop (a cursor, left at raw 368) wrote two different id spaces, and
one pirate was left standing in the deserted bar. 40 catches that walk and
nothing else game-wide — 48 and 64 add no further walks. Both constants must
move together.

Note that a *dispatch* is not a walk: `SC_164` takes the object id as a script
argument and compares it against 295/296 with no arithmetic. Each literal is
remapped independently and needs no affinity. The live-range rule distinguishes
the two (a dispatch has no literal seed).

## What this fixed

| where | was |
|---|---|
| room 30 safe handle | `> 407` remapped to `> 124`, cursor pinned at 404 — the combination puzzle was a stopper |
| room 12 / SC_091 monkey head | frames 145-156 split across compact and pool; mouth animation dead in both the wide shot and the close-up |
| room 11 vista, room 15 fork | frame walks seeded/bounded with raw ids against pooled objects |
| room 1 EN/EX | `Var[100] = 19..23` walk: the seed remapped to compact 60 and the bound did not, so the loop ran once on the wrong object |
| rooms 4 / 14 | **walkbox** numbers `19`/`21` were being remapped as object ids (19 -> 60) |
| SC_130 | a coordinate `19` in `startScript(131,[...,179,19])` remapped to 60 |

Rooms 1/4/11/12/14/15 were not on cart 1 when these were found, so only room
30 and SC_130 were verified in play at the time.

## The other half: the family-clear table

`build_family_table()` (src/build_crt.py) bakes ScummVM's same-rectangle
equivalence classes for `o5_drawObject`. It used to bake **raw SCUMM ids**
while `drawobj_family_clear` (gfx/conv_drawfamily.s) matches them against the
**runtime** id in the SETSTATE comm bytes. So in every room the compact map
touched, drawing a remapped family member matched no family, its siblings were
never reset to state 0, and `if (getState(f)==0) drawObject(f)` latched after
one pass — the exact freeze the family table exists to fix, still live in
seven rooms. Now remapped through `objimg_runtime_id_map()`.

This *enables* clears that previously never fired, in rooms 12, 15, 28, 37, 53,
81 and 89. Rooms 28/37/53/81 were eyeballed after the change and render
normally. One thing to know if something odd turns up there: the grouping is by
exact `(x, y, width, height)`, so objects with a degenerate `0x0` hotspot —
room 53's foyer has thirteen — all land in one "family". No script drawObjects
any of them today (checked against every literal drawObject target in the
game), and ScummVM's own loop would group them the same way, so this is
faithful rather than safe-by-design.

## Computed ids: `drawObject(base + expr)`

The cursor rule above only sees a walk seeded by a *plain literal*
(`Local[0] = 151`). SCUMM also computes frame ids inside an expression, where
no literal remap can reach the base:

    Local[4] = 204 + Local[0]*14 + Local[1];  drawObject(Local[4])   ; room 15 LS_202
    Local[0] = 123 + getRandomNr(2);           drawObject(Local[0])   ; room 11 LS_203

Both shipped the raw SCUMM base. A raw id below `MAX_OBJECTS` is a **compact
slot**, so room 15's waterfall stamped state 1 on whatever owned compact
204..244 on every visit — the ghost-ship hatch and deck doors (205/207: open
before the ego ever boarded), cinnamon sticks, root beer, pieces of eight,
LeChuck, the Sword Master map pin — and room 11 stamped a banana, LeChuck and
a sign. Room 15's family is not affine in SCUMM64 either (204..235 pool,
236..245 identity, 241 compact 93), so remapping the base could not work.

`ls.py` (`objid_expr_xlate`) now translates the computed SCUMM id at the use
site, at runtime, in `CONV_SCRATCH_1`: `if (v < MAX_OBJECTS) v += POOL_BASE`,
then one equality case per reachable id whose SCUMM64 id is neither its pool nor
its identity id. Only a def that immediately feeds a `drawObject`/`setState`
qualifies (no other write, no jump landing between), and the expression's
base literal must itself be reachable — so an offset off an already-remapped
cursor (room 15's `Local[1] = Local[0] + 3`) is left alone. The reachable
range is an interval evaluation: literals, `random(N)`, and loop counters
bounded by their seed and back-edge compare (a global bound counts if the
script only assigns it constants). An unbounded operand falls back to the
base's frame family (consecutive ids sharing its room and name). Cases are
limited to the current room's objects. A range with nothing to translate
emits nothing: of the nine computed sites game-wide (rooms 11, 15, 28, 35, 59,
78, 86, SC_102) only rooms 11 and 15 needed code (+12 B, +35 B).

## Stateful runs on the hub carts (MI2)

A walk can only stay out of the compact space if nothing in it is stateful.
MI2 has runs that must be stateful, because the scripts own them: the three
library books 302..304 (rooms 21, 28, 30, 43 step through them by owner, test
`302 < id < 305` and index array 334 by `id - 302`) and room 60's ground and
holes 667..674 (ordered, stepped, and `hole + 1` read). Three mechanisms keep
those consistent; all are data in `patches.json` and are inert for games that
do not declare them (MI1 and Loom convert byte-identically).

- **`stateful_pins.id_runs`** — `gen_object_defs_wholegame._plan_runs` gives
  each run one consecutive block of compact ids before anything else is
  placed. The hub carts are full (Phatt uses all 209 ids), so a run takes the
  block that displaces the fewest objects, and those move into the ids the run
  gave up. SCUMM ids in range (compact_identity) never move. The books became
  113..115 (306 and 324 moved to 109/110); room 60's run 180..187 on Booty.
- **`object_literals`** — rewrites the run's literals in every non-object
  position of that room's local scripts (seeds, bounds, `id - base`). It skips
  the object operands themselves (`obj`, `obj_a`, `obj_b`): their handlers
  remap the raw id, and rewriting it first remapped it twice (room 60's
  `getState(669)` became 669 -> 167 -> 16167, a tombstone in room 16). An entry
  `{"lit": 305, "as": 302, "plus": 3}` maps a run's end bound that is not an
  object worth an id to `id(302) + 3`.
- **getActorX taint by reach** (`ls.py` `_xtaint_reach_of`) — an x-coordinate
  taint now only applies where a getActorX result can reach unredefined, so a
  reused local no longer halves an object loop much later in the script
  (MI2 `SC_048`: `!= 76` had become `!= 38`).

The audit that found these is a live-range scan of every script with the
dialect reader (ordered compares, steps and arithmetic on object-holding
variables), checked against each cart's id map. Re-run it when a cart is added:
rooms not yet on a cart have no map to check against.
