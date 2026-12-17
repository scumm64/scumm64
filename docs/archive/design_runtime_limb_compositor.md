# Design: Runtime Limb Compositor (multi-cell sprite actors)

**Status:** done. Phases 0-6 are built; Phase 5 (training machine) landed as
a planted figure instead of a composited actor, and the fights are verified by
replays. Not built, because the fights do not need them: elevation for
composited actors, the X-expanded z-mask, and draw order between the two
fighters. The build model is `tools/graphics/limb_compositor.py` (`measure`, `cycles`)
and the 6502 cell compositor is `tools/graphics/limbcomp/compose.s`, run under py65 and
checked bit for bit against the Python render. §0 has the measured results;
where they overturned the first design, the sections below say so.

## 0. Phase 0 results (2026-10-27)

Run: `python3 tools/graphics/limb_compositor.py measure` (data) and `... cycles` (every
reachable draw key through compose.s on py65; ~45 s).

### 0.1 Data: 11.5 KB for the three fighters

| | CO_044 ego | CO_045 opponent | CO_087 pirates |
|---|---|---|---|
| Limb states reached / draw keys | 2 942 / 622 | 2 719 / 522 | 13 152 / 1 848 |
| Layout keys (body limbs only, §5.3) | 94 | 89 | 88 |
| Keys needing a 4th cell (clipped) | 13 | 13 | 27 |
| Worst loss in one key | 11 px | 8 px | 9 px |
| Cels, 2 bpp + 6 B header | 2 429 B | 2 078 B | 2 601 B |
| Anim defs + command bytes | 343 B | 321 B | 360 B |
| Hash (check byte + layout index) | 212 B | 201 B | 198 B |
| Layout records (count + 4 B/cell, limb mask included) | 1 043 B | 1 014 B | 949 B |
| **Total** | **3.9 KB** | **3.5 KB** | **4.0 KB** |

What it took to get there (the first state walk gave 1 900+ keys per costume,
75% needing a 4th cell):

- **Path-sensitive chore pairs.** SC_098 is enumerated path by path (every
  condition both ways, locals tracked per path), giving 23 same-tick groups. A
  value-set cross product invents pairs SC_098 never posts (`(8,14)`), which
  were most of CO_045/087's 4-cell keys.
- **The disarm is terminal.** Chore 13 sets L6 (the dropped sword), which no
  other chore names, so without a declaration every later pose carries it.
  After a disarm the fight ends: only talk or a redress follows. Declared per
  costume (`terminal: [13]`; Phase 1 moves it to `actor_overrides.json`).
- **Layout key = body limbs.** The talk chores name only head limbs (L3 on
  44/45, L6/L7 on the pirates), which loop for up to 18 frames, so every head
  phase multiplied every body frame. Each layout now covers the union of all
  head variants reachable with its body key. That cost no extra cells
  (CO_045: 17 four-cell keys before and after the union).
- **Chore 10 dropped from CO_044.** SC_057 posts it on the ego at the gym
  *before* SC_110 dresses them (CO_001 at that point).

Posting time does not matter: the `grouped` walk (pairs atomic, posted at any
step) and the `settled` walk (posted only once every play-once limb has ended)
reach the **same** layout keys, because every pair, stand and chore 12
rewrites the whole body (L1/L2/L4). The limbs may therefore step on any
cadence, `MASK_PHASE` included, without table misses.

Rejected: half-resolution copies of the cels that land in X-expanded cells
(+5.8 KB; nearly every cel lands there at both parities). The runtime
decimates instead (§6.3).

### 0.2 CPU: compose.s on py65, every draw key, 0 mismatched cells

| cycles per composite (≤3 cells) | CO_044 | CO_045 | CO_087 |
|---|---|---|---|
| average | 16.2 k | 16.0 k | 19.8 k |
| p95 | 20.6 k | 19.8 k | 25.3 k |
| max | 23.6 k | 23.1 k | 29.4 k |

The exit target (≤ 20 k per actor) holds on average for all three, not at
the pirates' tail. Where it went:

- X-expanded cells were ~20 k each at first (a blit set up per decimated
  row). Decimating a cel's visible rows once into a buffer, with
  straight-line code per cel width, halved that.
- The build picks the **cheapest** minimal cover (`cover_cheapest`: canonical
  minimal covers ranked by a cycle model calibrated on py65, then each cell
  slid within its coverage slack). −7% to −17% at no ROM cost.
- Odd cel offsets inside an X-expanded cell are decimated exactly (pairs on
  the cell grid). Flooring them to even was cheaper but changed ~32% of those
  cells' pixels and would shift a limb one game px against its full-resolution
  part in the neighbouring cell.
- Remaining profile (pirates): clear + copy ~17%, row loops ~55%, decimation
  and setup the rest. No single hotspot left.

Levers not yet pulled: recompose only the cells whose limbs changed (talking
touches one cell), a `y0 × wb` table instead of the repeated add in
`blit_cel`, and staggering the two fighters across frames (§7).

### 0.3 RAM (main-loop scratch, transient)

Canvas 85 B (a guard byte + 21 × (3 + 1 guard)) and the decimation buffer
(≤ 21 × 4 B). The spike uses `$0340` and `$0600`; Phase 2 has to place them.
`$0340-$03BF` (128 B) holds the canvas but not both.

