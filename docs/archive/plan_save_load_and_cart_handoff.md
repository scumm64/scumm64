# Plan: save/load system and two-cart hand-off

**Status:** IMPLEMENTED: save/load (`game/saveload.s`), the F5 menu, and the
cart 1->2 and 2->3 seams; 3c was superseded by the whole-game object model.
The on-disk format section and the 58-object-cap flag below are historical:
the current format is in `src/game/saveload.s` (`SAV_VERSION` 10+, obj_state
one 472 B region). Not yet done: the real-hardware checklist (F5 key,
joystick slot clicks, 1541 timing).

## Context

MI1 does not fit in one 1MB EasyFlash. The shipping target is a **two-cart
edition** (each cart a standard ≤1MB EF, so the Ultimate II's EF emulation
accepts it); a single 2MB cart is a downstream *packaging* of the same
partitioned content (banks 0–63 = cart 1, 64–127 = cart 2, the seam code
flips the high bank bit instead of asking for a physical swap).

The two-cart split needs a **state hand-off** at the seam. On real hardware
an EasyFlash cart cannot be hot-swapped — swapping cart 1 for cart 2 means a
reset/power-cycle, so **all RAM and REU contents are lost**. The only channel
that survives the swap is non-volatile storage: **disk**. This forces a
save/load system — which a C64 adventure of this length wants anyway. The two
are the same subsystem: the cart hand-off is one special invocation (auto-save
at the seam, auto-load on cart 2 boot) over a general player-facing save/load.

### Seam location

The natural act boundary is the **voyage from Mêlée Island to Monkey Island**
(the classic "disk 2" point): Cart 1 = Parts 1–3 (Mêlée), Cart 2 = Parts 4–5
(Monkey + LeChuck). It is narratively clean, a natural save point, and
**quiescent** — scripts idle, no cutscene, ego settled. Saving state-at-rest
(not the VM thread stack) keeps the format small and avoids serializing or
resuming mid-cutscene script frames.

### Capacity (informational)

Cart 1 currently holds the first half at ~2/3 occupancy (~21 banks free).
Wide-room compression is expected to shrink first-half logic to ~half a cart,
leaving ~half a cart (~512 KB) for first-half animation and sound — generous
for EGA costume frames + SID audio. The seam is feasible as drawn.

## The canonical save-state vector

`tools/emulator/progress_snapshot.py` is the working prototype of this — it dumps/restores
story state over the VICE monitor as a stand-in for savegames. The on-cart
system serializes the **same** state to a disk file. Audited contents:

| Region          | Addr   | Size  | Contents |
|-----------------|--------|-------|----------|
| `vars`          | $CC20  | 512 B | SCUMM globals Var[0..255], 16-bit lo/hi. Includes literal Bit[] (packed into Var[140..175] + class bits in 176), and converter high-var/high-local remaps — everything var-shaped. |
| `bitvars`       | $1D20  | 128 B | Variable-indexed Bit[] array (`BIT_VARS_BASE`), written by OP_LDBITVAR_V/OP_STBITVAR_V for `Bit[base + Var[x]]` refs. **Added 2026-07-04 — missing from the original audit** (and from progress_snapshot.py v1); persistent story state, cleared only at boot (game.c init). |
| `obj_state`     | $1DF4  | 120 B | 40 × ObjectState{state,owner,room} (ids 0..39; owner==1 → inventory). **Also holds mug dynamic-class at $1DF7–$1E00** (overlaid on unused obj_state[1..4]). |
| `obj_state_ext` | $CB44  | 54 B  | 18 × ObjectState{state,owner,room} (ids 40..57). |
| `current_room`  | (BSS)  | 1 B   | Live room id (`_current_room`; read by symbol — BSS floats across builds, do not hardcode). |
| ego x / y       | (BSS)  | 3 B   | `_actor_x` (word), `_actor_y` (byte). Outside bulk regions; **optional** (spawn-table fallback on load). |

**Total ≈ 818 bytes.** One small disk file; no streaming.

### NOT saved (re-derived on room load)

Untouchable mask, inventory UI cache, verb registration, actor sprites/walk
state, and all transient VM state (running script slots, cutscene pointers,
dialogue tables). This is the quiescent-seam contract: serialize state-at-rest,
poke it back, then trigger a room (re)load so the scene/UI/scripts rebuild.

## Audit findings

1. **`class_bit_map` is Var-resident — CONFIRMED 2026-07-04.** The map is
   consumed at *build time* only: `class_alloc.py` emits (var, bit) pairs that
   `scumm2mi64/opcodes.py` `bit_to_packed` lowers into ordinary Global[140..175]
   + Global[176] reads/writes in the converted bytecode, and boot seeds are
   injected into the boot script by `build_global_scripts.py`. There is no
   engine-side RAM array and none can appear without a converter rewrite —
   class-bit state rides inside `vars` structurally, not incidentally.

1b. **Bit variables have a SECOND store — found 2026-07-04 by the audit for
   work item 1.** Literal `Bit[N]` refs are packed into globals (above), but
   variable-indexed refs (`Bit[base + Var[x]]`) are emitted as
   OP_LDBITVAR_V/OP_STBITVAR_V against the dedicated 128-byte array at
   `BIT_VARS_BASE = $1D20` (vm_fetch.s). That array persists across rooms
   (boot-only clear, game.c) and was missing from both this plan's original
   vector and progress_snapshot.py v1. Now a 4th bulk region (`bitvars`);
   snapshot format bumped to v2.

1c. **Audited NOT-persistent (documented in the checker):** untouchable mask
   $CEC4 (re-seeded from static class-24 data every room entry;
   cross-room runtime setClass is a documented no-op), ext_state $1E6C
   (room-local, cleared by game_change_room), per-actor room table $1CD0 and
   verb_table $1460 (rebuilt on room load).

2. **Mug dynamic-class state is captured incidentally.** `MUG_DYN_CLASS_BASE`
   was relocated off the unsafe $CB7A to **$1DF7–$1E00, overlaid on unused
   `obj_state[1..4]`** (fix for the corroding-mug clobber: the indexed opcodes are word-indexed,
   so 5 mugs span 10 bytes, and at $CB7A they reached live actor state and
   a sprite background-save buffer; the lowest real object id is 20, so
   `obj_state[1..4]` is free). It rides inside the captured `obj_state`
   region by side effect of that placement, not by a save-driven decision.

