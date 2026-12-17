# SCUMM64 Architecture

## Display System
- **Resolution**: 160x200 multicolor bitmap, UI panel included (no raster split; a hi-res panel split was prototyped and parked: its NMI costs 3.7% of pan speed, and scrolling has no spare CPU)
- **UI**: 9-verb interface + sentence line + inventory (classic LucasArts style)
- **Actors**: Hardware sprites (multiplexed), 2 sprites per actor (48x21 pixels)
- **Cursor**: Hardware sprite

## Coordinate Systems
- **Logical game view**: X ∈ [0..159], Y ∈ [0..199]
- **Hotspot/walk grid**: 80x50 cells (2x4 pixel coverage)
- **Cell lookup**: `cellX = x >> 1`, `cellY = y >> 2`

## Actor System
- Max 6 visible actors per room
- Y-sorted sprite multiplexer
- 4 discrete depth/scale levels based on walkbox zones (100%, 85%, 72%, 60%)
- Fixed-point 8.8 positions for smooth sub-grid Y movement
- Prebuilt costume frames (no per-frame composition)

### Sprite cell anchoring

Costume frames are rendered at build time into 12x42 game-px cells
(`tools/graphics/render_costume.py scale_figure_to_cell`), **anchored by the costume
ORIGIN** — the feet hot-spot SCUMM positions every cel against via its
rel_x/rel_y offsets — not by the content bounding box. The origin lands at
cell column `CELL_ANCHOR_X = 6.0`, bottom row `CELL_ANCHOR_Y = 41.0`. The
runtime pins that point on `(actor_x, actor_y)`:

- X: sprite registers address the cell's LEFT edge, so every actor draw
  site subtracts `ACTOR_HALF_W = 6` game px before `game_to_sprite_x`
  (mirroring the cursor's `CURSOR_HOTSPOT_X` compensation).
- Y: `ACTOR_FOOT_Y = 41` puts the cell's bottom row on `actor_y`.

These constants form a triad — `CELL_ANCHOR_X/Y` (render_costume.py),
`ACTOR_FOOT_Y`/`ACTOR_HALF_W` (game.c), and the `ACTOR_FOOT_Y`/
`ACTOR_HALF_W` equates in `game/npc_masks.s` (plus the hardcoded −12/−41 in
`game_change_room.s`) — and MUST move together. Walk-behind masks use the
same expressions, so draw and mask stay pixel-aligned. History: bbox-centred
cells + left-edge pinning drew every sprite actor ~6 px right of its logical
position, plus a per-costume/per-facing ±1–3 px error.

### Box locks gate the DESTINATION, not the path

`setBoxFlags(box, 128)` sets `kBoxInvisible`, and in SCUMM v4/v5 that flag is
read in exactly ONE place: `Actor::adjustXYToBeInBox()` — i.e. when choosing a
destination box.  Pathing runs through `getNextBox()`, which reads the BOXM
matrix straight out of the room resource, so an actor standing in, or walking
through, a locked box is completely ordinary.  The only thing that makes a
lock affect a path is an explicit **`createBoxMatrix()`**, which rebuilds BOXM
via `areBoxesNeighbors()` (false the moment either box is invisible).  In MI1
that is rooms 7 and 39 and nothing else.

SCUMM64's walkbox BFS used to mask locked boxes unconditionally — the behaviour
you get if `createBoxMatrix()` ran every frame.  It is right for the layout
rooms and wrong everywhere else, and it is not a cosmetic difference: room
12's entry script locks boxes 9-12 while the monkey head is shut, and SC_091
parks the ego at SCUMM64 (438,80) — inside box 11, whose only neighbour, box 10,
is also locked.  Every click then resolved to "no path" and the player was
sealed in with no way out.

So the mask is room-conditional: `box_locked_path` (gfx/walkbox_asm.s) is used
by the two BFS call sites and consults the live flags only for rooms that
rebuild their matrix.  **Destination selection — `walk_snap_impl`,
`walk_snap_aabb_impl`, `target_near_locked_box`, `walk_snap_to_reachable` —
still calls `box_locked` in EVERY room**; that half *is* `adjustXYToBeInBox`
and was already faithful.  Which rooms rebuild is game knowledge, derived from
the IR by `tools/unpack/extract_box_matrix_rooms.py` into
`data/<game>/box_matrix_rooms.json` and emitted as `GAME_BOXMATRIX_ROOMS`.

### The ego's box is the walker's stored box

ScummVM answers `getActorWalkBox` and the scale/z-mask box (`setupActorScale`,
`getMaskFromBox`) from the stored `Actor::_walkbox` and never recomputes it.
SCUMM64 recomputed both by containment on every pass, and SCUMM's v<=5 inside
test is four one-sided slope checks, so it fails on box EDGES -- where walks
end, and the whole way along room 33's 2-px-tall boxes.  Each failed query
paid a full box scan, and `getActorWalkBox` the proximity snap on top: ~15%
of a walking pass in room 33 (its LS_202 polls the box every pass), the scale
lookup ~5% in every room.

Now, after each slot-0 `walk_update`, Bank 8's dispatcher stamps where the
walker put the ego and the box it had him in (`EGO_BOX_STAMP`, $1BEE-$1BF4:
x, y, box, room, stepped flag).  `walk_find_ego_box_impl` returns that box
while the ego is at exactly that spot in that room, and otherwise looks as
before; `ego_setup_scale` goes through the same lookup
(`rom_walk_find_ego_box`).  Anything that moves the ego without the walker
(putActor, room entry, a loaded game) changes x/y or room, so the stamp just
misses -- no invalidation hooks.

The walker's `WS_CURRENT_BOX` therefore has to be right, which it was not:
- `@direct_walk` (no box path) left the previous walk's box there and in
  `WS_PATH[0]`; it now sets both to NO_BOX (room 18's jungle exit,
  `getActorWalkBox(ego) <= 4`, read a stale box and ignored the click).
- arriving at the final target after the last crossing re-ran the waypoint
  block, pushed `WS_PATH_INDEX` past `WS_PATH_LEN` and read `WS_PATH[len]`, a
  byte from an earlier walk (now clamped).

Room 33 walk: 4.29 -> 3.86 s/100 px.  Mid-walk the box still lags one pass
at each crossing (the walker sets it on the pass after it reaches a
crossing point), as before.

### Who gets the two NPC slots (costume 0 and limits.yield_costume)

With both NPC slots held, a position `putActor` for a third actor evicts slot
1 (`drain_putact.s`), except where `apos_victim` (`actor_pos.s`) says no: a
costume-0 newcomer never evicts, and a costume-0 occupant yields its slot to a
visible newcomer.  `game.json limits.yield_costume` (a number or a list of up
to two) gives effect costumes the same rules (`GAME_YIELD_COSTUME` /
`GAME_YIELD_COSTUME2`, tested in `apos_hid`), so the effect shows while a slot
is free and is skipped when it would take a character's.  Loom sets [4, 149]:
the draft sparkles (learning a note, casting a draft), which took Chaos's or
the swan's slot in the ending, and room 47's water ripples, which took the
talking swan's.  An actor drawn by a planted
row gives its slot up once its figure shows (rule 2, `anim_npc_tick`), and an
actor_obj_map `"hidden"` actor never takes one.

### Actor placement snap and the IgnoreBoxes class

`npc_snap_slot1/2` (game.c, called from `drain_putact.s`) snap a spawned
NPC's position to the nearest unlocked walkbox — EXCEPT for actors whose
SCUMM **class 22 (IgnoreBoxes)** is set. ScummVM's `Actor::classChanged`
maps `setClass(actor, ±22)` to `_ignoreBoxes`, and `adjustXYToBeInBox`
returns the raw position for such actors; SCUMM games plant static NPCs
off (or on locked) walkboxes exactly this way (MI1: troll, storekeeper,
lookout, citizen). Snapping them drags them visibly off their scripted
spots.

Plumbing: the flag is one
bit of the per-actor class byte `VM_ACTOR_CLASS[16]` (romcall.h; VMSTATE
`$414D`, so Bank 17, Bank 8 and MAIN all read it, and saved as SAV_VERSION 9
region 8). The byte holds what ScummVM keeps for the three actor classes:

| bit | meaning | written by |
|---|---|---|
| 0 | class 20 NeverClip (`_classData`) | `setClass(a, ±20)` |
| 1 | `_forceClip != 0` | `setClass(a, ±21)` (v3/v4), cleared by Init / class 0 |
| 2 | `_ignoreBoxes` | `setClass(a, ±22)` (v3/v4), cleared by Init / class 0 |
| 3 | class 21 in `_classData` | `setClass(a, ±21)`, read by `classOfIs` |
| 4 | class 22 in `_classData` | `setClass(a, ±22)`, read by `classOfIs` |

- The converter (`scumm2mi64.util.emit_actor_class`) lowers every
  `setClass` of class 0/20/21/22 whose target is a literal actor or a
  variable to `OP_ACTOR_CLASS` ($9C c): the actor comes off the eval stack,
  c is the SCUMM class byte ($7F = class popped too, `$40|cls` =
  `classOfIs` query). Bank 17 pops the operands; the body is Bank 18's
  `vm/conv_actor_class.s`. A v5 game would route only class 20.
- `actorOps Init` clears bits 1 and 2 in the VM (ScummVM `initActor`).
- `class_alloc` never allocates a class bit for `(actor, 20/21/22)`;
  the bits the old `(actor, 22)` pairs held are `retired_bits` in
  `patches.json` so every other pair keeps its position.
- Readers: `walk_ignores_boxes` (Bank 8 walk) and `actor_ignores_boxes`
  (game.c, the putActor / spawn snap).

### Ego draw gate: actor room vs current room

ScummVM draws an actor only while its `_room == _currentRoom`
(`putActor` toward another room on a visible actor calls `hideActor`);
the cutscene idiom `putActorInRoom(ego, 0)` therefore hides ego. SCUMM64
tracks ego's `_room` at `ACTOR_ROOM_TABLE+1` (`$1CD1`, maintained by
`game_change_room.s` and the PUTACT drain, read by `OP_FOLLOWCAM`) and
the draw paths gate on it:

- `game.c update_actor`: if `$1CD1 != current_room`, ego sprites 1+2 are
  disabled and the visible-flag reset (same shape as the throw-costume
  suppress path).  The same arm honours `ego_reveal_hold`:
  `handle_room_change` sets it after `game_change_room`, `vm_msg_and_tick`
  clears it after the next VM tick, so the ego's sprites stay off until the
  script that loaded the room has run its post-`loadRoom` slice — SCUMM
  draws the first frame of a room only after that slice.  The ego's
  `setCostume` is a mailbox (`VM_EGO_COSTUME_PENDING`) drained at the end
  of the pass into `ego_costume`, which the planted row's costume gate
  reads, so a decision taken any earlier sees the OLD costume: that was one
  frame of the standing sprite on the beach (CO_072) and in the galley
  (CO_110).
- `game_change_room.s` room-entry tail: cursor-only, always.  It no longer
  switches the ego's sprites on (nor prefills their cells); `update_actor`'s
  forced refresh on its first enabling pass does that.  The sprites are off
  for the whole load, so the extra pass is not a visible delay.

The deliberately-stale mirror after a bare `loadRoom` (SC_120 world map)
is honored: ego is correctly NOT drawn on the map, and
`followCamera(ego)`'s cross-room bounce still works because the gate
affects drawing only, never the mirror itself.  A bare `loadRoom` leaves
the ego's `_room` exactly as scripts last set it — including a
`putActorInRoom(ego, …)` by the OLD room's exit script, which runs inside
the change.  `game_change_room` used to restore the value
OP_LDROOM had snapshotted, undoing that put: MI2's cliff view (room 59,
SC_055) then left the ego "in" 59 and the seagull cutscene's
`actorFollowCamera(ego)` stranded the player there.