### 0.4 ROM: one bank no longer holds the fight — DECIDED: two banks (2026-10-28)

compose.s is **2 441 B code + 3 840 B tables = 6.2 KB** (15 page tables:
HI/LO/MH/ML × 3 phases, M0, DECH, DECL; the unrolled decimators are ~1 KB of
the code). §5.4 estimated 3.5 KB, so a bank has ~9.8 KB for data, against
11.5 KB. Options:

1. Two banks, each with its own copy of code + tables (§5.4 already planned
   that for later costumes): e.g. CO_044 alone (6 KB free for the next
   composited costume) and CO_045 + CO_087. +6.2 KB engine ROM on cart 1.
2. Shrink the engine to fit one bank: derive the MH/ML masks from M0 (−1.5 KB
   tables, ~+15% cycles), DECL = DECH >> 4 (−256 B), loop the decimators
   (−~0.8 KB, slower X-expanded cells).
3. Pack the layout records (dx/dy nibbles, shared records across keys that
   differ only in a limb mask): perhaps −1 KB of data.

**Decision: option 1.** Each compositor bank carries its own copy of code +
tables; costumes are assigned to banks by the build. Known quality debts from
the previews (not blocking): the cover picker optimises cycles
only, so the X-expanded cell sometimes holds the face/torso at half resolution;
and the greedy 4th-cell fallback can waste a cell and drop a blade tip. Both
are build-side (cover selection) fixes.


This is the `BIGSPRITE` render class (class code 2 in
`build_crt.py RC_CLASS_CODE`, emitted today but never rendered). An earlier
design assumed a cutscene-only 4×2 sprite block. This doc replaces that with a general
mechanism: **any costume can be drawn as up to 3 hardware sprites at per-frame
offsets, composited at runtime from the costume's own limb cels.**

Runtime compositing is for sprite actors only; *planted* actors (baked into
the bitmap, animated by posted chore sequences) stay out of it. Companion doc:
`docs/known_limitations.md` (palette remaps); the conflict with a
half-sprite multiplexer is in §9.

---

## 1. Problem

A sprite actor today is one fixed 12×42 game-px cell: two stacked hardware
sprites, anchored centre-bottom on the feet (`ACTOR_HALF_W = 6`,
`ACTOR_FOOT_Y = 41`, the `sprite_y + 21` in `game.c`, and the same constants in
`npc_masks.s`). That fits a standing or walking human. It does not fit:

- **Swordfights.** The en-garde stance is about 29×30 game-px: a body 12 px
  wide plus a blade 16–20 px long. Lunges reach 38 px wide. The disarm throws
  the sword over the head (59 px above the feet) and leaves it behind the
  fighter.
- **Wide creatures**, such as the vultures (wider than tall).

The budget for the swordfight is **≤ 20 KB of cart data** (engine code
excluded), with another 10–20 KB expected for other animations later.

## 2. What was measured, and why the simpler options fail

Sources: the chore set the scripts can play (§3), rendered at the ego's world
scale (0.894), one facing per costume. Costumes: CO_044 (Guybrush), CO_045
(the room-44 opponent), CO_087 (road pirates, 5 palette variants).

(Measured before Phase 0 with a (base, pair) frame list; §0.1 has the state-walk
numbers.)

| Option | Result | Verdict |
|---|---|---|
| Today's 1×2 cell, clip the rest | Drops the blade, the point of the scene | no |
| Classic 1×2 body + 1 attachment sprite | Exact in only 4–11 frames per costume; up to 54 px lost per frame. The fight bodies lean 10–20 px off the anchor, so a fixed body cell cuts them | no |
| Free-offset cells, plain 12×21 | 4 cells in most frames (body ×2 + blade ×2) | too many sprites |
| **Free-offset cells, one may be X-expanded (24×21, half horizontal resolution)** | **≤3 cells in ~91% of frames.** The expanded cell holds the blade, the lunge arm or a wide stance | **yes** |
| Bake every frame's cells into ROM | ~75 KB (cell blocks barely repeat, because each frame is cut differently) | over budget ×4 |
| Cells byte-aligned to the anchor, pre-shifted cels | ~half the frames then need >3 cells; pre-shifted cels ~17 KB | no |
| Cheap 6502 rule to pick cells at runtime (greedy on cel rectangles) | loses ~6% of pixels, up to 85 px in one frame | no — layouts must come from the build |
| Planted bitmap | the fighters change position between exchanges and fight in 3 rooms | no (but right for the training machine, §9) |

**The design that fits:** store each costume's **limb cels once** (SCUMM's own
representation), keep **per-limb state** at runtime, look up a **build-chosen
cell layout** for the current limb state, and **composite** the cels into ≤3
sprite cells.

| Data, 3 fighters, everything the scripts can play | Size |
|---|---|
| Limb cels, 2 bpp, pre-scaled, one facing (40 + 36 + 46 cels) | 5.8 KB |
| Layout table (limb-state key → cell layout; naive encoding) | 4.8 KB |
| SCUMM anim definitions + limb command streams for the fight chores | 0.9 KB |
| **Total** | **≈ 11.5 KB** |

That leaves ~8 KB of the 20 KB for the training machine (CO_107) as a planted
bitmap and for slack. Nothing has to be cut.

## 3. The chore set is static

