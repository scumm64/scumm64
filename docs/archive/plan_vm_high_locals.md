# Plan — SCUMM Local[7..15] stored in the VM, not in globals

**Status:** IMPLEMENTED for MI1 and Loom (steps 1-4) and Indy3 (step 5); also
used by MI2, Indy4 (15/5) and Zak (10/5). Cosmetic leftover: no debug counter
for slots waiting at `OP_LOCALS`. The survey below showed that 16 locals for
every slot has no RAM to live in, so this doc proposes a **frame pool**.

## 0. As built (2026-10-17)

Where it differs from §3/§4, the build wins; the sections below are the
reasoning that led here.

- **RAM (§4):** no eviction was needed. Frames are `$1D46-$1D9F` (90 B, the
  spare tail of the retired BIT_VARS block, after the class-24 store; Indy3
  changes class 24 on only ~80 ids of the 152 the store holds, so it will
  not grow into the frames). The map is `$1FD0` (16 B); SLOTPROF_TAB moved
  to `$1CF0`. Both regions were marker-tested over a full part-1 replay
  (147 events, many rooms; the CPU was advancing and the class-24 bytes next
  door were live). `$1C20-$1CFF` was left to the global-script chunk-residency
  window (`plan_perf_backlog.md`).
- **Map value** = the frame's LOW address byte, 0 = none (every frame is in
  page `$1D`), so Bank 18 needs no frame table.
- **Frame size per game:** `2*(max_local-6)` from `game.json limits.max_local`
  and `local_frames` (MI1 11 / 9 frames of 10 B; Loom 10 / 11 of 8 B;
  Indy3 will be 15 / 5 of 18 B). `gen_game_limits.py` checks the pool fits.
- **Allocation is in the STARTED script, not at start:** `OP_LOCALS` (`$A7`,
  1 byte, the opcode `$53` first picked collides with the `& 0x1F == $13`
  var-form arm) is its first instruction. A full pool makes it wait there
  (yield without advancing), so the engine's own starts (sentence, EN/EX,
  verb dispatch) never have to.
- **Release is lazy:** a frame is in use while an ACTIVE slot's map entry
  points at it; `vm_find_and_init_slot` (the only inactive -> active path)
  clears the new slot's entry. No stop/kill/room-kill/freeze hook, and no
  MAIN bytes (MAIN has ~100 B). `chainScript` moves the entry with the
  locals (`vm_chain_save/restore_locals`, `CHAIN_FRAME_TMP = $CF2E`).
- **Local arrays:** `OP_LDL/STL_INDEXED` keep their format; `ext_hi = 0`
  means "this slot's frame" (13 B in Bank 18 ROMH, 2 B left in LOCIDX).
- **Args past 5** no longer borrow pool globals: `global_space.arg_overflow`
  (MI1 `[64, 65, 66]` for room 11 LS_201's 8 args; Loom `[232, 233]`, which
  also restores the 2 args room 6 LS_200 used to DROP). The callee prologue
  copies them into `Local[5..]`.
- **Retired:** `high_local_pool.py` (now `scumm2mi64/high_locals.py`: the
  scan + `begin_script`), every `high_local_pool` patches section, the
  registry's `HIGH_LOCAL` claim. MI1 globals free again: 67-71, 91, 98, 99;
  Loom: 175-178, 234-238.
- **Cost:** Bank 17 +77 B (the accessors got smaller; `OP_LOCALS` ~55 B),
  Bank 18 +13 B, MAIN 0.
- **Gates run:** py65 tests of the assembled Bank 17/18 code
  (`tools/tests/test_local_frames.py`, frame cases in
  `test_local_indexed.py`, incl. the two-instance positive control); the
  converted bytecode differs from HEAD in exactly the 11 MI1 offenders; MI1
  replays: part 1 chain PASS (697 events), swordmaster PASS, part 4 (cart 3)
  PASS. Cart 2 chain passed rooms 11 (LS_201, the 8-arg call) and 18, then
  diverged at a room-12 walk click (event 366); part_3_under_monkey_island
  diverges in the room-39 maze (event 7). **Both reproduce identically on a
  cart built without this change**, so they predate this change — but room 39 LS_206's
  Local[7] is therefore not replay-gated yet (its diff is the mechanical
  Var[69] -> Local[7], two sites).
- **Loom:** all 11 offenders get OP_LOCALS (G31/44/68/95, rooms 4, 6, 23 x2,
  41 EN, 69, 70); warning census and check_global_space OK.
- **Not yet gated:** Loom had no recordings when this was built, and
  a release Loom cart does not link at HEAD (HICODE over HITAIL by 6 B,
  reproduced on a clean HEAD; not this change — MAIN is untouched here).