3. **`current_room` and ego pos live outside the bulk regions (BSS).** The
   Python tool reads them as JSON metadata via `game.lbl`; the on-cart
   serializer links against the C symbols (`current_room`, `actor_x`,
   `actor_y`) directly, so no address is hardcoded anywhere.

### The structural risk

The vector is complete **today by coincidence** — every persistent dynamic
store happens to sit inside Var[] or obj_state. **Nothing enforces that.** A
future feature that parks new persistent state outside those regions (exactly
what the original $CB7A placement would have been) drops out of the save with
**no build error**. This is the project's signature failure mode — the reason
`check_mem_collisions.py`, `check_remap_vs_game()`, `check_game_usage()`, and
the `OPCODE_SIZES` invariant exist. The plan's first work item closes it.

## Work items

### 1. Build-time guard: persistent state ⊆ save vector — DONE 2026-07-04

Implemented in `tools/checks/check_mem_collisions.py` ("SAVE-VECTOR GUARD" section):

- `SAVE_VECTOR` — the bulk regions; scalars are read by symbol at save
  time.  Now **five**, 1176 B total (this list was stale from the
  2026-07-26 object-model migration until 2026-09-16):

  | region | addr + size | added |
  |---|---|---|
  | `vars` | `$CC20+512` | v1 |
  | `bitvars` | `$1D20+128` | v2 (2026-07-04) |
  | `obj_state` | `$1DF4+472` | v5 — unified 2 B/slot; the old `$1DF4+120` core plus the `$CB44+54` ext block are GONE |
  | `persist_val` | `$1970+48` | v5 (2026-07-14) |
  | `actor_room` | `$CEE6+16` | **v6 (2026-09-16)** |
- `PERSISTENT_REGIONS` — the audited registry of cross-room state; every
  byte must fall inside `SAVE_VECTOR` or the checker exits nonzero naming
  the stray region.
- Anchor checks — `GLOBALS_BASE`/`BIT_VARS_BASE` symbol addresses (source
  scan) and `OBJ_CORE`/`OBJ_EXT` linker segments (game.map) must match the
  vector; a relocation fails the check until serializer + snapshot tool +
  guard are updated together.
- The audited NOT-persistent exclusions are documented next to the tables.

The residual manual step: new cross-room state must be *added* to
`PERSISTENT_REGIONS`. The allocation-table habit this repo already has
(every fixed address gets an entry) plus the comment block at the tables
make that the natural place a reviewer looks.

### 2. On-cart serialize / deserialize to disk — DONE 2026-07-04 (VICE-verified)

Implemented in `src/game/saveload.c` + `src/game/saveload_iec.s`; mailbox
`save_request`/`save_result` polled by `save_poll()` in the main loop
($80|slot = save, $40|slot = load — the F5 UI and the monitor test driver
share this path). Two-pass load: pass 1 validates magic/version/checksum
writing nothing; only a valid file is re-read straight into the live
regions. Verified end-to-end in VICE: save→mutate→load round-trip,
empty-slot probe (ERR_EMPTY, state untouched), and both parity directions
(cart-written file imports via `progress_snapshot.py import`;
Python-`export`ed snapshot loads on cart with obj_state byte-exact).

Hard-won implementation facts (all documented in the source):

- **KERNAL's vectored file API is unusable** — SCUMM64's refill routine +
  IRQ stub squat on the indirect vectors $031A-$0333. The core therefore
  uses the NON-vectored IEC primitives (LISTEN/SECOND/CIOUT/TALK/TKSA/
  ACPTR/UNLSN/UNTLK) directly.
- **$02A1 hazard**: LISTEN/TALK begin with the RS-232 idle wait ($F0A4)
  which spins until $02A1 == 0; SCUMM64's keep-cart trampoline occupies
  $0292-$02AA so $02A1 is a nonzero code byte → KERNAL hangs forever.
  `iec_guard_begin/end` zero/restore it around disk ops.
- **cc65 charmap**: uppercase C char literals compile to SHIFTED PETSCII
  ($C1-$DA) on the c64 target — the drive's filename/mode parser rejects
  them. All protocol bytes are explicit hex values.
- **Buffers**: hdr/fname/rs232-stash live at $C9C8-$C9E1 (mask-copier
  scratch, temporal-exclusion) because BSSRAM is full.
- **Cost**: the original cc65 build cost 1,447 B MAIN; ported to
  assembly 2026-07-04 (`saveload.s`, 919 B — the C files are deleted). Same API except `save_probe(slot)` returns
  the room id via the `save_probe_room` global instead of a pointer
  arg. Regression-gated with `tools/emulator/test_saveload_e2e.py` (round-trip,
  empty slot, Python↔cart parity in both directions, bitvars byte-exact).
  MAIN free after the port: ~1,380 B.

**Test harness**: the locally-built VICE 3.10's true-drive IEC emulation
is non-functional (drive CPU runs but never sees ATN — verified with a
stock C64, no cart; this is likely why the project runs `-drive8type 0`).
Use the KERNAL-trap virtual drive instead:
`-trapdevice8 -drive8type 1541 +drive8truedrive -8 saves.d64`.
Real hardware is unaffected — the engine code is plain KERNAL IEC.
Driver script pattern: poke `_save_request` via the remote monitor
(`tools/emulator/test_saveload_e2e.py`; boot-skip = poke
$CFA9=1 while $CFA6 != 0 until room 33).

The restore *mechanism* already exists and is proven in `cmd_restore`: **poke
the regions back, then queue a room change through the engine's pending-room
mailbox ($CF60) with spawn coords ($CF61–$CF64)** so the scene/UI/scripts
rebuild from restored state. The C version is the same contract, sourced from a
disk file instead of Python over the monitor.

- **Save**: gather the vector (the bulk regions + `current_room` + optional ego
  pos) into a buffer, write a small header (magic + `SAV_VERSION` + the
  `SAVE_MAP_HASH` byte), write to a disk file via KERNAL/drive calls.  The
  header version is the ENGINE's `SAV_VERSION`, NOT the snapshot tool's
  `FORMAT_VERSION` — conflating the two left `progress_snapshot.py export`
  emitting files the cart rejected `ERR_FORMAT` for two engine versions
  running (fixed 2026-09-16; it now stamps `ENGINE_VER_WRITE`).
- **Load**: read the file, validate header/version, poke the regions, set
  `$CF60` (+ spawn coords or zeros for spawn-table fallback), let the engine
  resume into a clean room load.