Every exchange goes through **`SC_098(attacker, defender, kind, [walk])`**. It
picks chores from literals with `getRandomNr` and posts **two chores
back-to-back** on each fighter:

- attacker: first `{6, 11}` (or `2` on the walk path), then `{14, 16, 17}`
- defender: first `{7, 8, 10, 11}` (or `2`), then `{13, 14, 15, 16, 17}`
  (`13` = disarm)

Callers: `SC_097` (road fights, roles either way round) and `SC_057` (Smirk's
gym). `SC_110` dresses the fighters (`Init`, costume, `TalkAnimNr`, `Palette`)
and **always** faces the ego W (`animateCostume(…,248)`) and the opponent E
(`249`). So each costume needs one facing only.

Two consequences:

1. **Frame enumeration is a build-time job.** Replays only sample the random
   branches, so they cannot be used to decide what to keep. The build walks the
   chore set.
2. **Limb state has history.** A chore only sets the limbs it names (ScummVM
   `costumeDecodeData`). Measured: every `SC_098` pair sets the body limbs, but
   CO_044 keeps limbs 3 (head) and 6 from earlier posts, and CO_045 keeps limb 3.
   The head comes from chore 3 or the talk chores (4/5, or 22–29 for the
   pirates). So a pose is (pair step) × (head state) × (limb-6 state), not just
   the pair. The build must explore reachable **limb states**, not
   (base, chore) pairs (§5.1). The numbers in §2 used a (base, pair)
   approximation; Phase 0 redoes them with the state walk. Expect the same order
   of magnitude.

## 4. Overview

```
 VM: OP_ANIMCOSTUME (Bank 17)            MAIN draw loop (per composited actor)
 ───────────────────────────            ─────────────────────────────────────
 post chore → per-actor FIFO   ───►     1. drain FIFO: apply each chore to limb state
                                         2. advance limbs at the anim cadence
                                         3. dirty? (limb state, x, y, scroll, mask) — else stop
                                         4. key = limb codes → layout (build table)
                                         5. for each of ≤3 cells:
                                              clear 64 B temp
                                              blit every cel touching the cell (limb order 0..15)
                                              z-mask the cell (rom_mask_sprite, per cell)
                                              copy temp → the cell's sprite block
                                         6. set the cells' X/Y, $D01D bits, pointers, colour
```

Everything game-specific is data: which costumes are composited (render class),
their cels, anims and layouts. The engine never names a costume, chore or room.

## 5. Build side

### 5.1 Frame enumeration (the state walk)

For each composited costume:

1. **Chore set.** Collect the chores scripts post on actors wearing it: literal
   `animateCostume` args, `TalkAnimNr` chores, the init/walk/stand chores, and
   chores reached through locals. For the fight that is `SC_098`'s literal
   tables. Computed chore arguments the static scan cannot resolve are declared
   per costume in `actor_overrides.json` (a `chores` list), the same way other
   converter facts are declared.
2. **Walk.** BFS over limb states. Start: after `Init` (chore 1). Edges: post a
   chore (limbs it names reset to their start), or advance one step (play-once
   limbs clamp at `end`). Same-tick pairs (`SC_098`) are posted as an ordered
   pair. A state is the tuple of (limb, command index) for active limbs.
3. **Gate.** Every reachable state gets a layout (§5.3). The build fails if a
   state needs a 4th cell and loses more than a set number of pixels, unless the
   costume opts into clipping (§9).

### 5.2 Cels

- Each (limb, cel code) used by any reachable state is rendered **once**, at the
  costume's world scale (one scale per costume: the ego's, for fighters;
  `costume_cell_scale` is wrong here — it gives the training machine 0.61
  because its stand includes a raised arm).
- **Pre-mirrored** for the facing(s) the scripts use. Both facings → stored twice
  (or a runtime mirror; §11).
- Colours mapped to sprite pixel codes at build: `%00` transparent, `%01`
  `$D025`, `%10` sprite ink, `%11` `$D026`. This is the same quantisation the
  pool path does today (`quantize_codes`).
- Format: `w_bytes, h, rows` (2 bpp, 4 game px per byte, left-aligned), plus the
  cel's `rel_x/rel_y/move_x/move_y` already scaled. The runtime computes cel
  positions the SCUMM way (accumulated moves), so positions are not stored per
  frame.

### 5.3 Layouts

For each layout key the build runs the exact cover solver: ≤3 cells, cell
left/top at any offset from the anchor, at most one cell X-expanded (24 wide),
and keeps the minimal cover cheapest to composite (§0.2). Normal cells come
first in priority (lower sprite numbers, drawn on top); the X-expanded cell is
last. A cell draws only the limbs with a pixel that no higher-priority cell
holds (the record's limb mask), so a body pixel a normal cell holds is never
drawn again at half resolution.

- **Layout record:** count + per cell (dx s8, dy s8, flags: X-expanded /
  hidden, limb mask: which limbs draw into this cell, §6.3). Cells are in
  sprite priority order. Distinct layouts per costume: 83 / 82 / 73 (§0.1).
- **Key → layout:** a perfect hash over the *body* limbs' cel codes (the drawn
  limbs minus those the talk chores name; §0.1), computed at build time, with a
  1-byte check. The layout covers every head variant reachable with that body. A miss (a state the walk did not reach) uses the last
  good layout and clips. The gate makes misses impossible for scripted chores.
