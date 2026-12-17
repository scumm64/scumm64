# Plan: stops that hold, and walks to where an actor already stands

Status: PARKED 2026-11-19; nothing implemented. Nothing player-visible is
broken: the MI2 SC_048 data workaround (turn-then-stop, verified in VICE)
covers the only known breakage, the Phatt arrest, and stays until M3. The
MI1 finale's recorded extra punches may be the player's timing (a slow root
beer gets punched in vanilla too). Revisit if another stop-then-animate site
misbehaves (46 in MI2). Engine side of the two divergences described at the
top of `docs/known_limitations.md`.

## 1. The two divergences

**A. Zero-length walks.**  ScummVM's `Actor::startWalkActor`
(actor.cpp ~850-916) returns without touching `_moving` when the actor
already stands on the box-adjusted target.  It only turns the actor toward
`dir`, and it keeps any walk already in progress.  SCUMM64's `_walk_start_impl`
(`src/gfx/walkbox_asm.s`, `@activate`) always activates a walk, so for a
pass the actor is "moving":
- `getActorMoving` returns 1.
- `WaitForActor` waits.
- Scripts that watch for movement fire.  MI1's finale guard SC_122 at Stan's
  (room 59) is one: it says "if the ego moves, LeChuck punches him".

**B. Stop-walk.**  `animateCostume(a, 252..255)` is ScummVM's chore 2:
`startAnimActor(stand)` plus `stopActorMoving()`, and only if the actor is
in the current room (v3-6).  SCUMM64 posts the actor to the one-byte
`VM_STOP_WALK_ACTOR` mailbox (`src/vm/vm_rom.c`, OP_ANIMCOSTUME), and three
things differ from ScummVM:
1. Every `animateCostume` writes the mailbox, and any one that is not a
   stop clears it again.  So stop-then-turn in one tick loses the stop
   (MI2 SC_048, the Phatt arrest).
2. Anims 252-254 are not stops at all.
3. A stopped NPC keeps its `VM_NPCn_WALK_ACTIVE`, so `WaitForActor` on it
   stays blocked until its next walk (`src/game/npc_walk.s`
   `_npc_walk_update`).  This came from the March cook-patrol work (MI1
   room 28), the same change that added cutscene script freezing.  The
   freeze may be what really fixed the cook.  In ScummVM, waits on a
   stopped actor release.

## 2. What the experiments showed (MI1 cart 3, part 4 replay, 53 events)

| Build | Result |
|---|---|
| HEAD (control) | PASS 53/53. The finale takes two extra punches: Stan's, then the dock, then the alley. |
| B only (stop holds) | FAIL x3 in room 59: the click on LeChuck does nothing |
| A + B | FAIL at event 28: "Pick up root beer" never takes effect |
| A only (ego zero-length walk skipped) | **PASS 53/53**.  The dock punch is gone: Stan's, then the alley, then the ending |

Also with B only, the cart-1 part-1 chain failed at event 432 (map, room
85 → room 33), and the control passed 673/673.  The cart-2 maze failure
(event ~481) is there in the control too, so it is not related.

A research pass over the sentence chain (2026-11-19) found no code that
runs a sentence when a walk ends.  SC_002's `WAIT_ACTOR` is a level test
(`vm_msg_tick.s` sets `VM_WALK_ACTIVE = _walking | queued walk`, and
`vm_tick_phase1.s check_flag_wait` releases on 0).  So a skipped walk
releases at once, and A only passing agrees.  The A + B pickup failure
therefore comes from B, probably from a stop that stays pending; it is not
diagnosed yet.

## 3. Milestones

**M0: zero-length walk = no walk (A), ego and NPCs.**
1. Ego: the `@activate` check (compare `saved_actor_x/y` with
   `WS_FINAL_X/Y`, set `WS_ACTIVE = 0`, return).  Done as an experiment;
   the part 4 replay passes with it.
2. Keep a walk already in progress, as ScummVM does: skip only when the
   walker is not active.
3. NPCs: `walk_start_ws` @npc sets `NPC_WALKING = 1` and
   `VM_NPCn_WALK_ACTIVE = 1` regardless of the walker (npc_walk.s ~489-494).
   It should read `WS_ACTIVE` after `rom_walk_start`, as the ego branch
   does.
4. Turn to the destination direction is not modelled.  The walkobj drain
   carries no `dir`.  Note it; it is not needed for the bugs.
5. Verify with replays, each from its own scratch tree and with a control
   cart for every failure: MI1 carts 1-3, MI2 take 3 (gated), Loom.
6. Check the finale by hand: does the alley punch that is left also
   happen in vanilla?  In play, the root beer works on the first use
   at Stan's.  If the alley punch is SCUMM64-only, find its trigger before M1.

**M1: diagnose B's regressions with M0 in place.**  Build A + B and read
these at each stall:
- `$CFE7` (`VM_PENDING_SENTENCE`)
- `$CFA5` (cutscene counter)
- `$19C1` (`SENTENCE_START_CMD`)
- Var[32] (the input script)
- `VM_STOP_WALK_ACTOR`
- the NPC walk-active bytes

Stalls to read:
- cart 3, part 4 "Pick up root beer"
- cart 1, event 432 (room 33, before the map)

Find out exactly which wait or gate a stop that stays pending blocks.

**M2: stops as ScummVM does them (B).**
1. Only anims 252-255 post a stop.  No other animate touches it.
2. Per-actor requests: a 16-bit mask, one bit per actor 1-15, in place of
   the single byte.  Two stops in one tick both land.  It needs a free
   byte; check with `check_mem_collisions.py`.
3. Applying a stop clears the actor's walking state and its
   `VM_NPCn_WALK_ACTIVE`, so waits release.  This drops the "keep it
   blocked" rule.
4. Gate the stop on the actor being in the current room (ScummVM v3-6).
5. Test MI1 room 28's cook patrol; part 1's chain covers the kitchen.  If
   it breaks, the cutscene freeze is not enough, and the cook needs its
   own look.
6. Cost: Bank 17 (OP_ANIMCOSTUME) plus MAIN (`_npc_walk_update`).  Measure
   with `code_cost.py`.

**M3: retire the workaround.**  Remove the SC_048 entry from
`data/mi2-dos/patches.json`.  Test the Phatt arrest from the backed-up
travel save made before Phatt (a local `.d64`, not in the repo).  No replay of
the island is needed.

**M4: recordings.**  If the finale changes, re-record MI1 part 4
(about a minute of play).  Re-run every chain, then
update `known_limitations.md` (remove the entry) and this plan's status.

## 4. Rules for the work

- Every engine change gets control carts (the same scratch copy with the
  change reverted), and replays run from the build's own tree.  A failure
  only counts against the change if the control passes.
- A and B land in that order.  B without A is what broke the finale.
- Test runs are visible when someone wants to watch, headless
  (`-console`) otherwise.