- **Trigger discipline**: only at a quiescent point (idle, controllable, no
  dialogue/cutscene) — same precondition `progress_snapshot.py` documents.
- **Format parity**: keep the on-cart file layout and the Python snapshot
  schema in lockstep so the test tool can read/write real savegames (and
  vice-versa) — this keeps `progress_snapshot.py` useful as a test accelerator.

Disk dependency: the canonical VICE launch uses `-drive8type 0` (no drive);
save/load testing needs a real/virtual drive enabled in the harness.

### 2b. Player-facing F5 pause/save/load UI — DONE 2026-07-04 (VICE-verified)

`src/game/pause_menu.c` (+ `pause_f5.s` matrix scan) — the game-specific
visual layer over the engine core. F5 toggles a modal pause: the UI area
(rows 18-24) is replaced by a status row and two slot rows
(`Save: 1..8` / `Load: 1..8`); the room view freezes (main loop gate
after `switch_to_bitmap()` — no VM ticks / actor / NPC / input
processing while open, cursor stays live). Click a digit to act; a
successful load closes the menu and the queued room change rebuilds
scene + UI. Slots are NOT pre-probed (a real 1541 would stall the menu
for seconds); loading an empty slot reports "Empty slot." harmlessly.
Opening is refused during cutscenes, dialogue, and fullscreen rooms.

- F5 scan: direct matrix read (column 0 / row bit 6) with a DDRA
  widen/restore dance — GETIN is dead and cia_init leaves DDRA=$80.