### Full-size characters (`game.json "tall_sprites"`, Zak)

`GAME_TALL` builds use sprites 1-3 for the ego (a head over a "T" of two
double-height body cells) and 4/5, 6/7 for the NPC slots (head + one
double-height body cell), 63 rows instead of 42. The shape sits in byte 63 of
the head cell. Other games keep 1/2, 3/4 and 5/6. Body cells store 21 rows
shown twice (`$D017`), so the head keeps full detail and the body loses half
its vertical detail; Zak's figures are 64-71 rows tall, which the 42-row pair
shrank to 60 %. See `src/game/tall.inc`.

### The ego object and the actor it represents

The ego is a built-in object: sprites 1/2, walker 0, `_actor_x/_actor_y`,
`_ego_costume`, `_ego_facing`. In most games it is actor 1, always. A game
with `game.json "ego": {"dynamic": true, "playable": [...]}` (Zak) can hand
it to another playable actor:

- `VM_EGO_BOUND` (VMSTATE, address from `game_limits`) names the actor the
  object represents. Every "is this the ego?" test goes through
  `game/ego_bound.inc` (`EGO_CMP`, ... / `EGO_ACTOR_ID` in C), which is the
  plain `#1` in other games. **Use the macros in new code.**
- Writing `VAR_EGO` binds nothing. `actorFollowCamera` of a playable actor,
  or `loadRoomWithEgo`, does (`game/ego_bind.s`): the old actor is parked in
  the per-actor tables, the new one is loaded from them, and the inventory
  script runs. An actor that is not playable never binds; the camera follows
  it as an NPC (`cam_gate.s cam_follow_x`).
- The converter then keeps `Var[1]` a runtime value. Literal-only actor
  operands use `$FF` = pop from the eval stack (`util.EGO_OPERAND_POP`).
- The tables, facing and binding are a save region (`EGO_SAVE_END`).

Design and test record: `docs/plans/plan_zak_fmtowns_v3.md` §2 and "M5 result".

### Sentence stack (`dialect.sentence_stack`, Zak)

ScummVM's `_sentence[]` is a stack: doSentence pushes, and the top runs once
no unfrozen sentence script is running. SCUMM64's mailbox (`SENT_MBX_*` +
`VM_PENDING_SENTENCE`) holds one. With the flag, `OP_DO_SENTENCE_ARGS` first
pushes a still-pending mailbox to `SENT_STACK` (VMSTATE), and
`check_pending_sentence` pops it when `sentence_busy` is clear. Other games
keep the single mailbox.

### Untouchable (class 24) is global state

ScummVM's `_classData[]` is game-wide; SCUMM64's untouchable mask (`$CEC4`,
one bit per index in the room's object list) is rebuilt from the static
class table on every room entry (`obj_class.s _obj_seed_untouchable`).
Runtime `setClass(obj, ±24)` changes survive through the **global class-24
store** (`gfx/conv_class24.s`, Bank 18 ROMH):

- `build_crt.py build_cl24_table` lists every object a converted script
  literally setClass(..,24)'s (MI1 130, Loom 141; cap 152) into the table at
  `$A980`.
- `CL24_VALID` / `CL24_VAL` (19 B each, `$1D20` / `$1D33`) record "changed
  at runtime" and the current value per listed object.  They live in the
  retired BIT_VARS block, which is already in the save vector and zeroed at
  boot — zero means "use the static class", so the save format did not change.
- `conv_untouch.s` records every change (`cl24_set_hook`); the
  `CONV_FUNC_PERSIST_INJECT` dispatch re-applies the recorded values to the
  fresh mask on room entry (`cl24_inject`).

Before it, only a runtime CLEAR on a compact id (< `MAX_OBJECTS`) survived a
room reload (`obj_state` bit 5, still in place).  Loom's room 9 could not be
left after its egg scene (SC_47 reloads the room after opening the exit);
MI1's Meathook visit needed two attempts.  ScummVM's `isPlayer()` is the
Player CLASS (23 in small-header games), not "is the ego" — SCUMM64's
`box_locked` still uses the latter (`WALK_ACTOR_ID` vs `VAR_EGO`).

## Animated Bitmaps vs Actor Sprites

**Key C64 Constraint**: The original SCUMM engine treats both characters and animated background elements (fire, torches, water) as "actors" with costumes. On C64 with only 8 hardware sprites, we must differentiate:

### Actor Sprites (Hardware Sprites)
True characters that move around the game world:
- Walk between positions, appear in multiple rooms
- Use pathfinding and walkbox logic
- Need sprite multiplexing for Y-sorting
- Examples: Guybrush, the lookout, storekeeper, pirates

### Animated Bitmaps (Bitmap Region Animation)
Static decorative elements with looping animation:
- Fixed screen position (no walk logic)
- 2-4 frames cycling on a timer
- Draw directly to screen bitmap, no sprite slot used
- Examples: Fire/torches, water ripples, flickering lights, flags

**Identification Criteria** (SCUMM actor is actually an anim bitmap if):
1. Costume used in only one room
2. No `walkActorTo` calls for this actor
3. Has looping `animateCostume` call
4. Often uses `Scale()` to fit scene (e.g., distant fire at Scale(128))

**Example - Room 38 Lookout Fire**:
```
ActorOps(3,[Init(),Costume(48),Scale(128)]);  // Costume 48 = fire, only in room 38
putActor(3,134,97);                            // Fixed position
animateCostume(3,3);                           // Looping fire animation
startSound(Var[85]);                           // Fire crackling sound
```
This should be converted to an animated bitmap, not an actor sprite.

**Implementation Approach**:
- Store as small bitmap regions in room bundle (new section type)
- Fixed screen coordinates (no sprite positioning overhead)
- Frame cycling in game loop (every N frames, configurable)
- Direct bitmap writes (faster than sprite rendering)
- Companion sound ID for ambient audio

**Benefits**:
- Frees sprite slots for actual characters
- Lower CPU overhead (no sprite multiplexing)
- Smaller memory footprint (no costume/walk data)
- More authentic C64 aesthetic (bitmap animation was common)

**TODO**: Add anim bitmap support to:
1. Room bundle format (anim bitmap section)
2. Converter tools (detect static actors, extract frames)
3. Game loop (frame cycling logic)

## Z-Plane Sprite Masking (Prince of Persia C64 Technique)

Sprites can walk behind foreground elements (poles, boats, etc.) using per-pixel masking.

**Mask Data Format** (`mask_vX.bin`):
- Byte 0: `y_start` (first scanline with mask)
- Byte 1: `y_end` (last scanline with mask)
- Bytes 2+: 20 bytes per row (160 pixels, 1 bit per game pixel, MSB first)

**Key Implementation Details**:

1. **Hires vs Multicolor Resolution**: Sprites are hires (8 VIC pixels = 4 game pixels per byte), mask is multicolor (8 game pixels per byte). Each mask bit expands to 2 sprite bits via 16-entry lookup table.

2. **Double Buffering Required**: Use tape buffer (`$0340-$03BF`) as temp storage, not sprite memory. Flow:
   - Copy original sprite → temp buffer
   - Apply mask → temp buffer
   - Copy masked result → display sprites
   This prevents flicker (unmasked state never visible).

3. **16-bit Multiply for Row Offset**: Mask rows can be 80+, so `row * 20` exceeds 255. Must use proper 16-bit math with `rol` to track carry.

4. **ROM Module Location**: Mask assembly routine in Bank 4 (`mask_sprite.s`); single-room mask data at offset `$1400` in view banks; wide-room masks column-packed into column-bank ROMH (next item).

4b. **Wide rooms: a rolling 20-column window.**  A wide room's mask is stored per byte-column (solid top run,
   raw middle, solid bottom run; `tools/build/mask_columns.py`).  `$C000` holds
   `y_start, y_end` and 144 x 20 B of rows, but as a RING: mask column `c`
   lives at buffer column `c mod 20`.  When the camera crosses an 8-px
   boundary, `load_wide_mask()` passes the offset the buffer holds and Bank
   18's `gfx/mask_wide_rom.s` decodes only the column that entered (~4.4k
   cycles; a full rebuild — room entry, camera jump, after the fullscreen
   dialogue menu — pre-fills the rows with the mask's `fill` byte and decodes
   20 columns, ~45-100k).  ROM reads go through a 62 B RAM helper at `$0AC2`
   (strided copy, EF shadows first); the loader's state block is
   `$0B20-$0B33`.  The reader derives the ring position itself:
   logical window byte `j` is at buffer column `(scroll_x >> 3 + j) mod 20`,
   and window px = screen px + `(scroll_x & 7)`.  Single rooms have
   `scroll_x = 0`, so their row-major buffer is the same layout.
   **Anything that dumps `$C000` in a wide room sees rotated columns.**

5. **Which actors are masked** (ScummVM `drawActorCostume`, v4/v5): class 21
   AlwaysClip always, class 20 NeverClip never, otherwise the mask of the
   actor's walkbox (`getMaskFromBox`; build_room packs it into the box's
   static flags byte, read by `box_zmask`). A mask-0 box is never clipped.
   The ego latches `ego_zmask` in `ego_setup_scale`; an NPC slot reads its
   stored box `NPC_BOX` (`npc_masks.s npc_clips`). SCUMM64 has one z-plane, so
   masks 2/3 clip against it.

See [toolchain.md](toolchain.md) for workflow to add z-masks to new rooms.

## VM/Script System

Minimal bytecode VM (not full SCUMM v5, only the MI1 subset needed). ~50 core opcodes covering flow control, vars/flags, room/object/inventory, actors, text/UI, audio. Runs from EasyFlash ROM (Bank 17, 16KB: ROML $8000-$9FFF + ROMH $A000-$BFFF).

### Script Slots

8 concurrent script slots (cooperative multitasking). Each slot has a 7-byte structure:

| Field | Size | Description |
|-------|------|-------------|
| pc_lo/hi | 2 | Program counter (offset into script bytecode) |
| state | 1 | EMPTY(0), RUNNING(1), WAITING(2) |
| wait_type | 1 | What the slot is waiting for |
| delay_lo/hi | 2 | Delay counter / phase-1 result stash |
| rom_bank | 1 | EasyFlash bank for ROM-based scripts |

Slot storage is split across two RAM regions:
- **Slots 0-3**: $CF31-$CF4C (28 bytes, in ROM parameter area)
- **Slots 4-7**: $1F20-$1F3B (28 bytes, high RAM below bitmap)

Per-slot local variables (4 locals × 2 bytes each):
- **Slots 0-3**: $023A-$0259 (32 bytes)
- **Slots 4-7**: $1F3C-$1F5B (32 bytes)

### Locals

SCUMM gives every script instance 16 locals (v3-v5).  A VM slot (16 of them
today; the table above predates slots 8-15) holds them in two tiers:

- **Local[0..6], native, every slot.**  Local[0..3] in 8 B per slot
  (`$023A` slots 0-3, `$407C` slots 4-7, `$1578` slots 8-15); Local[4..6] in
  6 B per slot (`$3F43` slots 0-7, `$15B8` slots 8-15).  One source:
  `src/vm/vm_local_tables.inc`.
- **Local[7..MAX_LOCAL], a per-slot frame.**  A script whose top local is 7+
  starts with `OP_LOCALS` (`$A7`, 1 byte; emitted by
  `tools/convert/scumm2mi64/high_locals.py`).  It claims one frame of
  `2*(MAX_LOCAL-6)` bytes from a pool of `LOCAL_FRAMES` at `$1D46-$1D9F`
  (`game.json limits.max_local / local_frames`; MI1 11/9, Loom 10/11), zeroes
  it, and maps it in `LF_MAP` (`$1FD0`, one byte per slot: the frame's low
  address byte, 0 = none).  A full pool makes the started script wait at that
  opcode, so engine-side starts never block.  `OP_LDL/OP_STL` and the
  local-array opcodes (ext_hi 0) then reach the frame; without one they read
  0 and drop writes.