- **Step 5, Indy3 (2026-10-18):** `game.json` has `limits` (`max_local: 15`,
  `local_frames: 5`: 5 × 18 B = 90 B, the whole pool) and
  `global_space.arg_overflow: [17, 18]`.
  - **Global callees take > 5 args now.** Indy3 starts SC_89 (the flight-map
    route) with 7 args from SC_084/091/110 and SC_132 with 6 from SC_131;
    the old cap dropped args 5–6 silently. `high_locals.global_arg_overflow()`
    scans every start/chain site for the max arity per global script and
    grants the `arg_overflow` slots to those past `ARG_WINDOW`;
    `util.arg_stage_global` serves callers (ls.py, oc.py, chainScript) and
    `build_global_scripts._prologue_arg_cap` the callee's prologue (SC_89:
    `OP_LOCALS; LDG 20..24, 17, 18 → STL 0..6`). MI1 and Loom have no such
    call: their global scripts rebuild byte-identical (MI1 full script
    regen clean; Loom globals built with HEAD's tools and these are `cmp`
    equal).
  - **Global placement pinned:** `class_bits [254, 44, 45]` (class_alloc
    needs 45 runtime bits; 34 variable-object sites stay on the runtime
    fallback), `class_bit_map.json` generated. Left free: 13, 27, 40, 41.
    No slot ≥ 54 is free, so the save mailbox is `0` (disabled) until M9.
  - `build_global_scripts.py` runs end to end for Indy3 (131 scripts, 44
    warnings: 20 recursive starts, 19 setClass drops, 3 saveLoadGame, 2
    getActorWidth — S3/census material).
- **Open:** no debug counter for "waiting at OP_LOCALS" yet (a stuck
  script shows as a slot parked on `$A7`).

## 1. Why

SCUMM64 slots hold Local[0..6]. `tools/convert/scumm2mi64/high_local_pool.py` moves
Local[7+] into reserved SCUMM globals:

- dedicated blocks for scripts that can run alongside anything;
- one shared transient pool for the rest.

That design has run out on three counts:

- **Space.** Indy3 uses 209 of the 256 globals. After SCUMM64's roles, 5
  slots are free (13, 17, 18, 27, 40). Indy3 needs:
  - ≥ 2 dedicated slots: SC_2, the sentence script, and SC_4, the verb
    script, both running on every click;
  - a ≥ 9-slot pool: SC_89 uses Local[7..15];
  - about 2 globals of class bits.

  MI1 has one free global left.
- **Correctness.** Pool slots belong to a *script number*, not to a running
  *instance*. Indy3's SC_073 starts SC_56 twice in parallel (the goon
  escort in act 1); both instances would share Local[7..12]. The module
  already records one proven co-activity bug of this class in MI1 (SC_043
  vs SC_037, 2026-10-05).
- **Saves.** Pool globals are in the save vector, but nothing restores the
  slots that own them. That is harmless only because no script is running
  across a save.

`high_local_pool.py` itself names the correct fix: the VM should hold the
locals SCUMM guarantees.

## 2. Survey (2026-10-16)

**Native local storage today** (`src/vm/vm_local_tables.inc`):

| Part | Locals | Slots 0-3 | Slots 4-7 | Slots 8-15 |
|---|---|---|---|---|
| low | Local[0..3], 8 B per slot | `$023A` | `$C81C` | `$1578+(i−8)·8` |
| high | Local[4..6], 6 B per slot | `$3F43+i·6` (slots 0-7) | | `$15B8+(i−8)·6` |

**Accessors:**

- **Bank 17:** `vm_fetch.s` `_vm_read/write_local` (no bounds check;
  idx ≥ 7 reads a neighbour), `_vm_clear_locals`, `vm_slot_helpers.s`
  (arg copy, slot init clear, chain save/restore through `$CFD4` / `$CF28`),
  and `vm_tick_phase1.s` (sentence Local[0..2]).
- **Bank 18:** `conv_local_indexed.s`, which computes addresses by formula
  with `cpy #7` / `cpy #4` limits.
- **MAIN:** `verb_dispatch.s` (room sentence locals, kill clear) and
  `obj_class.s` (startObject args).

The bytecode needs no change. `OP_LDL $0B idx` / `OP_STL $06 idx` already
carry a full index byte.

**Facts that shape the design:**

- **No RAM block of 288–512 B is visible to Banks 17/18 and MAIN** (below
  `$8000` or in `$C000-$CFFF`). The largest free hole is 16 B (`$1FD0`);
  `docs/architecture.md` §"Reclaiming a page" had to *evict* tenants to get
  `$1C00`.
- **Locals are not in the save vector** (`saveload.s`: 6 regions, no slot
  state). A save never captures a running script's locals, so this change
  forces no `SAV_VERSION` bump.
- **Slots 8–15 are never cleared at boot.** `_vm_clear_locals` clears only
  slots 0–7. This is a latent bug to fix along the way.

## 3. Design: a frame pool

- **Frames:** K frames of 18 B each, one per running script *instance*
  that needs it, holding Local[7..15].
- **Map:** a 16-entry slot → frame map, 1 B per slot (`$FF` = none).
- **Converter side:**
  - The converter knows each script's top local (the same scan
    `_high_locals_by_key` does today). It emits that as a new prologue
    byte or an `OP_LOCALS n` instruction at script start.
  - A script with top ≤ 6 costs nothing.