- Debug hooks (mirroring handle_input's replay protocol): poke $C6=1 +
  $0277=$28 toggles the menu; $0277=$29 with $0278=is_load, $0279=slot
  acts on a slot. The whole flow is VICE-verified through these
  (open/freeze/save/empty-load/load/close screenshots + state checks).
- **Real-hardware checklist** (not emulator-verifiable here): the F5
  key itself (xdotool cannot reach VICE's matrix on the headless
  display; the scan sequence is stock-KERNAL-identical), joystick-fire
  slot clicks, and real 1541 timing (scratch-then-open replace flow).
- Cost: ~960 B MAIN (pause_menu.o 725+155, pause_f5.o 37). The 367 B
  squeeze this left was resolved the same day by porting the
  get_room_message cluster to `game/room_msg.s` (~1,059 B cc65 → 491 B) — **MAIN free: 935 B**, so the 0.5 KB music budget
  fits again. That port also fixed a LIVE bug: `cross_room_read_message`
  still had the broken single-run carry chain in its step-2/3 address
  math, returning raw offset-table bytes instead of text for cross-room
  inventory examines against large source tables (rooms 30/70 verified
  via `tools/probe_room_messages.py`, an A/B monitor-trampoline probe since
  removed).

### 3. Cart-boundary auto-save / auto-load

A thin layer over (2). NOTE 2026-07-23: the shipping cart split changed to
**cart 1 = parts 1+4, cart 2 = parts 2+3** (packer verdict, see
game.json `planned_cart_split`, since removed). The seam is now
the **end-of-part-1 dock cutscene**, not the Monkey Island voyage:
room 83's `LS_200` tail is `call_script(119); stop_self`, and `SC_119` is
the entire Part-2 transition (title card room 97 → sailing shot 87 →
part-1 inventory strip via `setOwnerOf(...,0)` → `loadRoom 19`). The
data-layer snip: cart 1 replaces the `call_script(119)` with the save
trigger + "insert cart 2" screen; cart 2's boot patch runs the load and
then starts SC_119 unmodified.

- **3a. Script-facing save/load trigger — DONE 2026-07-24 (VICE-verified).**
  No new VM opcode (bank 17 is ~40 B from full; an opcode + wait-channel
  did not fit): requests go through a **var-mailbox** instead, the
  sanctioned script↔engine channel. `game.json limits.saveload_req_var /
  saveload_res_var` (mi1-ega: Var[62]/Var[63], vetted free + claimed in
  `global_registry.py`, enforced by `check_game_usage()`) →
  `gen_game_limits.py` emits `SAVELOAD_REQ_ADDR/RES_ADDR` →
  `save_poll` (saveload.s) consumes the req var each frame alongside the
  existing `_save_request` byte mailbox. Encodings (mirror real SCUMM v4
  `o4_saveLoadGame` commands): `$80|slot` save, `$40|slot` full load,
  `$60|slot` **state-only load** (new bit-5 modifier: poke state, skip
  spawn/pending-room — the requesting script drives the next loadRoom;
  needed because the saved room lives on the *other* cart). Malformed
  commands answer ERR_FORMAT rather than hanging the polling script.
  Script protocol: preset res var to 255, write req var, yield until
  res ≠ 255 (result = SAVE_* codes from saveload.h). The direct C API
  (`save_read`, F5 menu) is pinned to full-load semantics; state-only is
  reachable only via the mailboxes. `$C0|slot` = probe (header-only
  validity check, real v4's "test if save exists") added 2026-07-24:
  the seam save MUST verify its write with it — KERNAL IEC save_write
  reports OK from the transfer status alone and does not confirm the
  file persisted (no-disk / unformatted / write-protected / full-disk
  can slip through), and the seam save is the one save the player
  cannot redo. Regression harness: `tools/test_saveload_varmb.py` (since removed)
  (var save/state-only/full/malformed/probe + byte-mailbox regression
  + Var[63] no-leak canary).
- **3b. Data-layer seam patches — cart-1 side DONE 2026-07-24
  (VICE-verified end-to-end)**: `regenerate_083` in
  `regenerate_scripts.sh` replaces LS_200's tail `call_script(119)`
  with a jump to a 78-byte appended handshake: save `$80|0` → poll →
  on error, narrator prompt "Please put a formatted save disk in
  drive 8." + 3 s delay + retry → on OK, **verify with `$C0|0`
  read-back probe** (false-OK guard, see above) → on verified OK,
  CUTSCENE (engine-level input freeze, never ended) + terminal screen
  ("Part One is complete!  Insert cartridge two…", re-shown on a
  loop).  Two new messages appended to room 83's message table; room
  83 is cart-1-only so the patch needs no cart gating.  Test recipe
  (VICE): poke `Var[212]=3` + pending-room 83 from controllable room
  33 — 212 selects the dock scene (1→SC_062, **3→LS_200 departure**,
  6→inventory-strip only); answer the two crew-farewell dialogues by
  poking `Var[205]=120` (the MI64_DLG_SLOT choice channel); skip
  overrides via `$CFA9`.  Driver:
  `tools/test_seam_cart1.py` (since removed).
- **3b-cart2. Cart-2 boot handshake — DONE 2026-07-24 (VICE-verified
  end-to-end).** SC_001's boot injects the continue-from-save handshake
  via a NEW generic mechanism (needed because the handshake is bigger
  than the site it replaces, which NOP-only patches can't do):
  `build_global_scripts.py` `_apply_appends` — the global-script analogue
  of the room-83 seam patch — appends bytecode + messages to a global
  script and repoints an anchor with a JMP; the spec (bytecode as a token
  list with `{"jr":N}` block-relative jumps + `{"msg":K}` message ids)
  lives in `patches.json` `global_script_appends`, gated `when:cart2_boot`
  (which implies `skip_intro`). Built with `--cart2-boot`.
  **The anchor is SC_001's COLD-boot path**: at boot `Local[0]==0`, so
  instr 348 `jump_unless L0E07` branches to L0E07 (`put_actor_room(EGO,38)
  + followCamera`), NOT instr 350's `load_room 38` (that runs only on the
  `Local[0]!=0` warp entry — anchoring there did nothing, found live).
  Anchor = `5f 01 26 0e 01 a0 00 48 00`. Handshake: insert-disk prompt →
  `$60|0` state-only load (retry ~3 s until valid) → `START_GLOBAL 23`
  (cursor/hover, replaces the anchored body's call) + `START_GLOBAL 119`
  → STOP. **Required engine fix**: `game.c` now calls `save_poll()` in
  the blank-screen main-loop branch — the handshake loads while the
  screen is blank (SC_001's `load_room(0)` precedes the first room), and
  that branch previously skipped the mailbox → infinite poll.
  Verified: boot → load `Var[63]=0` → SC_119 runs 97→87→19 → playable in
  room 19 with verbs/cursor. **Build gotcha**: the global blob path is
  shared, so a `--cart2-boot` blob must be built AFTER a normal `make`
  (which rebuilds it un-flagged from `patches.json`/deps), then packed
  with a direct `build_crt.py` call. A cart-aware (suffixed) blob path is
  the clean fix, built next (3b-cart2 below).
- **3b-cart2 build. Cart-aware blob + minimal cart-2 target — DONE
  2026-07-24 (VICE-verified end-to-end on a real cart-2).**
  Cart-aware blob: `build_global_scripts.py --cart2-boot` writes a
  DISTINCT basename (`global_scripts_cart2boot.bin` /
  `index_cart2boot.json`) so it coexists with cart-1's blob; each cart's
  `game.json` entry names its blob via `"global_blob"` (default
  `global_scripts`), which `build_crt.py` reads; the Makefile derives the
  basename + `--cart2-boot` flag from the active cart's manifest entry
  (data-driven, no cart ids in the Makefile). Minimal target:
  `game.json` `carts[]` gained **`cart2min`** — SC_119's path only
  (rooms 97/87/19) + `global_blob: global_scripts_cart2boot` +
  `"audio": false`. `build_crt.py` honors per-cart `"audio": false` to
  skip the cart1-tuned SID stream placement (the one cart2-trial blocker
  a minimal cart hits) — boots silent; cart-1 unaffected. `make
  CART=cart2min` → `build/mi1-ega/cart2min.crt` (21 banks, 336 KB).
  cart2/cart3 are `"audio": true` since 2026-10-18 (per-cart track list:
  `tools/audio/gen_snd_tracks.py --cart <id>` ships a track on every cart whose
  `rooms[]` holds its home room).
  Verified: boot skips intro → insert-disk handshake → `$60|0` load
  (`Var[63]=0`) → SC_119 runs 97 → 87 (sailing) → 19; lands PLAYABLE in
  room 19 with the deck bitmap rendering correctly + verb UI + cursor.
- **3b-remaining. Full cart-2 (the plan; done 2026-09-02, next entry)**: expand `cart2min` toward the
  `_cart2_disabled` parts-2+3 set (39 rooms). Clears the remaining
  cart2-trial packing blockers (village 25 msgs >16KB, hellmaze 39
  walkboxes, part-2 costumes/objimg, and either keep `audio:false` or
  re-tune the SID part-pool for cart-2's bank map). Verify the
  inventory-cache concern (the C-side `inventory[]` is built from boot
  defaults before the `$60` load; the cart2min test used a zero-payload
  save so inventory was empty — re-test with a REAL end-of-part-1 save
  that carries items; SC_119 strips part-1 inventory and room 19 starts
  near-empty so it should self-heal, but confirm).
- **3b-remaining — DONE 2026-09-02.** `cart2` is in `carts[]`; `make GAME=mi1-ega CART=cart2` packs all 39 rooms into 57 of
  64 banks and runs the hand-off end to end into room 7 with a REAL
  end-of-part-1 seam save. The inventory-cache concern above is answered:
  the cache rebuilds correctly, and the reason the panel still drew blank was
  a different bug entirely — obj_table's room filter, since fixed.
  Still open on that cart at the time: audio (the SID part-pool assert),
  part-2/3 actor curation, object images, rooms 25/39.

- **3c. Cross-cart object-id capacity — CLOSED 2026-09-02, obsoleted by the
  object-model migration. Everything from here to the end of §3c is
  historical; do not implement it.** The whole milestone existed because
  `obj_state` had 58 compact slots and part 1 had consumed all of them. The
  2026-07-26 migration (engine half and data half) made
  that premise false: `MAX_OBJECTS = 236`, one unified 2 B/slot table, and
  `gen_object_defs_wholegame.py` gives all 203 stateful objects in the game a
  compact id in [20,229] — **one whole-game id space, both carts**. So there
  is nothing to make cart-aware: no id reuse, hence no carried-inventory
  pinning (survivors keep their ids by construction), no post-load re-seed
  (the `$60` load restores exactly the slots it should), no curation of ~30
  items into 38 slots, and no shared-room (1/27/70/72) divergence problem —
  one `scripts.json` is correct on both carts. Both carts share one
  `SAVE_MAP_HASH` (`$A4` when 3c closed; the value changes with every change
  to the id layout), so the guard passes by construction rather than by
  discipline.

  What survived from §3c, and where it went:
  - the **map-hash header byte** shipped standalone and is live;
  - the **`id_by_cart` per-cart id plumbing** was dead code for
    MI1 — and came back to life for Indy3 on 2026-10-18 as the
    **stable/local split** (`game.json` `limits.object_ids: "per_cart"`,
    `docs/plans/plan_indy3_ega_v3.md` M4): a game whose stateful set does not fit
    `MAX_OBJECTS` keeps one STABLE id everywhere for the objects a seam
    must carry (pickupable, referenced outside their home room, pinned, in
    a room on several carts) and lets each cart reuse
    `[GAME_STABLE_OBJECTS, MAX_OBJECTS)` for its own rooms' objects. The
    `$60` state-only load clears the local range (`saveload.s`) and
    `SAVE_MAP_HASH` fingerprints the stable range only, so the cross-cart
    load passes by construction. MI1 stays whole-game (nothing to delete);
  - the **missing cart-2 regen recipes** were written by the migration (35
    ship-room `regenerate_NNN()` in `regenerate_scripts.sh`);
  - the **carried-survivor name resolution** worry was real, but the failure
    was in `build_obj_table.py` (its room filter), not the name bank;
  - **dropping the v3 legacy load branch** happened at the v5 bump.

  Historical record follows.

- **3c (historical). Cross-cart object-id capacity — REOPENED 2026-07-25 (the
  "can't take part-2 objects" bug).** The 2026-07-24 "mostly de-risked / no
  structural renumbering" assessment was WRONG. Whole-game-unified
  `object_defs.json` gives every object ONE global id, and only ids < 58
  get an `obj_state` slot with an **owner** field (the sole place
  inventory ownership lives; `inventory[]` is a `u8` array of these small
  ids). **All 58 slots (ids 20–57) are already consumed by part-1
  objects** → every part-2 pickable/openable kept its raw SCUMM id
  (feather pen 81, chest 83/87, ink 88, fuse 260, rope ladder 266 …),
  which is ≥ 58 → room-only (state via the `ext_state` linear table, but
  **no owner**, and id 266 can't even fit a `u8` inventory slot). See the
  full diagnosis in §3c-DETAIL below.

  This is a genuine capacity problem, not a discipline rule: a shared
  whole-game object_defs CANNOT hold both parts' stateful objects in 58
  slots. The fix needs a **cart-aware object-id layer** so part-2's cart
  reassigns the 20–57 space to part-2 objects (part-1's objects aren't on
  cart-2, so no on-cart collision), plus:
    1. **Carried-inventory pinning** — objects the player carries across
       the seam (the SC_119-survivors) must keep the SAME compact id in
       both carts, so the loaded `owner==PLAYER` points at the right
       object. SC_119 strips 402/410/630/586/331/373–377; whatever
       survives (+ any part-1 object a part-2 script references) is the
       pin set.
    2. **Re-seed after load** — the `$60` load restores part-1's obj_state
       into the reused 20–57 slots, so cart-2 boot must re-initialize
       part-2 objects to their bundle-default state after the load (before
       SC_119 / room 19 entry).
    3. **map-hash header byte** — ✅ DONE 2026-07-25 (standalone, ahead of
       the rest of 3c). v4 save header carries `SAVE_MAP_HASH` (obj_state
       id-space fingerprint); load mismatch → ERR_FORMAT. At the time both
       carts shared hash `$98` (one id-space); the cart-aware remap this
       step anticipated never landed (3c closed). See the format section
       below. The v3 legacy load branch was dropped at the v5 bump.
    4. **Reconvert** part-2 room + global scripts against the new id map;
       regenerate obj_table/class/name_bank per enabled-cart set.
  Also fix the latent **MAX_OBJECTS mismatch**: `update_obj_defs.py`
  uses `MAX_OBJECTS=80` for small-id assignment, but the engine's
  `game_limits.h MAX_OBJECTS=58` — the tool can hand out unusable ids
  58–79.

  Decision 2026-07-25: DOCUMENT ONLY for now, snipe smaller issues
  first. This is the milestone blocking a playable part-2 (take objects,
  open doors, correct initial visibility of chest / Monkey-Island bmp).

#### §3c-DETAIL — the four symptoms → one root cause

Reported in play (cart2min continue, ship interior): can't pick up any
object (game acts as if taken, but nothing enters inventory); can't open
the captain's-cabin door; some objects show before they should (chest
inside the cabinet hoverable before opening it; Monkey-Island bitmap
drawn before the voodoo potion); look-at descriptions fire normally.

| Symptom | Mechanism |
|---|---|
| take fails, "acts as taken" | `obj_pickup(id≥58)` → `obj_get_state` returns NULL → no owner set, no `inv_add`; the OC script still ran. id 266 also overflows the `u8` `inventory[]`. |
| look-at works | descriptions are room messages printed by the OC script, independent of obj_state/owner. |
| door won't open / chest & bmp show early | high-id objects ride `ext_state`, which resets to room-bundle draw defaults on every room entry; combined with the `setClass(_,1–4/20) DROPPED — no storage bit` warnings during part-2 reconversion, the state/class gating that should hide/lock them never persists. |

`update_obj_defs.py` only compacts a pickable's id when the object is
NOT already in the defs; the July trial batch committed the
part-2 objects with `id = scumm_id`, so the updater skips them forever.
Confirmed by static read of `game/objects.c obj_get_state`
(`id >= MAX_OBJECTS → NULL`), `obj_pickup`, and the id census of
`object_defs.json` (ids 20–57 all taken by part-1; 11 part-2 pickables
all room-only).

#### §3c-PLAN — implementation sketch

**The one real design fork — how to make ids cart-aware.** `object_defs.json`
is read by many tools (converter, obj_table, class_table, name_bank,
gen_game_limits). Two shapes:
- **(A) Per-cart id column.** Keep ONE whole-game `object_defs.json`, but give
  each object an optional per-cart id (e.g. `"id_by_cart": {"cart2": 24}`),
  defaulting to the global `id`. Every consumer already loads the file; teach
  the handful that matter (converter's remap, obj_table, name_bank,
  gen_game_limits hash) to prefer the active cart's id. Shared/carried objects
  simply omit a per-cart override → stable id in both carts. **Recommended** —
  smallest blast radius, keeps one source of truth, and the carried-inventory
  "pin set" is just "objects with no per-cart override".
- **(B) Separate `object_defs.<cart>.json`.** Cleaner separation but duplicates
  every shared object and every tool's path logic; more drift risk. Avoid
  unless (A) proves unworkable.

**Ordered steps (assuming A):**
1. **Enumerate part-2's stateful set** — the pickables/openables in the cart-2
   room dirs (the §3c-DETAIL 11 pickables + the doors/hatches/chests that need
   open/closed state). Assign them cart2 ids in 20–57. Part-1's objects aren't
   on cart-2, so the whole 20–57 range is free to reuse on that cart; only the
   **carried-inventory survivors** (SC_119 keeps everything it does NOT strip;
   strip list = 402/410/630/586/331/373–377) must keep their part-1 ids.
   Compute the survivor set from a real end-of-part-1 save's `owner==PLAYER`
   objects minus the strip list — do NOT guess it.
2. **Fix `update_obj_defs.py`** — (a) `MAX_OBJECTS = 80` → import the real 58
   from game.json limits (the tool can currently hand out unusable 58–79);
   (b) allow *re-assigning* an already-present object's id for a cart (today it
   `skipped`s anything in `known_ids`, which is exactly why the part-2 objects
   are stuck).
3. **Teach the consumers the cart id** — converter obj-id remap (so part-2
   `setState`/`pickup`/`OC` bytecode uses the new compact ids), `build_obj_table.py`,
   `build_name_bank.py`, and `gen_game_limits.compute_save_map_hash` (so the
   cart-2 hash diverges from cart-1's `$98` — the map-hash guard then does its
   job automatically).
4. **Re-seed part-2 obj_state after the `$60` load** — the load overwrites
   20–57 with part-1's values; cart-2 boot must reset the part-2 objects to
   their bundle-default state *after* the load and *before* SC_119/room-19
   entry. Natural home: the boot handshake, right after the load poll succeeds
   (patches.json `global_script_appends`, or a small engine pass keyed off a
   "cart2 boot" flag). Verify the door starts CLOSED and the chest/MI-bmp start
   HIDDEN.
5. **Class gating (don't forget)** — the "door won't open / chest & bmp early"
   symptom is only *partly* the id problem. High-id objects DID get `ext_state`,
   which resets to bundle-default each room; and the part-2 reconversion dropped
   `setClass(_,1–4/20)` ("no storage bit"). After the id fix, re-run
   `scumm2mi64.class_alloc` over the cart-2 rooms and **check whether those
   dropped classes are load-bearing** for the visibility/lock gating (class_alloc
   only allocates a bit when a class is BOTH mutated and tested — if the tests
   live in the not-yet-converted part-3 scripts, the bit looks unused and gets
   dropped). This may be a separate follow-up from "take objects".
6. **Save format** — the map-hash byte is already live (§3). Once cart-2's hash
   diverges, **drop the v3 legacy load branch in `saveload.s begin_read`** (it
   currently loads unchecked — a hole once v3 saves are incompatible). Bump nothing
   else; v4 already carries the hash.
7. **Regen + reconvert + rebuild**, per-cart. Watch the same footguns hit today:
   the room-table stale-`--cart` bug is fixed, but re-diff every
   reconverted script, and remember `name_bank.bin`'s committed baseline is
   cart-1 (building cart2min dirties it — don't commit that).

**Verification is cheap and scriptable — reuse today's harness:**
- **Take/state without mouse**: the `$C0` probe / `$40` load / `$60` state-only
  loads are all driven by poking `Var[62]` (`$CC9C`) and reading the `SAVE_*`
  result in `Var[63]` (`$CC9E`) — no menu, deterministic. `$C0|slot` header-only
  probe → `Var[63]` = 0 (OK) / 3 (ERR_FORMAT) is how the map-hash was verified.
- **F5 pause menu** via debug keyboard-buffer pokes (no real keys — KERNAL scan
  is dead): `$0277=$28` toggles the menu, `$0277=$29` performs a slot action with
  `$0278`=is_load and `$0279`=slot, each armed with `$C6=1`. **The menu stays open
  after a save**, so a slot action needs the menu ALREADY open — don't
  double-toggle open+act in one go.
- **Object-state probe**: `obj_state` core is at `$1DF4` (id×3, owner at +1),
  ext at `$CB44`. To confirm a part-2 pickable got a real slot after the fix,
  read its owner byte before/after a scripted pickup.
- `_current_room` is **per-build BSS** (cart-1 `$BE71`, cart2min `$BE2A`) — always
  resolve it from the fresh `src/game.lbl`, never reuse a prior address.
- Isolate the test emulator on its own monitor port + scratch dir (a private
  copy of a save) so it never touches another running VICE or real saves.
- Single-cart (2MB) edition shares the identical state path; only the
  swap-vs-bankflip step differs.

#### §3c-FOUNDATION 2026-07-25 — per-cart id FOUNDATION landed (no-op), capacity re-measured

Goal: tackle full both-cart 3c.  This step built and verified
the deterministic **per-cart object-id infrastructure** (approach A), fixed
the `update_obj_defs.py` latent bug, and RE-MEASURED the capacity — correcting
two wrong assumptions in the sketch above.  No object got a per-cart id yet
(that is the curation phase); everything below is a strict no-op until
`id_by_cart` overrides are added.

**DONE (committable, verified strict no-op on both carts):**
- **Data model.** An object opts a cart into a different compact id via
  `"id_by_cart": {"<cart>": <id>}` in `object_defs.json`.  Effective id =
  `id_by_cart.get(cart, id)`; when overridden, the original `id` (which
  doubles as the implicit SCUMM source) is pinned into `scumm_id` so the
  converter's pass-2 remap maps SCUMM→cart-id.
- **Shared resolver.** `tools/lib/game_paths.py` `apply_cart_ids(defs, cart)` +
  `load_object_defs(game, cart)` — every id-consuming tool routes through it,
  so keying on `entry['id']`/`entry['scumm_id']` is cart-aware for free.
  NO-OP guarantee: only overridden entries are touched, only `id`/`scumm_id`.
- **Consumers wired with `--cart`:** `gen_game_limits.py`
  (compute_save_map_hash now takes cart-effective defs → each cart's reused
  20..57 space yields a DISTINCT map-hash, so the save guard bites
  automatically), `build_obj_table.py`, `build_class_table.py`,
  `build_name_bank.py`, `convert_scripts.py` (the id_map two-pass), and
  `build_room.py` `load_id_map()` (reads `$SCUMM64_CART`, since it runs at make
  time with no CLI — bundle hotspot ids track the reconverted scripts).
- **Makefile:** `CART_ARG = $(if $(CART),--cart $(CART),)` + `export
  SCUMM64_CART`, threaded into all four generators with a `$(CART_STAMP)` dep so
  switching carts regenerates.
- **`update_obj_defs.py`:** `MAX_OBJECTS` now read from
  `game.json limits.max_objects` (58) instead of the hardcoded 80 that handed
  out unusable ids 58..79.
- Verified: full `make` cart1 and `make CART=cart2min` both succeed; zero
  tracked-file changes (after the known cart2min name_bank re-dirty, restored);
  SAVE_MAP_HASH stays `$98` on both (no overrides yet).

**Left open in `update_obj_defs.py` (moot once 3c closed):** allow *reassigning* an already-present
object's id for a cart (it still `skipped`s anything in `known_ids`).  Deferred
because the actual cart-2 assignment will be **hand-authored** `id_by_cart`
overrides (only ~30 objects, and the auto-assigner cannot know which of 9
room-69 idols is the real take) rather than machine-assigned.

**CAPACITY — re-measured (corrects two wrong assumptions above):**
- The sketch assumed part-2 "fits by reusing the 20..57 space (38 slots)".
  RAW counts blow past that: **cart2 (parts 2+3) = 59 stateful, cart1 (parts
  1+4) = 63 stateful** entries — each far over 38, and cart2 even over the full
  58-slot `obj_state`.
- BUT the raw list is heavily inflated by (a) duplicate SCUMM representations
  of one inventory item (room 53 `'vase'` is BOTH compact 41 and scumm 630;
  `'business card'` 42 & 683; `'necklace'` 38 & 312), (b) puzzle multiplicity
  (room 69's 9 `'idol'` decoys — only the "wimpy little idol" 738 is a take;
  triplicate `'vines'`/`'rope'`/`'note'`), and (c) scenery false-positives from
  the pickup-verb scan.  Deduped, cart2's ~44 distinct names collapse to
  **≈30 genuine inventory items → fits in 38**.  cart1 ALREADY fits (it is the
  shipping game; its 38 slots are a curated mix of part-1 AND some part-4
  objects — the part-4 objects still at id≥58, e.g. idol 586/vase 630, are the
  ones broken there too, latent).
- **Curation is therefore the crux and cannot be fully automated** — it needs
  the game-knowledge call of which flagged pickables are real inventory items.
  IF a cart's curated set exceeds 38, the fallback is raising `MAX_OBJECTS`
  (enlarge `obj_state`; RAM-map hunt for +3 B/slot across the fixed OBJ_CORE
  $1DF4 / OBJ_EXT $CB44 regions; `inventory[]` is u8 so ids must stay <256;
  save-vector + format bump).  Measure the curated set first.

**SHARED-ROOM architecture (the real gap in §3c-PLAN):** rooms **1, 27, 70,
72** are on BOTH carts, but a room's `scripts.json` is committed ONCE with its
SCUMM64 ids baked by `convert_scripts` at regen time, and `build_room.load_id_map`
applies bundle-hotspot ids at make time.  Per-cart id REUSE works for
single-cart rooms because `obj_table`/`name_bank`/`class_table` are already
room-filtered per cart (id 24 = mug on cart1's build, = feather pen on cart2's
build — the two never coexist).  Shared rooms break this: one `scripts.json`
can't hold cart-divergent ids, and if a shared-room object took id 45 while
cart1 already uses 45 for a part-1 object, `build_obj_table` would error
"Duplicate object ID".  Resolution options (decide during curation):
  (a) **Globally-stable reserved ids** for the ~11 shared-room stateful
      objects — same id on both carts, in a sub-range neither cart's
      part-specific objects reuse.  One `scripts.json` works everywhere.  Cost:
      those slots are spent on both carts (tightens the 38 budget on the
      already-tight cart1).  Feasible only if both curated sets + the reserve
      fit 38 — else needs MAX_OBJECTS growth.
  (b) **Keep shared-room objects room-only** on the cart where they are not
      interacted with (room 27/1 are the part-4 *epilogue* cutaway — likely no
      pickups there), giving them cart-2 ids and leaving cart-1 to not
      reference them.  Verify per shared room that the non-interacting cart
      truly never pickups/owns them.
  (c) **Per-cart scripts.json** for shared rooms only (larger architecture
      change; avoid unless a+b fail).

**CARRIED-SURVIVOR name resolution (found live):**
`build_name_bank.py` currently UNIONS all carts' room dirs — this is
LOAD-BEARING today: a cart-2 build resolves the names of carried part-1 items
(fish, pieces of eight, …) whose rooms live only on cart 1 via that union.
The union is safe ONLY while ids are NOT reused across carts; once cart-2
objects reuse cart-1 ids, the union would emit two names for one id.  When
per-cart reuse lands this MUST become "active cart's rooms + the
carried-survivor pin set" (initial_room bypass).  Filtering to the active cart
prematurely EMPTIES cart2min's name bank (verified: "No rooms with objects
found") — do NOT do it before the pin mechanism exists.

**PIN SET (carried survivors) — computed from the real end-of-part-1 save**
(a local seam save, room 38): owned objects were compact ids
{20 meat, 21 fish, 31 pieces-of-eight, 32 rubber chicken, 33 sword, 34 shovel,
35 breath mints, 36 yellow petal}.  SC_119 strips scumm 402(sword=33) /
410(shovel=34) / 331(meat=20) / 630 / 586 / 373–377(mugs).  **Survivors =
{21 fish, 31 pieces-of-eight, 32 rubber chicken, 35 breath mints, 36 yellow
petal}** — several genuinely USED in part 2 (rubber chicken at the rope
crossing; petal/mints in the voodoo recipe, room 84 is on cart2min).  cart-2
MUST NOT reuse ids 21/31/32/35/36, and must include their names/obj_table
entries (initial_room bypass) despite their rooms being cart-1-only.  A single
save shows one playthrough — widen the pin set to the UNION of part-1 compact
ids referenced by any part-2/3 script before shipping.

**MISSING cart-2 regen recipes:** the ship rooms (7/8/9/14/17/19/…) have NO
`regenerate_NNN()` in `regenerate_scripts.sh` — they were reconverted ad-hoc
(the July trial batch).  Reconverting them with `--cart cart2min`
requires reconstructing each `convert_scripts` invocation (entry script,
x-scale, exclude flags).  Add committed `regenerate_NNN()` recipes (with
`--cart cart2min`) as part of the curation phase — do not leave them ad-hoc.

**RE-SEED after `$60` load (unchanged from step 4):** the state-only load
overwrites 20..57 with part-1 values; cart-2 boot must reset the reused part-2
slots to bundle-default AFTER the load and BEFORE SC_119/room entry (natural
home: the boot handshake in `patches.json global_script_appends`, right after
the load poll succeeds).  Survivors keep their pinned ids → their restored
owner is correct; reused ids get wiped to the part-2 object's default.

**Ordered remaining work (mechanical once curated):**
1. Curate cart-2's genuine stateful set (dedup idols/vines/notes/scenery);
   decide the shared-room strategy (a/b/c) and whether the curated set + pins +
   reserve fit 38 or force a MAX_OBJECTS bump.  Same for cart-1's part-4 tail
   (idol 586/vase 630/etc. currently latent-broken).
2. Hand-author `id_by_cart` overrides (avoid pin ids 21/31/32/35/36 on cart2).
3. Add committed `regenerate_NNN()` recipes for the cart-2 rooms with
   `--cart cart2min`; reconvert; `build_global_scripts.py` needs the same
   `--cart` for global-script obj-id remap (wire it — not done yet).
4. build_name_bank: implement "active cart + carried-survivor pins" and the
   initial_room bypass for survivors.
5. Re-seed part-2 obj_state in the cart-2 boot handshake.
6. Drop the v3 legacy load branch once cart-2's hash diverges from `$98`.
7. Rebuild + VICE-verify BOTH carts (pickup sets owner; door opens; chest/MI
   bmp start hidden) using the poke-Var[62]/read-obj_state harness.

### 3d. Cart 2 -> cart 3 seam (part 3 -> part 4) — BUILT 2026-09-24

Same pattern one cart later, on **save slot 1**: cart 2's SC_128 (Part-4 transition) is replaced by the save handshake, and cart 3 boots with a `$61` state-only load then runs SC_128 unmodified. The room set is cart 3's `rooms[]` in `game.json`. The seam stayed hidden at first because room 70's LS_204 gated the whole part-3 ending on `Var[27 Bit 9] == 1`, and a packed bit read as its mask (never 1); `util._cmp_operand_as_value` now normalises a Bit operand to 0/1 in every cond_* compare unless the other side is a literal 0.

## Open questions / flags

- ~~**`class_bit_map` boot consumption**~~ — resolved 2026-07-04 (finding 1):
  build-time lowering into globals, structurally Var-resident.
- **58-object cap** — *historical: superseded by the whole-game object model
  (obj_state is one 472 B region).* HIT 2026-07-25 (part-2 objects), see 3c above. The
  40+18=58 compact slots are entirely consumed by part-1; part-2 needs a
  cart-aware id space. No longer a "check later" flag — it's the 3c
  milestone.
- ~~**Disk file/device conventions**~~ — decided 2026-07-04:
  device 8, VICE harness `-drive8type 1541 -8 saves.d64`; fixed slots (no
  typed names yet); menu opens with F5 (direct matrix poll — KERNAL GETIN
  is dead, IRQ sources masked). One sequential file per slot,
  `MI64.SAV<n>`; slot 0 reserved for the cart-seam auto-save, slots 1..8
  player-facing.
- **Multi-slot player UI** — same serialize core; file layout allows N slots
  from the start (see format below).

## On-disk savegame format (v4 — 2026-07-25)

*Historical.* The current format is defined in `src/game/saveload.s`
(`SAV_VERSION` 10+, with obj_state as one 472 B region); the v4 layout
below is kept as the record of the design.

One sequential PRG-less file per slot (`MI64.SAV<n>,S`). Little-endian.
Keep in lockstep with `tools/emulator/progress_snapshot.py` (JSON↔binary) and
`tools/checks/check_seam_save.py`.

| Offset | Size | Field |
|--------|------|-------|
| 0      | 4    | magic `MI64` ($4D $49 $36 $34) |
| 4      | 1    | format version (=4) |
| 5      | 1    | room id |
| 6      | 2    | ego x (lo/hi) |
| 8      | 1    | ego y |
| 9      | 1    | flags: bit0 = ego pos valid (else spawn-table fallback); bits 4-7 = the writing cart (`GAME_CART_ID`, hub games only, 0 = not recorded; docs/plans/plan_mi2_hub_carts.md 9) |
| 10     | 2    | checksum: 16-bit additive sum of payload bytes |
| 12     | 1    | **map-hash** = `SAVE_MAP_HASH` (obj_state id-space fingerprint; game_limits) — **v4 only** |
| 13     | 512  | vars ($CC20) |
| 525    | 128  | bitvars ($1D20) |
| 653    | 120  | obj_state ($1DF4) |
| 773    | 54   | obj_state_ext ($CB44) |
| 827    | 48   | persist_val ($1970) |

Total **875 bytes** (v4). The loader validates magic + version + (v4)
map-hash + checksum before poking anything; a bad/incompatible file
leaves the running game untouched (ERR_FORMAT / ERR_CRC).

**Versions:**
- **v4** (13-byte header): adds the offset-12 map-hash byte, which every
  later version keeps. On load, hash ≠ this build's `SAVE_MAP_HASH` →
  ERR_FORMAT (the 3c cross-cart guard; one whole-game id-space, so cart-1
  and cart-2 shared one hash, `$98` at the time). 1/256 aliasing is accepted; widen to 2 bytes if a real collision
  appears.
- **v3** (legacy, 12-byte header, no hash): still loadable, unchecked,
  while v4 was current; the branch in `begin_read` was dropped at the v5
  bump.
- **v2** (pre-persist_val): NO LONGER accepted (the zero-fill upgrade is
  dead code).

The map-hash constant is computed at build time by
`tools/build/gen_game_limits.py compute_save_map_hash` from the stateful
(id < MAX_OBJECTS) entries of `object_defs.json`, emitted into
`game_limits.{h,inc}`, and consumed by `game/saveload.s` (write + verify)
— so the byte and the check move together. Verified 2026-07-25 on cart-1:
v3 loads, engine writes v4 (`$98`), valid v4 probe → OK, tampered-hash
probe → ERR_FORMAT.

## Relationship to other work

- Prerequisite-adjacent to the back-half playthrough: promoting
  `progress_snapshot.py` semantics into an in-game save/load accelerates testing
  (jump straight to trials/ship/endgame instead of replaying Mêlée).
- Pairs with the wide-room compression work that frees the per-cart AV budget.
- The corroding-mug puzzle (room 41, MI1) is the origin of the MUG_DYN_CLASS
  placement that the vector depends on (point 2 above).