- **Lifetime is lazy:** a frame belongs to whichever ACTIVE slot points at
  it.  `vm_find_and_init_slot` clears the new slot's map entry, so no stop /
  kill / room-kill path needs a hook; `chainScript` moves the entry with the
  native locals.  Two instances of one script hold two frames — the
  shared-global pool this replaced could not (`docs/archive/plan_vm_high_locals.md`).
- Locals are not saved.  The frames sit inside saveload region 1, so a load
  rewrites them under any script still running — no worse than the pool
  globals they replaced, which were saved too.

### Eval Stack

Shared 16-bit eval stack at **$1F6C-$1F7B** (8 entries). Stack pointer at **$CF30** (STACK_PTR). The eval stack is **global, not per-slot** — STACK_PTR is reset to 0 at the start of each slot's execution per tick. This means computations must complete within a single tick or values are lost.

### Scheduler / Opcode Yield

Each tick the VM walks the slot table and runs every RUNNING slot until it
yields (`vm_run_all_slots`, vm/vm_slot_helpers.s). A **round-robin budget**
exists — service at most N slots per tick, resuming where the last tick
stopped — but **the default is unthrottled (N = 15, i.e. all of them)**.

State is packed into one byte, `VM_RR_STATE` ($CF91): **high nibble = budget**
(0 selects the built-in default, so an uninitialised byte cannot wedge the VM),
low nibble = the round-robin cursor. Poke the high nibble to retune live —
`> cf91 30` is budget 3, `> cf91 f0` is the shipping default. main() seeds it
to 0.

The budget is kept but off because it optimises the wrong thing. Throttling
does buy frame rate (measured in the bar, interleaved, populations matched:
3.19 passes/s unthrottled, 4.26 at budget 3, 6.88 at budget 1) but a click is a
CHAIN — SC_004 → sentence dispatch → walk/verb — and every link waits its turn,
so what a player feels is the PER-SLOT service rate, `fps x budget / running`.
That falls 1.7-3.0x. In play the throttled build felt clearly worse. A smarter policy could still use the mechanism: service
slots that just became runnable first, and spend the leftover budget
round-robin on the long-running animation pollers.

**There is no opcode cap.** A slot runs until it hits an explicit yield point:

```
breakHere / OP_YIELD          →  yield, slot stays RUNNING
delay(n)                      →  yield, slot becomes DELAYED
WAIT_* (walk, camera, NPC,    →  yield, slot becomes WAITING
        dialogue input)
STOP / LOAD_ROOM              →  yield out
yield-on-condition opcodes    →  classOfIs, getDist &c. park the slot until
                                 their result arrives
```

An old 28/40-opcode cap and its 160/240 replacement were both removed
(vm/vm_fetch.s). SCUMM's dispatch model expects a script to
run a whole iteration between yield points, and capping it mid-loop let another
script race the global scratch var the loop was counting on — that is what
deadlocked SC_014's dialogue choices and corrupted SC_022's ~600-opcode setup.
`VM_OPCODE_COUNT` ($CFE1) is still incremented inline by the dispatch loops but
no longer gates anything. `NO_YIELD_GUARD` ($CFD5) remains: OP_STG arms it to 4
when writing Global[0], protecting the `STG V0 … consumer` staging window.

Since a yield leaves the slot RUNNING with its saved PC parked at the same
instruction every pass, **a slot the scheduler never services is
indistinguishable from a healthy poller** from outside the engine. That is not
hypothetical — a scan off-by-one once starved slot 15 forever and read
as a 1.25x speed-up. `make SLOTPROF=1` adds per-slot service counters
(vm/slotprof.inc) and `tools/perf/perf_fps_sampler.py verify` turns them into a
pass/fail check; run it before and after ANY change to `vm_run_all_slots`.

**A nested callee that parks on a query parks its caller too.**
`getDist` is answered by the main loop, a tick later.  When a NESTED callee parks on
it, `vm_run_slot_until_idle` sets the caller `WAITING` on `WAIT_NESTCHILD`
(18, child slot in DELAY_LO) instead of letting it run on — SCUMM's
`runScriptNested` never returns there.  `vm_tick_phase1`'s census releases
the caller as DELAYED 1 once the child is no longer parked (or is frozen), so
the child runs first.  Without it Loom's SC_26 stopped every SC_7 mid-getDist
and no draft could be cast.

### Timing: the wall-clock frame clock

One main-loop pass is **not** one frame. The loop is frame-gated
(`pass_gate`, game/obj_class.s, at the top), so a pass is at least one video
frame, but a real pass spans 4-16 frames in gameplay and up to ~46 in a
script-heavy room — measured 11.5 passes/s idle, 3.1 while scrolling, 1.1-4.5
in the SCUMM bar.

**The gate.**  A pass starts once (a) the 50 Hz CIA
tick has advanced since the last pass started, and (b) the beam is in the
border (line >= 251, or < 50).  (a) is the property that matters: the VM
advances script delays by >= 1 tick per pass, so two passes in one frame
would run scripted timing fast.  (b) only keeps a pass from starting
mid-screen.  It replaced a wait for raster 251 at the END of every pass plus
`wait_raster(50)` at the top (which also fires at PAL line 306, since only the
low byte is compared), i.e. every pass started in the vertical blank and paid
the time from wherever it ended to line 251: ~13k cycles, ~8% of a walking
pass.  Nothing at the start of a pass is raster-timed (fine scroll is always 0;
sprites and the column shift run later at any line).

**Scrolling passes run one script.**  On a pass where the screen
scrolled (scroll_x changed; not in a cutscene), the VM services ONE running
script, round-robin (`vm_scroll_budget` in game/vm_msg_tick.s sets
`VM_SCROLL_BUDGET` $1BF5; Bank 17's `_vm_run_all_slots` reads it as the tick's
budget).  Phase 1 still counts every waiting script's delay every pass, so
script time is unchanged; a running script just gets a turn every N-th
scrolling pass.  Bar pan 3.96 -> 4.81 col/s, room 33 walk 3.84 -> 3.41
s/100 px.  Two weaker forms were measured and rejected: half the running
scripts per tick (+9%, not felt) and skipping the whole VM tick every other
pass (+17%, but the camera's column steps alternated long/short: visible
stutter).  A GLOBAL round-robin budget was tried and reverted because it
slowed clicks (vm_slot_helpers.s);
this one applies only while the screen moves.

`game/frame_clock.s` publishes **two different steps per pass**, because the
original engine paces its two kinds of timer differently and so must SCUMM64:

| consumer | step | why |
|---|---|---|
| message dismiss / wait timers (`bmptext.c`, `ui_tick`) | `_frame_elapsed` — measured 50 Hz ticks, clamped [1..50] | **wall clock.** A line must be readable for N *seconds* |
| VM `delay` countdown (`vm_tick_phase1.s`) | `SCRIPT_DELAY_STEP` ($CF90) = `min(_frame_elapsed, clamp(Var[19], 1, 15))` | **nominal engine tick**, mirroring ScummVM's `decreaseScriptDelay(delta)` |