- **Allocation at slot start:** if the script declares top ≥ 7, the VM
  takes a free frame and zeroes it.
- **Pool exhausted:** the start fails loudly, by **yield-retry**. The
  starting script waits a frame, as the walk mailboxes do. A debug build
  can also count these.
  - K is per game: game.json `limits.local_frames`, generated into
    `game_limits.inc`.
- **Access:**
  - `_vm_read/write_local` with idx ≥ 7 reads the slot's frame at
    `frame_base + (idx−7)·2`;
  - idx > 15 is a converter error (SCUMM has 16 locals at most in v3–v5).
  - `conv_local_indexed.s` swaps its `ext` path for the frame. The `ext`
    operands become unused: drop them, and **update `OPCODE_SIZES`**.
- **Release:** every path that kills a slot frees its frame: stop, the room
  kill in `verb_dispatch.s`, `chainScript` (which keeps the frame, as it
  keeps Local[0..6]) and `freeze`/`kill` all.
- **Chain save/restore:** `CHAIN_LOCALS_TMP` keeps only Local[0..6]; the
  frame stays attached to the slot across the chain.
- **Instances:** each `startScript` of SC_56 is its own slot and so has its
  own frame. That fixes the shared-pool bug by construction.

**What it retires:**

- `high_local_pool.py`, the `high_local_pool` section of every
  `patches.json`, and the registry's `HIGH_LOCAL` claim. That frees
  MI1's 11 globals (64–71, 91, 98, 99) and Loom's.
- Every hardcoded `> 6` / `<= 6` in the converter becomes a check against
  `MAX_LOCAL = 15`:
  - `util.py:1049,1097,1607,1634,1672,2167`;
  - `oc.py:584,1063,1077`;
  - `ls.py:2141,3026,3040`;
  - `local_arrays.py`.

**Sizing** (measured per game before pinning K):

| Game | Scripts with Local[7+] | Worst co-active (estimate) |
|---|---|---|
| MI1 | 11 offenders | 3 (SC_2, SC_64, SC_43) + transients |
| Loom | 25 | dedicated 4 + 1 room |
| Indy3 | 15 | SC_2, SC_4, SC_56 ×2, SC_119/SC_89 at most one |

K = 6 ⇒ **108 B of frames + 16 B of map = 124 B.** Frames could be sized
to the game's real top local (Indy3 15, Loom 10, MI1 11) to save bytes.
A fixed 18 B frame keeps the address arithmetic to a single shift-add.

## 4. The RAM step (a decision to make)

**124 B must be found in RAM that Banks 17/18 and MAIN all see.**
Candidates, cheapest first:

1. **Retire the per-slot high half.** Move Local[4..6] into the frame
   scheme, making frames Local[4..15] = 24 B, and free the 96 B at
   `$3F43-$3F72` + `$15B8-$15E7`.
   - Cost: every script using Local[4..6] (most) then needs a frame, so K
     must cover all co-active slots. That is effectively 16 frames ×
     24 B = 384 B.
   - **Rejected:** it makes the problem bigger.
2. **Evict a tenant**, as for `$1C00`. Candidates must be cold or
   MAIN-only data that can move under the KERNAL (`$E000+` HITAIL) or into
   the bitmap tail. `check_mem_collisions.py` lists every tenant. A sweep
   for ≥ 124 B of such tenants in one region is the first task.
3. **Split the map from the frames.** The 16-B map fits the free 16 B at
   `$1FD0` (it moves to SLOTPROF only under `make SLOTPROF=1`; that build
   would need a different home). The frames alone then need 108 B.

**Recommendation:** option 2 for the frames, option 3 for the map. The
eviction sweep comes first and is its own commit, with a positive-control
marker test (marker-test an address before placing data there).

## 5. Gates

- **MI1:** every replay chain passes (part 1, part 2 cart 2, coda,
  swordfight). Converted bytecode changes wherever a pool global becomes a
  native local, so byte-identity is not available. Behaviour is the
  yardstick, plus a census showing no `Local[7+]` access drops.
- **Loom:** its replays pass.
- `tools/tests/test_local_indexed.py` is rewritten for the frame path.
- `test_vm_vice.py`'s `VM_LOCALS=0x023A` and `slot*8+idx*2` stay valid for
  Local[0..3] (that test has since been removed).
- `check_mem_collisions.py` passes, with new rows for the frames and the
  map.
- **Positive control:** a test script that writes Local[15] in two
  concurrent instances of one script and reads back distinct values.

## 6. Order of work

1. RAM sweep and eviction (§4), one commit.
2. VM: frame pool, map, allocation, release, idx ≥ 7 access, boot clear of
   all 16 slots' locals. Engine A/B on MI1 with the converter unchanged:
   no script declares a frame yet, so behaviour is identical.
3. Converter: `OP_LOCALS` / prologue byte, native Local[7..15], retire
   `high_local_pool`, `OPCODE_SIZES`.
4. MI1 + Loom regen and replays.
5. Indy3: drop its provisional `high_local_pool`; class bits get the freed
   globals (Indy3 then has 5 spare + whatever class_alloc needs).
