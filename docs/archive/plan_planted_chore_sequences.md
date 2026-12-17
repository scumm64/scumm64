# Plan: planted actors as live SCUMM actors — chore sequences, talk, script gags

**Status: shipped.** M0-M7 done (see each milestone's "outcome" below): M0
VICE-checked in rooms 51 and 57; M3's troll approved in VICE; M4 with step 2
narrowed to the cannon firing, plus the sprite-slot rules and the flier's
landing ("M4 follow-up"); M7 retired kind 0 (dogs and meat on sequences).
The Fettuccini brothers' talk frames (CO_027), open at M5, were curated
later. Still open, as data work in the curation GUI rather than engine work:
the parked room-35 pirate and the rollout to the other bitmap talkers (M7
outcome).

M0 outcome: idle entries take explicit `poses` (the curated frame
ids) and the baker refuses byte-identical frames in a cycle; the troll (57) and
the room-35 citizen are one baked pose each (byte-identical to the frame that
shipped 27/28 times); the room-51 actor-11 row is DELETED — it was drawn at
room entry as a second Guybrush on the tent pole (confirmed in VICE), and a
presence gate would only have left it hanging at the arc end after the shot;
the flier returns as a sprite in M4. `tools/graphics/synthetic_objs.py [--purge]`
reports/drops orphan synthetic records and `build_crt` warns about any. Cart 1:
OG index 2580 -> 2020 B used, 117 records / ~50 KB of object blobs gone
(rooms 35, 51, 57; room 35 is on cart 3 too). The original frame picks
for these three were never persisted anywhere, so they could not be restored;
the GUI now writes and re-loads them (`idle.poses`).

Written after the room-57 troll flip exposed that a planted figure can only
ever be a looping background prop. Measured facts in this doc were taken on
that tree; the source line numbers below are from that time and have drifted.

**Goal.** A planted (bitmap) actor should behave like a SCUMM actor: it plays the
animation a script starts with `animate(actor, chore)`, it plays its talk
animation while it speaks, and it plays a one-shot gag once and holds the last
frame — all data-driven, for any v3–v5 game the engine runs. The two motivating
cases are **the troll talking (room 57)** and **the circus cannon gag (room 51,
LS_203)**.

**Non-goals.** Moving planted actors (a bitmap is baked at one spot — moving
actors stay sprites, see §6.4); per-limb runtime compositing (frames stay
pre-baked composites); `AnimSpeed`/`InitAnimNr` fidelity beyond what §8 lists.

---

## 1. What existed before this plan (and what was broken)

### 1.1 The pieces

| piece | where | does |
|---|---|---|
| RA table | `src/build_crt.py:2548` `build_render_anim_table`, bank-8 ROMH `$AA00` (512 B window) | one fixed 16-B row per (room, actor): kind 0 = var-gated guard/eat (dogs, meat), kind 1 = chore-mapped (pirate, dogs' devour, the curated idles) |
| lookup | `src/game/sprite_rom.s:1159` `ra_lookup_nth` | scans the whole table per slot per pass under SEI, stages 15 B at `$0340` |
| ambient driver | `src/game/game.c:338` `anim_tick`, `MAX_ANIMS 3`, state `anim_state` (HIRAM `$F800`) | kind 0 in C; kind 1 → `anim_chore_mapped` |
| kind-1 handler | `sprite_rom.s:1248` `anim_chore_mapped` (329 B) | a posted chore → **one held frame** `base + chore`; otherwise loops `idle` |
| ego planted | `sprite_rom.s:1480` `ego_throw_tick` (302 B), called from `update_actor` | while `ego_costume` has a kind-1 row for (room, actor 1): suppress the ego sprite, show `base + chore` |
| sprite chores | `sprite_rom.s:933` `npc_chore_tick` (312 B) | pooled sprite NPCs play curated CX frames for a posted chore |
| chore post | `src/vm/vm_rom.c:2147` (`OP_ANIMCOSTUME`, anim < 244) | writes the **single** latch `VM_ANIM_PENDING_ACTOR/CHORE` (`$1FCD/$1FCE`) |
| talk anims | `vm_rom.c:1811` | `actorOps TalkAnimNr` is a **2-byte skip**; converter (`tools/convert/scumm2mi64/ls.py:4113`, `:6579`) **bails** on a non-literal operand |
| bake | `tools/graphics/gen_actor_patches.py:301` `bake_animations` | chore → one pose (`{chore, layers}` / `{chore, anim, frame}`); idle/cycles → `frames` decimated over `layers` |
| curation | `tools/curation/curate.py:1668` `_plant_plan` / `/api/plant_bake` | always writes `chore_map: {chores: []}` + `idle: {layers: [first picked anim], frames: N}` |

The SCUMM-bar substrate (`objimg_draw_object` / `objimg_erase_object` through
`blit2_draw`) is the right render path and stays. Text-over-animation is already
solved (object cells inside the live message box are dropped), so talk frames
cannot eat speech text.

### 1.2 Defects found while planning (independent of the new feature)

**D1 — curated idles bake N identical frames.** `_plant_plan` records
`idle: {layers: [anims[0]], frames: len(poses)}`; `composite_layers` then
decimates `anims[0]`'s cycle over N frames. When that anim has a 1-step cycle
(CO_020 anim 6, CO_014 anim 6) every frame is step 0. Verified on the baked
bytes: room 57 objs 1654..1680 (the troll, 27 frames) are **byte-identical**;
room 35 actor 3 objs 1712..1739 (28) likewise; room 51 actor 11 bakes 11 frames
of a 5-step anim (6 duplicates). The curated frame picks never reach the cart,
and the "animation" is a still image.

**D1b — orphaned records.** Room 51 carries 22 synthetic records (bases 1688 and
1754) and room 35 carries 31 (1662..1692) that no `actor_animations.json` entry
references — leftovers of earlier bakes at other base ids.

Measured recovery on cart 1 if D1+D1b are cleaned (keep one record per distinct
frame, drop unreferenced): **112 objects (560 B of OG index) and ~46 KB of
object data** (room 35 ~12.4 KB, room 51 ~19.9 KB, room 57 ~15.1 KB; room 35 is
also on cart 3). For scale: a cart-1 audit at the time found ~31 KB free, and
the text-compression spike saves ~23 KB.

**D2 — room-51 phantom (likely, needs VICE).** The actor-11 kind-1 row (CO_040,
planted at (170,48) = the end of the cannon flight arc) has no presence gate, so
its idle frame 0 is default-ON at room entry and cycles forever — a flying
Guybrush in the tent before the cannon is ever fired. Actor 11 is only put in
the room by LS_203.

**D3 — the chore latch loses posts.** `$1FCD/$1FCE` hold ONE (actor, chore) and
are never cleared. Two actors animating in one tick (LS_207: `animate(3,5)`
then `animate(4,10)`) lose the first post. Re-posting the same chore cannot
restart an animation (SCUMM `startAnimActor` always restarts). And because the
latch persists across rooms, a kind-0 `trigger_chore` can re-fire on re-entry
if the posting actor has not animated since (the ego rarely does).

**D4 — talk animation is not modelled.** `TalkAnimNr` is skipped; nothing posts
talk chores; the converter drops `TalkAnimNr(Local[5],Local[6])` in SC_046 (the
shared setup of the roaming costume-18 NPCs).

**D5 — one frame per chore.** kind 1 cannot play a multi-frame chore. The only
multi-frame triggered playback is kind 0's single `trigger_chore` → eat cycle.

**D6 — the GUI cannot express chores.** It has no chore list, no per-chore frame
picks, and re-baking reallocates the id block.

D1/D1b/D2 are cheap and worth doing first regardless (M0).

---

## 2. Reference semantics (ScummVM, v3–v5)

Everything below is what SCUMM64 should approximate; cite these when in doubt.

- **`animate(a, N)`** (`Actor::animateActor`): N 244..255 are direction/stop
  commands (SCUMM64 already handles them); **N < 244 → `startAnimActor(N)`**. The
  costume anim actually played is `N*4 + oldDir(facing)`
  (`ClassicCostumeLoader::costumeDecodeData`, costume.cpp:1023).
- **`startAnimActor(f)`** (actor.cpp:2692): no-op unless the actor
  `isInCurrentRoom()` and has a costume; otherwise **restarts** the anim
  (`animCounter = 0`, decode from the start) and sets `_frame = f`. Chore
  numbers `CHORE_REDIRECT_*` map to init/walk/stand/talk frames.
- **Limb persistence.** `costumeDecodeData` only touches the limbs whose bit is
  set in the anim's mask; every other limb keeps its current cel. A talk anim
  typically activates ONLY the head limb (CO_020 anim 18: 1 limb; CO_027
  anims 16-19: 2), so a talking frame = previous body + talking head.
- **Loop vs play-once comes from the costume.** Per limb, `extra & 0x80` marks
  the anim as play-once: `increaseAnim` stops at `end` and holds; otherwise it
  wraps to `start` (costume.cpp:1072, 1158-1165). `tools/graphics/render_costume.py`
  already decodes it (bit 15 of `LimbState.curpos`).
- **Pacing.** `animateCostume` advances once per engine pass (when
  `_animSpeed` is 0 or 1). A pass is `VAR_TIMER_NEXT` ticks (MI1 sets 6 →
  ~10 Hz). SCUMM64 also runs each script once per main-loop pass, so **one costume
  step per pass keeps a planted sequence in lock-step with the script's
  `yield`s** — LS_203 yields 29 times while chore 8 (19 steps) plays, exactly as
  in the original. Wall-clock speed then degrades with the pass rate the same
  way scripts do (`src/game/frame_clock.s` explains why that is the right model).
- **Talk** (`actorTalk`, actor.cpp:3466; `stopTalk`, :3564): a new actor line
  first `stopTalk()`s any line up, then, if the speaker is in the current room,
  `runActorTalkScript(_talkStartFrame)` (skipped when `_frame == f`) and sets
  `_useTalkAnims`. When the line ends, `stopTalk` runs
  `runActorTalkScript(_talkStopFrame)` if `_useTalkAnims`. The narrator (255)
  has no talk anims.
- **Defaults** (`Actor::initActor`): init 1, walk 2, stand 3, **talk start 4,
  talk stop 5** for v3, v4 and v5 alike (v1/v2 swap to 5/4).
  `actorOps` sub-op 5 sets both (var operands allowed, `getVarOrDirectByte`),
  sub-op 8 (`SO_DEFAULT` = `initActor(0)`) and sub-op 10 (`SO_ANIMATION_DEFAULT`)
  reset them.
- **Appearance.** `showActor` (v3+) runs `startAnimActor(_initFrame)` when the
  costume needs init — i.e. "idle" is the init chore (default 1), which is why
  the troll's curated idle sits on anim 6 = chore 1.

---

## 3. Design overview

```
 VM (bank 17)                      MAIN (main loop)
 ────────────                      ────────────────
 animate(a,N<244) ──┐              game.c message pump
                    ├─► ACTOR_CHORE[a] = N            ◄── talk start / stop posts
 actorOps TalkAnimNr│    ACTOR_CHORE_SER[a] = ++SERIAL      (same tables)
 actorOps Init/Dflt ┘    ACTOR_TALK_START/STOP[a]
                                        │
                                        ▼
                    consumers compare SER[a] with their own "seen" copy:
                    • planted player (new kind 2; NPC slots + the ego slot)
                    • npc_chore_tick (pooled sprites)
                    • kind-0 trigger (until M7 retires kind 0)
                                        │
                                        ▼
                    RA kind-2 row ─► SQ rows (chore → obj run, frames,
                    tick, end mode, overlay) ─► objimg draw/erase
```

Four ideas carry the design:

1. **Per-actor chore state replaces the latch** (fixes D3). Every post lands;
   a post SERIAL makes "same chore again" a restart.
2. **Talk is just two more chore posts**, made by MAIN at the start and end of
   an actor's line, from per-actor talk tables the VM maintains (fixes D4).
3. **A chore maps to a frame sequence**, with end behaviour (loop / play-once
   and hold) derived from the costume and pacing derived from the cycle length
   (fixes D5). "Idle" becomes the sequence for the init chore.
4. **Talk frames can be head-only overlays** drawn over the rest pose
   (220 B/frame for the troll instead of 572 B), because talk anims only move
   the head limb.

---

## 4. Engine design

### 4.1 Per-actor RAM

A new fixed block at the bottom of HIRAM, game-independent, outside cc65 BSS
(the HIRAM `BSS` run start moves from `$F800` to `$F840`; BSS uses 376 of its
1,248 B at the time, so this costs nothing that is in use):

| address | name | written by | read by | notes |
|---|---|---|---|---|
| `$F800-$F80F` | `ACTOR_TALK_START[16]` | VM (store-only) | MAIN | default 4 |
| `$F810-$F81F` | `ACTOR_TALK_STOP[16]` | VM (store-only) | MAIN | default 5 |
| `$F820-$F82F` | `ACTOR_CHORE[16]` | VM + MAIN | MAIN | last posted chore (0..127), `$FF` = none |
| `$F830-$F83F` | `ACTOR_CHORE_SER[16]` | VM + MAIN | MAIN | serial of that post |
| `$1FCD` | `CHORE_SERIAL` | VM + MAIN (RMW) | — | was `VM_ANIM_PENDING_ACTOR`; low RAM because bank-17 code must read-modify-write it |
| `$1FCE` | — | — | — | freed (was `VM_ANIM_PENDING_CHORE`) |

Why a serial and not a toggle bit in `ACTOR_CHORE`: bank-17 code runs with the
KERNAL mapped over `$E000-$FFFF`, so it may only **store** there (a read
returns the KERNAL ROM byte, so a read-modify-write corrupts the value). `inc CHORE_SERIAL` happens in low RAM;
`sta ACTOR_CHORE_SER,x` is a plain store.

Boot: the defaults are seeded where `ACTOR_COSTUME` is zeroed at boot (one
loop, 4/5 × 16). The default values are a **dialect fact**, not an engine
constant: add `actor_defaults: {talk_start: 4, talk_stop: 5}` to `game.json`
(v1/v2 games would say 5/4), generated into `GAME_TALK_START_DEFAULT` /
`GAME_TALK_STOP_DEFAULT` by `tools/build/gen_game_limits.py`.

`tools/checks/check_mem_collisions.py` gains the five rows; the `$1FCD/$1FCE` rows
change owner.

### 4.2 VM changes (bank 17, `src/vm/vm_rom.c`)

1. **`OP_ANIMCOSTUME`, anim < 244** (`vm_rom.c:2147`): replace the latch write
   with
   ```
   if (actor_room[act] == <current room>) {      // SCUMM isInCurrentRoom
       ++CHORE_SERIAL;
       ACTOR_CHORE[act]     = anim;
       ACTOR_CHORE_SER[act] = CHORE_SERIAL;
   }
   ```
   The room gate is ScummVM's; check it against metaroom alias rooms
   (201..220 → 58) before relying on it — if `actor_room` holds the parent id
   while the current room is an alias, compare through the alias map or drop
   the gate (posting to an absent actor is harmless when every consumer is
   gated on presence anyway, §4.4).
2. **`actorOps TalkAnimNr`** (`vm_rom.c:1811`): store instead of skip, with
   `vm_fetch_byte_param(0x80)` / `(0x40)` exactly like `STEP_DIST`, so variable
   operands work.
3. **`actorOps Init` (sub-op 8) and `AnimDefault` (10)**: reset the actor's talk
   pair to the defaults; Init also sets `ACTOR_CHORE[a] = $FF`.
4. **Converter** (`ls.py:4113` and `:6579`): emit the var form instead of
   bailing. **Critical invariant (CONTRIBUTING.md):** if the emitted width of an
   actorOps sub-op changes, `OPCODE_SIZES` / the actorOps size logic in
   `tools/convert/scumm2mi64/util.py` must change with it, or `adjust_message_ids()`
   desyncs and silently corrupts later message ids. Diff every converted
   script before and after.

Bank-17 cost: ~60–80 B (408 B free).

### 4.3 Talk posting (MAIN, `src/game/game.c` message pump)

One new byte `talk_anim_actor` (`$FF` = none; HIRAM BSS) mirrors ScummVM's
`_useTalkAnims`.

- **Line start** — the actor-message branch (`game.c:2612`, `msg_type == 2`,
  `a = vm_msg_actor`): if a talk-anim line is up, post its stop chore first
  (`stopTalk`). Then, if `a < 16` and the actor is in the current room, post
  `ACTOR_TALK_START[a]` (skip when `ACTOR_CHORE[a]` already equals it, as
  `runActorTalkScript` does) and set `talk_anim_actor = a`. The ego's own lines
  (printEgo, dialogue choices) post too — harmless unless the ego is planted.
- **Line end** — the existing `prev_msg_active && !msg_active_now` edge
  (`game.c:2656`, already ScummVM's stopTalk for `VAR_TALK_ACTOR`): post
  `ACTOR_TALK_STOP[talk_anim_actor]`, clear `talk_anim_actor`.
- **Narrator** (`a >= $80`): nothing.

Ordering to verify: the stop pose must be drawn **after** `bmptext_restore`
repaints the text rows, otherwise cells that were clipped under the message box
are restored to the pre-message head. Posting at the end edge and drawing in the
next `anim_tick` should give that order; confirm in VICE.

MAIN cost: ~60–80 B. A shared `chore_post(actor, chore)` helper (asm, ~20 B)
serves both posts.  (Shipped as `talk_line_post` / `talk_line_end` in
`sprite_rom.s`; see "M3 outcome" for what changed from this sketch: every
displayed line runs the stopTalk, not only actor lines.)

### 4.4 The planted player (new RA kind 2)

**RA kind-2 row** (16 B, same stride, so `ra_lookup_nth`'s scan is unchanged):

```
room u8 | costume u8 | actor u8 | kind=2 |
sq_off u16      offset of this row's first SQ row (from the SQ table base)
sq_count u8     number of SQ rows
rest u8         SQ index of the rest sequence ($FF = none: draw nothing at rest)
presence_obj u16  as kind 1 (0 = none)
listen u8       actor whose chores drive this row (0 = own actor) — the meat
                listens to the ego's throw chore
flags u8        bit0 costume-gated (actor must wear `costume`: ego_costume for
                actor 1, ACTOR_COSTUME[a] otherwise)
                bit1 room-gated (actor_room[actor] == current room)
                bit2 cells unified across ALL sequences (no erase on any swap)
3 B spare
```

**SQ row** (6 B), in a new SQ table in bank-8 ROMH:

```
chore u8        chore number; $FE = the rest sequence
obj u16         first object id of the run (frame k = obj + k)
frames u8       frame count; bit7 = single-blit swap within the run
                (gen_actor_patches.unify_cycle_cells verified)
tick u8         main-loop passes per frame (derived, overridable in data)
mode u8         bits0-1: 0 loop, 1 once-and-hold, 2 once-then-rest
                bit2: overlay (frames draw over the rest frame; "erase" =
                      redraw the rest frame)
                bit3: delta: frame 0 is a KEY over every cell
                      the run touches, frame k only the cells that differ
                      from frame k-1 (gen_actor_patches._bake_delta).  Swaps
                      draw over (bit7 set; build_crt checks every frame lies
                      inside the key), erase_drawn erases the run through
                      its key, anim_repaint_column redraws key + deltas up
                      to the frame on screen (sprite_rom.s rc_delta).  Never
                      on the ego's row.  An object a script draws over the
                      figure mid-run stays on top until the run ends (a
                      unify run repaints it at the next swap).
```

**Where.** RA uses 131 of its 512 B. Put SQ in its own window: `$A600-$A7FF`
(512 B) inside the column-index area (`$A000-$A7FF`, 137 B used on cart 1),
with a build assert that the column index stays below `$A600` on every cart.
512 B = 85 sequences, roughly 20 planted actors with 4 sequences each.

**Per-slot state** (HIRAM BSS, ~9 B per slot): cached row address (u16, found
once at room entry instead of a full table scan per slot per pass), current SQ
index, frame, tick, seen serial, drawn obj (u16), flags. `MAX_ANIMS` rises
from 3 to 6 for NPC slots (room 83 alone has 7 bitmap actors, several of whom
speak), plus one dedicated ego slot. ~63 B of HIRAM.

**Algorithm, per slot per pass:**

```
present = presence_obj ? obj_state(presence_obj) != 0 : true
present &= !(flags.bit1) || actor_room[actor] == current_room
present &= !(flags.bit0) || costume_of(actor) == row.costume
if !present:
    if drawn: erase(drawn); drawn = 0
    seq = NONE; continue
L = listen ? listen : actor
if ACTOR_CHORE_SER[L] != seen:                 # a new post (or a re-post)
    seen = ACTOR_CHORE_SER[L]
    s = find_sq(ACTOR_CHORE[L])                # <= sq_count rows, 6-B stride
    if s: start(s)                             # frame 0, tick 0
    # an unbaked chore holds the current frame (as kind 1 did)
elif seq == NONE and rest != $FF:
    start(rest)
else:
    if ++tick >= sq.tick:
        tick = 0
        if ++frame == sq.frames:
            mode loop          -> frame = 0
            mode once-and-hold -> frame = sq.frames-1, stop advancing
            mode once-then-rest-> start(rest)
show(sq.obj + frame)
```

`show(o)`: nothing if `o == drawn`. Otherwise, if both frames belong to a
single-blit run (or flags.bit2), draw `o` over `drawn`; else erase `drawn`, then
draw `o`. For an overlay sequence, "erase the overlay" means draw the rest
frame. `drawn` is tracked explicitly so every erase targets exactly what is on
screen.

**Room entry.** Cache the row addresses, set every slot's `seen` to the actor's
current serial (stale posts from an earlier visit must not replay — this also
removes D3's re-fire), and start the rest sequence. Divergence from SCUMM:
an actor whose last chore was a held pose shows its rest pose on re-entry. Entry
scripts normally re-establish poses; revisit only with a concrete case.

**Code.** The player replaces `anim_chore_mapped` (329 B) and `ego_throw_tick`
(302 B). Estimate 500–600 B asm, ZP-free like the old handler (safe across the
music IRQ and `objimg_draw/erase`). It runs from the main loop only and already
reads HIRAM, so it is HICODE-eligible if MAIN gets tight (HITAIL has 284 B).

### 4.5 The ego

The ego slot uses the same player, called from `update_actor` (where
`ego_throw_tick` was called) so the sprite-suppression decision and the
bitmap stay in the same pass. Its row is found by (room, actor 1, costume ==
`ego_costume`) — flag bit0 — exactly the old rule, and re-resolved only when
`ego_costume` or the room changes. `update_actor` keeps suppressing `$D015`
bits 1+2 while the slot is active. Room 36's throw entry becomes a kind-2 row
(chores 6/7 as one-frame once-and-hold sequences), byte-for-byte the same
pictures.

### 4.6 Sprite consumers

`npc_chore_tick` switches from the latch to `ACTOR_CHORE[slot actor]` /
`ACTOR_CHORE_SER` (keeping its "walking wins" rule). Pooled sprite NPCs then
receive talk chores too — the Fettuccini brothers, the roaming costume-18
pirates — and play them if the build baked CX frames for those chores. That is
sprite talk gestures for free, and also a behaviour change:
gate it behind a `game.json` flag until the curated talk frames exist, so no
sprite NPC starts gesturing with frames nobody chose.

### 4.7 kind 0 and kind 1

kind 1 rows keep working through M2–M6 (the player can treat a kind-1 row as a
kind-2 row with one-frame once-and-hold sequences, so `anim_chore_mapped` can be
deleted at M4). kind 0 (dogs' guard/eat, the meat) is exactly "chore 9 →
play-once 8 frames, hold" and "listen to actor 1, chore 7": migrate both to
kind 2 at M7 and delete kind 0 from `anim_tick` (~300 B of C).

---

## 5. Build and bake

### 5.1 `actor_animations.json` v2 entry

```jsonc
{
  "room": 57, "actor": 5, "costume": 20, "x": 135, "y": 120, "mirror": false,
  "base_obj_id": 1654,
  // room gate (flags.bit1) is ON by default: drawn only
  // while actor_room[actor] == current room.  "presence": "always" opts out;
  // "presence_obj": N hands the figure to the presence hook instead.
  "sequences": {
    "rest": {"anim": 6,  "steps": [0]},
    "4":    {"anim": 18, "steps": [0, 2, 4, 6, 8], "overlay": true},   // talk start
    "5":    {"anim": 22, "steps": [0],             "overlay": true},   // talk stop
    "6":    {"anim": 26, "steps": [0, 2, 4, 6, 8]}                     // a gesture
  }
}
```

- `anim` defaults to `chore*4 + oldDir`, with the facing taken from
  `costume_placements.scripted_facing`; `layers` stays available for hand
  composites.
- `steps` are the curator's picks (from the GUI) — never a decimation of a layer
  list (that is D1).
- `mode` is **derived** unless given: play-once if every active limb of the
  anim has the play-once flag, else loop. `once-then-rest` is never derived (it
  is not SCUMM behaviour); it exists only as an explicit curation override.
- `tick` is **derived** unless given: `round(cycle_len / len(steps))` passes per
  baked frame, so a decimated sequence still lasts as long as the original. Old
  hand-tuned values (`tick: 8`) remain as overrides.
- Object ids: the entry owns one contiguous block from `base_obj_id`, laid out
  in sequence order; a re-bake that keeps the frame count keeps every id.

### 5.2 Rendering frames

- **Limb persistence done properly.** Generalise
  `render_costume.render_talk_frame` (hardcodes limb 1) into
  `render_limb_state(c, [(anim, step), ...])`: start from the rest anim's limb
  states and let each later anim REPLACE the limbs it activates, then
  `_composite_limbs`. This is SCUMM's actual rule and fixes the earlier approximation that
  rendered each anim in isolation (the room-35 pirate's heads, the room-36
  throw arm).
- **Overlay frames** bake the diff against the rest frame instead of the clean
  background, and must stay inside the rest frame's cell set (build assert).
  Measured, troll: talk head 10 cells / 220 B per frame vs 26 cells / 572 B for
  a full-body frame.
- **Cell unification.** Keep `unify_cycle_cells` per sequence. Add an opt-in
  entry-wide unify (flags.bit2) for figures where erase-then-draw flickers.

### 5.3 Serialisation (`build_crt.py`)

`build_render_anim_table` emits kind-2 rows plus the SQ table. Asserts: SQ
fits its window; every `obj` run is present in the room's objimg; the overlay
cell subset; `num_objs <= 255` per room (existing).

**The OG index is a hard ceiling.** Every baked frame costs 5 B there; cart 1
has 236 B (~47 frames) left. M0's cleanup gives back 560 B. If that is still
not enough after the rollout, the options are (a) moving CI (`$BD00`, 18 of
768 B used) to let OG grow, or (b) a run-length OG entry for a sequence
(one entry + count). Decide only when a real build needs it.

*Update:* neither — the index moved out of bank 8 into a per-cart
region (game.json cart `og_index`; docs/architecture.md "OG index
relocation").  MI1 headroom after the move: cart 1 186 entries, cart 2 262,
cart 3 592; raise `size` for more.

### 5.3b Planted groups (`over_actors`)

Figures standing closer than their width (MI1 room 25: three CO_009
cannibals 25 px apart, each ~38 px wide) share cells.  Baked one by one over
the bare room, each frame would erase its neighbours' edges.  An entry may
name the neighbours it stands with:

    "over_actors": [{"actor": 4, "x": 355, "y": 138}, {"actor": 5, "x": 380, "y": 140}]

Each item selects ONE entry of the same room (`x`/`y` pick among several rows
of that actor; a bare int works when the actor has one row) and uses its rest
pose (frame 0, its own mirror and z-clip).  The baker
(`gen_actor_patches.with_neighbours`) paints every neighbour into the
background in SCUMM's draw order — `scumm_draw_order` reproduces ScummVM
`processActors`' non-stable v4/v5 sort on y, ties included — so the clean
room, the erase bytes and every frame of this entry all show the neighbours;
the ones drawn AFTER this actor are repainted over each of its frames
(`composite_figure(front=...)`).  Every member of a group lists the others, so
any member's frames contain the whole group's shared cells and the engine can
draw the rows in any order.  Tools only: no engine or format change.

Limits: the neighbours are baked in their REST pose.  A neighbour shown in
another pose (a turn, a gesture wider than its rest) while this actor redraws
gets its edge cells back in the rest pose until it redraws itself; an overlay
that only touches a head is unaffected.  Not combinable with `over_objects` /
`erase_to_objects` (refused: objects would paint over the neighbours).
Measured, LS_217 lineup: 17-20 cells (374-440 B) per standing cannibal.

### 5.4 Dedupe and orphan guard (M0, and kept as a permanent check)

`gen_actor_patches` refuses to bake two byte-identical frames into one
sequence (it reports the duplicate steps); `build_crt` warns about any
synthetic record in a room's objimg that no RA row, `actor_config` static or
`actor_obj_map` entry references.

---

## 6. Tooling

### 6.1 Chore discovery (`tools/graphics/costume_placements.py`)

New `scripted_chores(game)` → per (room, actor): literal `animate(actor, N<244)`
in that room's scripts, and the talk pair the scripts set (`TalkAnimNr`
literals, else the dialect default) if the actor speaks (any `print` with that
actor). Global scripts count where their room context is known
(`_scan_global_places` already does this for placements). Variable chores are
listed as "unresolved". This is what makes the GUI's chore list concrete instead
of "pick any frames".

### 6.2 Curation GUI (`tools/curation/curate.py`, `curate_ui.html`)

For a planted row the frame grid becomes **per sequence**: a row per
discovered chore (rest, talk start, talk stop, script chores) showing the anim,
its cycle length, the derived mode and tick, and an overlay toggle (default ON
for talk chores whose anim only activates limbs inside the rest pose). Picks
are per sequence. Save writes the v2 entry by text splice (the `_aa_spans`
approach the GUI already used) and re-bakes that one entry; the cost line
shows per-sequence bytes plus the OG entries consumed.

`_plant_plan`'s idle-only path is replaced. Fixing D1 does not wait for this:
M0 makes the existing path write the picked steps.

### 6.3 Catalog

`gen_animation_catalog` rows for planted actors carry their sequences, and
`cost_bytes` becomes the sum of the baked sequences (it is 0 or `null` for the
three curated idles before this plan, which hid D1's 46 KB).

### 6.4 Moving actors

A planted bitmap cannot follow `putActor`. The cannon's flier (actor 11,
13 positions) belongs in the sprite pool: CO_040 chore 10 is 5 steps, ~9 cells
per frame; actor 11 already has `role: sprite`. Check the 12-px sprite width
against its 4-cell bbox before committing. Baking one placement per position
(~13 × 198 B ≈ 2.6 KB) would also need an engine "pose by position" mapping —
not worth a mechanism for one gag.

---

## 7. Budget

### 7.1 Engine

| resource | free then | change | notes |
|---|---|---|---|
| MAIN `$4000-$BFFF` | 1,131 B | +500–600 player, +60–80 talk posts, +40 entry cache, −631 (`anim_chore_mapped` + `ego_throw_tick`); M7 −~300 (kind 0) | net about −50 to +100 by M6, −350 to −250 after M7 |
| HITAIL | 284 B | optional home for the player | |
| Bank 17 | 408 B | +60–80 | TalkAnimNr store, Init/Default resets, serial post |
| HIRAM fixed | — | +64 B (`$F800-$F83F`) | BSS moves to `$F840`; ~870 B free there |
| HIRAM BSS | ~870 B | +~65 B slot state, +1 `talk_anim_actor` | |
| low RAM | — | 0 (`$1FCD` reused, `$1FCE` freed) | |
| bank-8 ROMH | SQ window | 512 B at `$A600` (from the CP index's end to `$A7FF`) | per cart |

### 7.2 Cart data (cart 1)

| item | cost | OG entries |
|---|---|---|
| M0 cleanup | **−~46 KB** | **−112** |
| troll: rest + 5 talk overlays + stop overlay | 572 + 6 × 220 ≈ 1.9 KB | 7 (vs 27 before) |
| troll gesture chore 6 (5 frames, play-once) | ~5 × 308 ≈ 1.5 KB | 5 |
| cannon, ego chores 6/7 (put on / take off, 5 steps each, curated 3) | ~2 KB (measure) | 6 |
| cannon, ego chore 8 (19 steps → ~10) | ~10 × 352 ≈ 3.5 KB | 10 |
| cannon, ego chore 9 (the shot, 54 cells, 9 steps → ~5) | ~5 × 1,188 ≈ 5.9 KB | 5 |
| flier (sprite pool, chore 10) | sprite-pool bytes, ~5 frames | 0 |
| other bitmap talkers (rooms 29, 31, 34, 35, 45, 70, 83 — 16 actors found in room scripts alone) | ~1–2 KB each with overlays | ~5–7 each |

The rollout is paced by curation; M0 pays for the troll and the cannon several
times over.

### 7.3 Effort

| milestone | sessions |
|---|---|
| M0 cleanup | 0.5–1 |
| M1 per-actor chore state + talk tables + converter | 1 |
| M2 kind-2 format, SQ table, player (NPC slots) | 1.5–2 |
| M3 talk posting + troll proof | 0.5–1 |
| M4 ego slot + cannon gag | 1–1.5 |
| M5 sprite consumers | 0.5 |
| M6 curation GUI + chore discovery | 1.5–2 |
| M7 kind-0 migration, rollout to other talkers | 1 + curation-paced data |
| **total** | **~7.5–10** |

This is higher than the first estimate (~5–6): M0, the per-actor state that
D3 forces, the ego unification and the kind-0 migration were not in it.

---

## 8. Milestones

Each milestone ends with a build, `python3 tools/checks/check_mem_collisions.py`, and
the checks listed. Manual verification in VICE is marked **[VICE]**.

### M0 — clean the shipped planted data (no engine change)
1. Fix `_plant_plan` to write the picked steps (a `cycles`/`steps` form the
   current baker already understands, or the v2 `sequences` if M2's baker
   lands first).
2. Re-bake rooms 35 (actor 3), 51 (actor 11), 57 (actor 5) with one record per
   distinct frame; purge the unreferenced records (1662..1692 in room 35;
   1688.. and 1754.. in room 51).
3. D2: gate the room-51 actor-11 row (a presence object, or delete the row
   until M4 moves the flier to the sprite pool). **[VICE]** confirm the
   phantom existed and is gone.
4. Add the dedupe/orphan guards (§5.4).
- Check: OG used on cart 1 drops by ~560 B; freemap shows ~46 KB more free;
  rooms 35/51/57 look the same as before (the troll, the citizen) **[VICE]**.

### M1 — per-actor chore state and talk tables
1. HIRAM fixed block, BSS move, `CHORE_SERIAL`, boot seeding, `game.json`
   `actor_defaults`.
2. VM: `OP_ANIMCOSTUME` serial post; TalkAnimNr store (var operands); Init /
   AnimDefault resets.
3. Converter var-form TalkAnimNr + the `OPCODE_SIZES` check; diff all converted
   scripts (only the TalkAnimNr sites may change).
4. Switch the existing consumers (kind-0 trigger, `anim_chore_mapped`,
   `ego_throw_tick`, `npc_chore_tick`) from the latch to the tables with "seen
   serial" semantics. No new behaviour beyond D3's fix.
- Check: room 36 meat + dogs **[VICE]**, room 35 pirate poses **[VICE]**,
  all three MI1 replays PASS, Loom replay PASS (Loom shares the VM).

**M1 outcome.** As specified, with these decisions made on the way:
- **No room gate on posts** (§4.2): every consumer is keyed by the current
  room already; the gate would only add metaroom-alias risk.
- **Stale posts:** `game_change_room.s` sets `ACTOR_CHORE[] = $FF` before the
  entry script runs; a consumer's FIRST look at an actor in a room acts on
  whatever chore is there (so an entry script's own `animate()` lands), later
  looks act on a changed serial.  This removed a latent replay: the old latch
  could re-fire room 36's meat throw on re-entry if the ego had posted nothing
  since (kind 0 tests the trigger before the "already done" gate).
- **Sprites keep "same chore = carry on"** (`npc_chore_tick`): restarting on
  a re-post needs M5's pacing first (sprite chores step every 6 passes, so a
  script re-posting every few frames would freeze them).  Planted kind 1 and
  kind 0 act on every new post.
- **Load** resets the talk pairs to the defaults (`saveload.s`, after the
  region poke): the save vector cannot carry HIRAM.
- **Converter:** TalkAnimNr uses STEP_DIST's var-staging path; the only
  changed bytecode corpus-wide is MI1 SC_046 and Loom SC_017 (verified per
  script against the previous converter).  `disasm_mi64` now sizes TALKANIM and
  PALETTE var forms (PALETTE's had desynced the walk).
- **Cost:** MAIN +134 B (997 free), bank 17 +113 B (295 free).
- **Checks:** cart-1 chain PASS (691), cart-3 part 4 PASS (53); cart-2 chain
  diverged in the hell maze, which is flaky on the baseline too (baseline
  maze-only FAIL, M1 maze-only PASS + FAIL; baseline chain PASS).  Room 36
  meat/dogs throw and re-entry identical to the baseline in VICE; room 35 pirate idle identical; LS_216's
  `TalkAnimNr(6,5)` seen landing in `ACTOR_TALK_START[10]`.  Loom not run
  (Loom was not playable yet).
- **Open for M3:** `oc.py` (object scripts) still skips every actorOps sub-op
  but the ego's walk speed; the MI1 regen warns `actor_ops skipped in OC:
  {'sub': 5, 'a1': 7, 'a2': 1}` — one object script's TalkAnimNr(7, 1) is
  dropped.  Locate and lower it before talk animation relies on it.

### M2 — kind 2 and the player
1. `build_crt`: kind-2 rows, SQ table at `$A600`, asserts.
2. `gen_actor_patches`: v2 `sequences`, `render_limb_state`, overlay diff,
   mode/tick derivation.
3. Player in asm (NPC slots), room-entry row cache, `MAX_ANIMS` 6.
4. Convert the troll's entry to v2 with only a rest sequence (no behaviour
   change yet).
- Check: troll, pirate, dogs unchanged **[VICE]**; replays PASS; MAIN within
  budget.

**M2 outcome.** As specified, with these decisions made on the way:
- **Format:** the kind-2 row carries the ROMH *address* of its first SQ row
  (`sq_addr`), not an offset from the SQ base — one less 16-bit add in the
  player.  SQ table at `$A600` (`build_crt.SQ_INDEX_OFF`), `'SQ' | count |
  6-B rows`; every cart asserts the column index ends below it.  Format and
  entry form are documented in `tools/graphics/planted_sequences.py` (the ONE module
  the baker, `build_crt`, `synthetic_objs`, the catalog and the tests resolve
  entries through).
- **kind 1 is gone from the NPC path.** `build_crt` emits every NPC
  `chore_map` entry as kind 2 (idle → rest loop, each mapped chore → a
  one-frame once-and-hold; the data files are untouched) and
  `anim_chore_mapped` is deleted.  The ego's throw row (actor 1 + chore_map)
  is still emitted as kind 1 for `ego_throw_tick` until M4.
- **Presence rule carried over:** rest frame 0 of a presence-gated row IS the
  presence object (its run's `obj+0` is never rendered, kept default-OFF);
  the player never erases the presence object on the absence edge (the hook
  does).  Room-gated rows (flags bit1 — every row without a `presence_obj`
  unless it says `"presence": "always"`) have rest frame 0
  default-OFF and the player draws it on the first present pass.  The build
  warns when no script ever puts the row's actor in its room (it would never
  show) and leaves rows in aliased pseudo-rooms ungated (the gate compares the
  alias).  Every room load resets the player (game_change_room.s sets the
  anim_state room tag to $FF), so a reload of the same room redraws it.
  Since such a frame is neither default-ON nor state-drawn, the scroll
  refills cannot bring it back: after each coarse-scroll column load (and
  setCameraAt's window reload) game.c calls `anim_repaint_column`
  (sprite_rom.s), which redraws every slot's drawn object in that column
  (objimg_draw.s mode 4: by id, one column), rest frame 0 first under an
  overlay.  Without it the voodoo lady (room 29, x 360, out of view from the
  door) stayed blank until her hands-up overlay drew over bare chair.
- **Silent rest start:** the first start of the rest sequence from "nothing
  playing" only records what is on screen (default-ON or hook-drawn rest
  frame 0); a chore posted on the very first pass therefore erases the rest
  pose before drawing, as kind 1 did.
- **No row cache, no `MAX_ANIMS` BSS growth beyond 49 B:** `ra_lookup_nth`'s
  per-pass scan stays (7 rows; slots with no row go INACTIVE once per room),
  so config still costs zero persistent RAM; `MAX_ANIMS` = 6 (`anim_state` =
  1 + 6×8 B).
- **Overlay playback is implemented in the player** (bit2 of mode): an
  overlay target draws over what is there; erasing an overlay restores rest
  frame 0 and the player treats that as drawn.  The baker bakes overlay
  frames as the diff against the SHIPPED rest record's cells (not a
  re-quantised rest), filtered to the cells whose EGA pixels differ, and
  asserts the subset.  No overlay data ships yet (M3).
- **Costume gate (flags bit0) is parsed by the build but NOT evaluated by
  the player** — the ego's costume lives in `_ego_costume`, not
  `ACTOR_COSTUME[1]`; M4 adds it with the ego slot.
- **`render_limb_state` / `limb_state_after`** generalise
  `render_talk_frame`; `anim_play_once` reads the play-once flag.  A v2
  `anim`+`steps` chore frame = rest anim's limbs then the chore anim's.
  `tools/tests/test_planted_sequences.py` (60 checks) covers the serialiser
  round-trip, derivation on CO_020/040/046/019, overlay rules, the kind-1
  conversion and the shipped tables; `test_planted_composite_figures.py`
  enumerates v2 entries under the legacy keys (34 figures, 0 changed).
- **Troll:** v2 entry with only a rest sequence (`anim 6, steps [0]`); obj
  1654 untouched, figure hash identical; RA/SQ bytes differ from the kind-1
  form only in the derived tick (1 vs 8, irrelevant for one frame).
- **Cost:** MAIN −323 B (674 free; the player is ~720 B after a dedupe pass —
  `drop_overlay`, `set_drawn`, `tgt_drawn`, `sq_copy`, `sq_first`, `has_pres`
  shared — and the three other RA scanners share its `b8_map`/`b8_unmap`),
  bank 17 unchanged, HITAIL unchanged, bank-8 ROMH +51 B (SQ).  Of what is
  left, ~90 B is overlay playback (M3's) and ~35 B the room gate / listen /
  unify flags no shipped row uses yet.  M4 (−`ego_throw_tick` ≈290 B) and M7
  (−kind 0 ≈300 B) are the planned paybacks.
- **Checks:** rooms 57/36/35/28 A/B'd against a baseline build in VICE;
  cart-1 chain replay.

### M3 — talk
1. `chore_post` helper, `talk_anim_actor`, start/stop posts in the message pump.
2. Troll v2 entry: talk start (anim 18) and stop (anim 22) as overlays.
- Check: the troll's mouth moves while he speaks and closes after; text never
  clipped wrongly; dialogue with a narrator line in between **[VICE]**. Room
  35's pirate now changes pose when he talks (`TalkAnimNr(6,5)` and friends) —
  confirm that reads as intended **[VICE]**.

**M3 outcome.** As specified, with these decisions made on the way:
- **Engine** (`sprite_rom.s`, LOWCODE): `talk_line_post(speaker)` runs for
  every displayed message (game.c `vm_msg_and_tick`): it first does stopTalk
  for a talk-anim line still up, then for an actor speaker (< 16) posts
  `ACTOR_TALK_START` and records `_talk_anim_actor`; narrators (`$FF`,
  `$E0|colour`) only stop.  `talk_line_end()` runs on the existing
  `prev_msg_active && !msg_active_now` edge and posts `ACTOR_TALK_STOP`.  A post
  is skipped when the actor's chore already IS that chore (ScummVM
  runActorTalkScript's `_frame == f`).  `game_change_room` clears
  `_talk_anim_actor` without posting (startScene's stopTalk runs in the old
  room).  No room gate on the start post (as M1: consumers are room-keyed).
- **Ordering (§10.6) holds:** `ui_tick` (bmptext restore) runs before the end
  edge in the same pass, and `anim_tick` draws the stop pose later in that
  pass.  Measured in VICE: after each troll line the head cells are
  pixel-identical to before the line (only the cursor differs).
- **Sprites ignore talk posts** until M5 (§4.6): `talk_post_ser` /
  `talk_post_act` name the latest talk post and `nc_step` treats it as
  nothing new, so a gesture in progress carries on exactly as before M3.
  This is a hard gate, not a `game.json` flag yet — M5 adds the flag when it
  bakes the first sprite talk frames.
- **Troll data:** CO_020 anim 18 (10-step loop) shows only 5 distinct heads,
  in the order A B A C D A B D E D (steps 0,1,3,4,8 are the distinct ones).
  A sequence is a run of distinct objects, so the entry plays A B C D E
  (`steps [0,1,3,4,8]`, derived tick 2, same 10-pass cycle).  Divergence: the
  original's repeat order is not reproduced.  5 overlays of 8 cells
  (880 B with the single-blit union); obj 1654 byte-identical after the
  re-bake.
- **`as_rest` sequences** (new entry form): anim 22 step 0 (the talk stop)
  renders identical to the rest pose, which the overlay baker rightly
  rejects.  `"5": {"as_rest": true}` emits an SQ row that plays the rest run
  itself — no object ids, nothing baked.  Not allowed on `presence_obj`
  entries (rest frame 0 is the hook's object there; the player's `obj_of`
  substitutes it only for the rest index).
  `"16": {"as": "14"}` is the same alias for any sequence listed
  before it: the chore's SQ row plays that sequence's run.  First user: the
  room 60 training machine (CO_107), whose fight posts five body chores
  (13-17) that the planted figure shows as three poses (16 plays 14's thrust,
  13 the rest).
- **Init chore (RA byte 12, staged `$034B`):** an UNBAKED post of the row's
  init chore (entry `init_chore`, default 1; `$FF` when there is no rest)
  restarts the rest sequence, as `startAnimActor(_initFrame)` does.  Found
  through the room-28 pirates' `TalkAnimNr(7,1)`: their stop chore is the
  init chore.  Measured: an unbaked chore keeps the CURRENT sequence playing
  (it does not freeze an idle), so for room 28 this only restarts the loop at
  frame 0; it matters when a held gesture is followed by `animate(a, 1)`.
- **Converter (`oc.py`):** object scripts now emit TalkAnimNr exactly like
  `ls.py` (ACTOROPS sub 5, var bits, locals staged first, sized in
  `colliding_opcode_sizes`).  It was 5 dropped sites in 4 rooms, not 1:
  room 12 (actor 2, 9/9), room 19 (actor 4, 9/11, twice), room 28 (actor 3,
  7/1), room 35 (actor 10, 6/5).  Per-room diff against the previous converter
  (committed scripts were byte-identical to it): only the 5-byte inserts and
  absolute jump targets +5; message ids identical (`disasm_mi64 --messages`).
- **Save/load (§10.3) audit:** every planted talker's pair is set right
  before its lines (troll uses the defaults; rooms 28 and 35 set it per line).
  Room 25's cannibals and SC_046's roaming NPCs set pairs once at setup — not
  re-run after a load — but they are sprite actors, so it only matters at M5.
- **Cost:** MAIN +118 B (cart 1 debug: 650 → 532 free; Loom cart 1 builds,
  629 free), bank 17 and HITAIL unchanged, cart-1 OG +5 objects.
- **Checks:** troll in VICE (warp 555): each line cycles objs 1655-1659 and
  the end returns to 1654; text over the head not clipped.  Room-28 pirates
  (part-1 replay to the bar, then talk to obj 332): start 7 / stop 1 posted,
  idle loops after.  A/B vs a baseline build: rooms 28,
  34, 36 re-entry and room 35 entry pixel-identical; differences only at the
  troll's head mid-line, the room-35 pirate's pose during dialogue (expected,
  **[VICE]**), and room-36 ego timing phase.  Replays: cart 2 chain PASS
  (627 events), cart 3 part 4 PASS (53).  Cart 1 chain diverges at event
  193/673 (room 53: the dialogue menu offers msg 38 where the recording chose
  37) on the M3 cart twice AND on a baseline control cart built the same
  way — pre-existing, not M3; the 192 events before it pass on both.
- **Not checked in VICE:** a narrator line between two actor lines (covered by
  the same `talk_line_post` path, no scene found that does it on cart 1).

### M4 — the ego slot and the cannon
1. Ego slot through the player from `update_actor`; delete `ego_throw_tick`;
   room 36's throw row → kind 2.
2. Room 51 ego entry (CO_040; chores 6, 7, 8, 9; anchor from the cannon spot,
   facing S from `animate(ego, 250)`), flier to the sprite pool (§6.4).
- Check: the full cannon gag **[VICE]**; room 36 throw still lands on time
  **[VICE]**; cart-1 replay through the circus.

**M4 outcome.** Step 1 as specified; step 2 narrowed (below).
- **Ego slot:** the player has 7 slots (`ANIM_SLOTS`), slot 6 the ego's
  (`EGO_SLOT`).  `update_actor` calls `sprite_rom.s ego_planted_tick`, which
  stages the room's kind-2 row for the ego (actor 1) and runs the player on
  it; the player reports `_anim_present` and the caller hides the ego sprites
  when it is set.  `anim_tick` skips the ego's row.  Both drivers call
  `anim_room_sync` first, because the ego tick runs before `anim_tick` in a
  pass and must not act on the old room's drawn object.
- **Costume gate (flags bit0) now evaluated by the player:** the ego's
  costume is `_ego_costume`, an NPC's the per-actor table at `$FFC3` (0 =
  never set = the row's).  `build_crt` refuses an ego entry without
  `"costume_gated": true`.  On an NPC row that does not state the key,
  `build_crt` (`gate_flags`) infers it: gated when the scripts dress that
  actor in another costume in the same room (`costume_placements.
  room_costumes`) — room 83's actor 10 is the ghost ship (CO_097) and the
  governor (CO_077).  Listen rows and the ego are never inferred.
- **Kind 1 retired:** `ego_throw_tick` (and its LOWCODE state) deleted; the
  room-36 throw row is a costume-gated kind-2 row with the same objects
  (1566/1567).  A/B against the M3 cart: the room-36 throw frames are
  pixel-identical (the only differences are the cursor and the ego sprite's
  walk timing on re-entry).
- **`unify_all` with `delta` runs:** allowed now; the shared
  cell set covers every full frame and each delta run's KEY frame (the deltas
  stay inside their key, `delta_tail_objs`), so a sequence switch draws over
  instead of erase-then-draw.  First users: the room-35 pirates (the whole
  group blinked on every talk start/stop) and the map seller; +15 / +11 cells.
- **Dressed and animated in one slice:** when the gates first
  pass with rest frame 0 NOT on screen (room-gated, or not the first look) and
  the pending post is a baked full-figure (non-overlay) sequence, the player
  starts that sequence without drawing the rest first (`full_post`).  Drawn,
  the rest flashed for one pass: room 60's machine showed its end pose before
  the entrance (SC_057 posts Costume(107) and chore 19 together).
- **A row with no rest is present only while one of its sequences plays.**
  Before a baked chore is posted (or after an unbaked one) the ego stays a
  sprite.  This is what lets room 51's cannon row leave LS_200's helmet scene
  (chores 6/7, same costume, another spot) to the sprite without a position
  mechanism.  Room 36 posts the costume and chore 6 in the same tick, so the
  throw is unchanged.
- **New end mode `once_clear` (SQ mode 3), derived:** a play-once anim whose
  last costume step draws nothing (CO_040 anim 34: the ego vanishes into the
  cannon; anim 38: the smoke is gone) takes its frame off the screen at the
  end and the actor stays planted, so the sprite does not reappear.  Holding
  the last baked frame left visible smoke on the cannon.
- **`"unify": false` per sequence:** the baker's cell union (one blit per
  swap) is skipped for that sequence.  The explosion frames barely overlap,
  so the union would multiply their cost; the jump could take it (to be
  judged in VICE if the swap flickers).
- **Room 51 entry** (ego, CO_040, SCUMM (318,122) = game (159,122), where
  LS_207 walks him before calling LS_203; facing S; objs 1760-1772): chore 8 =
  anim 34 steps 0,2,...,14,17 (9 frames, ~3.1 KB), chore 9 = anim 38 steps
  1,3,5,7 (4 frames, 3.3 KB), both tick 2 so each lasts as long as the
  original.  Full fidelity (all 18 + 8 steps, tick 1) would cost 12.7 KB.
  VICE: replayed part 1 to the cannon (127 events) and fired it: frames
  1760-1768 play (helmet on, jump, dive), clear, 1769-1772 explode, clear;
  the ego stays planted afterwards.
- **Not done in step 2:**
  - *Chores 6/7 (the helmet scene, LS_200)* need a second ego row for the
    same costume at another spot (SCUMM (242,135)); one row per (room, ego)
    is found.  They stay sprite, as before M4.
  - *The flier (actor 11)* cannot be a pooled sprite with chore frames yet:
    (1) the sprite pool keys its curated CX rows by costume anim
    (chore×4+facing, `pool_blob.py`), while `animate(a, N)` posts the chore
    N, so `npc_pool_chore_range` never matches a scripted chore — a
    pre-existing sprite-path mismatch for M5; (2) the two NPC sprite slots
    hold the Fettuccini brothers during LS_203.  At this point the flier showed CO_040's
    pooled stand frame when a slot frees up (seen at the top left of the tent
    mid-flight).  Open decision (§10.8); resolved by the M4 follow-up.
- **Replays:** cart 2 chain PASS (627), cart 3 part 4 PASS (53); cart 1
  passes room 36's throw and the circus cannon and stops at the pre-existing
  event-193 divergence (room 53), same as the baseline at M3.
- **Cost:** MAIN −92 B against M3 (debug cart 1: 532 → 624 free; the ego
  tick, costume gate, no-rest rule and once_clear replace `ego_throw_tick`),
  cart-1 object data +6.4 KB (room 51).

**M4 follow-up: NPC sprite-slot rules 1 and 2.**  Root cause of
the room-51 green brother vanishing for the rest of the scene: LS_203's
`putActor(11, ...)` for the slotless flier takes NPC slot 1 (the position
path binds an unslotted actor into slot 1, evicting its holder), and nothing
ever offered the evicted actor (4) a slot again.  ScummVM draws every actor
in the room; SCUMM64 has two NPC sprites.
- **Rule 1 — waiting actors are re-offered a freed slot.**
  `actor_pos.s apos_slot_clear` tail-calls `drain_putact.s
  _npc_seed_room_slots`, the room-entry binder: every actor whose `_room` is
  this room and holds no slot is waiting, so the actor-room table is the
  queue (no RAM; order = highest actor id, not wait time).  `npc_bind_slot`
  no longer binds an actor already in slot 1 into slot 0 as well.
- **Rule 2 — an actor shown as a planted bitmap gives up its sprite slot.**
  `sprite_rom.s anim_npc_tick` wraps the player for NPC rows: it records
  `anim_planted[actor]` (16 B after `anim_state` in HIRAM BSS, cleared with
  it, valid while `anim_state[0] == current_room`) and, when set, releases
  the actor's slot through `apos_slot_clear` (rule 1 then rebinds).  The
  binder skips flagged actors.
- **Rule 3 — an actor whose planted figure stops showing gets a slot back**
  (added later).  `anim_planted_begin`/`_end` (sprite_rom.s, HICODE) bracket
  anim_tick's row loop: the rows OR their verdicts into `anim_planted` (an
  actor can own a row per costume; any one shown counts), and an actor that
  was planted last pass and is not now (a costume-gated row whose costume
  changed, a chore-only row that ended, a spot row walked off) re-runs
  `_npc_seed_room_slots`.  Before, rule 2's release was permanent until a room
  change: room 45's Elaine, planted for the rope (CO_109), never came back as
  the CO_077 sprite.  MAIN +3 B, HITAIL +36 B.
- **Room 51 data:** the flier's landing.  CO_040 has 46 anims, so chore 11
  facing S (anim 46) is a no-op in SCUMM and the landed flier keeps anim 42's
  last step; the entry bakes that frame for chore 11 at SCUMM (170,105)
  (obj 1773, 220 B, no rest so the flight stays a sprite).  VICE: slots go
  (3,4) → (3,11) for the flight → (3,4) on landing; the landed Guybrush is a
  bitmap and the green brother is back for "It works!".
- **Cost:** MAIN +45 B, HITAIL +16 B (debug cart 1: 579 / 897 free), HIRAM
  BSS +16 B, cart 1 +~250 B.
- **Checks:** scene A/B against the M4 cart (rooms 28, 34, 35, 36, 57)
  identical apart from cursor and timing phase.  Replays: cart 3 PASS (53);
  cart 1 reaches the pre-existing event-193 break (room 53) with everything
  before it passing, the circus included; cart 2 chain failed in the hell maze
  (room 39), and the maze recording alone then went 1 PASS / 1 FAIL on the
  same cart — the known maze flakiness, not the slot rules.

### M5 — sprite consumers
`npc_chore_tick` on the tables, talk chores behind the `game.json` flag; curate
Fettuccini talk frames as the first sprite case.
- Check: brothers talk **[VICE]**; replays PASS.

**M5 outcome.** Engine and build side done; the first talking
sprite is the room-38 lookout (his talk rows were already curated), not the
Fettuccini brothers (CO_027 has no curated frames — left to curation, below).
- **CX rows keyed by chore (CX version 2).** `pool_blob` keyed rows by the raw
  costume anim while scripts post the chore N of `animate(a, N)`
  (anim = N*4 + oldDir), so a scripted gesture found whatever anim had the
  chore's number (room 41's seagull: `animate(7, 8)` played walk anim 8; room
  70's `animate(6, 8)` the same).  Rows are now `{chore, info, first,
  count}`, `info` = SCUMM64 facing bits 0-1 | passes per frame bits 2-6 | loop
  bit 7 (`pool_blob.cx_info`); `npc_pool_chore_range` takes the row for the
  slot's facing, else the chore's first row (the fire faces S, its only row is
  E).
- **Pacing and end mode from the costume**, as the planted player:
  `NPC_CHORE_TICK_RATE = 6` is gone; each row steps every `round(steps/kept)`
  passes and loops or holds by the costume's play-once flag.  The room-38
  fire (4 of 4 steps) now steps every pass instead of every 6th — the
  original's rate; to be judged in VICE.
- **A re-post restarts the chore** (startAnimActor), **walking ends it**
  (SCUMM's walk plays the walk chore and arrival the stand chore; the old
  "gesture holds through a walk" rule is gone).
- **Talk:** `game.json "sprite_talk_anims"` (`GAME_SPRITE_TALK`, default
  off) replaces M3's hard gate in `nc_step`.  On: a talk post with a curated
  row plays it; a talk post with NO row leaves the sprite as it is (a talk anim
  moves only the head), except that an uncurated stop ends a curated start's
  loop.  MI1 turns it on: at this point only the lookout (CO_033, rooms 38/83) has
  talk rows; the seagull's chore-4 row is never reached (it never speaks).
- **Partial-limb frames are completed at bake time** (`pool_blob.bake_fid`).
  A curated single-anim frame whose anim touches a proper subset of the stand
  pose's limbs and not the body limb is drawn over the facing's stand pose
  (anim 4 + oldDir, the pool's stand frame) — SCUMM limb persistence.  It
  hits exactly the lookout's talk heads (CO_033 anims 16-22, which baked as
  floating heads) and CO_054's chore-8 head (anims 32/33, room 70).  Body
  poses missing a head stay a curated `"a+b"` layer choice (a frame
  composited from two anims, the GUI's per-anim layer control); CO_035 (stand on limb 3, everything else
  on limb 4) is untouched.  The curation GUI still previews these frames
  alone (M6).
- **Cost:** MAIN +116 B (debug cart 1: 579 → 463 free; +16 B of that is the
  talk path, compiled out when the flag is off), cart 1 CO_033 blob
  5840 → 5456 B.
- **Checks:** VICE, room 38: the fire plays from LS_201's own `animate(3, 3)`
  (facing fallback, loop, prop flag kept so it animates under the dialogue
  menu); the lookout plays talk chore 4 (the row for his current facing; S = 3
  frames at 5 passes each) for each of his lines and chore 5 (closed mouth = stand) after each, body
  intact.  Replays: REPLAY_RESULTS.
- **Not done:** Fettuccini brothers' talk frames (CO_027 un-curated: actor 3
  talks with 4/5 = anims 16-23, actor 4 with `TalkAnimNr(9,10)` = anims 36-43;
  plain talk-anim picks now bake correctly, no layers needed); the room-35
  low-fibre pirate (parked); the helmet scene (M4); the cart-1
  event-193 divergence (pre-existing).

### M6 — curation GUI
Chore discovery, per-sequence picker, overlay toggle, per-sequence cost, v2
splice-save + single-entry re-bake.
- Check: re-curate the troll entirely from the GUI and get a byte-identical
  entry to M3's.

**M6 outcome.**
- **Sprite rows preview and price what ships.** The limb completion moved
  from `pool_blob.bake_fid` to `anim_frames.stand_completion` / `baked_fid`
  (`pool_blob.bake_fid` is now an alias, emitter bytes unchanged); `fid_hash`,
  `bake_plan` and the GUI's frame/strip previews go through it.  This also
  re-pinned `test_bake_cost_matches_emitter` / `test_composite_cost_matches_emitter`,
  which M5 had broken (CO_026, CO_033, CO_002's default keeps include head-only
  talk anims).  Each anim row shows "+ stand N", loop/play-once and the chores
  the scripts post to the costume's wearers; the cost line lists the CX rows
  with frames, passes/frame and end behaviour (`bake_plan` rows carry
  `info`/`tick`/`loop`).  `?complete=0` on a preview shows the raw anim.
- **Chore discovery** (§6.1): `costume_placements.scripted_chores` /
  `chores_for(room, actor)` — literal `animate` chores, `TalkAnimNr` pairs and
  speaking (`print`) per (room, actor) from the IR; global scripts count for
  the room they `put_actor_room` the actor into.  A global script with no room
  is NOT folded in (SC_067's `TalkAnimNr(12,13)` on "actor 4" is not the
  lookout's); it is returned as `maybe`.  VAR_EGO = actor 1.
- **Planted sequence editor** (§6.2): a "chore sequences" card on planted
  rows (target picker over shipped entries and placements): one row per
  sequence with anim, per-step picks, "same as rest", overlay (defaulted on
  when the anim's limbs are a proper subset of the rest anim's), unify,
  mode/tick overrides next to the derived values, object ids, and a motion
  preview rendered through `planted_sequences.frame_figure` (the baker's own
  composite).  "use grid picks" turns the main grid's picks (composites
  included) into `poses`.  Endpoints `/api/planted_seq*`.
- **Price / save:** `gen_actor_patches --animations --entry-json F --dry-run
  --json OUT` bakes a draft in memory (per-sequence bytes, cells, union
  growth); save splices the entry in place (canonical key order, indent 1),
  writes nothing when unchanged, keeps the id block when the frames still fit,
  and re-bakes that entry alone with `--purge-objs` for ids it no longer owns
  (a v2 bake only replaces ids it re-emits: a shrunk entry used to leave
  orphan frames).  Older idle/chore_map entries load as seeded sequences and
  convert in place (id block kept); kind-0 entries (dogs, meat) are refused
  until M7.
- **Check:** in a separate tree, the troll cut to rest-only and rebuilt
  through the save path (keys sent out of order) gives an
  `actor_animations.json` AND a room-57 `.objimg` byte-identical to M3's (the
  troll's bake is byte-stable); the room-35 citizen converts with its id and
  sidecar unchanged.  The cannon and flier resolve unchanged.
- **Sprite frames flip per anim** (follow-up, found in play: the purple
  brother talked facing west and stood facing east).  The build used ONE flip
  per costume for curated frames (`resolve_mirror`: the row's `facing`
  override, else the last scripted facing) while the stand/walk grid flips
  per anim; since M5 plays the CX row of the actor's facing, every curated
  frame now flips by its own anim (`anim_frames.sprite_mirror`; build_crt's v2
  AND v3 blobs, the catalog cost and the GUI's sprite previews).  The rule is
  ScummVM's (`flip_for`, SCUMM_FLIP): cels as stored for E/S/N, flipped for W
  — ClassicCostumeRenderer draws flipped when `_mirror` is FALSE.
  render_costume's per-anim default is the inverse (flips all but W); the
  stand/walk grid hides that for E/W by indexing its blocks with SCUMM64's facing
  code (block 0 = SCUMM64 E = anim 4), and W/E anims share their cels, so its E/W
  frames are right, but its S/N frames are drawn flipped against the original
  (pre-existing, not changed here).  A first per-anim attempt used the inverted
  default and the green brother turned east to talk (seen in VICE).  The row
  `facing` is ignored for sprites (the GUI hides the control and offers to
  clear a stale one; CO_027 and CO_033 carried "0").  `resolve_mirror` stays
  for planted bakes.  The GUI lists the facings the scripts turn a costume's
  wearers to (`costume_placements.scripted_facings`) and warns about each
  curated chore missing one: the cart then plays that chore's first row,
  drawn for another facing (CO_031 chore 9 W only, scripts also turn it E;
  CO_054 chore 9 E/S only, scripts turn it W).
- **Direction commands per actor** (engine; found in play: the purple brother
  talked facing west).  `animate(a, 244..251)` rode the one-byte
  `VM_SETCOST_PENDING` mailbox ($CB46), so two actors turned in one tick lost
  the first: room 51's LS_204 turns actor 3 east and actor 4 west back to
  back, and the purple brother kept the slot default (south, read in VICE),
  found no south talk row and fell back to the west one.  Now the VM stores
  `ACTOR_FACING[a]` ($F840-$F84F, romcall.h; HIRAM/BSS starts at $F850) and the
  main loop applies it to the ego / the actor's slot and clears it; a turn for
  an actor without a slot waits for one; the room change and boot clear it.
  VICE (warp 777): slot facings E/W as scripted.  MAIN 463 -> 470 B free.
- **Catalog:** planted rows' `sequences` carry per-sequence `baked_bytes`; an
  `as_rest` alias no longer double-counts the rest frame in the row total.
- **Curation:** the page itself was not yet exercised in a browser; the
  first curation task is CO_027 (the brothers' talk chores, sprite rows: room
  51 actor 3 chores 4/5, actor 4 chores 9/10).  A local
  `animation_overrides.json` had an override for `r57.actor5.chore`, the
  troll's pre-M2 row id (now `r57.actor5.sequences`); it merged as a row with
  no backend and crashed `curate.py` at start-up — `totals()` now tolerates it.

### M7 — retire kind 0, roll out
Dogs and meat to kind 2 (`listen: 1` for the meat), delete kind 0; then the
other bitmap talkers, paced by curation, watching the OG budget.

**M7 outcome: kind 0 retired; the rollout is curation.**
- **The dogs play the scripts' chores** (actor 3, CO_019, facing S).  Room
  36's scripts make the var gate unnecessary, as SCUMM intends: LS_200 starts
  five LS_202 copies only while Bit[15] (drugged) is clear; each loops "wait
  20-40 frames, `animate(3, N)`" for N = 4..8 (one poodle each, 8 = the
  leashes); LS_201's throw posts 9 (lunge), 10 (eat), 11 (settle), sets the
  bit, then 13 (an empty anim).  So: rest = anim 6 (the pack lying, also the
  drugged re-entry pose — nothing animates them then), chores 4-8 = overlays
  that play once and return to rest, 9/10/11 = lunge / eat / one settle frame;
  13 is unbaked (holds).  Approximation: one poodle moves at a time (a new
  post cuts the previous one short); SCUMM animates each limb independently.
  Steps are a budget cut (distinct poses only): 9.9 KB vs 8.0 KB for the
  kind-0 guard/eat; the faithful full set priced at ~23 KB.
- **The meat is a `listen: 1` row** on actor 3 (actor-1 rows are the ego's own
  player slot), no rest, chore 7 = the 8-frame arc played once and held.  New
  sequence option `"crop": "detached"` (the part of the frame that has left
  the body, `gen_actor_patches.render_meat_crop`); `"unify": false` keeps the
  shipped per-frame cells — the eight records are identical in content to the
  kind-0 bake (cell order aside), same ids 1581-1588.
- **Baker:** an overlay frame that reaches outside rest frame 0 grows the rest
  record with those cells as they are on screen (clean background), so
  redrawing the rest still erases the overlay (a poodle jumping above the
  lying pack); `--purge-objs` never purges an id another entry of the room
  owns (two rows on one actor are baked together by `--only`).
- **Engine:** kind 0 deleted from `anim_tick` (game.c; slots with any other
  kind go inactive) and from `build_render_anim_table` (a `cycles`/`gate`/
  `trigger_chore` entry is now a build error).  MAIN: release cart 1 470 ->
  1,071 B free, debug 1,047 B (the plan's estimate was ~300 B).
- **VICE (warp 444, room 36):** dogs lie at rest and poodles jump on
  LS_202's posts; plain meat: the arc lands (obj 1588 held), the dogs lunge
  and eat, LS_202 restarts; drugged meat (Var[176] bit 1): 9 -> 10 -> 11 -> 13,
  Bit[15] set, and on re-entry the pack lies still with no chore posted.
- **Rollout (curation, in the GUI's chore-sequence editor):** bitmap actors that
  speak and have no entry yet — room 29 actor 3 (CO_015), 34/8 (CO_013), 35/9
  (CO_104), 59/3 (CO_021), 70/4, 70/5, 70/8, 83/4, 83/5, 83/8, 83/9, 83/10;
  plus 35/10 (the parked pirate, old form).  Watch the OG index per cart.

### After M7 — glides and the inferred costume gate

Room 83 (CU dock) shipped two static bitmap actors, LeChuck's ship (actor 10,
CO_097, obj 1543) and the Sea Monkey (actor 9, CO_049, obj 1542). Synthetic
statics are forced default-ON, so both showed on every visit; the scripts
place them only in LS_202 (the ship sails off: Scale 255 -> 165 and x 75 -> -16,
one step per frame) and LS_200. A planted row for each fixes it (room gate),
with two additions:

- **Inferred costume gate** (`build_crt.gate_flags`): an NPC row that does not
  state `costume_gated` is gated when the scripts dress that actor in another
  costume in the same room (`costume_placements.room_costumes`) — actor 10 is
  also the governor (CO_077, LS_201), actor 9 wears CO_023 in SC_062. Listen
  rows and the ego are never inferred. No shipped row changes (RA bytes
  identical).
- **`glide`** on a sequence (`planted_sequences._glide_specs` /
  `scale_figure`): N frames moved by (dx, dy)·k/(N−1) and scaled linearly
  (SCUMM actor scale, about the feet), the chosen steps cycled; defaults to
  mode once, `unify` false. The GUI's sequence editor has a "glide" toggle.
  The ship at 8 frames, -90 px, 255 -> 165: 7.2 KB. Timing (`tick`) is tuned
  against LS_202, which removes the actor after ~91 script frames.
- **Z-plane clip** (`gen_actor_patches.entry_zclip` / `zclip_figure`): a
  planted frame is baked with every pixel the room's z-planes cover made
  transparent when the scripts make the actor AlwaysClip (class 21, ScummVM
  `_forceClip`) in that room (`costume_placements.actor_clips`), or the entry
  says `"zclip": true`. LS_202 sets the ship `[IgnoreBoxes, AlwaysClip]`;
  room 83's z-plane is a dithered dark patch top-left, so the ship fades into
  it and is gone by x ~ -4: its glide ends at dx -72 (scale 255 -> 183) with
  mode `once_clear`. Actors without the class (ScummVM masks them by their
  walkbox's mask) are not clipped yet. Shipped AlwaysClip rows: 29/3 loses 0
  pixels; 57/5 (troll) would lose 606 of 22,034 on its next re-bake (pin
  `"zclip": false` to keep the old look); 28/3 is old-form, not affected.

---

## 9. Testing

- **Static:** `check_mem_collisions.py` every milestone; a new
  `tools/tests/test_planted_sequences.py` covering the RA/SQ serialiser round-trip,
  mode/tick derivation on CO_020/CO_040/CO_046/CO_019, overlay subset checks
  and the dedupe guard; the existing `tools/graphics/test_planted_composite_figures.py`
  must stay byte-identical for un-migrated entries.
- **Replays:** all three MI1 carts and Loom after M1, M2, M4, M5, M7 (cap 8
  emulators; stagger launches; never probe a running replay's monitor).
- **VICE checks:** listed per milestone. The scenes that exercise every
  path: room 57 (talk), room 35 (pirate chores + talk-driven pose changes),
  room 36 (ego throw, meat listener, dogs), room 28 (presence-gated pirates),
  room 51 (cannon, flier).
- **Performance:** measure passes/s in room 51 during chore 9 (54-cell frames)
  and in room 35 with several talkers; if erase-then-draw flickers, unify
  cells (flags.bit2) for that entry.

---

## 10. Risks and open questions

1. **OG index on cart 1** (§5.3). M0 first; track OG headroom in every
   milestone's build output.
2. **`actor_room` vs metaroom aliases** (§4.2). Verify before gating on it.
3. **Save/load.** The new tables are not in the save vector. After a load,
   talk pairs fall back to defaults until a script sets them again, and every
   actor shows its rest pose. Every `TalkAnimNr` in MI1 is set by a room or
   dialogue script (rooms 19, 25, 31, 35, 51; SC_046/067/092/110), none only at
   boot — but whether each is re-run after a load before the line it serves is
   NOT verified; check it in M3. Adding the 32 B of talk tables to the save
   vector is the fix if a case shows up.
4. **Behaviour changes that are correct but visible:** the room-35 pirate's
   pose changes when he talks; pooled sprites receive talk chores (gated, §4.6).
5. **`once-then-rest` is editorial.** Keep it override-only, per the project
   rule that every mechanism must be general and faithful, with pacing and
   taste decided in data.
6. **Stop-pose vs text restore ordering** (§4.3).
7. **Facing changes mid-scene.** Sequences are baked for one facing per entry;
   an actor that turns while planted needs per-facing sequences. No case known
   yet in MI1.
8. **Decisions needed:** overlay talk frames as the default (recommended);
   rest pose on re-entry vs persisting the last chore; the flier as a sprite vs
   dropping it.

---

## 11. Engine/game separation

The engine names no room, actor, costume or chore: talk defaults come from
`game.json`; every chore→frames mapping, presence rule and listener comes from
`actor_animations.json` through the RA/SQ tables. Each new mechanism (per-actor
chore state, talk posts, sequence playback, overlays, listeners) serves every
planted actor in every game; nothing is added for one scene.

## 12. Files

`src/vm/vm_rom.c`, `src/rom/romcall.h`, `src/game/game.c`,
`src/game/sprite_rom.s`, `src/c64_4000.cfg`, boot seeding (where
`ACTOR_COSTUME` is zeroed), `src/build_crt.py`, `tools/graphics/gen_actor_patches.py`,
`tools/graphics/render_costume.py`, `tools/graphics/costume_placements.py`, `tools/curation/curate.py`,
`tools/curation/curate_ui.html`, `tools/curation/gen_animation_catalog.py`,
`tools/convert/scumm2mi64/ls.py`, `tools/convert/scumm2mi64/util.py` (OPCODE_SIZES),
`tools/build/gen_game_limits.py`, `tools/checks/check_mem_collisions.py`,
`data/<game>/game.json`, `data/mi1-ega/actor_animations.json`, the affected room
`.objimg` sidecars. Docs to update as milestones land:
`docs/architecture.md` (memory map, RA/SQ formats).
