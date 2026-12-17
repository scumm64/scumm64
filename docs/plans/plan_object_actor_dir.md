# Plan: objects' actor direction (facing at walk-to-object and room entry)

Status: **planned, not started** (parked; scoped 2026-12-03). Note: the
unpackers already emit `<actor_dir>`; `convert_room.py` and `build_room.py`
do not read it yet.

## The divergence

In MI1 EGA, walking to the dock room's poster always ends with Guybrush facing
N, whichever way he came from. In SCUMM64 he keeps the heading of his last walk
step (sometimes S). Leaving the Scumm Bar and coming back to the dock room
puts him facing S in the original; SCUMM64 leaves him facing W (his last
heading).

## What SCUMM does (ScummVM)

Every object header carries an **actor direction**. v3/v4 store it in the low
3 bits of the OBHD height byte (`h_ad & 7`, `object.cpp` ~1046/1063); v5 has
`cdhd->v5.actordir`. `getObjectXYPos(obj, x, y, dir)` returns it as
`oldDirToNewDir(actordir & 3)`, where 0 = W (270), 1 = E (90), 2 = S (180) and
3 = N (0) (`util.cpp` `oldDirToNewDir`).

It is used in two places:

1. **`walkActorToObject`** (`script_v5.cpp` `o5_walkActorToObject`):
   `startWalkActor(x, y, dir)`. The walk's `_walkdata.destdir` is that
   direction, and on arrival the actor does `turnToDirection(destdir)`
   (`actor.cpp` ~1267 / ~1313). A plain `walkActorTo` passes -1 and keeps the
   walk's own heading.
2. **`loadRoomWithEgo`**, v4 path (`o5_loadRoomWithEgo`): the ego is put at the
   door object's walk point, and `if (a->getFacing() == oldDir)
   a->setDirection(dir + 180)`. So he faces away from the door unless the
   entry script already turned him. The optional walk that follows
   (`x != -1`) is `startWalkActor(x, y, -1)` and keeps its own heading.

`putActorAtObject` does NOT set a direction.

### MI1 data

The v4 unpacker already writes it: `OBHD.xml` `<actor_dir>`
(`tools/unpack/unpack_v4.py` `obj()`). Whole game: 564 objects with 0 (W), 99 with 1
(E), 82 with 2 (S), 193 with 3 (N).

- Room 33, the dock: poster 438 has `actor_dir` 3 (N), and the bar door 437
  has 3, so entering from the bar gives 3 + 180 = S. Both match the
  reported behaviour.
- Room 28, the bar: door 323 has 1 (E), door 322 has 0 (W).

## Where SCUMM64 loses it

- `tools/convert/convert_room.py` (~line 410) reads `walk_x`/`walk_y` from `OBHD.xml`
  into `objects.json`, but not `actor_dir`.
- `tools/build/build_room.py`: the 11-byte object record (`RoomObject.to_bytes`,
  `<HHBHBHB`) has no field for it. The height byte has free low bits in
  SCUMM, but it has many engine readers, so do not repurpose it.
- Engine: the walk-to-object path (`VM_PENDING_WALKOBJ` → `main_loop.s`
  `walkobj` / `_resolve_getdist_pos` → `$0235` dest; the sync variant in
  `drain_putact.s`) carries a destination and no direction. Arrival has no
  turn. Room entry (`game_change_room.s`, `VM_PENDING_EGO_OBJ`) places the
  ego at the door's walk point and never sets a facing from the object.
  Per-actor direction commands already exist: `ACTOR_FACING` at `$FA40`
  (16 bytes, $FF = none, MAIN applies and clears).

## Steps

### M1: carry the direction into the bundle (data only)

- `convert_room.py`: add `"actor_dir": int(<actor_dir>) & 3` to each object
  in `objects.json`. v5 (MI2) and v3 (Loom, Zak, Indy3) need the same from
  their unpackers' headers. Check `unpack_v5.py`, `unpack_v3.py` and
  `unpack_v3towns.py`, which all mention `actor_dir`.
- `build_room.py`: a per-room **direction table**, 2 bits per room-object
  index, packed 4 per byte, `ceil(n/4)` bytes. Locate it like the parent-gate
  table, derivable from a header count or offset so no record grows. Bump the
  bundle version and keep the reader tolerant of an absent table (all W,
  matching the old behaviour, or "no turn").
- Cost estimate: 1–20 B a room, a few hundred bytes per cart. Run
  `check_mem_collisions.py` and watch the 5120-byte bundle limit
  (`build_room.py`) for the fullest rooms.

### M2: turn on arrival after walkActorToObject

- When a walk-to-object is drained (`main_loop.s walkobj`, `drain_putact.s`
  sync path), look up the object's direction in the current room's table by
  its room-object index (`_resolve_getdist_pos` already finds the object) and
  store it as the actor's **pending destination direction**. Any new walk or
  put for that actor clears it (ScummVM: `startWalkActor(..., -1)`
  overwrites `destdir`).
- When that actor's walk completes (the same place the walk-stop and
  zero-length-walk logic lives; see `docs/plans/plan_stop_walk_zero_walk.md`: an
  engine change there broke MI1's finale and cart 1 and was
  reverted, so tread carefully), post it as an `ACTOR_FACING` command and
  clear the pending byte.
- Zero-length walk (already at the walk point): ScummVM still turns. SCUMM64
  must too, which is exactly the poster case when the player is already
  standing there.
- RAM: one byte per actor that can walk to an object. Start with 16 (actors
  0–15), or ego-only if no 16-byte home is found. Page $CF is full, so look in
  HIRAM, or alias a cleared-at-room-change table such as ACTOR_CHORE's
  neighbours, and run the collision checker.
- Code placement: MAIN is tight for MI2 (record the free bytes at the time).
  Prefer a ROM-bank lookup (Bank 18 room/bundle helpers) with a small MAIN
  hook. HICODE only if never entered from ROM or IRQ (see `c64_4000.cfg`
  HITAIL rules).

### M3: facing on loadRoomWithEgo (v4 rule)

- After `game_change_room.s` puts the ego at the door object's walk point,
  if the entry script did not turn him (compare the facing before and after,
  like ScummVM's `oldDir`), set the facing to door direction + 180.
- v5 does this inside `startScene` (`room.cpp`): check whether MI2's path
  needs the same and gate it per dialect if the versions differ.

### M4: verification

- VICE: dock poster from both sides and while standing on the walk point;
  bar → dock (expect S); a door whose direction is E/W (bar 322/323).
- Replays: MI1 carts 1–3, Loom, MI2, Zak. A changed facing can move later
  positions and timings, so divergences are expected and must each be
  explained, not re-recorded blindly.
- Add a known_limitations entry if anything is deliberately left out (e.g.
  NPC arrival facing if M2 ships ego-only).

## Engine/game separation

Nothing here names an MI1 room or object. The direction is per-object data
from the original files, and the rules are ScummVM's for v4/v5. If v3 differs,
gate it on a `dialect` flag in `game.json`, not on a game id.