**How long a message stays up.** Speech uses SCUMM64's own timer (2 s + 15 ms
per char, capped at 4.8 s) unless game.json `text.charinc_var` names a
VAR_CHARINC (Loom: ScummVM's `60 + len * VAR_CHARINC` jiffies, all text).
`text.narrator_charinc` gives NARRATOR lines alone (actor-255 prints) that
SCUMM talk delay, 16-bit and uncapped (`gfx/bmptext_timer.s`): MI1's
SC_117/118 "Meanwhile" captions sit under a script `delay 480` and are cleared
by the script itself, so the speech timer dropped them halfway. MI1 sets 4,
ScummVM's default VAR_CHARINC.

**Message pages.** The runtime wraps at the first space at or past
`GAME_TEXT_WRAP_COL` (MI1: 25) and pages every 5 rows (the background save
window). A message that would spill onto a second page is laid out by the
converter instead (`scumm2mi64.util.widen_overflowing_page`): broken at the
narrowest width up to 38 columns that fits one page and prefixed
`WIDE_TEXT_MARKER` ($02), which turns the runtime wrap off for it
(`MSG_WRAP_COL` $09D8). MI1 has three such messages: SC_118's caption
(it used to show "anchor." alone on a second page), one SC_161 line and the
room-30 store note.

The clock is CIA1 Timer B, armed at boot by `snd_irq_install` (TA free-runs at
one 50 Hz tick — a PAL frame's duration, latch 19655 on PAL and 20403 on NTSC,
picked at boot by `snd_set_tick_latch` — and TB counts TA underflows DOWN from $FFFF); `frame_clock_tick()`
derives both steps from `(frame_last - $DC06) & $FF` once per pass. Only the
script step needs a shared address — it is the one value bank-17 code reads,
and page $CF is plain low RAM so it reads the same from MAIN, bank 17 and any
ROM bank. `Var[19]` is `VAR_TIMER_NEXT`, a **reserved SCUMM engine global**
(MI1 sets 6 at boot and retunes it per scene), so a script that changes the
tempo retunes SCUMM64 with it.

**PAL and NTSC run the same cart.** The engine is pass-paced, not
frame-locked, so the only standard-specific facts are the tick latch above and
the music raster IRQ's two compare lines (`snd/snd_irq.s`: 120 and 252). Every
VIC raster compare must stay **< 256** — NTSC has only 262/263 lines, so a
compare >= 256 never matches there (the old line 276 silently killed the music
IRQ on NTSC hardware). A ca65 `.assert` enforces it; see
`docs/archive/plan_pal_ntsc_support.md`.

Why scripts are deliberately *not* wall-clock: SCUMM advances script delays by
a fixed nominal tick per pass and then sleeps so the pass really lasts
`delta/60` s. SCUMM64 cannot hit that rate in script-heavy rooms, and advancing
delays by measured time there makes every delayed script "always ready" — it
runs on *every* pass instead of every Nth, per-pass VM work rises without
limit, and the loop rate collapses, taking the cursor and the walker (which
step once per pass) with it. Measured in the SCUMM bar: 4.3 passes/s with a
step of 1, 3.6 with the nominal 5, 2.1 with measured elapsed. The nominal tick
keeps the original's graceful degradation: animation cadence suffers first,
input latency last.

Before the wall-clock frame clock, *all* timers counted passes
with constants written as if a pass were 1/60 s, so a "2 second" message held
for 10-33 real seconds. Note what stays per-pass by design: **actor stepping.**
SCUMM moves an actor `speedx` units per loop iteration (MI1 runs its loop at
10 Hz), and SCUMM64's walker likewise steps 4 game px per pass — so walk speed
still scales with the loop rate, exactly as in the original.

**Cadence/debounce counters are NOT durations** and stay per-pass: the ego
mouth-flap timer, cursor pulse, `ui_restore_delay`, skip-input edge detection,
`SND_PUMP_CTR`.

### Phase 1 / Phase 2

Each tick has two phases:

**Phase 1** (`vm_tick_phase1.s`, assembly): Checks all WAITING slots for completion of their wait condition (delay expired, walk finished, dialogue selected, etc.). Transitions WAITING→RUNNING. Results are stashed in the slot's delay_lo/hi fields and flagged in PHASE1_RESULT_BITS ($CFE2). The actual eval push happens at the start of Phase 2 via `vm_slot_push_pending()`.

**Phase 2** (`vm_rom.c`): Executes opcodes for each RUNNING slot up to the yield limit.

### Assembly Helpers (vm_fetch.s)

Several critical operations use assembly to avoid cc65 ROM bugs:

| Function | Purpose |
|----------|---------|
| `vm_fetch_byte` | Read script bytecode (ROM or RAM) |
| `vm_eval_push/pop` | Push/pop 16-bit values on eval stack |
| `vm_binop_read/write` | Read operands / write result for binary ops |
| `vm_read/write_global` | Access 256 × 16-bit globals at $CC20 |
| `vm_read/write_local` | Access per-slot local variables |
| `vm_byte_cmp` | Safe byte comparison (see below) |
| `vm_check_yield` | Stack-aware opcode yield (see above) |
| `vm_fetch_byte_param` | SCUMM v5 variable-encoding parameter fetch |

### cc65 ROM Comparison Bug

cc65's `>`, `<`, `>=`, `<=` operators between two volatile memory operands generate runtime library calls (`tosgtax`, `tosltax`, etc.) that **fail in EasyFlash ROM context**. The `==` and `!=` operators work (inlined as CMP/BEQ), and comparisons with immediate constants work.

**Fix**: `vm_byte_cmp()` uses native 6502 CMP instruction. Stores 3-way result to CMP_RESULT ($CFF8): 1 = GT, 0 = EQ, $FF = LT. C code then checks `CMP_RESULT == constant` (which works). Applied to GT, LT, LE, GE opcode handlers in vm_rom.c.

### Scene clicks: the input script commits, the sentence script walks

A click in the game view goes `handle_input` → the personality's
`ui_scene_click()`. Both personalities now follow SCUMM's `checkExecVerbs`:
the click goes straight to the input script, and the **sentence script walks
the ego**. Nothing on the C side walks to an object or waits for the ego to
arrive.

- **MI1** (`pers/mi1/ui_pers.c`): resolve the actor (its object id, via
  `npc_slot0/1_obj_id`) or object under the cursor, then
  `ui_commit_scene_click(id)`, which writes Var[108] (or Var[109] when Var[110]
  is awaiting a second object) and runs SC_004 nested. SC_004 `doSentence`s;
  the engine starts SC_002 next tick, and SC_002 does
  `walkActorToObject` / `WaitForActor` / `getDist <= 16` (class 8: no walk;
  class 10: walk to `VAR_VIRT_MOUSE`; GIVE to an actor: `walkActorToActor`)
  before it runs the verb. The C verb display resets at click time unless
  SC_004 left the sentence waiting for its second object. An **empty-space**
  click still walks in C (`rom_walk_snap` + `walk_edge_nudge`), and then also
  commits obj 0 to the input script in every room. That commit is what cancels
  a sentence in progress: the stock SC_004's walk-to branch runs
  `doSentence(STOP)`. Its `walkActorTo(VIRT_MOUSE)` is dropped in stock-SC_004
  rooms so the C walk stands.
- **Loom** (`pers/loom`): posts area 2 to SC_5/SC_6, which walk themselves.

MI1 used to walk the ego to the object in C and commit the sentence on
arrival (`pending_verb`/`pending_object`, an arrival check in
`update_actor`, a class-8 skip and a (0,0) walk-point fallback that imitated
SC_002); clicks now commit at once and the game's SC_002 does the walk.

**Walk mailboxes are single-slot.** `walkActorTo` (`VM_PENDING_WALK`) and
`walkActorToObject` / `walkActorToActor` (`VM_PENDING_WALKOBJ`) each hold one
request, which the main loop drains after the VM tick. ScummVM starts a walk
inside the opcode, so it has no such limit. A second walk for a **different**
actor in the same tick therefore yields without advancing its PC and retries
next tick, instead of overwriting the first. `OP_WALKDIST` waits for an empty
WALKOBJ mailbox, so it always runs in the same dispatch as its WALKOBJ. The
WALKOBJ drain starts an ego walk directly rather than re-queuing it through
`VM_PENDING_WALK`. Before this, SC_033's `walkActorTo(ego)` on MI1's island
map could lose its slot to LS_200's monkey walk in the same tick. The exit
then ran SC_034's relative `putActor` from the ego's unmoved spot. The C
pre-walk had been hiding the loss. `game.json` `wait_for_queued_walkobj`
(both games) makes `WaitForActor(ego)` hold for a WALKOBJ that is still queued.

### Reserved SCUMM Globals

SCUMM64 claims SCUMM globals for converter and engine mechanisms. **The canonical,
machine-checked registry is `tools/convert/scumm2mi64/global_registry.py`** — its
`check_disjoint()` runs at the top of `convert_scripts.py` and
`build_global_scripts.py`, so two mechanisms claiming the same global fail the
build. (That check exists because it happened: the high-local
overflow pool claimed Global[176], where the class-bit pins already lived, and
SC_002 clobbered the troll/meat/cake class flags on every actor-targeted
sentence.)

**Placement is per game**: every role's slot
numbers live in `data/<game>/game.json` `"global_space"` — read by
`tools/convert/scumm2mi64/global_space.py` for the converter and by
`tools/build/gen_game_limits.py` for the engine (`GS_*` in `game_limits.{h,inc}`,
behind `romcall.h`'s `VAR_VIRT_MOUSE_*_SLOT`, `LDROOM_VAR_SCRATCH`,
`VM_DLG_SLOT_*`, `VM_VAR193_*`). The prep overlay is per-game in
`patches.json`, the save mailbox and the Local[7+] frame pool in `game.json`
`limits`.
`python3 tools/checks/check_global_space.py [--game G] [--propose]` checks a
placement against the game's own reachable script usage and lists free slots.
Still engine-fixed: arg staging `Var[20..24]` (`$CC48` in asm; games remap
their own 20..24 users away). The table below is **MI1's** placement; Loom's
is in its `game.json` (bits alias `Var[214..221]` with base 0, the rest in
`Var[222..231]`).

Summary of claims (see the registry for authoritative members and rationale):

| Claim | Globals | Purpose |
|-------|---------|---------|
| bit pool | `Var[140..175]` | SCUMM `Bit[0..575]` packed 16 bits/global (`global_space.bit_vars`: `Bit[n]` → `Var[base + n>>4]`; v3 games use base 0, ScummVM's exact aliasing). Unused Bit indices (576+ → `Var[176]`, plus verified gaps) store the auto-allocated runtime class bits (`class_alloc.py`). |
| class-bit window | `Var[176]` | runtime-mutable object classes (`data/class_bit_map.json`). A pair whose `setClass` has a VARIABLE object is invisible to the set/tested classifier, so it must be **pinned** in `patches.json` `class_pins` (room 18's rope anchors 254.6/255.6 are); the converter then resolves the variable against the objects the same room tests with that class — a literal test adds its object, a test through a variable adds every object the room owns, and only objects with a bit for the class are kept (`script_scan.scan_room_class_tests` → `opcodes.emit_var_class_bit_write`; Loom room 4's owl holes are class 3 marked and tested only through locals; a pool object matches under its pool id and, in its own room's scripts, under its raw SCUMM id, `opcodes._emit_obj_match`). |
| startScript arg overflow | `Var[64..66]` | args 5..7 of a room-local callee (`global_space.arg_overflow`, `high_locals.py`; room 11 LS_201). `Local[7+]` no longer use globals: they live in the VM (see "Locals"), which freed `Var[67..71, 91, 98, 99]` |
| arg staging | `Var[20..24]` | startScript/chainScript argument convention + cutscene arg staging |
| prologue-free callee arg flag | `Var[41]` | "a script staged args in `Var[20..]` for a callee with no unconditional prologue" (`opcodes.SCRIPT_ARGS_FLAG`). Set by the `startScript` sites in `ls.py`/`oc.py`, consumed and cleared by the gated prologue `build_global_scripts.py` gives scripts 2 and 3. Those two are prologue-free because the ENGINE writes their locals (sentence dispatch) or they inherit them (`chainScript`); without the flag a script-level `startScript(2, [verb, objA, objB])` silently ran the sentence script with `Local[0..2] = 0` — room 18's LS_203 is installed as `VAR_SENTENCE_SCRIPT` and does exactly that, so every click in the crack answered "I can't reach it." Must stay EXCLUSIVE (enforced by `check_game_usage()`): a stale non-zero value would make the next engine-dispatched sentence overwrite its own operands. |
| engine slots | `Var[193, 205, 72, 112]` | clicked-verb mailbox, `MI64_DLG_SLOT` (dialogue choice verb id — was 199, then 190, then 196 which turned out to be MI1's pirates **visit counter** and wedged the room-28 dialogue, now **205**, enforced game-free at build time by `global_registry.check_game_usage()`), virtual mouse X/Y. `Var[194]` (MI1 money) is no longer claimed: the engine never names it |
| save/load var-mailbox | `Var[62, 63]` (per-game: `game.json` `limits.saveload_req_var/res_var`) | script-facing save/load requests (real SCUMM v4 exposes `saveLoadGame` as an opcode; SCUMM64 routes the same commands through globals so no VM opcode / bank-17 bytes are needed). Script writes `$80\|slot` save / `$40\|slot` load / `$60\|slot` **state-only** load (poke state, skip room re-entry — the cart-handoff boot entry) to the req var; `save_poll` (saveload.s) answers with the `SAVE_*` code in the res var. Protocol: preset res to 255, write req, yield until res ≠ 255. Addresses reach the engine via generated `game_limits.inc`; both slots enforced game-free by `check_game_usage()`. |
| preposition-class overlay | `Var[73, 74]` (per-game: `patches.json` `preposition_overlay.globals`) | Runtime storage for the sentence-PREPOSITION class tier, SCUMM classes 1..4 = `VerbOps(129 "in", 130 "with", 131 "on", 132 "to")`, which `SC_008` walks to tell `SC_004` whether "Use &lt;obj&gt;" needs a second object. `class_table.bin` holds the static tier; eight MI1 objects mutate it at runtime and ROM cannot. One **nibble per object**, four objects per global, holding a **delta** XORed over the static bits by `eval_classofis` — so all-zero means "exactly static", which is what a fresh boot *and* a savegame predating the overlay both supply (no boot seed, no `SAVE_MAP_HASH` change). Slots assigned by `scumm2mi64/prep_overlay.py`; the globals must be **contiguous** (the engine reads them as one byte run via `PREP_OVERLAY_ADDR`). |
| converter scratch | `Var[248, 249]` | multi-operand local staging (`CONV_SCRATCH_1/2`) — **known overlap with game `Var[248..257]` usage, see registry `KNOWN_GAME_OVERLAPS`** |
| remap targets | ~44 slots | `util._global_remap` re-housing of game globals >255 and 140-175 sources |

When adding a new reserved slot: verify it against the whole-`.dmp` scan
(`python3 -m scumm2mi64.script_scan`, which covers OC handlers and indexed
shadows that `data/ir/` misses), claim it in `global_registry.py`, document it
here, and re-run `python3 -m scumm2mi64.global_registry`.

## Room Bundle Format

Each room is a self-contained bundle with:
- Header (37 bytes): magic/version/room geometry + scale fields + script offsets/sizes + verb_script
- Object table (11 bytes each: obj_id, x, y, w, h, walk_x, walk_y) plus 11-byte zero terminator
- Walkbox table (17 bytes each: 4 vertices at half-scale + flags + 8 adjacent indices).
  The flags byte is build_room's repack of SCUMM's: bits 0-1 the z-mask
  (`box_zmask`), bits 2-4 the walk-direction code (`flags & 7`: 1 face E/W by
  the x movement, 2 N/S by the y movement, 3 W, 4 E, 5 N, 6 S; ScummVM
  `Actor::remapDirection`, applied by `game/facing_delta.s` to the walker's
  `WS_CURRENT_BOX` after every step), bit 5 the X/Y flip of a code-1/2 box,
  bit 7 INVISIBLE (seeds the live lock table `BOX_FLAGS`).  Room 18 locks
  every box to N/S, the village, hell-hall and church stairs lock theirs.
- Shared-edge table, directly behind the boxes (base = boxes + count*17; no
  header field): count, then count x 6 bytes `box_a, box_b, x1, x2, y1, y2`
  (X half-scale), max 42 entries.  `get_crossing_point` aims a walker at the
  overlap of the two boxes' bounding rectangles; a pair listed here replaces
  that overlap with the edge ScummVM's `findPathTowards` finds
  (`build_room.py scummvm_shared_edge`).  Only pairs where the two differ are
  listed: line boxes (stairs, ramps, map paths: the store's staircase used to
  be climbed beside, not on) and trapezoids wider than their shared edge.
  v3 games emit an empty table: their walker (`findPathTowardsOld`) uses
  gates, not edges.
  A bundle that would not fit its 2048 B of RAM ($0C20-$141F) with the table
  gets an empty one too (`build_room.py bundle_ram_size`; only MI1 room 39).
- Object script table (5 bytes/entry: obj_id, verb, script_offset)
- Script bytecode payload (messages are now sourced from Bank 25 name/message bank)

View graphics are stored separately and loaded on demand. The bundle contains only the logical room data.

**View Switching**: Rooms wider than 160px use column-level scrolling. Columns are 180-byte units packed across shared banks.

## RoomInfo Structure (8 bytes)

The `room_table[]` in `game.c` maps each SCUMM room ID to its EasyFlash bank assignments. Auto-generated by `build_crt.py`'s bin packer.

```c
typedef struct {
    u8 scumm_id;          // SCUMM room ID
    u8 view_bank;         // Bank containing view+mask (ROML)
    u8 bundle_bank;       // Bank containing bundle (ROMH, may differ from view_bank)
    u8 view_offset_hi;    // View data offset: $8000 + view_offset_hi*256
    u8 mask_bank;         // Bank for wide mask (0 = in view_bank at MASK_OFFSET)
    u8 mask_bpr;          // Mask bytes per row
    u8 flags;             // ROOM_FLAG_WIDE | HAS_MASK | ROMH_BUNDLE | VIEW_IN_ROMH | MASK_IN_ROMH | FULLSCREEN
    u8 mask_offset_hi;    // Wide mask ROM offset: $8000 + mask_offset_hi*256
} RoomInfo;
```

Key fields:
- **`view_bank != bundle_bank`**: enables ROMH sharing — small single rooms share ROML, bundles go in empty ROMHs of other banks
- **`view_offset_hi`**: enables single-room offset packing — multiple rooms in one ROML at different page offsets
- **`mask_offset_hi`**: enables wide mask packing — multiple masks share one bank at different offsets (column-format blobs, 0.3-1.6 KB each on MI1)
- **`ROOM_FLAG_VIEW_IN_ROMH` / `ROOM_FLAG_MASK_IN_ROMH`**: view (and, for `romh_masked` single rooms, the welded mask) load from ROMH (`$A000+`) instead of ROML. `mask_load_view()` reads the mask in 16K cart mode with source page-hi `$B4` (= `$A000+$1400`) vs `$94` for ROML; the page-hi is passed via `$CFE9` (shared with the wide-mask base — the single and wide paths are mutually exclusive per room).

## Memory Map

Key RAM locations:
- `$18AE`: single-room mask loader stub (`mask_sprite.s`, 76 B; was `$0180`)
- `$0200-$021F`: ROM call trampoline code
- `$0220-$028D`: Scroll column loader stub (110 bytes)
- `$0290-$033F`: Scroll wide column helper (~150 bytes, must not overlap $0340+)
- `$0340-$03BF`: Sprite mask temp buffer (also the limb compositor's canvas
  + decimation buffer, inside a compositor ROM call only)
- `$0400-$07FF`: Screen RAM
- `$0800-$0BFF`: Sprite data (cursor + 6 actor sprites)
- `$0AC2-$0B3F`: wide-room mask loader RAM helper (62 B strided copy,
  installed from Bank 18 on first use) + its state block `$0B20-$0B33`;
  asserts keep both below the `$0B40` rom_copier sweep
- `$0B48-$0BC3`: Limb compositor RAM (`src/lc/lc_ram.inc`: inputs, placement
  scratch, one actor's limb state `LC_STATE` `$0B5A-$0B84` — a second
  composited actor's is swapped in from MAIN BSS — scalars, ZP `$B0-$BF` save,
  `LC_OWNED` sprite allocation; `docs/archive/design_runtime_limb_compositor.md`)
- `$0BC7-$0BF0`: EXT2 `val[40]` + count + ovf (identity-object anim state)
- `$186E-$18AD`: BOX_FLAGS[64] (per-box lock flags, bit 7 = locked)
- `$1C00-$1CFF`: **VM_SCRIPT_WINDOW** — 256 B, page-aligned, RESERVED for the
  global/room script streaming cache.  Won by evicting five tenants; see
  "Reclaiming a page" below.
  Its top 16 B (`$1CF0`) hold SLOTPROF_TAB in `make SLOTPROF=1` builds only.
- `$1D20-$1D45`: class-24 store (`CL24_VALID/VAL`); `$1D46-$1D9F`: the
  Local[7+] frame pool (see "Locals"); both in saveload region 1.
- `$1FD0-$1FDF`: LF_MAP, slot -> Local[7+] frame
- `$1FE0-$1FFF`: WS_PATH (32-byte walk path)
- `$2000-$3F3F`: Bitmap (8000 bytes displayed)
- `$3FA0-$3FEF`: EXT2 `id[40]` (u16) — ordinary RAM in the bitmap window's
  undisplayed tail
- `$4000-$BFFF`: MAIN — BOOT0+STARTUP+VMSTATE+LOWCODE+CODE+INIT+ONCE (32 KB, near-full)
- `$4060-$416C`: VMSTATE (269 B, pinned; `src/vm/vm_main_state.s`) — slot 4-7
  structures, their Local[0..3] and ROM/msg offsets, the shared eval stack
  (`$40AC`), the slot 0-7 eval saves (`$40BC`), GATE_BITS, `VM_ACTOR_SPRSRC`
  (`$413D`), `VM_ACTOR_CLASS` (`$414D`, saved) and `NPC_BOX` (`$415D`, the
  NPC slots' stored walkbox + its key, derived, not saved).  In MAIN's lower
  half so Bank 17 always sees it; it used to sit at `$C800-$C8E4`, inside
  the z-mask buffer, where masks over 102 rows and the VM overwrote each
  other (the ego's legs showed through opaque walls).
- `$E000-$F9FF`: HITAIL — RODATA + DATA + HICODE (6.5 KB; 6 KB in a trace
  build, below).  Loaded in two pieces: the
  first 6 KB from Bank 0 ROMH offset 0 by `util/boot0.s`, the rest from
  bank 4 ROML `$1E00+` by `util/hitail_tail.s` (called from `main()`).  Bank
  0 ROMH `$1800-$1AFF` is the EasyFlash EAPI slot, which VICE and EasyProg
  overwrite on attach/flash whatever the `.crt` holds — so that bank can
  never feed more than 6 KB (see `docs/easyflash.md`).  MAIN-only: readable/executable at the
  `$01=$35` steady state, KERNAL-shadowed inside ROM calls (`$37`) and the
  saveload KERNAL window (`$36`).  `HICODE` hosts cold MAIN code evicted to
  buy CODE headroom — see the eligibility rules in `src/c64_4000.cfg` and
  `docs/archive/plan_highram_reclaim.md` steps 4 and 5.
- `$F800-$F9FF`: VMTRACE / ORPHANTRACE trace ring (512 B, 64 records; it
  shrank each time release HITAIL grew over it) — **trace
  builds only**, which link HITAIL at 6 KB
  (`make VMTRACE=1`), but treat it as permanently allocated: it is written
  from Bank 17, and writes to `$E000-$FFFF` reach RAM whatever `$01` says, so
  a release-layout neighbour here is corrupted *silently, only in the build
  you reach for to debug something else*.  It is also what now caps HITAIL.
  Exception: a `DEBUG_STEP=1` build with neither `VMTRACE` nor
  `ORPHANTRACE` has no ring, and links HITAIL at full size (`$E000-$F9FF`) so the
  replay step gate's HICODE does not compete with release code
  (`src/Makefile` `HITAIL_CAP`, cfg `__HITAIL_CAP__`; boot0 copies
  `__HITAIL_SIZE__`).  Release builds are unchanged.
- `$FA00-$FA3F`: per-actor chore state, fixed (romcall.h): `ACTOR_TALK_START[16]` /
  `ACTOR_TALK_STOP[16]` (actorOps TalkAnimNr; dialect defaults from
  `scumm_version`), `ACTOR_CHORE[16]` (last posted `animate()` chore, `$FF` =
  none since the room change) and `ACTOR_CHORE_SER[16]` (the post's
  `CHORE_SERIAL` value; the counter itself is `$1FCD`, low RAM because bank 17
  increments it).  Bank 17 only STORES here; MAIN reads at `$01=$35`.  These
  replaced the single `VM_ANIM_PENDING` (actor, chore) latch at `$1FCD/$1FCE`.
- `$FA40-$FA4F`: `ACTOR_FACING[16]`: a direction command
  (`animate` 244..251) not yet applied, as a SCUMM64 facing, `$FF` = none.
  Bank 17 stores it; the main loop applies it to the ego or the actor's sprite
  slot and clears it (a turn waits for an actor without a slot); boot and the
  room change clear it.  It replaced the one-byte `VM_SETCOST_PENDING`
  mailbox ($CB46), which dropped the first of two same-tick turns.
- `$FA50-$FC64`: cc65 BSS (HIRAM), same MAIN-only
  access contract.  The region is capped below the object-state bitset on
  purpose, so BSS growth into it is a link error.
  Its start is read from `c64_4000.cfg` by `tools/build/gen_game_limits.py`.
- `$FC65-$FCDF` (MI1; `OBJBITS_ADDR`/`OBJBITS_BYTES` from
  `tools/build/gen_game_limits.py`, opt-in via `game.json` `limits.object_state_bits`):
  the whole-game object-state bitset, `game/objbits.s`.  One "drawn" bit per
  object whose state lives in the per-room EXT2 table (identity ids
  `>= MAX_OBJECTS`, pool ids `CLASS_POOL_BASE+n`) — SCUMM keeps those states
  game-wide.  The room change writes EXT2 into the bits before clearing it;
  the next room's entry re-seeds EXT2 from them (Bank 18
  `rom/objbits_rom.s`, from a per-room table build_crt.py appends there)
  before the entry script, as state 1 + dirty.  ROM code reaches the bits
  through the LOWCODE helper `objbits_io` (game/objbits.s).  Saved (SAV_VERSION 10)
  through the low staging copy `OBJBITS_STAGE` (`$C9F4`), because the KERNAL
  covers HIRAM inside the IEC window.  See docs/object_state_bits.md.
- `$FE00-$FF7F`: DLG_DYN_TEXT[6][64] — MAIN-only readers/writers
- `$FF80-$FF9F`: ACTOR_ELEV_LO/HI[16] — per-actor elevation (VM writes from Bank 17; MAIN-only reads; HIRAM, outside the room-load sweep, so a value set before `loadRoom` survives)
- `$FFA0-$FFBD`: ACTOR_POS_XLO[14] / Y[14] / XHI[2] — per-actor NPC position
  memory (ScummVM `Actor::_pos`) for actors 2..15, owned by `game/actor_pos.s`.
  The two sprite slots used to be the only home of an NPC's position, so a
  `putActor` for an actor in another room was dropped and a later slot binding
  started from the (-100,-100) park.  Written by every NPC `putActor` drained
  (any room) and by slot release (walked position write-back: room change,
  `putActorInRoom` elsewhere, slot-1 eviction); read on a new slot binding and
  by `getActorX/Y` for a slot-less actor.  y = `$FF` means never placed.
  MAIN-only; not in the save vector (reset on load).
- `$FFBE-$FFF8`: free (59 B) for future MAIN-only fixed-address data
- `$FFF9-$FFFF`: boot NMI-park RTI + live NMI/IRQ RAM vectors — never allocate

### Reclaiming a page ($1C00-$1CFF)

There was **no free page-aligned 256 B window anywhere below `$D000`** — not
one free 128-byte half-page either.  Total free RAM outside MAIN and the
bitmap was ~630 B, but fragmented into holes of 96 B and smaller.  So the
window had to be *cleared*, not found.  Page `$1C` was the cheapest page to
empty (218 B of tenants, none of them referenced from converted bytecode, so
no script regeneration was needed):

| tenant | from | to | why the new home works |
|---|---|---|---|
| EXT2 `id[40]` | `$1C40` | `$3FA0` | bitmap window tail, past the 8000 displayed bytes; non-swept |
| EXT2 `val[40]`+cnt+ovf | `$1C90` | `$0BC7` | faceActor-mailbox slack; cleared per room anyway |
| BOX_FLAGS[64] | `$1BE0` | `$186E` | exact-fit slack DLG_DYN_TEXT left when it moved to `$FE00` |
| actor speed cache / VM_SETCOST_PENDING | `$1CC0` | `$CB46` | above the wide-mask write cap `$CB41`, below the dead actor-save reserve |
| VM_OWN_OVF | `$1CD0` | `$CB56` | same span |
| WS_PATH[32] | `$1CE0` | `$1FE0` | the old `$1FA0` failure mode (BSS overwrite) died when BSS moved to HIRAM |

EXT2 was split across two homes at zero code cost: its four addresses were
already four independent equates in every consumer.

Two stale claims surfaced while doing this, both worth remembering because
they each hid RAM or would have hidden a collision:

- `tools/checks/check_mem_collisions.py` claimed `$1CD0-$1CDF` was a live
  `ACTOR_ROOM_TABLE`.  That table had moved to `$CEE6`; the only
  live byte there was a one-byte diagnostic counter.  A stale row reserves
  RAM and hides it from FREE GAPS.
- The same table lists ZP `$0027-$00EF` as free.  It is **not**: `$50-$57` is
  the zx0 decompressor's working area (`util/dzx0.s`), and the KERNAL's own
  save/load path owns `$0090` upward.  Grep before trusting a ZP verdict.

Everything from `$E000` up is MAIN-only by construction.  `$F180-$FFF8` was
once documented as "free" while the VMTRACE ring
sat inside it and `tools/checks/check_mem_collisions.py` had no row for the zone at
all — so both the cfg and the checker reported it free.  Re-run the checker
after any change up here, and grep the zone before trusting a FREE verdict.

### High RAM Area ($C000-$CEFF)

This region is used for runtime buffers. Some areas are shared/overlapped.

**Sharing Rules:**
- **bmptext message save** lives UNDER I/O at $D000-$D7CF (bitmap $D000, screen $D640, colour $D708 via a per-byte `$01` bounce), so the **mask buffer** at $C000 survives a message and sprites stay z-masked while text is up. The fullscreen dialogue-menu save shares $D000-$D9D7 (one owner at a time) and still parks its colour block at $C9D8, inside the mask buffer.
- **$C400 (column buffer)** is inside the mask buffer area - coarse scroll calls `bmptext_cancel()` first

| Address | Size | Usage | Notes |
|---------|------|-------|-------|
| $C000-$CB41 | ≤2882 | z-mask buffer | No longer shared with the bmptext message save (now $D000-$D7CF under I/O) |
| $C400-$C4B3 | 180 | Scroll column buffer | Inside the mask buffer area; cancel text before use |
| $C9D8-$CAEF | 280 | Fullscreen dialogue-menu colour save | Overlaps the mask buffer; dlg_bg.s invalidates the mask |
| $CB80-$CBC7 | 68 | Actor state structs | 4 actors × 17 bytes |
| $C800-$C8E4 | — | (part of the z-mask buffer) | The VM's slot 4-7 / eval-save block used to live here; now VMSTATE at $4060 |
| $CC20-$CE1F | 512 | **VM globals** | 256 × 16-bit script variables |

### ROM Parameter Area ($CF00-$CFFF)

**IMPORTANT**: This area is shared between multiple modules. Carefully check this map before adding new allocations!

| Address | Size | Module | Name | Description |
|---------|------|--------|------|-------------|
| $CF00-$CF01 | 2 | romcall | param_x | 16-bit X coordinate |
| $CF02-$CF03 | 2 | romcall | param_y | 16-bit Y coordinate |
| $CF04 | 1 | romcall | param_a | Generic param A |
| $CF05 | 1 | romcall | param_b | Generic param B |
| $CF06 | 1 | romcall | param_c | Generic param C |
| $CF07 | 1 | romcall | param_d | Function ID |
| $CF08-$CF09 | 2 | walkbox/scroll | RESULT/actor_x | Walk: actor_x; Scroll: result |
| $CF0A-$CF0B | 2 | walkbox | actor_y | rom_walk_update actor Y |
| $CF0C | 1 | mask_sprite | MASK_ACTIVE | 1 if mask loaded |
| $CF0D-$CF0F | 3 | - | free | |
| $CF18-$CF19 | 2 | objects | current_room_objects | Ptr to object array |
| $CF1A-$CF1B | 2 | walkbox | current_walkdata | Ptr to walk data |
| $CF1C-$CF1D | 2 | walkbox | current_scale_y | Ptr to Y thresholds in bundle |
| $CF1E-$CF1F | 2 | walkbox | current_scale_val | Ptr to scale values in bundle |
| $CF20-$CF2F | 16 | vm_rom | (free) | (eval stack moved to $1F6C) |
| $CF30 | 1 | vm_rom | VM_STACK_PTR | Eval stack pointer (global, reset per slot per tick) |
| $CF31-$CF4C | 28 | vm_rom | VM_SLOTS 0-3 | 4 script slots (7 bytes each) |
| $CF4D | 1 | vm_rom | VM_ACTIVE_SLOT | Currently executing slot (0-7) |
| $CF4E-$CF4F | 2 | vm_rom | VM_PC | Working program counter |
| $CF50-$CF5F | 16 | vm_rom | VM temps | Yield flag ($CF58), opcode count ($CFE1), etc. |
| $CF60-$CF6B | 12 | vm_rom | VM<->game comms | Pending room/walk/message |
| $CF6C-$CF71 | 6 | vm_rom | Room script info | Entry/exit script offsets |
| $CF72-$CF73 | 2 | vm_rom | VM_SCRIPT_BASE | Script bytecode base address |
| $CF74 | 1 | walkbox_rom | walk_active | Walk state active flag |
| $CF75-$CF7A | 6 | walkbox_rom | walk_path | Walk path box indices |
| $CF7B | 1 | walkbox_rom | walk_path_len | Path length |
| $CF7C | 1 | walkbox_rom | walk_path_index | Current path index |
| $CF7D | 1 | walkbox_rom | walk_current_box | Current walkbox |
| $CF7E-$CF7F | 2 | walkbox_rom | waypoint_x | Current waypoint X |
| $CF80-$CF81 | 2 | walkbox_rom | waypoint_y | Current waypoint Y |
| $CF82-$CF83 | 2 | walkbox_rom | final_x | Final destination X |
| $CF84-$CF85 | 2 | walkbox_rom | final_y | Final destination Y |
| $CF86 | 1 | game | MASK_FRAME_CTR | Mask frame counter |
| $CF86 | 1 | game | MASK_FRAME_CTR | Mask animation counter |
| $CF88-$CF8B | 4 | bmptext | BMP_PTR, SCR_PTR | Render pointers (temp) |
| $CF90 | 1 | SCRIPT_DELAY_STEP | nominal engine tick for VM `delay`, [1..15] | game/frame_clock.s |
| $CF91-$CF94 | 4 | - | free | |
| $CF95-$CF9F | 11 | ui | verb_state | Verb highlighting state - DO NOT USE |
| $CFA2-$CFA4 | 3 | walkbox | LOADED_WALKDATA | box_count + boxes_ptr |
| $CFAA-$CFBF | 22 | walkbox | snap/crossing temps | snap_*, crossing_*, start/end_box |
| $CFC0-$CFC9 | 10 | walkbox | BFS_VISITED | BFS visited flags |
| $CFCA-$CFD2 | 9 | walkbox | crossing temps | crossing_cx/cy, bfs_temp_path |
| $CFD3-$CFD6 | 4 | walkbox | saved_actor | saved_actor_x/y for walk_start |
| $CFD5-$CFDE | 10 | walkbox | BFS_PARENT | BFS parent tracking |
| $CFE0 | 1 | mask | MASK_BPR | Mask bytes per row |
| $CFE1 | 1 | vm | VM_OPCODE_COUNT | Per-slot opcode counter (reset each slot) |
| $CFE2 | 1 | vm | PHASE1_RESULT_BITS | Bitmask of slots with pending phase-1 results |
| $CFE6 | 1 | bmpactor | BUNDLE_VER | Bundle version temp |
| $CFE8 | 2 | bmpactor | TEMP_HDR_SIZE | Bundle header size temp |
| $CFEA-$CFEB | 2 | scroll | scroll_x | 16-bit scroll position - DO NOT USE |
| $CFED | 1 | scroll | scroll_enabled | Scroll enable flag |
| $CFEE | 1 | scroll | scroll_coarse | Coarse scroll |
| $CFEF | 1 | scroll | scroll_fine | Fine scroll |
| $CFF8 | 1 | vm | CMP_RESULT | vm_byte_cmp output: 1=GT, 0=EQ, $FF=LT |

**Low RAM walkbox allocations (sprite mask temp buffer):**

| Address | Size | Owner | Symbol | Notes |
|---------|------|-------|--------|-------|
| $0340-$0349 | 10 | walkbox | BFS_QUEUE | BFS pathfinding queue |
| $034A-$0357 | 14 | walkbox | BFS temps | tmp_*, bfs_box_count, etc. |

**High RAM VM allocations ($1F20-$1F7B):**

| Address | Size | Owner | Symbol | Notes |
|---------|------|-------|--------|-------|
| $1F20-$1F3B | 28 | vm | VM_SLOTS 4-7 | 4 script slots (7 bytes each) |
| $1F3C-$1F5B | 32 | vm | Locals 4-7 | 4 slots × 4 locals × 2 bytes |
| $1F5C-$1F63 | 8 | vm | ROM offsets 4-7 | 4 × 2 bytes |
| $1F64-$1F6B | 8 | vm | Msg offsets 4-7 | 4 × 2 bytes |
| $1F6C-$1F7B | 16 | vm | EVAL_STACK | 8 × 16-bit eval stack |

This region sits between ROMH copier max ($1F1F) and bitmap RAM ($2000). Do NOT allocate here.

**Bundle RAM buffer ($0C20):**

Room bundles are loaded to $0C20 (low RAM), not the $C000 region. ROMH bundles' in-RAM portion (non-script prefix) can be up to **2 048 bytes** ($0C20-$141F, 8 pages); scripts stream from ROM. The cap used to be 17 pages (4 352 B); the upper range was reclaimed for the cc65 software stack. Current layout: str29_buf at $1900-$19C7, cc65 stack at $19C8-$1AFF (312 B, grown from 240 B after an instrument-proven ≥284 B overflow in deep game state that trampled the Bank-17→18 stub and the object-state table below it; obj_state_ext moved to $CB44). The Bank-17→18 stub, which once sat mid-stack at $1A00, now lives at $1D00, outside the stack (`romcall_asm.s VM_BANK18_CALL_ADDR`). $0C00-$0C17 is NPC state (no overlap).

### Main Code Segments ($4000-$9FFF)

The main game code uses cc65 segments, ending below the $A000 ROMH shadow zone:

| Segment | Start | End | Size | Description |
|---------|-------|-----|------|-------------|
| CODE | $4033 | $8E84 | ~20KB | Program code |
| RODATA | $8E85 | $9C80 | ~3.5KB | Const data (fonts, sprites, strings) |
| DATA | $9C81 | $9E4E | ~462B | Initialized variables |
| BSS | $9E91 | $9F9C | ~268B | Uninitialized variables |

**BSS breakdown**: objects.o uses 201 bytes.

### EasyFlash Bank Allocation

Banks are **auto-assigned** by `build_crt.py`'s bin packer. The layout below is the current output; it changes when rooms are added.

**Fixed banks** (hardcoded in startup code, linker configs):

| Bank | Usage | Notes |
|------|-------|-------|
| 0 | Startup + game code | ROML: cart header + game, ROMH: startup |
| 2-3 | Game code overflow | ONCE segment, $BF00 overflow |
| 4 | Mask + room-bundle ROM module, coarse-shift speedcode | bmpactor_rom.bin (~5.9 KB used: ~1 KB module + 4.8 KB `gfx/scroll_speed.s`, bank 8's whole coarse shift moved row by row (bitmap, screen, colour), reached through the bank-hop stub `h_spd_*` in the scroll RAM helper at `$0A00`; entry addresses reach bank 8's build as the generated `game/scroll_speed_addr.inc`); plus, with a game.json `ui_font`, the proportional panel-text renderer `gfx/proptext.s` + its 945 B font (function 1). The module must end below `$9E00`: the last 512 B hold the HITAIL tail image (build_crt.py asserts it). The ROML gap between the module end (`bmpactor_map.txt`) and `$9E00` is a pool gap |
| 5-7 | Game code overflow | Copied to RAM at startup |
| 8 | Scroll ROM module | ROML: scroll_rom.bin, ROMH: column index |
| 17 | VM ROM module | vm_rom.bin (16KB: ROML + ROMH) |
| 18 | Bmptext ROM module | bmptext_rom.bin |
| 25 | Name/message bank | name_bank.bin (ROML+ROMH). Tail: `$BFFA` payload end (build-time only), `$BFFC` CL64 class-table offset, `$BFFE` MS64 offset. Padding is `$FF` and `[payload end, $BFFA)` is a pool gap (~8.5 KB) |
| 34-N | Global scripts | `ceil(images/2)` banks, ROML+ROMH pairs (**sized to the script set the cart packs — see the packer invariant below**). A cart with `gscript_prune` (game.json) packs only the scripts its rooms can reach (`tools/build/prune_gscripts.py` → `build/<game>/<cart>.gscripts.bin`; MI1 cart 1: 126 of 170 scripts, 7 banks 34-40); other carts pack the whole canonical blob. A pruned script's index entry has bank 0, which the VM treats as not present. |

> **Critical packer invariant — gscript bank count.** The global-script images occupy banks `34 .. 34+ceil(images/2)-1`. `build_all_room_chips()` MUST reserve exactly that many banks (it calls `compute_gscript_ef_banks()`); a stale count lets the wide-column packer place room columns into a bank the gscript emit later overwrites — silent corruption (this is what scrambled the alley's right half when the scripts grew from 7 to 8 banks). When the image count is odd, the tail bank uses ROML only and its free ROMH is reclaimable (`gscript_romh_scavenge_bank()`); the gscript emit MERGES into that ROMH rather than overwriting, so a scavenged room there survives.

**Auto-assigned banks** (room data):

Wide room columns are **cross-room packed** — columns from all wide rooms share banks at 45 columns per bank (180 bytes each). A column index in bank 8 ROMH maps each room's columns to their (bank, slot) locations. Wide room masks are similarly bin-packed into shared banks with per-room offsets. Single-screen rooms are bin-packed by view+mask size, with bundles in ROMH (same bank or orphaned to an empty ROMH elsewhere). The packer uses first-fit-decreasing for all item types.

A masked single room can also be flagged **`romh_masked`** in `ROOM_DEFS` to pack its view+mask into a free ROMH half (view at `$A000`, mask welded at `$A000+$1400`), leaving its ROML bank unused — the lever for reclaiming a whole ROML bank when ROML is full but ROMH has slack. `mask_load_view()` reads such masks from ROMH in 16K mode (see Z-mask notes in `docs/toolchain.md`). Constraint: the room sits at ROMH offset 0 and its compressed view must be `< $1400` so it doesn't collide with the welded mask.

**Current utilization**: 64/64 banks used (1024 KB / 1024 KB). ROML is the binding side; most remaining slack is empty ROMH within used banks (reclaimable via `romh_masked`, `VIEW_IN_ROMH`, or for costumes/sprites/animation assets).

**Physical-flash CRT format**: `build_crt.py` emits a "dense" `.crt` (every used bank gets both a ROML and a ROMH `CHIP` packet, with bank 0's ROMH at `$E000` for Ultimax-mode boot) — this is what VICE expects, but real EasyFlash programmers reject all-`$FF` ROMH packets and don't recognize `$E000` as ROMH on bank 0. `tools/build/normalize_crt.py` drops the empty packets and rewrites bank 0 ROMH's load address to `$A000`; without that step the cart fails to boot on a real C64 while still working in VICE.

**This now runs automatically** as the final step of the Makefile's `$(TARGET)` rule, so every built `.crt` is already hardware-ready and no separate pre-flash step is needed. It runs unconditionally because it is a no-op under emulation: VICE's EasyFlash loader (`src/c64/cart/easyflash.c`) maps each packet with `(chip.start & $2000)`, so `$A000` and `$E000` resolve to the identical offset, and it pre-fills the flash image with `$FF`, so dropped packets change nothing. One artifact serves both the emulator and the physical cart — the manual-step version of this was forgotten every time. (As of the 64/64-bank builds there are no all-`$FF` packets left to drop, so only the bank 0 ROMH remap still has an effect.)

## Buffer Sharing and Mutex Requirements

### $C000-$C7CF: bmptext save vs mask buffer

The bmptext save buffer (2000 bytes) and mask buffer share the $C000 region. These systems are **mutually exclusive** - only one can be active at a time.

**Current State**: No formal mutex exists. The systems work because:
- Text dialogue (`bmptext_save/restore`) happens during gameplay pauses
- Masking is disabled during text display (TODO: verify this)

**Risk**: If masking is active while text is displayed, mask data would be overwritten by the text save buffer, causing visual corruption when sprites walk behind foreground objects.

**TODO**: Implement proper mutex:
1. Check `save_active` before loading mask data
2. Check `MASK_ACTIVE` before saving text background
3. Or: disable masking during text display

### $C400: scroll column buffer

The 180-byte column buffer at $C400 is inside the bmptext save area. This is handled by calling `bmptext_cancel()` before any coarse scroll operation, which:
1. Cancels the text display
2. Sets `save_active = 0` to prevent restore of corrupted buffer

This is correct behavior because after a coarse scroll, the saved background would be at the wrong position anyway.

## RAM Stub Initialization

Several ROM modules install executable stubs in low RAM for performance-critical operations:

| Address | Stub | Installer | Survives load_view? |
|---------|------|-----------|-------------------|
| $0180-$01C6 | Single-screen mask loader | `rom_mask_init()` | Yes |
| $0A00-$0AC0 | Wide column helper (193 B with lights) | `rom_scroll_install_helper()` | **No** (overwritten by view copier) |
| $0AC2-$0AFC | Wide mask helper (59 B) | Bank 18, on first use (`gfx/mask_wide_rom.s`) | **No** |
| $0B00-$0B0F | Lights row-copy stub (16 B, games with `lights`) | `rom_scroll_install_helper()` | **No** |

**IMPORTANT**: The $0A00 region is used as a decompression buffer by `load_view()` (copies 19 pages from ROM to $0A00-$1CFF). The wide column helper and wide mask helper are destroyed. `load_wide_view()` reinstalls them via `rom_scroll_install_helper()` before use.

The single-screen mask stub at $0180 survives `load_view()` and supports per-room offsets: for rooms packed at non-zero `view_offset_hi`, the stub's source high bytes ($018B, $0191, $019C) are patched from `$94` to `$94 + view_offset_hi` before the call, then restored after.

### Column Index Tables ($172E-$182D)

Populated at room load for wide rooms (`COL_BANK_TABLE` / `COL_SLOT_TABLE` in
`gfx/scroll_rom.s`; `tools/checks/check_mem_collisions.py` is the source of truth).
Shrunk from 160 to 128 entries, so a wide room is at most 128
columns (512 SCUMM64 px); the freed bytes went to the VM's local vars at $182E.

| Address | Size | Content |
|---------|------|---------|
| $172E-$17AD | 128 | Column bank table (bank number per column) |
| $17AE-$182D | 128 | Column slot table (slot 0-44 per column; a fullscreen wide room uses a 256-byte slot stride instead of slot*180) |

## Horizontal Scrolling System

### Column-Level Packing

Wide room columns (180 bytes each: 144 bitmap + 18 screen + 18 color) are packed across shared EasyFlash banks at 45 columns per ROML bank. A **column index** in bank 8 ROMH stores compact ranges per room; at room load, `rom_scroll_load_col_index(scumm_id)` expands these to flat lookup tables in RAM:

**Bank 8 ROMH also hosts the planted-actor tables** (all built by
`tools/build/build_crt.py`, read by `src/game/sprite_rom.s`): the SQ frame-sequence
table right after the CP index (from `$A400`; `$A502` on cart 1; the engine follows each RA row's `sq_addr`)
(`'SQ' | count | 6-B rows: chore, obj, frames|single-blit,
tick, mode|overlay`), the RC render-class table at `$A800`, the RA planted-
animation table at `$AA00` (16-B rows: room, costume, actor, kind, payload —
kind 2 sequences: sq_addr, sq_count, rest, presence_obj, listen, flags,
init chore; kinds 0 (var-gated cycles) and 1 are retired — the ego's rows
are costume-gated kind 2, played on the player's ego slot from `update_actor`
by `sprite_rom.s ego_planted_tick`), then RS/TT and the OG object-image
index at `$B000` (5 B per object, up to `$BCFF`) — unless the cart moves it
(below), the AC (room,actor)->costume
table at `$BD00` (two pages) and the CI curated-costume index at `$BF08`, after
the verb-image/charset pointers at `$BF00` (engine equates `sprite_rom.s AC_TABLE`/`CI_TABLE`).  Formats: `tools/graphics/planted_sequences.py` and the docstring of
`build_render_anim_table`.

**OG index relocation.** Every planted frame costs one 5-B OG
entry, and bank 8's 3328 B (665 entries) ran out first (cart 1 had ~32 left).
A cart may now put the index in a region of its own: game.json cart
`"og_index": {"bank", "offset", "size"}` (offset = combined 16K-window offset).
One function, `tools/lib/game_paths.py og_index_region`, feeds both sides:
`gen_game_limits.py` emits `GAME_OG_BANK` / `GAME_OG_ADDR` into
`game_limits.inc`, which `gfx/objimg_draw.s` uses for `map_bank8`'s bank and
`OGIDX` (same code size and speed — still immediate operands); `build_crt.py`
(`og_relocation` / `og_offer_rest`) reserves the bank from every room packer,
writes the index there, refuses a non-$FF region, and gives the rest of the
bank to the pool.  It also fails the build if `game_limits.inc` names a
different location than the one it wrote (a stale CART= build).  A cart with
no `og_index` (cart2min, Loom, Indy3) keeps bank 8 `$B000`.  MI1: cart 1 bank
61, cart 2 bank 62, cart 3 bank 63, 4096 B (819 entries) at `$8000` each.  The
old `$B000-$BCFF` stays empty and held back from the pool on those carts, as
growth room for the other bank-8 tables.  To grow it: raise `size`; to move
it: pick a bank wholly free in `build/<game>/<cart>.freemap.json` `leftover`.
Talk animation: the message pump posts each actor line's
`ACTOR_TALK_START` chore and, when the line ends, its `ACTOR_TALK_STOP`
(`sprite_rom.s talk_line_post` / `talk_line_end`, ScummVM actorTalk /
stopTalk), through the same per-actor chore table as `animate()`.

- `$172E + col`: bank number for column (128 bytes)
- `$17AE + col`: slot index 0-44 for column (128 bytes)

The scroll ROM converts slot indices to ROM addresses via precomputed `slot_offset_lo/hi` tables (slot × 180). This replaces the old `bank = base + col/40` arithmetic and eliminates the requirement for contiguous bank runs.

### View Loading by Room Type

- **Single-view rooms**: `load_view(0)` copies compressed view from `$8000 + view_offset_hi*256` to RAM buffer at `$0A00`, decompresses to bitmap. `mask_load_view(0)` copies mask via RAM stub at `$0180`.
- **Multi-view scrolling rooms**: `load_wide_view()` calls `rom_scroll_load_col_index()` to populate column tables, then loads 40 columns via `rom_scroll_load_wide_col()`.

### Room Change Checklist (for scrolling rooms)
1. Clear `scroll_result2` first (prevents stale coarse scroll trigger)
2. Set `scroll_enabled` based on `room_width > 160`
3. Call `load_wide_view()` (NOT `load_view()`) for wide rooms
4. Disable masking via `rom_mask_load_data(0, 0)` (wide mask not implemented)
5. Initialize `scroll_x` based on spawn position

### Camera follow

The follow camera reproduces ScummVM's v4/v5 `moveCamera()`
(`engines/scumm/camera.cpp`). Its thresholds are engine constants
(`camera._leftTrigger = 10`, `_rightTrigger = 30` in `resetScumm()`), not
game data. MI1's room scripts have no say in them.

- **Trigger.** The camera holds still while the followed actor is inside
  screen strips 10..30. A strip is 8 SCUMM px, which is 4 game px, so with
  `rel = actor_x - scroll_x` the actor is outside when `rel < 40` or
  `rel >= 124`.
- **Latch.** Leaving the strips sets `VM_CAMERA_MOVING`, which is ScummVM's
  `camera._movingToActor`. While it is set the camera steers to the actor's
  current x at the usual one strip per pass. It drops when the camera strip
  equals the actor strip. A walking ego is dragged at the trigger edge and
  centred once he stops. At a room or RoomScroll bound the latch stays set,
  as in ScummVM, and the camera follows him back from the bound.
- **followCamera.** OP_FOLLOWCAM (Bank 18) drops the latch and sets
  `VM_CAMERA_ENGAGE`. The next camera pass runs `setCameraFollows()`'s
  tail: an actor already beyond the triggers and more than half a screen
  from the camera centre gets a snap through the pending-setCameraAt
  repaint. A nearer one is glided to by the latch. Inside the triggers the
  camera does not move.
- **waitForCamera.** WAIT_CAMERA waits on `VM_CAMERA_BUSY`, ScummVM's
  `camera._cur.x/8 != camera._dest.x/8`. It is set when panning, or when
  latched and not yet at the clamped destination. OP_PANCAMERA and
  OP_FOLLOWCAM set it directly so a wait in the same tick holds.

The code is `cam_select_x` and `cam_post` in `game/cam_gate.s`, called from
`main()`'s camera block. SCUMM64 used to re-centre the ego on every
pass with a ±60 px lag band instead. Short walks scrolled when the original
holds still, and every 4 px walked cost a column of scroll.

ScummVM's `VAR_CAMERA_FAST_X` (Var[26]) snap mode is not implemented. No MI1
script sets it; in the original it is a player toggle. Status and the
remaining work (snap mode, original-speed glide): `docs/plans/plan_camera_snap_scroll.md`.

### Ego placement on loadRoomWithEgo

`game_change_room` SECTION C.5 mirrors v4's `o5_loadRoomWithEgo`: after the
entry script, the ego goes to the object's walk point unless the script already
placed him. `EGO_POSITIONED` ($CEF6) is ScummVM's `_egoPositioned`. The room
change clears it, and any drained `putActor` or `putActorInRoom` of the ego sets
it. The camera reset, follow and walk-to apply either way. Room 65's ladder is
the case: `LS_202` starts the climb at the top from the entry script, and the
door's walk point would land him at the bottom.

`getActorX/Y` drains the PUTACT queue before answering, so a script reads back
its own `putActor` in the same tick, as with SCUMM's synchronous put.

In rooms that rebuild their box matrix, the walker's box lookup prefers an open
box over a locked one that contains the same point (`fb_scan`,
`walk_find_box_hinted`). See `docs/known_limitations.md`.


## Lights: dark rooms and the flashlight

SCUMM's `lights(a)` stores `VAR_CURRENT_LIGHTS` (Var[9] in v3-v5, Var[12] in
v1-v2). Bit 1 is `room_lights_on`, bit 2 `flashlight_on`. Mode 11 is lit,
8 dark (actors stay in colour), 12 dark with a flashlight window around the
ego, 0 Indy3's all-black. Design and phases: `docs/archive/plan_lights.md`.

**Per game, in `game.json`.** A `lights` section (`flashlight` size in strips,
`flash_offset` in SCUMM px) turns the feature on: the converter emits the Var
store and `gen_game_limits.py` sets `GAME_LIGHTS` and the `GAME_FLASH_*`
constants. Without it (MI1) the opcode is dropped as before, and every lights
path assembles to nothing, so MI1's carts are byte-identical. Boot seeds Var[9] = 11.

**Black is screen 0 + colour 0** over `$D021` 0. The bitmap is always the
room's, so lighting a cell back only needs its screen and colour bytes, and
the actor sprites stay visible in the dark, as in ScummVM.

**The lit rectangle** (`rom/romcall.h`): world columns `[FL_WC0, FL_WC1)` x
view rows `[FL_R0, FL_R1)` at `$0B3C-$0B3F`. Lit is `0,$FF,0,25`, dark is
empty, mode 12 is the 7x7-cell window. Every writer of view screen/colour RAM
honours it:

- Bank 8's column loader (`gfx/scroll_rom.s`). `LIGHTS_MASK` (`$0AC1`) is $FF
  when the column's world column is inside, and the helper ANDs it into each
  screen/colour byte. A partly lit column is written black, then only its lit
  rows are copied (the stub at `$0B00` runs the helper's byte loop from row R0
  to R1), so no cell outside the rectangle is ever lit, even for an instant.
  Bank 8 function 14 (`SCROLL8_FUNC_LIGHT_COL`) is the colour-only variant.
- `objimg_draw` tests every cell (`lights_cell`); `_objimg_col_w` widens its
  column filter to a run of columns.

World columns keep the rectangle right across a coarse scroll. The helper
install sets it to all or nothing from Var[9]. Entry scripts run before the
view loads, so a dark room paints black from its first column.

**The watcher** (`game/lights.s`, top of every main-loop pass) catches mode
changes from scripts and monitor pokes alike:

- lit: full rectangle, then a setCameraAt-style repaint;
- dark: empty rectangle, then the 720 view cells cleared;
- flashlight: the window follows the ego (ScummVM `drawFlashlight`, whole
  cells). Columns it leaves are cleared. On a row move, the band of rows it
  leaves is cleared first. Columns it enters are relit in one run: colour-only
  column loads, then planted frames, then one pass of each object scan. While
  a message is on screen the window holds. When the message ends, the window
  is relit.

Wide (scrolling) rooms only. A single-screen room keeps the full rectangle and
ignores lights (plan Phase 6, Indy3 room 73).

Cost (Loom room 30): 217 cycles idle, ~16.7k for a one-column move, ~50k for a
row move.


## Save System
- Save data stored on cartridge (EasyFlash EEPROM/RAM)
- Full session state persisted (room, inventory, flags, object states, actor positions)

## Audio
- Original MI1 music converted to SID
- SFX triggers from scripts

## Object-image erases and the dialogue input menu

Three rules the MI2 card catalog (rooms 31/32) needed; all are engine-wide.

**A hide that hides nothing erases nothing.** An object's image cells carry the
background of where the image was BAKED.  `setState(obj, 0)` on an object
already hidden (state nibble 0, no erase pending) used to restore that baked
background anyway, wiping whatever had been drawn there since; ScummVM only
marks the strips dirty and redraws the objects in them.
`gfx/conv_set_state.s ss_redundant_hide` tags such a write with state bit 4,
and the drain (`game/objimg_dirty.s`) skips it, unless the image is
default-ON (drawn at room entry whatever its state says; `gfx/objimg_draw.s`
checks the OG index flag).  Bit 4 never reaches the stored state.

**Hiding a drawObject-moved object repaints the view.** Its baked background
belongs to another place, so in a scrolling room the drain sets
`_repaint_req` instead of blitting, and the main loop repaints the window the
way a camera jump does (`game/main_loop.s repaint_view`, the tail of
`setcamera`: background, room objects, live objects, planted frames, mask).  A single-screen room has no
column loader and keeps the baked erase.  The erase pass also no longer defers
positioned objects below RoomObject row 0 to "band 1": bands order draws only,
and the deferred erase never ran.

**Input menu (`dlg_mode` 2).** A dialogue menu that no script waits on: its
choices are verbs of the room's input script (`VAR_VERB_SCRIPT`), which the
room turns On and Off itself.  The converter (`scumm2mi64/ls.py
_room_input_menu`) recognises such a room — it opens the dialogue begin
script and no script of it reads the click var — and marks the menu with an
`OP_DIALOGUE_ADD` of choice 0 right after the BEGIN (`DLG_MSG_INPUT_MENU`
$F8); VerbOps on its choice verbs become menu adds and removes (the remove is
an add with the `DLG_MSG_REMOVE` sentinel $F9).  The VM (`vm_rom.c`) turns
the marker into `dlg_mode` 2 with no owner slot, so `game/dlg_cmd.s` keeps
the menu up; the room load (`game/roomload_rom.c`) turns it back into an
ownerless mode 1, which `dlg_cmd.s` tears down.  A click on an option is a
verb click for the input script (`ui_send_scumm_input(1, verb, 1)`, ScummVM
`checkExecVerbs`), and a click in the room goes to `ui_scene_click`
(`game/input_menu.s`, HICODE).  MI2 room 32 is the only such room in MI1 and
MI2; the engine side is compiled in only by game.json `dialect.input_menu`
(`GAME_INPUT_MENU`), and the converter refuses an input-menu room without it.

**No dialogue menu at all (`dialect.dialogue_menu: false`).** A game whose
scripts never open a choice menu (Loom) compiles the menu out:
`GAME_DIALOGUE_MENU` 0 drops the option renderer and the choice/page commits
(`game/ui_core.c`), their branches in `game/handle_input.s` and
`game/dbg_keys.s` (`%`), and leaves `dlg_try_draw_options` (game.c) an empty
stub for `dlg_cmd.s` / `vm_msg_tick.s`.  That is ~0.75 KB of MAIN and ~0.7 KB
of HICODE (Loom's DEBUG_STEP build: MAIN -127 -> +634 B free, HITAIL 27 ->
716).  `tools/build/gen_game_limits.py` refuses the flag while any converted script
still has a `DIALOGUE_*` opcode (`tools/checks/check_dialogue_menu.py`): such a
script would wait forever for a choice.  The VM's dialogue opcodes stay in
Bank 17 either way.

**Renamed objects carry the font's form.** `setObjectName` text is a message
(ASCII); every other name is PETSCII-shifted, which the name consumers draw
and the template expander (`vm_fetch.s`) undoes.  `apply_pending_setobjname`
(game.c) shifts the capitals once before storing the name
(`dlg_text_to_petscii`), so a template shows "Zelda Carbuncle Tells All" and a
hover label shows the capitals too.