- The naive encoding measured 4.8 KB for three costumes. Phase 0 tries to pack it
  (dx/dy fit in a nibble pair relative to the anchor in many records; layouts
  repeat across states that differ only in the head).

### 5.4 Placement in ROM

The compositor reads cels, anims and layouts while its own bank is mapped. An
EasyFlash bank maps ROML and ROMH together, so **code and data must share a
bank**:

- ROML start: compositor code + its tables (~3.5 KB estimated: code ~1.5 KB,
  shift/mask/decimate tables ~2 KB, §6.3).
- The rest of ROML + all of ROMH: composited costume data (~12.5 KB available).
  The fight needs ~11.5 KB, so it fits one bank.
- More composited costumes later (vultures…) go into further banks, each with its
  own copy of the code + tables (~3.5 KB per bank, engine cost).

## 6. Runtime

### 6.1 Chore posting: a per-actor FIFO

`OP_ANIMCOSTUME` (Bank 17) stores the last chore per actor in `ACTOR_CHORE`
(`$F820`, with the serial in `ACTOR_CHORE_SER`, `$F830`). Two posts in the same
tick collapse to the last. That is fine for today's consumers but **wrong for
the fight**: `SC_098`'s first chore sets limbs the second does not.

New: a small FIFO per *composited* actor slot (4 entries + head/tail), written by
Bank 17 (**stores only** if it lands under the KERNAL: a read from Bank-17 code
there returns KERNAL ROM — `romcall.h`, the `ACTOR_CHORE` block), drained in order by MAIN step 1. On overflow,
keep the newest (degrades to today's behaviour). The existing `ACTOR_CHORE`
table keeps working for every other consumer.

### 6.2 Limb engine

Per composited actor: up to **8 limbs** × (cmd index, end, flags: active /
play-once / stopped). The fighters use 3–5 limbs (CO_044: 1, 2, 3, 4, 6).
Applying a chore and stepping limbs follows ScummVM `costumeDecodeData` /
`increaseAnim`, using the SCUMM anim and command bytes stored in the bank (§5,
0.9 KB). Talk works without special cases: `talk_line_post` posts the talk chore
and the head limb loops like any other.

**Cadence:** limbs advance on the same clock as NPC walk frames (the
`MASK_PHASE` gate, every 3rd frame). Matching SCUMM's per-costume `AnimSpeed` is
out of scope (as in the planted player). Phase 0 showed the layout table does
not depend on when a chore lands (§0.1), so the cadence affects only timing,
never table misses.

### 6.3 Compositor

Per cell, into a canvas with a guard byte after each 3-byte row (§0.3; the
spike's `compose.s` is the reference implementation). As built in Phase 0:
one pass per source byte, Y indexing the source row and two destination
pointers, X the source byte into per-phase tables `dst = (dst & MHp[b]) |
HIp[b]` (and `MLp`/`LOp` for the next byte): ~55 cycles per source byte. A
shifted row's edge byte spills into a guard instead of being clipped. The
original sketch, kept for reference:

1. Clear 64 bytes.
2. For each limb in order 0..15 whose cel rectangle intersects the cell: clip the
   rows to the cell, compute the phase `(cel_x − cell_x) & 3`, and blit with
   - **shift tables:** for phase p ∈ 1..3, `hi_p[b]` / `lo_p[b]` (the byte split
     over two destination bytes), 6 × 256 B;
   - **opaque-mask table:** `m[b]` = `%11` for each non-transparent pixel pair
     (256 B), so a later limb covers an earlier one: `dst = (dst & ~m) | src`;
   - **X-expanded cell:** decimate 4 px → 2 px through a 256-byte table and
     combine two source bytes into one. That avoids storing half-resolution cels.
     *Built:* a cel's visible rows are decimated once into a buffer, pairs on
     the cell grid (an odd offset shifts the row one game px on the way), then
     blitted like a normal cel at floor(dx/2).
3. Z-mask the cell when the room has a mask: `rom_mask_sprite(x, y, buf)` is
   already per cell (it is called twice today, for upper and lower). An
   X-expanded cell needs a variant whose mask-bit expansion covers 2 game px per
   sprite pixel. **The fight rooms never have a z-mask**, so
   the fight skips this step entirely; the X-expanded variant is only needed for
   a later composited actor in a masked room.
4. Copy the 64 bytes into the cell's sprite block. This can tear for one frame if
   the raster is on that sprite, the same as today's `temp_to_sprite`.

**Only when dirty.** Steps 4–6 of §4 run only when the limb state, the actor
position, `scroll_x` or the room's mask state changed. In an unmasked room
position and scroll only move the sprites (X/Y registers), so only a limb-state
change recomposites. A fighter standing still
costs nothing: the sprite blocks keep the last masked result. This avoids a
composed-cell cache (384 B of RAM for two actors) at the price of recompositing
on every move. Fighters move only between exchanges (`SC_085`'s `putActor`
steps), so that is rare.

### 6.4 Hardware sprites and blocks

There are 7 usable blocks (32–38, `$0800-$09BF`). Block 39 holds message state,
and the VIC cannot fetch sprites from `$1000-$1FFF`. Today: cursor 32, ego 33/34
on sprites 1/2, NPC slot 0 35/36 on 3/4, slot 1 37/38 on 5/6, sprite 7 unused.

A two-fighter scene needs cursor + 3 + 3 = **7 blocks and 7 sprites: exactly
what exists.** Rule: a composited actor's third cell borrows **NPC slot 1's**
resources (block and sprite 5, 6 or 7). While two 3-cell actors are present,
slot 1 is unavailable; the slot allocator treats it as busy. The fights only
have two actors.

- **Per frame:** X/Y of each cell, `$D01D` (X-expand) bits, sprite pointers, and
  hide (disable) for a cell the layout marks empty.
- **Colour:** each cell's `$D027+n` gets the actor's ink. Both fighters share
  `$D025/$D026` (multicolour 1/2). That is the existing constraint for all
  sprites.
- **Priority:** lower sprite numbers draw on top. Within one actor it does not
  matter (each pixel belongs to one cell). Between actors, give the actor SCUMM
  draws later (higher y, then higher actor index) the lower numbers. Whether a
  blade must pass *behind* the other fighter is an open question (§11).

### 6.5 RAM

| Item | Bytes |
|---|---|
| Limb state, 2 composited slots × 8 limbs × 3 B | 48 |
| Chore FIFO, 2 × (4 + 2) | 12 |
| Per slot: costume bank/ptr, layout idx, dirty key (x, y, scroll), cell→sprite map | ~16 |
| Compositor ZP scratch (main loop only, shared with existing temps) | ~6 |
| **Total** | **~80 B** |

**Lifetime: only while a composited actor is in the current room.** For the
fight that is from `SC_110` dressing the fighters (right after the room loads)
to the room change. So the RAM does not have to be free everywhere, only
untouched by anything that runs during a fight: the insult dialogue menu,
message printing, sound effects, the VM. The state is initialised when the
actor is dressed, so a room-load path that clobbers it is harmless. A mid-fight
save does not need it (§9: rebuilt from `ACTOR_CHORE` on load).

Candidates, in order:

1. **`$0B40-$0BC3` (132 B) — recommended.** *(Phase 3: only `$0B48-$0BC3`;
   the mask helper reaches `$0B44`.)* Both former users are gone: the
   talking-NPC mask capture (`actor_talk_mask_capture`, retired,
   see `game.c` near `TEMP_LOWER`) and the `rom_copier` view sweep over
   `$0B40-$1C3F` (gone with the direct-decompress change, `roomload_rom.c`
   "HISTORICAL" block; the comment in `vm_slot_helpers.s` that still describes
   the sweep is stale). No symbol claims it in `check_mem_collisions.py`
   (2026-10-27). Checked 2026-10-27: the fullscreen view loader installs at
   `$0300` and writes only `$2000`, `$C000`, `$0400` and `$D800`
   (`roomload_rom.c`, fullscreen path); the dialogue and text code reference
   nothing in `$0Bxx`. Before use: register the range in
   `check_mem_collisions.py` as compositor state, room-scoped.
2. The tail of the room bundle buffer, reserved by the build only in rooms that
   host composited actors (the fight rooms' bundles are 269 / 1 743 / 349 B of a
   2 048 B in-RAM window). Verify that the whole bundle is RAM-resident.
3. HIRAM BSS (MAIN-only reads; Bank-17 stores only).

## 7. CPU (estimates — Phase 0 measures)

Measured work: the blitter touches **~430 destination bytes per frame** on
average (max ~770), counting cels split across cells.

| Step | Estimate per composite |
|---|---|
| Clear 3 cells | ~1.3 k cycles |
| Blit, ~35 cycles per touched byte (shift + opaque mask) | ~15 k |
| Limb engine + layout lookup | ~1–2 k |
| Z-mask ×3, copy ×3 | today's per-cell cost ×1.5 |
| **Total** | **~17–18 k cycles ≈ one PAL frame** |

When both fighters change pose in the same mask pass (an exchange), that is
~35 k cycles inside one 3-frame window (~55 k usable), so **~60% CPU for the
length of an exchange**. When idle, it is ~0. The fight rooms play **no music,
only sound effects**, so during a fight the compositor
competes with the VM tick and sound effects only. A composited actor in a room
with music (later, e.g. a walking one: about a third of the CPU) also has to
fit beside the music IRQ windows. Phase 0
decides whether this is acceptable or whether to:

- stagger the two actors across alternate passes,
- pre-shift only the largest cels (phase-0 fast path, no shift tables), or
- let the build choose cell origins so the biggest cel in each frame lands on
  phase 0.

## 8. Engine vs game separation

- Which costumes are composited is the **render class** in
  `actor_config.json` (`BIGSPRITE`), decided by the converter from measured
  widths and set by hand in `actor_overrides.json`. The engine reads the class
  table. It never compares a costume id.
- Chore sets come from the scripts plus declared overrides, never from engine
  constants.
- The only fixed facts in the engine are hardware ones (7 blocks, cell size,
  ≤3 cells).

## 9. Limits and non-goals

- **≤3 cells per actor, ≤2 composited actors at once.** ~9% of the fight states
  need a 4th cell. Those clip the cell covering the fewest pixels (measured loss
  is small; the gate reports it). A 4th cell would cost the cursor.
- **Planted, not composited:** the training machine in Smirk's gym (CO_107) stands
  at one spot (`walkActorTo(3,194,123)`) and is a multi-part contraption (9 limbs,
  a 72×35 cel). That is a `BITMAP_PLANTED` job with the existing chore-sequence
  player. Its ROM cost is not measured yet.
- **Palette variants:** CO_087's five pirates recolour several colours each
  (`Palette(13,15)`, `(5,7)`, …). One ink per actor cannot express that.
  `docs/known_limitations.md` already lists the sword-fight pirates. Build-time
  recoloured cel sets per variant would cost ~2 KB each.
- **Scale tiers:** composited costumes draw at one scale. Perspective scaling of
  a composited actor is not supported.
- **Half-sprite multiplexer** (an unbuilt design): it
  gives each actor one hardware sprite retriggered at the waist. A composited
  actor's cells cannot share that trick, so if the multiplexer lands, a
  composited actor costs one lane per cell column. Both can coexist; neither
  blocks the other.
- **Save/load mid-fight:** limb state is derived. On load it is rebuilt by
  posting the actor's `ACTOR_CHORE`. That is approximate; the head may come back
  in its default state.

## 10. Phases

0. **Spike (no engine changes). DONE 2026-10-27, results in §0.**
   - Port the measurement model into `tools/` (state walk, cover solver, layout
     packing). Re-measure §2 with the BFS state walk.
   - Write the blitter in 6502 and measure cycles on py65 (the `fmtb_core.s`
     harness pattern) over every enumerated fight frame.
   - Exit: data ≤ 12 KB for the three fighters, composite ≤ 20 k cycles per actor,
     or a documented reason to change §6.3.
1. **Build emitter + gate. DONE 2026-10-28.** `tools/graphics/limb_compositor.py emit`
   writes `data/mi1-ega/limb_compositor/` (bank images + manifest; make
   re-emits when an input changes); `build_crt.py limb_compositor_banks()`
   places them. As built:
   - Declarations moved to `data/mi1-ega/limb_compositor.json` (not
     `actor_overrides.json`); render classes untouched, so no engine change.
   - Bank: 16 page tables (the 15 compositor tables + a Pearson permutation
     for the hash) `$8000-$8FFF`, header `$9000`, costume blocks, code window
     `$B200-$BFFF` (3.5 KB, empty until Phase 2). Block format in the tool's
     "Bank emitter" comment.
   - Hash: two Pearson hashes over the body key (CHD displacement, check byte
     = h1). A rotate/xor hash was tried first: linear, so the seed could not
     break its collisions.
   - Sizes: CO_044 4 402 B, CO_045 4 013 B, CO_087 4 551 B (13.0 KB; fixed
     13-byte layout records and the hash cost ~0.5 KB per costume over §0.1).
     First-fit decreasing: bank 63 = CO_087 + CO_045 (**130 B spare**), bank 62
     = CO_044 (4 295 B spare).
   - Gate (`gate_costume`): the image read the runtime's way reaches the
     model's draw keys through its own limb engine, every key's lookup returns
     the model's layout and limb masks, every cel reads back, clip loss ≤
     `clip_px` (16).
   - Shipping: a bank ships on a cart that has one of its costumes' rooms
     (derived from SC_110's callers: 44/49/60 → cart 1 only). Banks are
     numbered from the top of the cart down; both `build_all_room_chips`
     callers reserve them. Their spare space is held back from the gap
     packers: offering it moved object images (51 banks instead of 50) and
     with them the engine's index tables.
   - Cart 1 leftover: 39 970 → 7 202 B (banks 62/63 were wholly unused).
2. **Static draw. DONE 2026-10-28.** As built:
   - Bank code `src/lc/lc_bank.s` (3 156 B of the 3 584 B window): dispatcher
     at `$8000` (the trampoline's JSR target, so the bank layout became code
     `$8000` / tables `$8E00` / data `$9E00`, format v2), `LC_FUNC_COMPOSE`:
     reset, post a chore list, draw key, Pearson lookup, per-cell compose,
     copy to the caller's blocks, return cell offsets + ink. RAM: inputs,
     result, limb state and scalars in `$0B40-$0BC3` (`lc/lc_ram.inc`);
     canvas + a 43 B decimation buffer (X-expanded cels in row chunks) in
     `$0340-$03BF` and ZP `$B0-$BF` saved/restored, both only inside the call.
   - Format v2: anim records pre-chewed into 3-byte ops over the drawn limbs,
     commands compacted to the intervals they name (≤ 184 B, 1-byte indices),
     ink per costume. Smaller by ~0.1 KB per costume.
   - Engine `src/game/lc_draw.s` (MAIN, linked only when `GAME_LIMB_COMP`):
     the LC directory (bank 8 ROMH `$AF80`, written by build_crt) maps
     costume → bank; `lc_ego_tick` (game.c, beside `ego_planted_tick`)
     composes on a costume or room change (a room entry redraws the ego's
     blocks) and places the cells every frame in sprites 1, 2, 5 (blocks 33,
     34, 37), with `$D01D` for the X-expanded cell. +465 B of MAIN (375 B
     left).
   - Pose: `_lc_pose` (DATA, pokeable for tests) = init (1) then stand (3),
     SCUMM's initActor defaults.
   - Verified: `limb_compositor.py bankcheck` (py65, 87 composes, 0
     mismatches, worst 27.6 k cycles) and in VICE, blocks read back from the
     running C64 equal the Python reference for the stand pose and for the
     lunge `(6,14)` (two normal cells + the X-expanded blade cell).
   - **Stopgaps until Phase 4:** sprite 5 / block 37 are taken from NPC
     slot 1 through `LC_OWNED` (`$0BC1`): `update_npcs` and
     `apply_npc_masks` skip slot 1 while it is set, so a slot-1 NPC is
     hidden while the ego is composited. No z-mask, no elevation.
   - **Interim regression:** in the fights the ego (CO_044) now stands in
     one pose until Phase 3 animates it. The opponents (NPC path) are
     unchanged.
   - The compose runs in one SEI'd ROM call (up to ~28 k cycles); music IRQ
     windows will be needed once a composited actor animates in a room with
     music.
3. **Limb engine + FIFO. DONE 2026-10-28.** As built:
   - **Post ring, not a per-actor FIFO.** `OP_ANIMCOSTUME` (Bank 17) already
     bumps `CHORE_SERIAL` (low RAM) per post; it now also STORES
     `(actor, chore)` at `LC_RING_ACT/CHORE[serial & 7]` (`$FFE3`, under the
     KERNAL — store-only works because the index comes from low RAM). The
     engine's talk posts (`talk_line_post`) do the same. `lc_draw.s` replays
     every post since its last serial, in order; more than 8 in one pass
     falls back to `ACTOR_CHORE` (the last post). No registration, so posts
     made in the tick that sets the costume are not lost. Bank 17 +45 B.
   - **Cadence:** one bank call per main-loop pass (= one VM frame for the
     scripts), in SCUMM's order: the scripts' posts, draw, then
     `animateCostume`'s step (ScummVM v4/v5 draws before it animates, so a
     chore's first cel is shown). A pose that did not change costs the call
     (~1-2 k cycles) but no compose (`LC_RES_DIRTY`).
   - Bank flags `LC_F_RESET` (costume change: reset + init chore 1, as
     `_costumeNeedsInit`), `LC_F_FORCE` (room change: the room-entry draw
     overwrote the blocks), `LC_F_STEP`. A pose missing from the table reuses
     the last layout. `lc_bank.s` 3 302 B.
   - **RAM bug found:** the wide-room mask helper (installed at `$0AC2` before
     every wide mask load) is 131 B, not the 125 B the collision checker
     recorded, so it ends at `$0B44` and overwrote the compositor's inputs
     on a room load. The compositor RAM now starts at `$0B48` (phase-disjoint
     scalars aliased to fit); the checker entry is corrected and an assert in
     `scroll_rom.s` fails the build if the helper reaches `$0B48`. (§0.3 and
     §6.5's "$0B40-$0BC3 is free" was wrong for that reason.)
   - Verified: `bankcheck` (py65) now plays sessions — reset, every chore
     group and talk chore with 20 steps each: 1 713 passes, 632 recomposes,
     0 mismatches, worst 30.4 k cycles. In VICE: a same-tick `(6,14)` pair
     injected into the ring plays out to the model's end state, its drawn
     blocks equal the model's, and the state survives room loads.
   - **Facing bug fixed:** the emitter took `render_costume._facing_mirror`
     as "flip", but ScummVM's `ClassicCostumeRenderer` draws a cel flipped
     when `_mirror` is FALSE — West only (`anim_frames.flip_for`, the rule
     the sprite pool already used). Every compositor cel was mirrored
     the wrong way: the ego (facing W) lunged away from his opponent, and the
     Phase 0 previews were mirror images. Flipped cels are now placed the
     ScummVM way (pixel 0 at −(acc+rel), extending left).
   - **Real fights:** `scenarios/swordmaster.jsonl` (DEBUG_RNG + DEBUG_STEP
     build) PASSES three times (38 events, end state matches) through the
     Sword Master fight (room 44) and a road encounter (room 49); window
     grabs show the ego lunging at the opponent, changing pose per exchange.
   - Not yet: the opponent (NPC path) — done in Phase 4.
4. **Allocation, opponent, dirty tracking. DONE 2026-10-28.** As built:
   - **Two composited actors.** lc slot 0 = the ego, lc slot 1 = the first
     NPC slot whose actor wears a composited costume (`lc_npc_tick`, called
     from `update_npcs` after `npc_dy_update`; per-NPC-slot costume → bank
     cache, so the bank-8 directory is scanned only on a costume change).
     Keyed on (costume, actor): a change resets the limbs and posts chore 1.
     Posts come from the same ring, filtered by actor, with a drain index
     per lc slot.
   - **Fixed sprite sets.** Set 0 = sprites 1, 2, 5 (blocks 33, 34, 37),
     set 1 = 3, 4, 6 (35, 36, 38). Either set takes a sprite of NPC slot 1,
     so `LC_OWNED` (`$0BC1`) is now an **allocation** (the whole set while
     its actor is composited, not the cells lit this frame): `update_npcs`
     and `apply_npc_masks` skip slot 0 while `$18` is owned and slot 1
     while `$60` is. With an ego and an opponent composited, both NPC slots
     are off, which the fights (two actors) allow. Releasing a set clears
     its `$D015`/`$D01D` bits and forces an NPC repaint (`npc_mask_force`).
     When the ego is off-room, `update_actor` also hides its third cell.
   - **Placement moved into the bank.** The bank now writes the set's X/Y,
     colour, sprite pointers and `$D010`/`$D01D`/`$D015` bits every call,
     from the persisted layout record (`LC_LAY`) and new inputs
     `LC_IN_SET`, `LC_IN_X`, `LC_IN_Y`. `LC_IN_BLK` and the `LC_RES_*`
     results (except `LC_RES_DIRTY`) are gone. Bank code 3 565 of 3 584 B
     (**19 B left**: the next feature needs the code window grown by a
     page, which bank 0's 300 B of spare data space barely allows).
   - **Limb state per actor.** The persistent bytes are one contiguous block
     `LC_STATE` (`$0B5A-$0B84`, 43 B: `LC_LAY` moved in front of `LC_CUR`).
     lc slot 1's copy lives in MAIN BSS (HIRAM) and `lc_swap` exchanges it
     with `LC_STATE` around slot 1's call.
   - **Dirty tracking** was already in place from Phase 3: the bank
     recomposes only when the draw key changed or `LC_F_FORCE` is set (a
     costume or room change: `game_change_room` zeroes the NPC blocks, the
     room-entry draw overwrites the ego's). Position and scroll changes
     only move the sprites.
   - Cost: MAIN 236 → 182 B free (placement out, the second slot, swap and
     NPC search in); HIRAM BSS +58 B. The debug build's HIRAM was 1 B over
     until the ego's cache entry was dropped (lc_run's per-slot
     costume/bank already caches it).
   - Verified: `bankcheck` now runs the costumes **interleaved on one
     machine**, alternating sprite sets, swapping `LC_STATE` per costume
     and scrambling every transient byte (`$0B52-$0B59`, `$0B85-$0BC0`,
     `$0340-$03BF`) and the VIC registers between passes. It checks blocks,
     placement (X/Y/MSB, colour, pointer) and that the other set's VIC bits
     are untouched: 1 713 passes, 0 mismatches, worst 31.4 k cycles.
     `swordmaster.jsonl` PASSES (38 events) on a DEBUG_RNG + DEBUG_STEP
     build, and window grabs of room 44 show both fighters composited and
     changing pose (the Sword Master is no longer the static NPC frame).
   - **Found in a VICE play test, and fixed:**
     - *Flicker on every pose change* (a frame of new images at the old
       layout's positions). The cells of a recompose now go to staging
       (all but the last in `$0100-$017F`, the bottom of the stack page,
       which only this SEI'd call uses — the call enters at SP `$F4`,
       measured, and refuses to run below `$A0`; the last cell stays in the
       canvas). `commit` then waits until the raster is outside the actor's
       rows (`[y+50-120, y+50+8]`, lines past 255 always clear) and copies
       all blocks; `place` follows at once. The canvas clear became a loop
       (it was 189 B unrolled), which paid for the commit: bank code 3 517 B.
       Worst call 35.5 k cycles.
     - *The opponent never drew his sword at the fight start.* SC_070 posts
       the draw-sword chore 12 on `Var[269]`, which SC_110 dresses as the
       opponent; the dressing scan only linked costume and posts within one
       script, so 45 and 87 had no layouts for it and reused the stand
       layout. `dressing_scan` now links an actor held in a global across
       scripts. Costume 45 also inherits 87's talk-stop chores through the
       shared global (harmless over-coverage). The bigger 45 made first fit
       fill bank 0 exactly, so the packer now uses worst fit: bank 0 = 87
       (4 015 B spare), bank 1 = 44 + 45 (253 B spare).
     - *Guybrush grey after the fight.* The bank inks sprites 1/2 with the
       fight costume's colour, but only the pooled-costume path latched the
       ego's own colour (`sprite_rom.s ego_spr_saved/def`) for restoring;
       `lc_ego_tick` now latches it the same way.
     - `bankcheck` sessions now also post every single chore (not only the
       groups and talk chores): 1 923 passes, 0 mismatches.
   - Not done: elevation for composited actors (the fights have none), the
     X-expanded z-mask variant (the fight rooms have no mask), and the
     choice of which actor draws on top (set 0 above set 1's normal cells,
     below its X-expanded cell; §11.2).
5. **Training machine as a planted actor.**
6. **Verify end to end** with the existing swordfight replays
   (`swordmaster.jsonl` and the road-fight chains), plus a visual check.

## 11. Open questions

1. ~~Where do the ~80 B of state live?~~ **`$0B40-$0BC3`** (§6.5): it only has
   to be untouched while a composited actor is in the room, its two former users
   are gone, and the room-load and dialogue paths do not write it. Register it
   in the checker when Phase 1 claims it.
2. Does a blade ever need to pass **behind** the other fighter? If so, sprite
   numbers must be chosen per frame, not per actor (§6.4).
3. Runtime mirroring vs storing both facings. The fight needs one facing per
   costume; the vultures may need both.
4. ~~Do the fight rooms have z-masks?~~ **Resolved: never.**
   §6.3 step 3 is skipped in the fight.
5. Is ~60% CPU during an exchange acceptable next to the VM tick and sound
   effects? (There is no music in the fight rooms. Music IRQ
   windows matter only for later composited actors in rooms
   with music.)
