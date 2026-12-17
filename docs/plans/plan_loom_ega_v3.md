# Plan — Loom EGA (SCUMM v3old) as SCUMM64's second game

**Status:** playable end to end on 2 carts (the seam is at SC_72 since
2026-12-11); M0-M8 done (music shipped with M8). Both replay chains pass
across the SC_72 seam (2026-12-17, `docs/debugging.md` "Loom chains"). Open:
real-hardware boot (10.5);
3.6 the freeze-resistant F flag (parked, see `plan_cutscene_freeze_per_script.md`);
7.3 transitions/dissolve/shake; 9.2 deferred enhancements; the overlap
between the message restore and the distaff; all three difficulties are
unverified.
**Decision:** Loom EGA (`data/loom-ega`, `ScummEngine_v3old`) — reaffirmed
2026-10-02 after an audit of Loom CD (v4, VGA art; the easier container and
dialect, but a harder art conversion).
**Supersedes:** the Loom lines of `docs/archive/plan_multigame_roadmap.md` Phase 5,
and corrects two of its claims (§1.4).
**Source files:** your copy of Loom EGA (`00.LFL`..`NN.LFL`,
XOR 0xFF; `99.LFL` charset is plain).
**Research artefacts:** `tools/v3_proto/` (research prototypes, see
Appendix D; since productionized and removed from the tree, `git log --
tools/v3_proto` has them) — notably `engine_findings.md` (1,100 lines, file:line evidence
for every engine/UI/audio claim below) and `toolchain_inventory.md`
(per-tool inventory of every reader of `unpacked/`).

---

## Play-test log — the opening (2026-10-14)

A play-test went from the intro to the egg scene; every blocker was an ENGINE
fault, none a costume gap (as for MI1's carts 2/3, actors are not blockers).
Fixed, each MI1-replayed (part-1 + cart-2 chains PASS):

| Symptom | Cause |
|---|---|
| Room 2: walk to the village hangs | pan finished at +-2 px; `while VAR_CAMERA_X > 440` never ended |
| Room 5 never scrolls | entry `setCameraAt` killed follow; `loadRoomWithEgo` re-arms it after the EN now |
| A Loom cart with MI1's UI | Makefile `CART_STAMP` used before defined; switching GAME kept old `game_limits.*` |
| Room 9 can't be left after the egg scene | class 24 rebuilt from static data on every room entry; now a global store (architecture.md "Untouchable (class 24) is global state") |
| Room 9: icon clicks move a "phantom" Bobbin, selection drops | `putActorInRoom(ego, current room)` bound actor 1 into an NPC sprite slot |
| E-C-E-D on the egg: "won't work on an egg" + "didn't do anything useful" | nested callee parked on getDist let SC_26 run on and stop it (`WAIT_NESTCHILD`) |
| Room 4 owl holes: every hole sings one note, so night vision can't be learned | LS_200 marks an examined hole with `setClass(Local[0],[131])` and replays the draft over holes whose class 3 is set, but class 3 is only ever tested through a variable, so `scan_room_class_tests` gave it no candidates and the mark was DROPPED. A variable-object test now makes every room object a candidate (bit-filtered); Loom: only room 4 changes; MI1: room 25 LS_211 gains a dead write on door 303 (+19 B) |
| (2026-11-25) Room 4: the fourth owl hole stays empty after the owl returns; night vision can't be learned (regression of a 2026-11-21 change) | that change matched the class-bit candidates of a variable object on their POOL id only (MI2's crypt, a clicked object); the holes reach LS_200 as literals (`startScript(200,[171])`, the 171..174 walk), which travel raw, so no hole was ever marked. `opcodes._emit_obj_match` now accepts both numbers for the converting room's own pool objects (`ScriptConverter.raw_class_ids`, unambiguous raw ids only). Only Loom room 4 changes. VICE-verified against the old cart, and on a save already past the owl cutscene |
| (2026-11-25) Room 9: a click on the distaff while Bobbin still walks does nothing (intermittent) | a click's input script is started from MAIN (`VM_FUNC` 6/8) with no calling script, but `vm_nest_push` recorded the stale `ACTIVE_SLOT` as the caller. When that slot held the old SC_6 and the new SC_6 landed in it, `vm_run_slot_until_idle` step 8c parked the slot on itself (`WAIT_NESTCHILD`, child = own slot). MAIN starts now run under `NO_CALLER_K` (`ss_main_run`); the cutscene opcodes keep the caller path. pre-flight replay: the click was lost in 7 of 9 runs before, 0 of 3 after |
| Room 6: dyeing never unlocks F ("That thread is too high for me!") | `Bit[N] = <variable>` was silently DROPPED (ls.py/oc.py lowered only literal values). SC_23 unpacks a draft's "cast" flag with `Bit[3435] = word & 16384`, so the flag stayed at whatever the first SC_34 set: every later first-cast check read "already cast" and skipped SC_34 + the SC_29 note unlock (F = Opening + Straw Into Gold + Dyeing all cast). Now `opcodes.emit_bit_write_var` (branchless `bit = v != 0`). 7 Loom sites (SC_23, SC_24, room 10 LS_200, room 16 LS_204), 0 in MI1. Saves made on older carts lack the cast marks of every draft after the first |

Open: room 81's black-duck close-up is actor 10 in costume 144 (SC_47) —
M6, bitmap-plant; its flat EGA-blue sky converts to a purple-blue dither
(palette match).  Distaff restore: a message's background restore can
repaint over the distaff strip (M9 "Found on the way", open; fix: clip
the save window to the message's real rows).  A scratch save of the room 9
state with the distaff was used to reproduce the cast.

---

## Notes — M4 after room conversion (2026-10-05)

**Done:**
- `data/loom-ega/regenerate_rooms.sh`: the work list is the unpacked `LF_NNN`
  dirs, and dir names come from `unpacked/roomnames.xml` (`room_NNN_roomNNN`
  until a `roomnames.json` overlay exists; renaming is cheap now, costly once
  a cart manifest names the dirs). **Rooms 82–85 are resource-only** (8 px
  wide, 0 objects, no script loads them or puts an actor in them). The recipe
  skips them behind a width guard, leaving **72 art rooms**. Output is
  pixel-deterministic (two runs differ only in PNG metadata). ~40 s.
- `data/loom-ega/regenerate_scripts.sh`: pre-passes (object defs,
  pseudo-rooms = none in v3, position targets, class_alloc), then converts
  every room dir with `--entry EN --auto-objects` and the class-bit map. The
  rooms dir and the global index are auto-detected. 72/72, ~30 s. **Order:**
  rooms → global scripts (`SCUMM64_GAME=loom-ega build_global_scripts.py
  data/loom-ega/unpacked/DISK01 -o data/loom-ega/global_scripts`; it needs the
  rooms for its room-id guardrails) → room scripts (they need the index).
- `build_room.py` builds all 72 bundles. Room 9 is the largest at 8.5 KB;
  7 rooms are over 5 KB, and MI1's largest is 15.8 KB. None are packed into
  a cart yet.
- **Committed** (2026-10-05): the pinned data (like MI1's; saves
  depend on it) `object_defs.json` (highest compact id 105),
  `class_bit_map.json`, `position_targets.json`, `pseudorooms.json` ({}),
  and `global_scripts/`. **Not committed:** `data/loom-ega/rooms/`
  (3.3 MB derived art + scripts.json) — regenerate with the two recipes.

**Fixes on the way** (MI1 regen byte-identical against a HEAD baseline in a
scratch worktree: scripts, 3 global blobs, 3 orphan bundles; MI1's
`position_targets.json` byte-identical):
- `CLASS_REMAP` is MI1's synthetic sentence tier (SCUMM classes 1..5 →
  SCUMM64 25..29), and it was applied to every game. It is now patches.json
  `synthetic_class_remap` (MI1: its 5 entries; Loom: empty). Loom sets AND
  tests classes 1/3/4 as ordinary flags (32 pairs), and MI1's table dropped
  those writes as "synthetic, build-time only".
- Loom class bits: `class_alloc` needs **65** runtime bits (classes 1/3/4/24
  set+tested, plus 12 actor ignore-box pairs). `global_space.class_bits` grew
  from 222 to [222, 227, 228, 239] (and 240 with the census fix below).
  Free globals now: **212, 241..255**.
- `ls.py` set_var_range still hardcoded MI1's bit window `140..175` (2.5
  missed it), so **every Loom setVarRange into Var[142..161] was silently
  dropped** (200 stores into the 142/152 arrays). It now uses `global_space`
  and never fires for a base-0 (v3 aliasing) game.
- `extract_position_targets.py` gained a reader backend, used when the game
  has no `ir/` (MI1's output is unchanged). Loom: 233 ids from 1,371 scripts.
- `build_room.py` pads 1-bit view PNGs (Loom's all-black rooms 61/65/69/70).

**Warning census now** (room scripts + globals):

| Bucket | Count | Milestone |
|---|---|---|
| ~~`setClass(actor,[0])` dropped~~ | 427 → 0 | **DONE (2026-10-05).** ScummVM `o5_setClass`: class 0 clears ALL class data and, for v3/v4 actors, `_ignoreBoxes`/`_forceClip`. Literal objects now lower to "clear every class_bit_map bit of obj" (`opcodes.emit_class_clear_all`, ls.py + oc.py) plus the untouchable-clear sentinel for a non-actor. MI1 regen: exactly rooms 31/35/37 change, one 8-byte clear each of actors 4/3/8's class-22 bit (Global[176] bits 6/5/10) + jump shifts. Variable-object class 0 (MI1 4 sites, Loom 25) is still dropped (in the var-object row) |
| setClass 20/21 (NeverClip/AlwaysClip) on actors | 336 | M6 (z-clip; set-only, but the engine reads it in ScummVM) |
| setClass 18 (YFlip) / 23 (Player) on actors | 23 | M6 (v3/v4 renumbering: 24 Untouchable, 23 Player, 19 XFlip, 18 YFlip; `object.cpp` putClass) |
| ~~setClass 3/4 set-only on objects~~ | 12 → 0 | **Not benign — FIXED by the census.** Rooms 4 LS_200, 8 LS_209 and 46 LS_202 test classes 3/4 through `Local[0]`, which names objects 171–174, 256–258 and 682–684. See M2.13 below |
| setClass on a variable object | 32 | M6.5 |
| actor_ops with non-literal args | ~28 | M6 |
| verb_ops SetXY unresolvable | 9 | M5 |
| recursive startScript(global) | 8 | M3.6 |
| message truncated | 7 | M5.5 |
| saveLoadGame | 5 | M9.3 |
| loadString var slot / LS arg overflow | 3 | census |

Class 24 is already handled (untouchable SETSTATE sentinel, as in MI1). The
589 "skipped" OCs are objects with **no verb table** (nameless scenery),
so skipping them is correct.

**M2.13 census — DONE (2026-10-05).** `tools/checks/check_warning_census.py` +
`data/loom-ega/warning_census.json`: 13 buckets, each with a regex, a reason,
a milestone, an exact count and the exact site list (room N / SC_N). Loom's
`regenerate_scripts.sh` now builds the global scripts itself (first, logged),
logs every room, and ends with the gate; a new diagnostic shape, a count
change or a site change fails it, including improvements (ratchet: lower the
allowlist in the fixing commit). Positive-controlled both ways. At the time:
**456 diagnostics, 0 unexplained.** Writing the reasons turned up one real bug:
- `class_alloc` counted a pair "tested" only on a LITERAL classOfIs, so
  set-only pairs read through a variable object lost their writes.
  New per-game option `patches.json class_alloc.var_tested_promote`
  (`script_scan.scan_var_tested_classes`): **ON for Loom** (+11 pairs → 76
  bits; class_bits += 240), class 24 excluded (≈120 set-only pairs; the engine
  tracks untouchability separately, and classOfIs never reads that mask, so the
  one variable class-24 test per game reads static data: Loom room 69 =
  copy protection, MI1 SC_33). Cost: the variable reads now override across
  13–29 candidates (game-wide), so room 4's bundle grows 7.0 → 8.0 KB;
  room-scoped candidates would be the optimization. **OFF for MI1** (MI1
  stays byte-identical): enabling it would promote 15 MI1 pairs —
  (7,13) (17,10) (258,6) (259,6) (416,12) (417,12) (418,12) (526,10)
  (528,10) (529,10) (531,10) (632,6) (634,6) (783,18) (923,13) — an **MI1
  audit item** (12/18 on the mugs may already be covered by the
  dynamic-class path).

**M4.3 object images — sidecars DONE (2026-10-05).** `regenerate_rooms.sh`
now runs `gen_object_patches.py` per room (6 jobs, ~2.5 min total) and
writes `<room dir>/<base>.objimg`, the file `build_crt.py` packs. It works on
Loom unmodified: **590 image objects, 15,397 changed cells, 524 KB raw** (MI1:
420 KB; the cart build's bg-strip/dedup shrinks both). All 72 bundles still
build. Facts for the next steps:
- Every Loom object starts hidden (genuine dobj state 0 for all 832), and
  scripts reveal them, the same model as MI1. So the drawn set at room entry is
  live state.
- `build_room`'s "non-interactive" row filter is NOT an image problem: the
  objimg runtime is keyed by the OG index, not the room table; positioned
  draws (0x05) and getDist/walk targets keep their rows.
- **M4.4 (state model) — DONE (2026-10-05).** Only the 86 setState
  targets had compact ids; drawObject-only objects live in the EXT2 side
  table (40 slots, **cleared on every room change**; per-room peak 31). In
  ScummVM `o5_drawObject` zeroes the object's same-rectangle family, sets it
  to 1, and the global state table makes room entry redraw it. So EXT2 is
  faithful exactly when the room's entry resets the family. New reader-backend
  rule `gen_object_defs_wholegame.draw_persistent_objects`: an image-bearing
  object drawn by any script needs a compact id unless the room's EN — or a
  local script EN starts — draws a family member, setStates it, or covers it
  with a setState id-walk. Result: **58 objects** (14 rooms) gain compact ids
  (144 total, highest 163; MI1 untouched — descumm backend, defs
  byte-identical). Room 28's 14 LS-drawn objects are covered by EN's
  setState id-walks; none of the 58 sits in an id-walk. Checks: every
  global-script draw of the 58 runs with its room loaded (90 after a
  loadRoom; SC_96/SC_106 are started from room 43/66 object handlers) —
  this matters because SCUMM64's state draw does not, like ScummVM, ignore an
  object outside the current room. The 5 variable-object draw sites are
  fine: room 6 LS_200's ids (212–238, from caller args) and room 62's
  (812–815) are entry-covered; room 4 LS_201's frames 178–189 are not, but
  every animation ends on a rest frame with 0 changed cells (identical to the
  background); room 70 LS_205 is the save screen's button flash.
- Room 1 (title + distaff pieces) now converts in `yuv` (2026-10-05;
  `COLORSPACE_YUV_ROOMS` in the room recipe, object images included): EGA
  blue maps to C64 blue instead of xyz's light-blue/purple dither.

**M3.1 — DONE (2026-10-06).** New `global_space.cursor_state` role:
the engine's cursor-visibility refcount (ScummVM `_cursor.state`) lives at
the generated `GS_CURSORSTATE_ADDR` (`game_limits.{h,inc}`). MI1 pins it to
its own VAR_CURSORSTATE Var[52] (listed in `accepted_overlaps`: SC_023 reads
it), so **every MI1 engine binary is byte-identical** (A/B at HEAD: 8/8).
Loom pins it to Var[241], a slot its scripts never touch; its Var[52]/[53]
are draft-table data again. The engine never used VAR_USERPUT beyond MI1's
boot seed, which is MI1 `boot_vars` data. Sites: `vm_fetch.s`
`_vm_op_cursor`, `vm_rom.c` `VM_VAR_CURSORSTATE`, `game.c` (3 reads + the
interactive-play restore).

**M4.5 room-viewer cart — gate MET (2026-10-06), in VICE.** `make
GAME=loom-ega CART=viewer` → `build/loom-ega/viewer.crt` (17 of 64 banks).
It boots, shows room 17 (Crystalgard's entrance, object images composited)
with Bobbin's sprite standing in the one area box, and walks him on a scene
click (synthesized: $1BE4/$1BE6 cursor + $1BE2). **Build only in a scratch
worktree** (a GAME switch leaves stale generated files; a later MI1 build
in the same tree produced wrong binaries until `make clean`).
What it took (all generic or data):
- `game.json` `carts: [viewer]` (rooms 17 + 56, `global_blob:
  global_scripts_viewerboot`, `audio: false`, **`ui_personality: mi1`**: a
  new per-cart override in `gen_game_limits.py`; the MI1 personality's
  scene-click router is the plan's temporary debug click path until M5.7),
  `spawn_fallbacks: []`, empty `actor_obj_map.json`, silent
  `sid/tracks.json`.
- Boot stub: `patches.json global_script_replacements["1"]` with `"when":
  "viewer_boot"` and a new **`scumm_hex`** form: original-dialect SCUMM
  bytes swapped under the script's own header and converted by the NORMAL
  path (prologue, boot seeds, x-scaling) instead of hand-assembled SCUMM64
  bytes. Stub = `Var[1]=1; putActorInRoom(1,17); putActor(1,140,130);
  loadRoom(17); cursor on; userput on; stop` (decoded by the v3 reader).
- `build_global_scripts.py`: replacements honour `when`; `scumm_hex` form.
- `extract_box_matrix_rooms.py`: reader fallback when there is no IR (v3:
  empty by construction, since `o3_setBoxFlags` never rebuilds the matrix);
  in Loom's recipe. MI1 output byte-identical.
- `gen_snd_tracks.py` accepts 0 tracks (all ids "absent"); the Makefile's
  `sfx_manifest.json` dep is a wildcard. `build_name_bank.py`: an empty name
  bank is legitimate (no compact objects on the cart). `build_crt.py`: the
  no-actor_config path returned `{}` to a caller unpacking two values (latent).
- `game_change_room.s`: **`GAME_SPAWN_COUNT`** (generated) assembles the
  spawn scan out when the table is empty, and **a room this cart does not
  carry is now refused before teardown** (`_lookup_room_bank` == 0 → stay
  put, drop a loadRoomWithEgo walk arm). The first viewer run JAMMED when
  room 17's Master Goodmold scene (EN → LS_200 → SC_66 → SC_68) loaded room
  56, which load_room_bundle's bank-9 fallback read as a bundle. Checked:
  the ROM room table `_lookup_room_bank` scans and MAIN's table agree on
  MI1 cart 1 (61 rows, identical ids). MI1 effect: MAIN only (ROM banks
  8/8 identical); MI1 intro A/B'd in VICE against HEAD, frame-identical.
- ~~OPEN (viewer): room 56 never seen loading~~ **RESOLVED 2026-10-06.**
  Room 17's ENTRY does not start the Goodmold scene: LS_200 polls
  `getActorWalkBox(1)` and chains SC_66 only when the ego CHANGES INTO box 8
  — and the stub spawns him inside box 8. Walking out (game (104,117)) and
  back in ((70,130)) plays the whole scene in VICE: 17 → 56 → 17 → 56 → 17,
  every line of SC_66/SC_68 renders (long lines paginate), Goodmold walks
  off, control returns. Store-watchpoint on $CEE6 (= `ACTOR_ROOM_TABLE[0]`,
  the current room) confirmed both visits. Cosmetic: one frame with a white
  rectangle over Goodmold's face as room 56 is entered (object-image hole
  before its drawObject lands). Actor colours are the MI1 sprite defaults
  (M6.3).

**M4.5 tour cart — the visual-check step (2026-10-06).** `make
GAME=loom-ega CART=tour` → `build/loom-ega/tour.crt` (31 of 64 banks): its
SC_1 stub (`when: tour_boot`) cycles the ego through rooms 17, 3, 5, 10, 16,
23, 24, 34, 36, 41, 43 (spawn = centre of each room's largest walkbox),
`delay(1200)` per room (~27 s observed), forever; a scene click still walks him.
- `global_script_replacements` values may now be a **list of `when`-gated
  variants** (two active for one blob = hard error), so the viewer and tour
  stubs coexist for SC_1. MI1 loader output identical for every blob.
- **Wide rooms must be typed `wide` in the cart manifest**, with `mask_bpr`
  = room.json width / 8 (game px; MI1's village 400 → 50). `build_room`
  already emits `.wide` for them; typed `single`, the cart references a
  `.view.zx2` that does not exist. Loom's 7 here: 5, 16, 23, 24, 34, 36, 41.
- **Both stubs now open with SC_1's own init bytes** (offsets 0x000–0x158
  and 0x17C–0x1AE; details in the patches.json desc). Without
  `VAR_TIMER_NEXT = 6`, every script `delay` advanced 1 tick per main-loop
  pass instead of 6 (frame_clock.s: `SCRIPT_DELAY_STEP` = clamp(Var[19],
  1, 15)) — a 20 s room held 75 s, and the wide room 16 held minutes. The
  Goodmold scene in the earlier viewer runs was paced by the same bug.
  Still skipped on purpose: the difficulty room and the hook vars
  (VERB/ENTRY2/EXIT/CUTSCENE scripts; M3.4/M5).

**Next, in order:**
1. ~~Judge the tour by eye~~ **DONE 2026-10-06: `tour.crt` checked in VICE.**
   Colours "good enough for a start"; masking and walk areas work. The
   white figure on room 17's pillar top (second pass only) is NOT a bug:
   the original animates a glimmer there (Crystalgard). NPCs still wear the
   generic white sprite (M6).
2. **M3 in progress** (started 2026-10-06) — see "M3 status" under
   the M3 table. Then the Loom UI (M5).
3. The 15-pair MI1 var-tested audit was declined (2026-10-05); the list
   stays above for reference.

## Notes — Loom room conversion + M2.13 census (historical, 2026-10-05; superseded by the notes above)

**Read first:** "M2 status" under the M2 table (what landed and why). Everything
below is the working state at that point.

**Done (2026-10-05):** 2.5/2.6 per-game global space, 2.8 and/or + 2.9 pool,
2.9b local arrays (OP_LDL/STL_INDEXED, constant tables OP_LDTAB — Bank 18
ROMH $A2BB-$A3F0), 2.10 oc.py parity. Every MI1
change was gated by a full regen diff; MI1's only intentional output changes
are rooms 30/77 (2.10) and the 77 OC ego-animate sites (approved).

**Reproduce the Loom conversion (all rc 0 at the time):**
- `make -C src GAME=loom-ega unpack` → `data/loom-ega/unpacked/` (gitignored;
  in a worktree, symlink it from the main tree).
- Object defs (not committed for Loom yet — committing
  `data/loom-ega/object_defs.json` like MI1's is an M4 call):
  `python3 tools/convert/gen_object_defs_wholegame.py --game loom-ega -o <scratch>/loom_object_defs.json`
- Globals: `SCUMM64_GAME=loom-ega python3 tools/build/build_global_scripts.py
  data/loom-ega/unpacked/DISK01 -o <scratch>/gs` → 114 scripts, 472 warnings.
- Rooms (76/76): `SCUMM64_GAME=loom-ega python3 tools/convert/convert_scripts.py
  data/loom-ega/unpacked/DISK01/LE/LF_NNN --entry EN --x-scale 0.5
  --auto-objects --obj-defs <defs> -o <scratch>/LF_NNN.json`
- `python3 tools/checks/check_global_space.py --game loom-ega --propose` — free
  globals then: 212, 227, 228, 239..255.

**What the room run still lacks (most warnings are THIS, not dialect gaps):**
- No `--rooms-dir` (converted rooms with walk points): 333× put_actor_in_room
  / 77× load_room_with_ego "room not in rooms_dir"; putActorAtObject falls
  back to (240,120).
- No global-script index: "startScript(N) offset unknown" and 192× "DROPPED
  startScript(N) in OC — not a global …".
- No Loom class allocation (`class_alloc` not run for Loom): 680 room (18 in OCs) + 448
  global setClass drops; 22 more on variable objects.
- `data/loom-ega/game.json` has PROVISIONAL `limits` + `gscript_first_bank`
  only — no `carts`, `spawn_fallbacks`; `gen_game_limits.py` fails on Loom;
  `data/loom-ega/regenerate_{rooms,scripts}.sh` don't exist (the dispatcher
  fails clearly). Writing these recipes is the start of M4.
- Real remaining dialect items for the census: 3 saveLoadGame (M9.3), 7
  truncated messages, `lights` (M7), actorOps sub-ops other than ego
  walkspeed in OCs (MI1 12 / Loom 3), constant-table x coordinates not
  x-scaled (M6), and the engine's Var[52]/[53] (M3.1 — blocks any Loom boot).

**Gates and traps (each cost time):**
- MI1 regen gate: scratch worktree at HEAD → run
  `data/mi1-ega/regenerate_scripts.sh`, then per cart `build_global_scripts.py
  <DISK*> -o data/mi1-ega/global_scripts [--blob global_scripts_cart{2,3}boot]
  --cart cartN` + `build_orphan_scripts.py --cart cartN` → snapshot
  `data/mi1-ega` (minus unpacked) → apply your diff → rerun → `diff -rq`.
- Engine A/B: compare `src/*.bin` + `game_cc65.prg`, NOT the `.crt` — png2prg
  re-encodes room 58's view nondeterministically.
- Shared git index: commit with a private `GIT_INDEX_FILE`, AND check
  `git diff HEAD -- <file>` for a peer's uncommitted hunks first (a peer's
  Makefile edits once leaked into a commit this way).
- `tools/tests/test_local_indexed.py` needs `SCUMM64_SRC=<dir with a built
  bmptext_rom.bin>`; `test_cmpops_oracle.py`'s fingerprint is address-
  sensitive (any Bank-17 growth ahead of vm_cmpops.s trips it).
- `check_mem_collisions.py --aliases-only` gates the MAIN build: reuse an
  address's existing NAME, don't introduce a new alias.

## Notes for M2 (historical, 2026-10-05; steps 1–5 now done)

**Update (later 2026-10-05):** steps 1–4 below are DONE (step 4 = 2.5/2.6) — read "M2 status" under the M2
table first; continue at step 5. The `scumm_disasm.py`/`ls.py`
line numbers in step 1 are now stale.

**State.** M0 fixed the reader for MI1 and added the parity gate; M1 added
the Loom extractor. Nothing converts Loom yet. Line numbers below were
re-grepped 2026-10-05 — the converter changes often, so re-grep before
editing.

**Setup:**
- `make -C src GAME=loom-ega unpack` → `data/loom-ega/unpacked/` (gitignored,
  ~3 s, deterministic; source: your copy of Loom EGA).
- `python3 tools/checks/check_reader_parity.py --game loom-ega` — baseline **216 /
  1,372** desynced segments; target 0. `--game mi1-ega` must stay at 0.
- Reference overlay for v3 decodes: `tools/v3_proto/v3reader.py` (subclasses
  the repo reader; got 0 desyncs in research). `tools/v3_proto/hist_diff.txt`
  = opcode/sub-op histogram Loom EGA vs MI1 vs Loom CD.

**Recommended order:**
1. **2.1–2.3 reader** (S): a factory keyed on `game.json` `scumm_version`,
   modelled as "v5 base + v4 overrides + v3 overrides". Today every gate in
   `tools/convert/re/scumm_disasm.py` tests `version == 4`, so `version=3` silently
   takes v5 paths (that is the 216). Call sites still hardcoding
   `version=4` (15): `ls.py:77,326,395,447,522,563,647,1095`, `oc.py:204`,
   `script_scan.py:47`, `build_global_scripts.py:373`,
   `extract_pseudorooms.py:52`, `maze_oracle.py:217`, `boot_warp.py:77`
   (new since the plan), plus `scumm_disasm.py:2818` (CLI). Then the v3
   decodes (Appendix B). Dialect gate: `game_config.py:100-107`
   (`SUPPORTED_SCUMM_VERSIONS`). Gate: Loom parity 0, MI1 parity 0, MI1
   regen byte-identical.
2. **2.11** `gen_object_defs_wholegame.py` off `descumm -n` (S).
3. **2.12 IR tier scoping** before any big converter work — list every
   consumer of `data/<game>/ir/` and decide regenerate-vs-retire.
4. **2.5–2.7 per-game global space** (the M2 big-ticket item). Start from
   `global_registry.py` `CLAIMS` (line ~204): it already enumerates every
   reservation — bit-pool, class-bit window, high-local pool, prep overlay,
   CONV_SCRATCH, arg staging 20–24, the new prologue-free callee arg flag
   (`opcodes.SCRIPT_ARGS_FLAG`), engine slots 193/194/205 + mouse mirror,
   save/load mailbox, remap targets. Make each claim's placement per-game
   data; the allocator's first test is reproducing MI1's current placement
   exactly. Engine-side constants that must become generated per game:
   `romcall.h:224-225` `VAR_VIRT_MOUSE_X/Y_SLOT 72/112` (MI1 remaps SCUMM
   vars 20/21 there; **Loom uses Var[112] natively, 26 refs**), the cursor/
   userput reads of Var[52]/[53] (M3.1), the save mailbox.
5. 2.8–2.10, then **2.13 warning census** as the closing gate.

**MI1 regression gate (how M0 did it):**
- `git worktree add --detach <scratch>/wt HEAD`; in it run
  `bash data/mi1-ega/regenerate_scripts.sh` (≈20 s; reproduces HEAD exactly)
  and, per cart (`cart1:global_scripts`, `cart2:global_scripts_cart2boot`,
  `cart3:global_scripts_cart3boot`), `build_global_scripts.py <DISK*> -o
  data/mi1-ega/global_scripts --blob <blob> --cart <cart>` +
  `build_orphan_scripts.py --cart <cart>`. Save that as the baseline, apply
  your patch, rerun, diff. **Compare against the baseline build, not HEAD**:
  committed cart2/cart3 boot blobs (and `name_bank.bin`) are sometimes stale.
- Ignore `.view.zx2` changes (png2prg is nondeterministic).
- A full cart build in the worktree (`make GAME=mi1-ega`) only rebuilds
  bundles/scripts/crt, not room art. VICE: own port (6520), screenshot via
  the monitor, kill your instance **by PID** (never `pkill -f`).

**Hygiene traps hit in M0/M1:**
- Parallel work shares the git index: commit with a private
  `GIT_INDEX_FILE` (read-tree HEAD, add only your paths, commit, then
  `git reset -q -- <paths>`).
- `make -p` with no target runs the default build in the shared tree
  (rebuilt everyone's carts once) — use `make -pn` or name a target.
- `make GAME=loom-ega` regenerates included makefiles; `game_limits.*` stays
  MI1's only because Loom lacks inputs — don't run Loom builds in the main
  tree once it has them.

**Landed elsewhere since the plan, relevant to M2/M3:**
OP_MUL/OP_DIV are SCUMM int16 (M3.7 done); startScript with > 5 args via
callee pool slots (part of M3.6); `util.instruction_size` is now the shared
bytecode walk; the mouse mirror moved off 198/199 to 72/112;
duel counters remapped onto native globals; NPC position memory
at $FFA0 (HITAIL grew to $F3FF); oc.py gained getActorCostume, var-form
startScript, CursorSoftOn.

**Open follow-ups from M0 (MI1, not blocking Loom):** SC_056 haggling uses
Var[209..218] natively = remap targets (latent, needs liveness analysis);
`render_costume` rejects `anim == num_anim`, non-empty in 107/115 MI1
costumes (needs an actor-art diff).

---

## 0. Executive summary

Loom EGA is a good second target. Its formats differ from MI1's in small,
mechanical ways, and every one converts losslessly into the v4 shape the
toolchain already consumes. A prototype normalizer already produces an
MI1-shaped tree that `convert_room.py`, `render_costume.py`,
`parse_adlib_sound.py` and `descumm -3` accept **unmodified**. The bytecode
difference is three opcode slots plus a handful of operand-order changes; a
v3 reader overlay decodes all 1,369 code segments with **0 desyncs** against
`descumm -3`. The converter already runs end-to-end on Loom with three shims.

The real work is not v3. It is:

1. **The UI.** The distaff is ~54 *image verbs* plus a script-driven input
   loop. SCUMM64 needs generic SCUMM image-verb support, a Loom personality,
   and to stop pre-walking the ego on scene clicks (SC_6 does it itself).
2. **Global-variable space.** Loom's draft table sits at Var[50..81], on top
   of SCUMM64's hardwired Var[52]/[53] (cursor/userput) and a dozen MI1-tuned
   reserved slots. Engine-owned cursor counters and a per-game global
   allocator are prerequisites to booting anything.
3. **Audio.** ~18 minutes of AdLib music requires Format B (already blocked
   for MI1 on driver space) and Loom's tempo-map timing.

Actors are **not** a big-ticket item (corrected 2026-10-02): crowded rooms
go through the existing curation pipeline (bitmap-planted static actors,
sprites only for movers); NPC elevation has landed; actor colour
(`ActorOps Palette`, 179 ops) is ~95% resolvable at build time — a converter
job like position resolution (M6).

Several items also fix **live MI1 bugs** (the `lights` opcode misdecode
clobbers Var[11]; `script_scan.py` reads global scripts one byte late) and
retire **engine-vs-game debt** (the MI1 verb-id→slot map hardcoded in
`vm_slot_helpers.s`; MI1's scene-click router living in engine core). Those
are scheduled first (M0) and are worth doing regardless of Loom.

**Estimate:** ~4.5–6 focused months to a full playthrough on 2 carts, with
the UI, the global-space allocator and audio (Format B) carrying most of the
uncertainty. First Loom
room on screen: ~5–7 weeks in.

---

## 1. Ground truth (measured 2026-10-02)

### 1.1 Game shape

| | Loom EGA | MI1 EGA (for scale) |
|---|---|---|
| Rooms | 76 (all 144 px high; 53 × 320 px, rest up to 960 px; 4 × 8 px script-only) | 82 |
| Objects | 832 (ids 100–931), 590 with images; 717 nameless | ~1000 slots |
| Global scripts | 114 (ids up to 125; the index's script 0 is junk) → 37.7 KB converted, 4 EF banks | 170 → 8 banks |
| Local scripts | 479; up to 34–37 per room | 376; max 21 |
| Costumes | 159 valid (format 0x58, same pixel codec) | 115 |
| Sounds | 63: 1–8 distaff notes, 9–12 SFX, 13–23 stingers, 25–32 score, 33–64 MT-32 (skip) | — |
| Globals | 134 distinct, max 213, none > 255; bit vars live in Var[214..221] | to Var[337] |
| Locals | up to Local[13] (27 scripts > 7) | ≤ 7 + pool |
| Inventory | **none** | yes |
| Object state reads | **none** (no ifState/getState) | many |
| Est. carts | 2 (3 if costumes blow up) | 3 |

### 1.2 Format deltas (all mechanical; full spec in Appendix A)

| Block | v3old | Conversion to MI1 shape |
|---|---|---|
| Every resource | `u16 size + 2 junk` header | re-head to 6 bytes |
| Room | fixed header + u16 offsets, no sub-chunks | split into HD/BX/BM/OBCD/OBIM/EN/EX/LS files |
| Background SMAP | identical to MI1 (`drawStripEGA`) | copy |
| Z-plane | single plane, no size word | prepend `len+2`, add 2 to non-zero strip offsets |
| Walkboxes | 18-byte records (no scale) | append `ff 00`; matrix identical |
| Object code | header 2 bytes shorter | insert 2 bytes; +2 to name and verb offsets |
| Object image | bare SMAP+zplane; offsets shared | owner = matching width, last wins (66/66 rooms agree with scummrp) |
| Local script | bare, no script-number byte | add header + number from room table |
| Costume | 1-byte palette, u8 anim-limb indices, cel origin −72/−100 | full rebuild (prototype works for all 159) |
| Sound | WA chunk then AD chunk (scummrp keeps only WA) | split, re-head both |
| Index 00.LFL | no room names; ~14 stale entries | validate; synthesize names |
| Charset | `99.LFL`, plain, 1-bit 8×8, 128 glyphs | copy out as `CH_000.dmp` |

### 1.3 Dialect deltas (full tables in Appendix B)

- **Opcode slots:** `0x30/0xB0` = setBoxFlags (138 uses; MI1 reader reads
  matrixOps and desyncs), `0x3B/0xBB` waitForActor (unused), `0x4C`
  waitForSentence (unused).
- **Operand order:** roomOps reads two words *before* the sub-op (138 uses);
  print sub-op 6 takes a word (6).
- **Semantics:** bit vars alias normal vars (`Bit[n]` = bit n&15 of
  Var[n>>4]); `cursorCommand` does not mirror into Var[52]/[53]; v3 override
  rules; `FF 07` string escape takes a variable; input script gets code 0;
  `setClass(actor,0)` clears ignore-boxes; walkActorToObject snaps to a box.
- **Engine var numbering is identical to v4** for every slot v3 has. v3
  lacks 27, 39, 50–54 — which Loom uses as ordinary globals (drafts).

### 1.4 Corrections to earlier docs

- Roadmap: "`input.cpp:446` excludes Loom from verb dispatch" — **wrong**.
  That line is the v3 right-click-skips-cutscene rule. Loom uses the normal
  `checkExecVerbs` → input-script path; its distaff *is* verbs.
- Roadmap: "v3 VAR map normalization needed" — engine var ids are identical;
  what is needed is evicting SCUMM64's hardwired use of Var[52]/[53] and
  MI1-tuned reserved slots.
- MI1 provenance audit: MI1's `BM.ppm`/`OI.ppm` come from SCUMM64's own
  `tools/convert/re/decode_*` tools, not ScummPacker.

---

## 2. Principles

1. **Normalize, don't fork readers.** One tool (`tools/unpack/unpack_v3.py`) turns
   Loom's LFLs into an MI1-shaped `data/loom-ega/unpacked/`. Readers change
   only where *semantics* differ (opcode table, var space, timing). The
   alternative touches ~40 call sites in ~30 files, including five
   duplicated OBCD walkers — exactly the silent-desync class CONTRIBUTING.md warns
   about for `OPCODE_SIZES`.
2. **MI1 stays byte-identical** through every shared change unless the
   change is a deliberate MI1 fix, in which case the regen sweep diff must
   contain *only* the intended sites (diff every room, not a sample).
3. **Dialect in the converter, game facts in `data/loom-ega/`.** Nothing
   Loom-specific in `tools/convert/scumm2mi64/` beyond "if v3"; nothing in `src/`
   beyond the personality module.
4. **Generic SCUMM features go to engine core** (image verbs, drawBox,
   engine-owned cursor counters, timers, entry/exit hooks). Loom CD, Indy3
   and Zak would reuse them. Only key tables and click policy live in
   `src/game/pers/loom/`.
5. **Build-time over runtime.** Bake what the game binds once (distaff verb
   images, the glyph cursor). Every per-game variation resolves through
   generated headers or link-time selection; MAIN is nearly full.
6. **Every new MI64 opcode updates the VM handler AND `OPCODE_SIZES`**, and
   passes `check_opcode_map.py`.
7. **Prove with a room viewer early.** A single-room Loom cart that boots
   and shows Bobbin standing is the first integration milestone; the UI and
   actors build on a running cart, not on converter output alone.

---

## 3. Milestones

Sizes: **S** < 1 week, **M** 1–3 weeks, **L** > 3 weeks.
Each milestone lists its gate. M0 can start now; M1+ follows the agreed
"MI1 playable end to end" gate, except where noted.

### M0 — Shared fixes that also help MI1 (do now) · ~1–1.5 weeks

| # | Item | Size | Where | MI1 effect |
|---|---|---|---|---|
| 0.1 | Decode `0x70/0xF0` as `lights(a,b,c)` (not isSoundRunning). MI1: `lights(11,0,0)` in SC_005 and EN of rooms 1/20/62 currently compiles to `Var[11] = soundQuery(0)` | S | `tools/convert/re/scumm_disasm.py:2447`, `ls.py`, `oc.py` | Stops a Var[11] (VAR_TMR_1 in v4) clobber; emit nothing or a lights op |
| 0.2 | `saveLoadVars` (0xA7) operand count | S | reader `:2019` | none observed |
| 0.3 | print sub-op 3 (erase: 2 words) and sub-op 8 (SO_SAY_VOICE: 2 words) operand counts | S | reader `:2703`, `:2709` | none in MI1; needed for Loom CD |
| 0.4 | cursorCommand 10–13 operand counts | S | reader `:2082-2098` | none observed |
| 0.5 | `getName` text escape no longer swallowed | S | reader `:1468`, text path | check MI1 sites |
| 0.6 | `script_scan.py:99` reads SC from `data[7:]` — should be `[6:]` | S | `tools/convert/scumm2mi64/script_scan.py` | Global-collision guards have been checking a mis-decoded footprint |
| 0.7 | `render_costume.decode_anim` bound `>=` vs ScummVM `>` | S | `tools/graphics/render_costume.py` | harmless today |
| 0.8 | **Descumm offset-parity regression test** (port `tools/v3_proto/xcheck3.py`): reader instruction offsets vs `descumm` for every script of the active game | S | `tools/` + Makefile `check` target | Catches the next "same length, wrong meaning" opcode early |

**Status 2026-10-02: DONE** (except 0.5, 0.7 — see below).
- Done: 0.1 lights, 0.2 saveLoadVars, 0.3 print 3/8, 0.4 cursorCommand
  10–14, 0.6 script_scan offset, 0.8 parity test (`tools/checks/check_reader_parity.py`,
  `make check-reader`, and a build-gating `READER_OK` stamp). MI1: 1 → **0**
  desynced segments of 1,936.
- Found and fixed on the way: `0x31/0xB1` is getInventoryCount (was a
  nonexistent "getBitVar"); `0x7D/0xFD` are findInventory (were filed under
  ifClassOfIs). Together they desynced MI1's SC_009, which had been
  converting to junk (a drawObject of obj 1600, a walk of actor 0). Decoded
  correctly it would zero the Var[134..139] inventory mirror after every
  conversation, so `patches.json` now replaces SC_009 with an empty body —
  SCUMM64's native inventory owns that window.
- The corrected scan exposed two pre-existing facts: SC_056 (haggling)
  natively uses Var[209..218], overlapping remap targets → recorded in
  `baseline_remap_collisions` as latent (needs liveness analysis); and
  SC_164's `pickupObject(163)` (the flint) → cart 3's orphan bundle now
  carries obj 163's handlers.
- Name-by-name review: every opcode MI1 uses now matches ScummVM's v4 table.
- **0.5 deferred to M5.5**: the getName escape has no consumer yet;
  exposing it would leak `{getName(N)}` into MI1 text.
- **0.7 deferred**: `render_costume` rejecting `anim == num_anim` is NOT
  harmless — that slot is non-empty in 107/115 MI1 costumes, so the last
  animation of each costume has rendered empty. Needs an actor-art diff to
  see which requested frames it affects (cart/sprite budget impact).
- VICE: cart 1 boots, room 62 entered and left by poke; rooms 1/20 (cart 2)
  verified at bytecode level only (−6 bytes each: the `Var[11]` store).

**Gate:** MI1 regen sweep; `scripts.json` diffs only at the `lights` sites
(and any 0.5 sites); global-script blob diff explained; VICE boot + rooms
1/20/62 entered. Commit per fix.

### M1 — Extraction & project scaffolding · ~1.5–2 weeks

| # | Item | Size |
|---|---|---|
| 1.1 | Productionize `tools/v3_proto/unpack_v3_proto.py` → `tools/unpack/unpack_v3.py`: raw-LFL reader (not scummrp), index validation (size fits; costume format byte 0x58; reject the ~14 stale entries — Appendix A.1), deterministic output, `--check-scummrp` cross-test (object-image ownership 66/66, WA bytes identical) | S–M |
| 1.2 | **dobj.xml convention decision.** MI1's is ScummPacker's (1-based ids; `<owner>` carries state). Recommend: emit ScummPacker's convention so the four consumers (`build_class_table.py:228`, `class_alloc.py:116-120`, `prep_overlay.py:69`, `build_crt.py:1400-1430`) stay untouched; `gen_object_defs_wholegame.py:327` reads raw ids — audit it against the same convention | S |
| 1.3 | Room names: synthesize `room%03d`, then overlay a hand-written `data/loom-ega/roomnames.json` (from ScummVM/community name lists) for readable dirs (`room_017_graveyard`) | S |
| 1.4 | `CH_000.dmp` from plain `99.LFL`; sounds split WA/AD; skip MT-32 ids 33–64 (data byte 2 = 0xA0 marks rooms 82/83's set) | S |
| 1.5 | `game_paths.py` layout hook (nothing else needed if the tree is MI1-shaped); `data/loom-ega/regenerate_rooms.sh` / `regenerate_scripts.sh` generated from the room list rather than 80 hand-written recipe functions | S |
| 1.6 | `data/loom-ega/game.json` grows to the MI1 schema: `ui_personality: loom`, `boot_vars` (Appendix B.4), `limits`, `spawn_fallbacks`, ego costume id (removes the hardcoded `'CO_001'` in `build_crt.py:4143-4153,4327-4330` — game fact into manifest), `scumm_version: 3`; empty `patches.json` skeleton | S |
| 1.7 | `.gitignore`/legal: the unpacked tree is game data — follow whatever MI1 does for `data/mi1-ega/unpacked/` | S |

**Status 2026-10-03: DONE.**
- `tools/unpack/unpack_v3.py` (from the prototype): raw-LFL reader, index
  validation (18 stale entries rejected — incl. costume 66 "format 0x81",
  sound 24, script 116 inside 114), MT-32 variants detected by signature
  (byte 4 = 0xC8, byte 6 = 0xA0) and skipped, `--check-scummrp` cross-check,
  `unpack_report.json`. ~3 s, deterministic (two runs byte-identical).
  Counts: 76 rooms, 832 objects / 590 images, 479 LS + 115 SC, 159
  costumes, 31 sounds all with AdLib, charset `charsets/CH_000.dmp`.
  scummrp cross-check PASS in 76/76 rooms.
- `drawStripEGA` copy-left at x = 0 reads the previous strip's last column
  (ScummVM writes into the screen buffer); the decoder now chains it for
  room backgrounds (0 occurrences in Loom, so the prototype's output was
  already exact). `tools/convert/re/decode_bitmap_v4_ega.py` crashes on Loom data,
  so BM.ppm/OI.ppm come from unpack_v3's own ScummVM port.
- 1.2: dobj.xml emitted in ScummPacker's conventions (`<id>` = object+1,
  `<owner>`/`<state>` nibbles swapped) so the four consumers stay untouched.
- 1.3: names synthesized as `roomNNN`; optional overlay
  `data/loom-ega/roomnames.json` supported, not authored yet.
- 1.5: `make GAME=loom-ega unpack`; `game_paths` needed no change (same
  shape); regen recipes deliberately absent (the dispatcher fails clearly
  until M2/M4 write real ones).
- 1.6: `game.json` "ego" {costume, stand_anim} replaces build_crt.py's
  hardcoded `'CO_001', 6` (MI1 values unchanged); Loom manifest rewritten
  (provisional ego, ScummVM boot vars, corrected dialect notes).
- 1.7: `data/loom-ega/unpacked/` is gitignored (40 MB, reproducible) —
  it could be committed like MI1's.
- M2 baseline: `check_reader_parity.py --game loom-ega` = 216/1,372
  desynced segments (version=3 currently falls into the reader's v5 paths).

**Gate:** `make GAME=loom-ega unpack` regenerates `data/loom-ega/unpacked/`
byte-identically twice; scummrp cross-check passes; counts match §1.1.

### M2 — Converter dialect · ~3–4 weeks

| # | Item | Size | Where |
|---|---|---|---|
| 2.1 | **Reader factory keyed on `scumm_version`** replacing 13–14 hardcoded `ScummV5Reader(..., version=4)` sites (`ls.py:77,311,380,432,507,548,632,1080`, `oc.py:164`, `script_scan.py:47`, `build_global_scripts.py:373`, `extract_pseudorooms.py:52`, `maze_oracle.py:217`). Structure as "v5 base + v4 overrides + v3 overrides" mirroring ScummVM (`tools/v3_proto/v3reader.py` is the overlay). The reader's gates test `version == 4`, so passing 3 today silently selects v5 decodes — the factory must make v3 explicit | S |
| 2.2 | v3 decodes: setBoxFlags `0x30/0xB0`; roomOps two-words-then-sub-op; print sub-op 6 word; waitForSentence `0x4C`; `FF 07` escape as variable | S | reader |
| 2.3 | Allow v3 in `game_config.require_supported_dialect()` (`game_config.py:73-74`) | S | |
| 2.4 | **setBoxFlags → SCUMM64.** MI1 sets box flags via matrixOps sub-op 1; reuse that MI64 opcode. Variable-box form (6 sites) needs a `_V` variant | S | `ls.py`, `oc.py`, VM if `_V` |
| 2.5 | **Per-game global space.** Today `global_registry.py` hardcodes MI1 windows: bit-pack 140–175, high-local pool 64–71/91/98/99, prep overlay 73/74, arg staging 20–24, engine slots 198/199/205, save mailbox 62/63, plus `_global_remap`. Loom natively uses nearly all of them (Appendix C). Replace with an **allocator driven by `game.json`**: each reserved role (`bit_pack`, `high_local_pool`, `arg_staging`, `saveload_mailbox`, `engine_scratch`, …) is placed in that game's free slots; collisions hard-fail. Loom has 76 free slots, one contiguous run 222–255 | M | `global_registry.py`, `opcodes.py`, `game_config.py`, `game.json` |
| 2.6 | **v3 bit variables.** Map `Bit[n]` onto SCUMM64's bit store through the same remap as globals; for Loom the bit-pack base becomes "Var[214..221] relocated" (or base 0 = exact v3 aliasing). `bit_to_packed` currently crashes (`Bit[3435] → Global[354]`) | S–M | `util.py`, `global_registry.py` |
| 2.7 | **Indexed-array relocation for Loom:** drafts `Var[50..81]` (accessed `Var[50+Local]`), plus arrays at 82–85, 86–89, 90–93, 126–133, 134–141, 142–151, 152–161 must move as blocks (`_INDEXED_ARRAY_MAP` is MI1 data today; make it per-game). Note 150 `setVarRange` writes into 142/152 | M | `util.py`, `patches.json` |
| 2.8 | `and`/`or` → existing `OP_BAND`/`OP_BOR` (13 sites; draft bit masks in SC_23–26, SC_34) | S | `ls.py:5818`, `oc.py:2646` |
| 2.9 | Locals beyond 7: high-local pool sized per game; **local-indexed array reads** (49 dropped with no warning) | M | `util.py`, `high_local_pool.py`, VM |
| 2.10 | `oc.py` parity with `ls.py`: `put_actor_at_object` (15), `walk_actor_to_object` (2), `set_box_flags` (3), `get_actor_costume` (1); `get_actor_elevation` (8, both) | S | |
| 2.11 | `gen_object_defs_wholegame.py:29,201` uses `descumm -n`; switch to the reader factory (or `-3` for v3) | S | |
| 2.12 | **IR tier.** `data/<game>/ir/` (1,663 files) is read by production tools but its global/room parts come from a deprecated descumm-text parser nothing live regenerates. Decide: (a) regenerate live for both games, or (b) move consumers to `.dmp` + reader. Scope it first (list consumers), then pick. Biggest hidden cost in the converter | M–L | |
| 2.13 | **Dropped-construct census as a gate:** run the converter over Loom, collect every `DROPPED`/`skip`/`unknown` warning into a checked-in allowlist with a reason per line. New warnings fail the build | S | |
| 2.14 | Optional: fold CGA branches (`VAR_VIDEOMODE == 4`, 94 tests) at convert time since the boot value is EGA (13) | S | |

**Gate:** reader parity 0 desyncs (M0.8 test, v3 mode); all 76 rooms + 115
global scripts convert; warning census reviewed; MI1 regen sweep
byte-identical (the factory must not change MI1 output).

**M2 status (2026-10-05).** Every step below was gated on an MI1 regen
(scripts, 3 global blobs, 3 orphan bundles, pseudorooms, class map) that is
byte-identical to a HEAD baseline built in a scratch worktree.
- **2.1–2.3 DONE**. `tools/lib/scumm_reader.py`: `make_reader()`
  takes the version from game.json; all 15 hardcoded `version=4` sites use
  it; `scumm_disasm.py --structured --version=N`. The reader's gates are now
  `version <= 4` for the v4 family plus `== 3` overrides: setBoxFlags
  (`set_box_flags` shape, literal flag byte), waitForSentence, roomOps
  words-before-sub-op, print sub-op 6 = SO_HEIGHT (word), actorOps scale 2
  bytes, `FF 07` → `{getStringVar(N)}` (room 70 only). Shared fix: findObject
  literal x/y are bytes (MI1 only uses 0xF5, unaffected). **Loom parity
  216 → 0**; 6 more segments desync only because `descumm -3` reads SO_HEIGHT
  without its word — reported by the checker, not counted. `game_config`
  allows v3.
- **2.11 DONE**. `gen_object_defs_wholegame.py` has a reader
  backend mirroring the descumm regex rules op for op; game.json
  `"object_scan"` (required) picks the backend and carries the talk /
  give-fallback verb ids (were MI1 constants in the tool). Loom = reader
  (86 stateful, as §4.4 predicted; no talk/give verbs). **MI1 = legacy
  `descumm-n`**: the reader finds +86 stateful / +9 pickupable / +2 walks
  that `-n` misses, and MI1 has ~1 compact id left — switching MI1 is a
  separate decision (would reclassify ids and break saves), not converter work.
  The corpus walk (`iter_all_scripts`, OC table) moved into
  `scumm_reader.py`; `script_scan` re-exports it.
- **2.12 SCOPED + converter core migrated** — see below.

- **2.5 DONE** (2026-10-05, two commits). `data/<game>/game.json`
  `"global_space"` pins every role (bit_vars base+window, class_bits,
  conv_scratch, arg_staging, script_args_flag, dialogue_slot, verb_mailbox,
  mouse_mirror; optional `accepted_overlaps`). `tools/convert/scumm2mi64/global_space.py`
  feeds opcodes.py / global_registry.py / class_alloc.py (the 30 literal
  `Global[20+i]` emits use `ARG_BASE`); `gen_game_limits.py` emits `GS_*`
  for the engine (romcall.h's mouse slots, LDROOM scratch, dialogue slot,
  verb mailbox; the three hardcoded `$CDA2` sites). Placements are pinned
  data, not computed per build (saves depend on them); the allocator is
  advisory: `tools/checks/check_global_space.py [--game G] [--propose]` checks a
  placement against the game's reachable script footprint
  (`scumm_reader.reachable`) and lists free slots. MI1 gate: converted data
  and every code binary byte-identical (A/B worktree build). Var[194] (MI1
  money) dropped from the engine claims — the engine never names it.
  **Still engine-fixed:** arg staging Var[20..24] (`$CC48` in
  `vm_slot_helpers.s`/`verb_dispatch.s`/`vm_rom.c`; Var[24]'s cell is also
  `VM_VERB_SCRIPT_OFFSET` and MI1's boot `VAR_CUTSCENEEXIT_KEY`) — games
  remap their own 20..24 users instead; `global_space` refuses another
  window. MI1 has exactly **one** free slot left (Var[106]).
- **Loom placement** (pinned in `data/loom-ega/game.json`): bits alias
  Var[214..221] (base 0), class bits 222, mouse mirror 223/224, verb mailbox
  225, dialogue slot 226, conv scratch 229/230; `global_remap` 20→223,
  21→224, 24→231. Free after that: 175–178, 212, 227, 228, 232–255. Registry
  gates pass on Loom. `data/loom-ega/patches.json` skeleton declares every
  required section (provisional: class_alloc, high_local_pool, string_slots).
  `dialogue_bridge: {}` now means "no MI1-style dialogue system".
- **2.6 DONE** by 2.5: `bit_to_packed` with base 0 *is* v3 aliasing
  (`Bit[n]` → bit n&15 of Var[n>>4]); the runtime indexed-bit opcodes use
  `PACKED_BIT_BASE` = $CC20 + 2·base, so they alias too. Loom's reachable
  Bit[] max is 3543 (Var[221]). The old crash (`Bit[3435] → Global[354]`)
  was base 140 + 214.
- **2.7 re-scoped:** with per-game placement, Loom's arrays (drafts Var[50..81],
  82–85, 86–89, 90–93, 126–133, 134–141, 142–151, 152–161, 179–183, 187–191)
  collide with **no** converter claim any more. The only remaining conflict is
  the engine's hardwired Var[52]/[53] (cursor/userput, M3.1). So 2.7 needs no
  block relocation unless M3.1 chooses to relocate the drafts instead of
  making the counters engine-owned (it should not).
- **2.8 DONE**: and/or → OP_BAND/OP_BOR in ls.py + oc.py (MI1 has
  none).
- **2.9 pool half DONE**: the reader scan shows Loom touches only
  Local[7..10] (6 global + 19 room-local scripts; the "Local[13]" above was
  wrong). Every global offender is DEDICATED (232..240) — Loom has free
  slots, so no co-activity analysis; room-local scripts share 241..244 and
  now take DISJOINT runs within a room (room 47 runs LS_201..204 together,
  all on Local[10]). MI1 unchanged (≤ 1 high-local LS per room).
- **2.9b DONE (2026-10-05).**
  `OP_LDL_INDEXED $A4` / `OP_STL_INDEXED $A5`, 5 bytes: op, base, ext_lo,
  ext_hi, ext_cnt. `Local[base + pop]`: idx 0..6 → the VM slot's native
  locals; idx ≥ 7 → `ext + 2·(idx−7)` while `idx−7 < ext_cnt`, else read 0 /
  write dropped (never a neighbour's storage). Body in **Bank 18 ROMH
  $A2BB-$A3F0** (`src/vm/conv_local_indexed.s`, segment `LOCIDX` pinned so
  the linker fails on overlap with CONVDRAW/DRAWFAM; 15 B spare), reached via
  the $1D00 trampoline with FUNC_ID $5F; Bank 17 pays a 22-B arm (64 B left),
  Bank 18 ROML 7 B (22 left). Tested on the assembled bytes in py65
  (`tools/tests/test_local_indexed.py`, 40 cases, entered through the real
  $8000 dispatcher; two mutated binaries fail it). The per-slot local tables
  are now ONE source (`src/vm/vm_local_tables.inc`, four former hand copies;
  vm_rom.bin and game_cc65.prg byte-identical with the refactor alone).
  Converter: local `setVarRange` (was silently dropped in ls.py — Loom 91
  sites) now stores element-wise; the indexed load/store emit the opcode
  with ext = the script's `Local[7]` pool slot and ext_cnt = its contiguous
  run; `high_local_pool` counts setVarRange spans and makes `Local[7..top]`
  dense for any script that indexes its locals. **MI1 effect:** room 75
  LS_200 (ghost-ship hull "Clank!" colours, Local[6..9]) now fills its table
  (+20 B; Local[7..9] → pool 69..71; its consumer, the print colour, is still
  literal-only) and SC_150 (dead: only SC_152, NOP'd, starts it) — every
  other MI1 byte identical; the room-75 diff is +20-shifted jump operands
  only. Loom: SC_113/SC_114 (co-active ambient-actor placers, Local[5..14])
  convert with dedicated runs 239..254.
  **Storage — DONE via option (a), constant-table lowering (2026-10-05).**
  `scumm2mi64/local_arrays.py` marks a local array CONSTANT when it is filled
  by exactly one literal setVarRange in the script's straight-line prefix,
  nothing reads it before that, nothing else ever writes or names its locals,
  no other local-array base aliases its span, and n ≤ 14. Its fill emits
  nothing and every read becomes **`OP_LDTAB $A6`** (`op, n, word×n`: pop
  index, push table[index], 0 when out of range) — no slot locals, no pool
  globals. Same Bank-18 body (it is the ext path with ext = the inline table),
  which still fits in $A2BB-$A3F0 because the per-slot addresses are now a
  formula + a 10-byte base table instead of a 64-byte table copy (the test
  checks the formula against the parsed `vm_local_tables.inc` for all 16
  slots). Bank 17 re-anchors a streaming slot's 32-byte window at PC before
  OP_LDTAB (the ACTOROPS Name precedent) — the window otherwise guarantees
  only ~13 bytes. Result: **34 of Loom's 36 arrays are constant**; the two
  that are not use OP_LDL_INDEXED (room 1 LS_211: native Local[2..4]; room 4
  LS_201: Local[7..10] in the 4-slot room pool). Loom's high-local demand
  dropped to ≤ 4 slots per room, SC_113/114 need none, and 239..255 are free
  again. **MI1 is byte-identical to before M2.9b** (both of its arrays —
  room 75 LS_200, SC_150 — are constant, and their reads were already
  dropped by other limits). Still open: these tables are SCUMM x
  coordinates fed to putActor and are not x-scaled (M6).
- **First end-to-end Loom global-script build** (2026-10-05):
  `SCUMM64_GAME=loom-ega build_global_scripts.py data/loom-ega/unpacked/DISK01
  -o <scratch>` → rc 0, 23 KB of inline messages. Warnings: 448 setClass with
  no storage bit (needs Loom class_alloc, M4/6.5), 13 setClass on a
  variable object, 7 truncated messages, 3 saveLoadGame (M9.3). Needed:
  provisional `limits` + `gscript_first_bank` in Loom's game.json, and two
  latent fixes (empty dialogue_bridge sentinel; an `import json` scoping bug
  in build_global_scripts.py that only bites without object_defs.json).
- **2.10 DONE (2026-10-05) except one decision.** Measured, not taken
  from the table above (set_box_flags / get_actor_costume / elevation had
  landed meanwhile): per instruction type in each game's OC handlers, does
  oc.py handle, skip, or not know it, vs ls.py. Ported from ls.py:
  `put_actor_at_object` (Loom 15; rewrite to putActor at the walk point, or
  a runtime WALKOBJ put for a drawObject-moved object), `walk_actor_to_object`
  (Loom 2, MI1 1), standalone `get_random` (Loom 3), `get_actor_room` (MI1 2;
  was in the skip list). Documented skips: `lights` (as ls.py, M7) and
  `createBoxMatrix` (data-driven via box_matrix_rooms.json). New catch-all:
  any other unmodelled non-result op in an OC is now a WARNING — oc.py used to
  drop those with NO diagnostic (that is how all four ported types vanished).
  The high-local pool now covers EN/EX too (keys R:room:0/1; Loom room 41's
  EN fills Local[6..8]; MI1 has none). **MI1 regen: only rooms 30 and 77
  change** — room 30's register handle now really asks
  `getActorRoom(11) == 30` (storekeeper present → "Hey! Get away from
  that!", else script 202; the result was stale before), and room 77's
  squeaky-door cutscene now walks ghost 6 to the door (`WALKOBJ 6 → 207`).
  Not VICE-tested; same emitters as ls.py. Loom: 76/76 rooms convert, 0
  catch-all hits.
  **OC animateCostume var forms — ported (approved 2026-10-05).**
  MI1's 77 OC `animateCostume(VAR_EGO, n)` sites now emit `11 01 nn` (oc's
  operand helper folds VAR_EGO to actor 1). Checked safe before the ego
  frames exist: turn commands 244–251 (29) set the ego's facing via the
  $CB46 mailbox (already works); chores < 244 (reach 10–13, stand 3, 6/7;
  48) post VM_ANIM_PENDING, which the sprite ego ignores — the only ego
  consumer is the planted-throw path, and it latches only chores its throw
  costume bakes (sprite_rom.s ego_throw_tick) — so they stay inert until the
  ego costume converts them. No handler posts an NPC chore or an anim-255
  stop-walk earlier in the same tick (single-entry mailboxes), verified by
  scan. MI1 regen: those 19 rooms + cart 2/3 orphan bundles, +3 B per site
  exactly, global blobs unchanged; cart boots in VICE (handlers not driven).
  Also still oc-only: actorOps sub-ops other than ego walk speed are skipped
  (MI1 12 sites: Costume ×7, sub 5 ×5, TalkColor, sub 17; Loom 3).
- unpack_v3 now skips resource id 0 (Loom's script 0 entry pointed at junk);
  Loom has 114 real global scripts, not 115.

**2.5 inventory — where each claim's placement lived before 2.5** (kept for
reference; every row is now per-game except arg staging):

| Claim (MI1 slots) | Converter source | Engine source |
|---|---|---|
| bit pool 140–175 | `opcodes._BIT_GLOBAL_BASE` | — |
| class bits 176 | `opcodes.CLASS_BIT_GLOBALS` (+ `class_alloc`) | — |
| high-local pool | patches.json `high_local_pool` | — |
| prep overlay 73/74 | patches.json `preposition_overlay` | — |
| conv scratch 248/249 | `opcodes.CONV_SCRATCH_1/2` | `romcall.h LDROOM_VAR_SCRATCH 248` |
| arg staging 20–24 | `global_registry.ARG_STAGING`, emitted prologues | `vm_slot_helpers.s` ($CC48..), `verb_dispatch.s` ($CC48), `vm_rom.c:4289`; **$CC50 = Var[24] is also `VM_VERB_SCRIPT_OFFSET` (romcall.h:1335) and boot `VAR_CUTSCENEEXIT_KEY`** — check before moving |
| callee-arg flag 41 | `opcodes.SCRIPT_ARGS_FLAG` | — |
| dialogue slot 205 | `opcodes.MI64_DLG_SLOT` | `romcall.h VM_DLG_SLOT_LO $CDBA` |
| Var[193] verb mailbox | (game's own) | `game_change_room.s:99`, `romcall.h:1685` |
| Var[194] money | boot_vars (generated) | `objects.c` formatter |
| mouse mirror 72/112 | patches.json `global_remap` 20/21 | `romcall.h:224-225` (cross-checked by `_check_mouse_slots`) |
| save mailbox 62/63 | game.json `limits.saveload_*_var` | generated `game_limits.inc` ✓ already per-game |
| Var[52]/[53] cursor/userput | — | `vm_fetch.s:1318`, `vm_rom.c:765`, `game.c:1853,1880,3914`, `game_limits.h` boot (M3.1) |
| remap targets | patches.json `global_remap`, `indexed_array_map` | — |

Only the save mailbox is already manifest-driven end to end; every engine
row needs a generated header (`gen_game_limits.py` is the existing path).

**2.12 IR tier — consumers and decisions.** Decision: **(b) move consumers
to `.dmp` + reader, milestone by milestone; never regenerate the
descumm-text IR for Loom.** MI1's committed `ir/` stays as frozen input
where switching would change MI1 output. (`ir/sounds`, `ir/sid_downmix`
are the live audio pipeline's output — a different tier, out of scope.)

| Consumer | Runs in | Reads from IR | Decision |
|---|---|---|---|
| `scumm2mi64/high_local_pool.py` | every convert | Local[>6] users | **Migrated** to the reader; identical on MI1 (11 scripts). Loom would have had NO high locals |
| `scumm2mi64/room_vars.py` | every convert | `g = VAR_ROOM` globals | **Migrated**; identical on MI1 ([101]) |
| `build_global_scripts.compute_prologue_arg_count` | Makefile | max local read | IR kept when present (MI1); reader rule when absent. The reader finds operands the IR dropped and would RAISE 13 MI1 counts (SC_24/34/35/44/61/63/67/85/98/109/130/133/151) — an MI1 change; the absent-IR path used to return 1 |
| `extract_box_matrix_rooms.py` | MI1 regen_scripts | createBoxMatrix calls | Port in M4 (Loom has none: v3 has no matrixOps) |
| `extract_position_targets.py` | MI1 regen_scripts | position-target ids | Port in M4 |
| `extract_walkbox_layouts.py` | MI1 regen_rooms | setBoxFlags layout dispatchers | Port in M4 (Loom: 138 setBoxFlags) |
| `build_obj_table.py` | Makefile | `ir/objects` verb 11 = pick-up | M4: MI1 verb fact → object_defs flags/manifest |
| `audit_person_classes.py` | Makefile | setClass person (133) | Port in M4 |
| curation: `gen_actor_config`, `costume_placements`, `anim_object_recon`, `objimg_hide_mine`, `measure_anim_budget` (+ `curate`, `layer_suggest`, `anim_frames`, `rebake_anim_frames`, `gen_animation_catalog` via imports) | manual | rooms/global IR | M6 (actor pipeline) |

Survey noise: whole-corpus walks now silence the reader's per-string
warnings (they repeated for the whole game in every converter process),
so the 2.13 census only sees warnings from the script being converted.

### M3 — Engine core prerequisites · ~2–3 weeks (parallel with M2)

These are engine-generic and must keep MI1 behaviour-identical.

| # | Item | Size | MAIN | Notes |
|---|---|---|---|---|
| 3.1 | **Engine-owned cursor/userput counters.** Today `vm_fetch.s:1311-1336`, `game.c:1535-1566`, `game.c:1827` and the boot seed read/write Var[52]/[53] directly; in Loom those are draft #1. Keep counters in engine bytes; mirror to Var[52]/[53] only when the manifest says the dialect defines them (v4/v5) | S–M | ±20 B | Blocks any Loom boot |
| 3.2 | **Generated verb-id→slot map + verb table sized per game.** The map in `vm_slot_helpers.s:2379-2420` (1..29, 62, 100, 101..108, 129..132) is an MI1 fact in engine asm — emit it from `game.json` via `gen_game_limits.py`. Loom needs ids 1–54 (SCUMM64 has 43 slots, `romcall.h:282-287`) | S | ~0 | Retires engine-vs-game debt |
| 3.3 | **VAR_TMR_1/2/3 ticking** (v3/v4 ids 11/12/13). Loom: draft timeout `TMR_1 >= 180`, double-click `TMR_2 < 40`. Note MI1 `regenerate_scripts.sh:112` works around TMR_1 never ticking — check whether to retire that patch | S | +20–25 B | |
| 3.4 | **Entry/exit hook scripts** VAR_ENTRY_SCRIPT/EXIT_SCRIPT (Var[29]/[30]; Loom sets SC_14/SC_15, run on every room change — SC_14 redraws the distaff) | S–M | small | Check MI1 for the same vars |
| 3.5 | **chainScript semantics:** ScummVM stops an already-running instance of the target before starting it (`runScript(recursive=false)`); Loom's SC_5→SC_6 chain relies on it. Verify `OP_CHAIN_GLOBAL` (`vm_rom.c:3888-3921`) / `vm_find_and_init_slot`; fix if two SC_6 loops would run | S | ~0 | |
| 3.6 | Freeze-resistant `startScript` (0x2A, 203 uses) and recursive (0x4A, 16) honoured; `chainScript` with up to 7 args (SCUMM64 stages 5 in Global[20..24]; a room-local `startScript` callee can take more through its high-local pool slots since 2026-10-02 — `high_local_pool.overflow_arg_slots` — but chainScript and global callees still cap at 5) | M | small | Related: `docs/plans/plan_cutscene_freeze_per_script.md` |
| 3.7 | ~~16-bit divide~~ DONE 2026-10-02: `OP_MUL`/`OP_DIV` are SCUMM int16 (`vm_fetch.s` `_vm_op_mul`/`_vm_op_div`), MI1's room-011 parabola fixed. Shifts still open (divide by 256/512, 8 sites) | S | ROM | |
| 3.8 | Move **MI1's scene-click router** (`game.c:1880-2040`: actor/object resolution, `rom_walk_start`, `pending_verb`) behind a personality entry `pers_scene_click(x,y)`. MI1 keeps it; Loom posts area 2 and lets SC_6 walk | S | 0 ±16 B | Pure code move for MI1 |
| 3.9 | `ui_core.c:58` falls back to MI1's SC_004 as verb script — take it from `VAR_VERB_SCRIPT`/manifest | S | ~0 | Small coupling |

**Gate:** MI1 behaviour-identical in VICE (boot, intro, a walk, a
conversation, a save/load, an insult fight); cart diff explained item by
item; `check_mem_collisions.py` clean.

**M3 status (2026-10-06).**
- **3.2 DONE (map half).** The verb id → slot map is game data:
  `game.json "verb_slots": {"ranges": [[lo, hi], ...]}` (slots in range
  order). `gen_game_limits.py` validates it (1 ≤ lo ≤ hi ≤ 254, disjoint,
  total ≤ `VERB_TABLE_SLOTS` 43) and emits `GAME_VERB_RANGES` (lo, end, off
  rows) into `game_limits.inc`; `vm_verb_slot_index` (vm_slot_helpers.s) walks
  it — 22 B smaller than the hardcoded compare chain. MI1 = `[[1,29], [62,62],
  [100,108], [129,132]]`. `tools/tests/test_verb_slot_index.py` runs the
  ASSEMBLED routine in py65 for ids 0..255 against the active game's manifest
  and pins MI1's manifest to the old hardcoded map (old binary passes it; the
  Loom map fails on the old binary). MI1 A/B (HEAD vs patch, scratch
  worktrees): only `vm_rom.bin` differs; `test_cmpops_oracle`'s fingerprint
  re-pinned for the −$16 relocation (4 operand bytes, no instruction changed)
  and now honours `SCUMM64_SRC`. **Table-size half OPEN → M5.1:** the table is
  43 slots of fixed RAM at $1460, so Loom is provisionally `[[1,43]]` (it
  names 1..54); the generator refuses more until M5.1 relocates the table
  for image verbs.
- **3.4 DONE.** New `game.json "room_hooks"`. `run_hook_scripts: true`
  (Loom) makes `game_change_room.s` run the dialect's hook vars as ScummVM's
  startScene does: VAR_EXIT_SCRIPT (Var[30]) before the room's EX,
  EXIT_SCRIPT2 (31) after it, VAR_ENTRY_SCRIPT (28) before the EN,
  ENTRY_SCRIPT2 (29) after the EN settle — each through
  `rom_vm_start_global_script_nested` (start + run to first yield). MI1 is
  `false` with `ported: {prev_room_var: 101, walkto_obj_var: 113}`: SCUMM64
  never ran MI1's SC_5/6/7 and instead writes Var[101] (SC_007's previous
  room) and Var[113] (SC_006's walk-to object) in engine asm — those two
  addresses were MI1 globals hardcoded in the engine, and on a Loom cart they
  clobbered Loom's own Var[101]/Var[113] (room 17's EN tests Var[113]). They
  are now generated (`GAME_PORTED_*_ADDR`, 0 = not written) and the hook
  calls assemble out for MI1: **every MI1 binary byte-identical** (A/B).
  Loom: both stubs now also carry SC_1's `ENTRY_SCRIPT2 = 14`,
  `EXIT_SCRIPT = 15`; in VICE the tour's Var[112] follows the previous room
  (0 → 17 → 3 → 5 → 10), written by Loom's own SC_15. SC_14 draws nothing
  yet (gated on the has-distaff bit). **Debt kept:** MI1 still runs the port
  instead of its hooks (switching = behaviour change, needs a VICE pass).
- **3.5 VERIFIED, no change.** `vm_find_and_init_slot` already does
  ScummVM's non-recursive `stopScript(target)` for any nonzero script id, and
  `OP_CHAIN_GLOBAL` stages the real id, so Loom's SC_5 `chainScript(6,[1])`
  kills the running perpetual SC_6 before the fresh one starts (chain-to-self
  is covered by the `VM_SELF_RESTART` path); the converter delivers the
  args (Global[20+i] for the prologue AND the caller's Local[i]). Two
  divergences, both harmless for Loom's chains: locals past the args are
  INHERITED from the caller (ScummVM zeroes them; MI1 relies on it for
  undersized prologues; SC_6 writes Local[1..3] before reading), and the
  kill also happens when the chaining script was itself started recursively
  (ScummVM inherits `recursive`). Note SC_6's double-click test reads
  VAR_TMR_2 — that is 3.3.
- **3.8 DONE.** New personality entry `ui_scene_click()` (ui.h; contract
  list in ui_personality.h): game.c's handle_input calls it for a game-view
  click that no cutscene owns; MI1's router (actor/object resolution,
  class-8 skip, pre-walk, pending sentence, empty-space walk, VAR_VERB_SCRIPT
  input post) moved verbatim to `pers/mi1/ui_pers.c` with its two HICODE
  helpers; the engine state it reads moved from game.c into
  `game/scene_click.h` (declarations only). MI1: only `game_cc65.prg`
  changes (CODE −3 B, HICODE same size). VICE A/B (code 666, Scumm Bar):
  identical clicks on empty floor, a mug (pre-walk + sentence) and the
  class-8 curtain leave both builds in the same state (ego (165,137),
  scroll 160). The NPC-click arm was not exercised (no NPCs there).
- **3.9 DONE.** `ui_send_scumm_input`'s SC_004 fallback (used when
  VAR_VERB_SCRIPT is 0 or names a room-local script the room lacks) is game
  data: `game.json "input_script_fallback"` → `GAME_INPUT_SCRIPT_FALLBACK`.
  MI1 = 4 (every MI1 binary byte-identical); Loom = 0 = ScummVM's
  runInputScript (no VAR_VERB_SCRIPT, no input script).
- **Cutscene hooks were already generic** (OP_CUTSCENE/ENDCUTSCENE run
  Var[35]/[36]). Both Loom stubs now carry SC_1's whole hook block
  ([0x168,0x1AE): ENTRY_SCRIPT2 14, EXIT_SCRIPT 15, CUTSCENE_START 2,
  CUTSCENE_END 3); only VAR_VERB_SCRIPT 5 stays out until M5. VICE: the
  Goodmold scene runs through Loom's own SC_2/SC_3 (UI line hidden during
  the cutscene, restored after), and scene clicks walk the ego afterwards.
  Cosmetic, open: one frame of black object-image holes in room 17 as it
  reloads from 56 (same family as the white-rectangle frame entering 56).
- **3.3 DONE (per game).** `game.json "script_timers": {first_var, count}`
  → `GAME_SCRIPT_TIMER_*`; `frame_clock_tick` adds the nominal script tick
  (`SCRIPT_DELAY_STEP`, the same step the VM's `delay` uses) to each timer
  every main-loop pass, as ScummVM's scummLoop does for VAR_TMR_1..3 (v3+).
  Loom: Var[11..13] (VICE: all three advance together, 562 → 919 over ~6 s).
  **MI1: count 0, unchanged, byte-identical** — ticking would be faithful,
  but SC_149's intro benchmark times a loadRoom with VAR_TMR_1 and would
  classify SCUMM64's slow room load as a "Molasses machine", dropping the
  ambient NPCs (regenerate_scripts.sh room-34 note). **Decision
  (2026-10-06): keep MI1's timers OFF.**
- **MI1 room hooks — deferred to the replay harness (2026-10-06).**
  Running MI1's real SC_5/6/7 instead of the port would also bring SC_6's
  `doSentence(STOP)` + SC_11/SC_12 and SC_7's talk-y / verb-colour resets on
  every room change (more faithful, less engine debt), but inside the
  room-change path where past timing bugs lived. Decide by A/B: build MI1
  with `run_hook_scripts: true` (drop `ported`), replay the
  full-game recording chunks against both builds, diff.
- **MI1 room hooks — SWITCHED 2026-10-12 after the A/B below.**
  Prerequisites landed first, generic and MI1 byte-identical with the port
  kept: (a) `VAR_ENTRY_SCRIPT2` now runs right after the EN's FIRST pass
  (ScummVM runEntryScript: EN nested to its first yield, then the hook) —
  it ran after the whole settle loop, too late for MI1's SC_006, whose
  Var[113] the forest EN reads after one breakHere; (b) game.json
  `room_hooks.walkto_obj_var` = the dialect's VAR_WALKTO_OBJ (Var[38]):
  set to the loadRoomWithEgo object for the room change, zeroed after the
  entry hook (o5_loadRoomWithEgo), so MI1's SC_006 has something to copy.
  Variant B = `run_hook_scripts: true` + `walkto_obj_var: 38`, no `ported`:
  MAIN +46 B. Replays (debug carts, step-gate recipe, worktrees):
  cart 1 part-one chain: A and B both diverge at the SAME coda point
  (room 37, Meathook's door, identical probe state) — a HEAD issue, not the
  hooks (run 17 passed before a replayer rework); cart 2 chain:
  B passes checkpoints 121/236/426, then the random maze stalls (the maze
  recording alone PASSES on B); cart 3 part_4: A 4/4 PASS, B 4/5 PASS (one
  "engine never parked" in SC_129's root-beer cutscene — no room change
  there, so not a hook path; cf. the known intermittent hang). Nothing seen
  that the hooks caused. Traps hit running replays from a worktree:
  copy mi64.sav0/1 into it (cart-2/3 boot handshake), stagger `--launch`.
  MI1 was flipped to Variant B as its own change. Still owed: rerun the
  part-1 chain once HEAD replays part 1 again (B is unchecked past
  Meathook's door), and more part_4 runs to rule the hooks out of the one
  hang. (The `run_hook_scripts` / `ported` opt-out was removed 2026-12-17:
  every game runs its hooks.)
- **3.6 — take up only AFTER the record/replay harness lands**
  (2026-10-06), and gate it the same way (full-game replay A/B).
- **Still open in M3:** 3.6 (freeze-resistant / recursive startScript,
  chainScript > 5 args).

### M4 — Rooms, objects, first boot · ~3–4 weeks

| # | Item | Size |
|---|---|---|
| 4.1 | Room conversion for all 76 rooms through the unmodified `convert_room.py` path (proven on rooms 2 and 17). Per-room curation only where the C64 quantizer misbehaves — EGA→C64 is the path MI1 already tuned | S–M |
| 4.2 | Walkboxes: 313/417 are degenerate line boxes (MI1: 242/695) — QA pathfinding on line-heavy rooms | S |
| 4.3 | Object images and `gen_object_patches.py`; decide whether non-owner objects that share an image offset ever draw (check drawObject behaviour in ScummVM) | S |
| 4.4 | **Object-state model.** 408 objects get state via drawObject/setState vs 216 compact slots; under MI1's rule only the 86 `setState` targets need compact ids. Loom never *reads* state, so measure whether its EN scripts redraw everything they change (if yes, state persistence needs far fewer slots). Size `max_objects`/`obj_state` per game from the measurement | M |
| 4.5 | Cart manifest for a **room-viewer cart**: boot SC_1 with a `patches.json` stub that loads one room (e.g. room 17) and puts the ego (CO_001) in it; no UI | S |
| 4.6 | Pseudo-rooms / 8-px script rooms; fullscreen rooms (none at 200 px in EGA) | S |

**Gate (first integration milestone):** Loom room-viewer cart boots in VICE,
shows a room with Bobbin standing, walks on click (temporary debug click
path). 5–10 converted rooms checked by eye.

### M5 — The Loom UI · ~4–6 weeks

**M5 status (2026-10-08).**
- **Verb table layout v2 DONE (5.1 storage).** The colour moved into the
  FLAGS byte (bits 4–7; bit 2 = image verb, `_TEXT` then holds a verb-image
  catalog index), so the table is FOUR arrays of N bytes packed from $1460,
  N = the game's slot count; `gen_game_limits.py` emits
  `VERB_TABLE_FLAGS/_X/_Y/_TEXT` (refuses 4N > 215). MI1 N = 43 (frees
  $150C–$1536, 43 B); Loom N = 53 = verbs 1..51 + 53..54 (52 is never used).
  Only Bank 18 (`conv_vmops.c`, +6 B: ROML now 16 B free) and MAIN
  (`ui_draw_verbs`) change for MI1; VICE A/B in the Scumm Bar: the verb grid
  is pixel-identical before and after selecting "Look at". (A census that
  seemed to show MI1 verb colours > 15 was a scan feeding LS files with
  their 1-byte header; real VerbOps colours are 0–15.)
- **Design for the rest of 5.1–5.4** (decided 2026-10-08): drawing is
  synchronous from the VerbOps handler via ONE new MAINCALL vector
  ("UI service", index 7 — the spare slot ORPHANTRACE borrows in debug
  builds) into a LOWCODE blitter assembled only for games with image verbs
  (`GAME_HAS_IMAGE_VERBS`, so MI1 pays nothing); the image catalog
  (per image: obj id, room, w, h, raw cells) is built by a new tool from the
  verb room's objects (Loom: room 1, objects 100–151) quantized against a
  black $D021 with `gen_object_patches.quantize_and_encode`, and packed into
  its own bank. Bank 18 ROML (16 B) and Bank 17 are too full to host it.
- **Image verbs DONE end to end (5.1–5.3 core, 2026-10-08), VICE-verified
  on the viewer cart.** Room 1's LS_211 binds the 52 distaff images, SC_14
  → SC_18 draws the distaff in room 17, SC_2/SC_19 hide it for a cutscene
  and SC_3/SC_18 redraw it, a click on thread 1 reaches SC_5 as verb 1 and
  Loom answers "I suppose I ought to point at something first."
  - `tools/build/build_verb_images.py` → `data/<game>/verb_images/verb_images.bin`
    (derived, not committed; run by Loom's `regenerate_rooms.sh`): every
    literal `Image()` object + every object assigned to a global used as
    `Image(var)` (Loom: 52 distaff + 98 icons via Var[104]), quantized
    against black in the room's colourspace, 34.9 KB of cells.
    `build_crt.py` packs only the cart's rooms' images (best-fit, whole
    image per gap), packs a runtime index (8 B/image) and writes its
    {bank, addr} at bank 8 ROMH $1F00 ($BF00), with a read-back self-check.
  - Converter: `VERB_IMAGE` ($01: obj lo/hi) and `VERB_IMAGE_VAR` ($21:
    gid) sub-ops (4 B, `VERB_OPS_SUB_SIZES`); local/mixed SetXY and Image
    operands stage through the conv-scratch globals (Loom's 9 "SetXY
    unresolvable" warnings gone; census bucket removed). Image-verb games
    skip the MI1-only 1-byte `OP_VERB_OFF` fast path (it never touched the
    verb table, so SC_19's lone `Off()`s left the distaff drawn).
  - Engine (`GAME_HAS_IMAGE_VERBS`, game.json `verb_slots.image_verbs`; MI1
    links none of it): `game/ui_verbimg.s` (LOWCODE, 699 B) =
    `svc_verbimg` (MAINCALL vector 7, called by Bank 17 after every verb
    sub-op: binds `Image(obj)` only if obj belongs to the current room —
    ScummVM setVerbObject — then drawVerb: ON → blit, OFF + drawn → clear,
    FLAGS bit 3 = drawn), `verbimg_find` (findVerbAtPos: highest ON image
    slot containing the cell → verb id) and `verbimg_redraw_all`
    (redrawVerbs after a room load: SCUMM64's room loader clears the whole
    bitmap, ScummVM's verb screen is a separate surface). Vector 7 refuses
    to coexist with ORPHANTRACE. (`verbimg_redraw_all` was removed
    2026-10-20, see 5.8.)
  - **5.7 first cut: `src/game/pers/loom/`** — scene click posts area 2 to
    VAR_VERB_SCRIPT (SC_5 → SC_6 does hover, select, walk; no pre-walk),
    verb-strip click posts area 1 + `verbimg_find`'s verb; sentence /
    inventory / verb highlight are stubs. Both Loom carts link it (the MI1
    debug-click override is gone). Loom MAIN now ends $BA84 (MI1: $BF4F).
  - **5.8 DONE:** game.json `"ui_strip": "script"` → `GAME_UI_STRIP_SCRIPT`:
    the engine no longer clears rows 18–24 at a cutscene start or room
    change. A single-screen room load now saves and restores the strip
    (`roomload_rom.c` `save_ui_strip`/`restore_ui_strip`, stashed in the
    dead mask buffer) instead of clearing it, as ScummVM never touches the
    verb screen on a room load. It used to re-blit every ON image verb
    (`verbimg_redraw_all`), which lost SC_018's `print`ed note letters and
    bars and put back the glow frames 9-48 that SC_031 switches on and
    never off (2026-10-20: the "sections in other colours" over the
    distaff after a room change).
  - Stubs now carry SC_1's whole setup incl. `VAR_VERB_SCRIPT = 5` and end
    with SC_1's own `chainScript(6,[0])`; the viewer visits room 1 first
    (LS_211) and sets Bit[3425] ("has the distaff", debug).
  - **Found on the way, fixed as data:** `opcodes.NO_PROLOGUE_SCRIPT_ARGC =
    {2: 3, 3: 1}` was MI1's script numbers hardcoded in the converter; in
    Loom 2/3 are the cutscene hooks, which then never received their
    argument (SC_2/SC_3 `Local[0] == 1` tests failed). Now patches.json
    `prologue_free_scripts` (MI1 unchanged). Also SC_6's mouse walk needed
    `scumm_unit_x_scripts: ["1:6"]` (it walked the ego to double the
    clicked x).
  - MI1 gate: every binary byte-identical; regenerated room scripts and
    the cart 1/3 global blobs identical (cart 2's blob can't be rebuilt from
    one disk by the recipe, in A or B).
  - **5.3 icon on hover DONE 2026-10-12** once startObject became
    synchronous: SC_8 tests Var[104] right
    after `startObject(obj,57)`, which SCUMM64 used to queue for the main loop.
    VICE, viewer room 17: cursor on grave 357 → Var[104]=361, verb 54 bound
    and drawn at (248,152); off the object it clears.  SC_6's click veto
    (`startObject(obj,55)` → `if (!Bit[3428]) walk`) has the same shape and
    now runs in order; not exercised in VICE yet.
  - **5.4 drawBox + 5.5 glyph prints DONE 2026-10-13** (VICE, viewer room
    17): the distaff's note letters (lit c d e, dark f g a b c'), the
    coloured thread pieces under the known notes, and getName under the
    icon all draw.  game.json `"label_font": {"charset": 0}` makes
    print(254) and drawBox lower to `OP_PRINT_GLYPH` ($B8: pushes x y colour
    [obj], then flags len text) and `OP_DRAW_BOX` ($B9: pushes x1 y1 x2 y2
    colour) — `tools/convert/scumm2mi64/glyph_print.py`, both ls.py and oc.py; MI1
    keeps OP_PRINT_AT.  The reader exposes v3 getName as
    `{getNameVar(local:N)}` (v3 only: MI1's speech relies on the skip).
    Renderer: `game/ui_verbimg.s` svc_glyph / svc_box (MAINCALL vector 7,
    Y=2/3), pixel-exact from CH_000 (build_crt packs it; pointer at bank 8
    ROMH $BF03): only set pixels draw (Loom erases by reprinting in colour
    0), each SCUMM x lands on fat pixel x>>1, a pixel takes the cell's slot
    holding its colour or claims a free one, else colour RAM (clash).
    drawBox in the background colour is a byte-mask fill.  The image-verb
    re-blit after a room load moved BEFORE the entry scripts
    (@after_view_load): after them it wiped the glyphs they had printed.
    Room 70's save-screen labels (getString) are dropped and allowlisted in
    the census (SCUMM64 keeps its F5 menu).  MI1 byte-identical.  Loom MAIN
    457 B free.
  - **FIXED 2026-10-13 (was "getDist after a walk reads 3"):** the
    distance was right; it was measured too EARLY.  SC_006 does
    walkActorToObject(ego) + WaitForActor + startScript(7); the walk sits in
    the WALKOBJ mailbox until the main loop drains it after the tick, and
    VM_WALK_ACTIVE (WaitForActor's flag) did not count a QUEUED
    walk-to-object, so the wait passed at once and SC_007's `getDist < 3`
    measured from where the click left the ego.  game.c now ORs in a pending
    WALKOBJ for the ego, as it already did for a pending walkTo (MI1's hell
    maze) — per game, game.json `"wait_for_queued_walkobj"`
    (`GAME_WAIT_QUEUED_WALKOBJ`), Loom on, MI1 off.  The getDist arithmetic
    (2x |dx|, +1 left of a room object) and the snap quantisation to even
    game x agree between walker and getDist.  VICE: one click on the grave
    walks, selects and prints "grave".
  - **Why MI1 keeps it off (replays 2026-10-13):** turned on for MI1 too, the
    cart-2 chain failed twice in the hell maze (HEAD baseline passes):
    clicking exit cave 538 walked the ego LEFT (292 -> 258) instead of in.
    MI1's personality pre-walks the ego in C before posting the sentence, so
    SC_002's own walkActorToObject is a second walk; waiting for it (the
    ScummVM-correct wait) lets the treadmill seam script LS_202 stop the
    sentence, where the old pass-through let the cave's teleport run.  The
    real fix is MI1's pre-walk (not ScummVM: SC_002's walk should be THE
    walk), a separate decision.
  - **SC_6 click veto VERIFIED 2026-10-13** (scratch viewer with room 4):
    clicking a forest exit (obj 169/170, verb 55 = cutscene + Bit[3428]=1 +
    its own walk and camera pan) sets Bit[3428] before SC_006's
    `if (!Bit[3428]) walk`, the exit's cutscene runs to the end and the ego
    lands on the exit's walk point.
  - **Hover cost REDUCED 2026-10-13 (6.6 -> 8.4 loops/s; idle 14.0).**
    SC_006 reruns SC_008 on every pass while an object is hovered and
    nothing is selected (Off + drawBox erase, startObject 57, Image(Var[104])
    + On) — the original does the same, so the scripts stay as they are: a
    data guard (`if (Local[2] != Var[102])`) would leave a stale icon, since
    14 objects pick their icon by state (wool, flask, tapestries, Hetchel…).
    Priced by stubbing each renderer with an `rts` in VICE: drawBox 31 ms,
    icon unbind/bind/blit 16 ms, script work ~29 ms per pass.  Now: box_bg
    computes the address and edge masks once per box and steps rows
    (31 -> 11 ms); the Image() catalog scan and load_entry's walk to entry
    n lost their per-entry `jsr` (load_entry is now (n-1)*8); copy_rows has
    separate copy/zero loops.  What is left is ~10 ms box, ~12 ms icon
    (720 bytes moved per pass) and ~29 ms of script work.
  - **Hover icon flash FIXED 2026-10-13 (play-test report; 8.4 -> 9.1 loops/s).**
    The per-pass erase + redraw ran on the visible bitmap and took longer
    than a frame, so the raster sometimes caught the empty box.
    `game/ui_verbimg.s` "Deferred erase": an Off on the image verb blitted
    last (`vi_clean`, nothing drawn since) records it instead of erasing;
    a background drawBox erases around its cells (`box_bg_sub`, HICODE); an
    On of the same slot, image and position just marks it drawn; any other
    draw (blit, erase, glyph, coloured box), a room load and the end of the
    VM tick (game.c `verbimg_flush`) pay the erase first.  The screen after
    every tick is what the immediate erase gave.  VICE: no blit at all
    during 4 s of steady hover; moving off erases once; selecting prints
    the name; deselecting and hovering again redraws without the stale
    name.  box_bg moved to HICODE to pay for it (Loom MAIN 70 B free,
    HITAIL 77 B).  MI1 binaries byte-identical.  Seen on the way, both
    builds alike: the Goodmold walk-in cutscene starts with the hover icon
    still drawn (SC_006 keeps hovering while it begins).
  - **5.6 cursor DONE 2026-10-13:** game.json `"cursor": {"charset": 0,
    "glyph": 1, "hotspot": [0, 0]}` (SC_1's SetCursorImg(1,1) /
    SetCursorHotspot(1,0,0); ScummVM redefineBuiltinCursorFromChar):
    tools/build/gen_game_limits.py renders the glyph into sprite 0
    (`GAME_CURSOR_SPRITE`, `GAME_CURSOR_HOTSPOT_X/Y`, used by
    gfx/scroll_cursor.s, move_clamp_cursor.s, game.c, pause_menu.c).  No key
    = SCUMM64's crosshair, byte-identical.  VICE: the arrow's tip hovers the
    grave.
  - **5.7 keyboard DONE, matrix scan VERIFIED 2026-10-13:** game.json
    `"key_input"` -> `GAME_KEY_INPUT`; handle_input calls the personality's
    `ui_poll_keys` while userput > 0 (ScummVM checkExecVerbs).  Loom's
    (pers/loom/ui_click.s, HICODE) scans q w e r t y u i / c d e f g a b
    SHIFT+C, RUN/STOP (= ESC 27), SHIFT+,/. (= < >), F1/F3 (= Loom's F6/F7
    music and speed toggles) and posts area 4, edge-triggered.  F5 stays
    SCUMM64's menu; Loom's F8 (restart) is unmapped.  Verified: a table hit
    reaches ui_send_scumm_input and SC_5 -> SC_10 -> SC_13 runs.  Matrix
    scan: xdotool XTEST keys DO reach VICE once its window has focus
    (`xdotool windowfocus --sync`; the earlier failure was synthetic
    XSendEvent events): every table key posts its Loom code (q w e r t y u
    i, c d f g a b, SHIFT+C 67, RUN/STOP 27, F1 320, F3 321, SHIFT+, 60,
    SHIFT+. 62), an unmapped key (z) posts nothing, and `<`/`>` change
    Var[165]/VAR_CHARINC through SC_5.  Fast back-to-back runs showed 4 of
    ~45 presses posting a different table key's code; a store watchpoint on
    the code bytes caught no foreign writer and the raw matrix showed no
    stuck key, so it is put down to the xdotool/monitor harness — worth one
    look on real hardware.
    Var[44]/[45] (VAR_MOUSE_X/Y, SC_5's staff formula) were already fed
    every pass in SCUMM pixels (game.c), not remapped for Loom.
  - **5.9 text details DONE 2026-10-13** (game.json `"text"`):
    colour bits 0x80/0x40 were already masked `& 0x0F` in all three paths
    (svc_glyph set_colour, ls.py labels, ACTOROPS TalkColor) and Pos was
    already sticky (glyph_print.LabelDefaults / ls.py label defaults).
    New: **no auto wrap** — `wrap_column: 40` moves the runtime's wrap
    (romcall_asm.s, MI1: first space past column 25) to 40, and the
    converter (`scumm2mi64.util.wrap_message`, from `add_message`) breaks
    only lines that do not fit 40 cells, at their last space: 41 of Loom's
    1640 lines (41-44 chars); every other line keeps the game's own `^`
    breaks (the 25-column rule re-wrapped 410 of them).  **Text speed** —
    `charinc_var: 37`: the dismiss timer is ScummVM's 60 + len *
    VAR_CHARINC jiffies (x0.84 to PAL frames, u8 cap 5.1 s); VICE: "(Text
    speed 3.)" at VAR_CHARINC 6 stays 2.58 s (old fixed timer 2.24 s).
    MI1 keeps both defaults (code binaries byte-identical; it also writes
    VAR_CHARINC, so the same key would give it SCUMM's timing — a separate
    decision, replays depend on message timing).
  - **Open:** cosmetic: two Goodmold lines once overprinted.

Mechanism (engine_findings.md §2): room 1 LS_211 builds verbs 1–53 from
room-1 objects 100–151 (8 note threads, 40 glow frames, staff 49, left end
50/51, practice box 53); verb 54 is the selected-object icon,
`Image(Var[104])`, set by each object's verb-57 script (99 distinct icon
objects across rooms). SC_5 is the input script: area 1 verb click, area 2
scene click (→ perpetual SC_6, which does hover, double-click and walking),
area 4 keys. SC_18/19/31/27/36 draw and animate.

| # | Item | Size | MAIN |
|---|---|---|---|
| 5.1 | **Image verbs (core):** per-slot type/image/w/h; `On` blits a cell blob into UI rows 18–24, `Off` restores background — executed immediately inside the VerbOps handler (glyph prints overlay in the same frame). Bank 17/18 next to `conv_vm_verbops_impl` (`src/vm/conv_vmops.c:202`). Verb table RAM ~440 B (MI1's is 215 B at $1460; a Loom cart reuses that arena, sized per game) | M | ~0 |
| 5.2 | **Build-time verb image binding:** ScummVM's `setVerbObject` copies an image only if the object is in the *current* room, so verbs 1–53 are bound once in room 1 and re-issues elsewhere are no-ops. Converter bakes verb→blob in ROM and asserts that runtime `Image(lit)` matches the baked binding (hard-fail otherwise). All distaff coordinates are multiples of 8 Loom px → cell-aligned at x_scale 0.5 | S–M | 0 |
| 5.3 | **Dynamic icon (verb 54):** icon objects converted per room into UI-area blobs in the room bundle (or a ROM side table keyed room+obj); `Image(var)` looks them up at runtime | M | small |
| 5.4 | **drawBox** rect fill in UI rows and view (only the full-screen-black form exists, `ls.py:5800-5821`; 87 uses) | S | ROM |
| 5.5 | **print(254) with variable position/colour and `getName`** (SCUMM64's `OP_PRINT_AT` handles literals only, `ls.py:2741-2800`) and Loom glyphs `\x10–\x17` + thread pieces at pixel-precise y (168–188). **Taste call** (§5 Q1): render Loom's font from `CH_000` vs bake thread art into the staff and recolour | M | ROM |
| 5.6 | **Glyph cursor:** bake glyph 1 of charset 0 into sprite 0 at build time, hotspot (0,0); visibility from the M3.1 counters | S | 0 |
| 5.7 | **`src/game/pers/loom/` personality:** verb hit test (ScummVM `findVerbAtPos`: highest ON slot whose rect contains the point, else 0), C64 keyboard → Loom codes (`qwertyui`, `cdefgabC`, ESC 27, `<`/`>` 60/62, F5–F8 = 319–322, space pause), area-2 scene post with no pre-walk, stubs for sentence/inventory per `ui_personality.h`. Completes roadmap Phase 4 step 4 | M | +400–600 B (paid from the ~1.5 KB the MI1 personality frees) |
| 5.8 | UI strip policy: do not clear rows 18–24 on room change for this personality — SC_14 (entry hook) and SC_2/SC_3 (cutscene hooks) drive visibility | S | ~0 |
| 5.9 | Text details: colour bits 0x80/0x40 masked to `&0x0F`; v3 has no auto word-wrap; sticky Pos default; `<`/`>` text speed via VAR_CHARINC | S | ~0 |

**Image-verb budget (5.1–5.3, 5.7 hit test), estimated 2026-10-02:**

| Resource | Cost | Notes |
|---|---|---|
| Effort | ~3–4 weeks | tooling 3–5 d (reuse the object-image cell converter; verb→blob and (room,obj)→icon tables; literal `Image()` asserted against the bake), engine ROM 4–6 d, table generalization 2–3 d (= M3.2), hit test 1–2 d, VICE integration ~1 wk |
| MAIN | ~0 B on MI1; ~70 B on a Loom cart (hit test) | Paid from the freed MI1 personality, or HICODE (main-loop only) |
| ROM code | ~350–450 B | Bank 17 is nearly full → own bank via the ROM-call trampoline, alongside the tables |
| Fixed RAM | Loom table 55 slots × 6 fields = 330 B (MI1: 215 B); TEXT field doubles as image id, one byte packs w/h | `$1539+` is live, so the table cannot grow in place: on a Loom cart it moves into RAM freed by MI1-only state (inventory, sentence). Generated address + `check_mem_collisions.py` |
| Cart | distaff ~540 cells × 10 B ≈ 5.4 KB raw (~3 KB deduped); icons ~25–30 KB raw (99 icons, sizes unmeasured) | ~2 banks; stored raw, no decompression buffer |
| Bundle RAM | 0 | Icons stay in ROM (bundle RAM prefix is capped at 2048 B) |
| CPU | glow swap (9-cell clear + 9-cell draw) ~4–5k cycles; full distaff draw ~35k cycles once per room entry | Negligible vs a VM tick |

Blit path: each image row is contiguous in bitmap, screen and colour RAM, so
the existing ROM→RAM copier can write straight from the image bank into the
bitmap (3 copies per row); fallback is a bank-local blitter. Verify the
copier's ABI first.

**Gate:** in VICE, in Loom's opening area: hover shows the object icon and
name, notes play (visually; audio comes in M8) by mouse and keyboard, the
first draft can be learned and cast, all three difficulty displays render.

### M6 — Actors · ~2–4 weeks

| # | Item | Size | Notes |
|---|---|---|---|
| 6.1 | Costume pipeline on normalized costumes (`render_costume.py` works unchanged); measure real sprite/frame budget (unknown until now — costume sizes were unmeasurable) | M | Feeds the cart estimate |
| 6.2 | **Crowded rooms via the existing curation pipeline.** Up to 10 actors in a room (room 26 LS_202), 7–8 in key scenes, mostly stationary (elders' council etc.): bitmap-plant the static ones, sprite only the movers, exactly as for MI1 (`actor_config.json`, animation catalog). Per-room curation work, not an engine feature | S–M | Curation |
| 6.3 | **Actor colour = build-time palette resolution.** OLD_BUNDLE costumes carry a 1-byte palette, so actor colour comes from `ActorOps Palette` (179 ops / 380 assignments). Measured: 75 ops sit with the `Costume()` setup, 95 more are literal-only, **9 use variables** (mostly the distaff note glow on the ego and actors 11/12, plus 2 helper scripts). Resolve each actor's palette statically (like position resolution) and bake per (costume, palette) variant in `render_costume.py`; cart cost = one variant set per distinct colouring. The 9 runtime sites: sprite-colour-register tweak or omit | M | Decision §5 Q3 (runtime glow only) |
| 6.4 | ~~NPC elevation~~ — **landed** (kitchen seagull). Verify Loom's 134 non-zero sites once the actor pipeline runs | — | Done |
| 6.5 | Actor classes on setClass: 0 (also clears ignore-boxes/clip in v3), 20–23 (418 sites currently "DROPPED — no storage bit") | M | |
| 6.6 | **Actor_v3 walking:** `findPathTowardsOld`, no locked-box check while walking, no scaling; walkActorToObject snaps target into a box. Compare walking feel against ScummVM | M | |
| 6.7 | Talk colours, talk animation on empty text (ScummVM `actor.cpp`) | S | |

**Gate:** the Loom island scenes with the elders play correctly with all
visible actors present (curated) and correctly coloured; walking matches ScummVM on 5 test
routes.

### M7 — Visual effects · ~2 weeks

| # | Item | Size |
|---|---|---|
| 7.1 | `lights`: 8 = room dark (actors in colour), 11 = normal, 12 = flashlight — 7×7 strips (56×56 px = 7 C64 cells at x_scale 0.5) centred on the **ego** with the Loom-v3 offset x+4, y−12 (`scumm.cpp:558`, `gfx.cpp:1862-1886`). 37 uses; room 30 toggles per click. **Plan: `docs/archive/plan_lights.md`** (2026-11-16; only room 30 stays dark/flashlit, 20 scripts). **DONE 2026-11-16**: Var[9] stores, dark modes, the flashlight window; room-30 recording `scenarios/loom/cart2-2.jsonl` continues `cart2-1.jsonl`. Room 65's actor silhouette is plan Phase 5 (with M6.3) | M |
| 7.2 | Room palette: bake the 2 live `RoomColor` sites into art (57/59 are CGA-only); `SetPalColor` flashes (49, 6 scripts) as border/$D021 flash or omit; Shake (16) | S–M |
| 7.3 | Transitions (oldRoomEffect / dissolve 128) | S |

### M8 — Audio · ~3–5 weeks (shares the Format B blocker with MI1)

| # | Item | Size |
|---|---|---|
| 8.1 | AD extraction is done by the normalizer (M1.4); register tracks in `data/loom-ega/sid/tracks.json` | S |
| 8.2 | **Loom timing:** Player_AD timer limit 473 (256 elsewhere), music ticks = byte3 × 2, event delta `max(1, VLQ>>2)` — ~2.16× faster per stored unit than MI1 (`player_ad.cpp:461-564`). Parameterize `generate_sid_tune.py:117-121`, `formatb.py:113`, `render_adlib_midi*.py` per game. Current fixed-tick model gives 0.88–2.58× duration errors | S — **DONE 2026-11-16**: `tools/audio/adlib_clock.py` (game.json `dialect.adlib_clock: "loom"`), used by `music_curation.load_ir`, so the formatb conversion, the curation tool and its AdLib reference share it. Within 1% of the step-exact reference player on all 19 tracks; MI1 sound data byte-identical. Loom opens almost every track with a tempo event, so most tracks were already within ~10%; SO_20 was 2.6× too slow, SO_19 1.4×, SO_32 1.2× |
| 8.3 | **Format B player fit** (driver has 541 B under $87FF) — same blocker as MI1; ~18 min of music is 22–35 KB in Format B vs ~160 KB in Format A, so Format B is mandatory for Loom | M (shared) |
| 8.4 | Distaff notes SO_1–8 (1-channel, 33 B each) and SFX 9–12 via the SFX path; music scripts 37/39/40 rely on `isSoundRunning` polling — make it truthful for SID playback | S |
| 8.5 | F6 music/SFX toggle (`Var[162]`); per-cart track subset; `MAX_SLOTS` | S–M |
| 8.6 | SID arrangement by ear (a matter of taste; algorithmic first) | L/content |

### M9 — Game patches (`data/loom-ega/patches.json`) · ~1 week

| # | Item |
|---|---|
| 9.1 | **Copy protection** (room 69): redirect `startScript(201)` → 205 in the three OCs (byte patch `0A C9 FF` → `0A CD FF`), as ScummVM does (`script_v5.cpp:2957-2962`). Keep room 69: it is also the difficulty picker (Var[123]) |
| 9.2 | ScummVM Loom-v3 workarounds: room 32 stairs (`script_v5.cpp:1094`), room 38 obj 623→609 (`:1234`), room 29→68 close-up (`:1832`), skip script 207 while 98 runs (`:2910`), room 23 shepherd line (`:2941`), Hetchel's two heads (`:3826`), fire animation speed (`script.cpp:914`) |
| 9.3 | **Save/load:** keep SCUMM64's F5 menu; patch SC_5's key-319 branch to the SCUMM64 mailbox (placed by the M2.5 allocator, not 62/63); room 70 save screen unused; drafts are plain globals so they persist via SAVE_VECTOR. Demo-mode branch (SC_43) unreachable after 9.1 |
| 9.4 | Boot values (Appendix B.4): VAR_VIDEOMODE 13 (EGA), VAR_SOUNDCARD 3 (AdLib; not 4 = MT-32), Var[39]=80, VAR_CHARINC 4 |

**M9 status (2026-10-14).**
- **Source patches (new, generic):** `patches.json` `"source_patches"` patch
  the game's ORIGINAL SCUMM bytes as the converters and scanners read them
  (`tools/lib/source_patches.py` `dmp_bytes`, used by ls.py / oc.py /
  script_scan.py / scumm_reader.py): same-length find/replace with an
  asserted count, or a whole-file replacement guarded by the expected
  original.  The unpacked tree is never modified; `tools/build/regenerate_scripts.sh`
  fails first if a pattern selects nothing.  MI1 has none: its regenerated
  scripts are identical (87 files).
- **9.1 DONE:** the three difficulty objects (876-878) call 205 instead of
  201 (`0ac9ff` -> `0acdff`).  VICE, scratch viewer with room 69: clicking
  PRACTICE sets Bit[3435] (difficulty chosen), the screen clears, no code
  wheel.
- **9.2 partly:** ScummVM bug #13367 ported (room 38: the open cell door 623
  gets the wall 609's handler, which tests Bit[3459] before walking out —
  the talkie's fix; a whole-file replacement of 623's OC).  Deferred, each
  a ScummVM *enhancement* rather than a script bug: room 32 stairs (depends
  on how drawObject state meets overlapping images; verify in that room
  first), room 29 -> 68 Rusty close-up and skipping script 207 while 98
  runs (visual), the room 23 shepherd line (restored content), Hetchel's two
  heads (M6 talk frames), intro fire timing (script 44, timing).
- **9.3 DONE (as SCUMM64's F5 menu, decision Q4):** Loom's own save key (319) is
  never posted (`ui_poll_keys` leaves F5 to SCUMM64), so room 70 / SC_4 are
  unreachable and `saveload_req_var` stays 0.  A menu load used to come
  back without the distaff's note letters and thread pieces: Loom's save
  screen leaves Var[100] (distaff drawn) at 0, so SC_14 redraws it on
  re-entry; a menu load restored 2 and SC_14 skipped.  `game.json`
  `"menu_load".zero_vars` (`GAME_MENU_LOAD_FIXUP`, pause_menu.c) zeroes
  it, as ScummVM's post-load pass through room 70 does.  VICE (`-joydev2 1`
  + keypad fire, F5 by xdotool): save with the grave selected, deselect,
  load -> room, ego, globals and the full distaff come back; the selection
  is cleared by the exit hook SC_15, as after the original's room-70 pass.
- **9.4 DONE:** `boot_vars` are seeded by `GAME_BOOT_VAR_SEED`; VICE reads
  Var[39] 80, Var[40] 1400, VAR_SOUNDCARD 3, VAR_VIDEOMODE 13.
  VAR_CHARINC needs no seed (SC_1 sets 5).
- **Found on the way:** `box_bg` wrapped its byte index on boxes
  wider than 32 cells, so a full-width box never erased cells 32-39: fixed.
  And a message's background restore is a snapshot taken when the message
  appeared, so anything drawn under it meanwhile is undone on dismissal
  (room 69 with the debug distaff: LS_205's box erased it, the "Select a
  Proficiency Level" restore painted it back).  Not a real-game case there.
  **OPEN since text position stage 1:** Loom's
  messages now land where the script puts them, so one low on screen saves
  rows that overlap the distaff strip, and its restore can undo a distaff
  draw made while it was up.  Fix (MAIN, unpriced): clip the `bmptext_save`
  window to the message's real rows, and have a draw over saved rows update
  the snapshot (or drop the restore for those rows).

### M10 — Carts, seam, playthrough · ~3–4 weeks

| # | Item | Size |
|---|---|---|
| 10.1 | Cart estimate refresh once M6.1 measures costumes (now: ~1.05–1.15 MB room data → 2 carts) | S |
| 10.2 | **Cart seam:** Loom has no MI1-style part breaks. Candidates: after leaving Loom Island; at the Crystalgard/Forge transition. Pick by room-graph cut with the fewest cross-cart references (reuse MI1's seam machinery and `check_seam_save.py`) | M |
| 10.3 | Save compatibility: `SAVE_MAP_HASH` per game; actor `_room` and the draft block in SAVE_VECTOR | S |
| 10.4 | Full playthrough at all three difficulties; regression harness (`replay_record.py`/`replay_play.py`) with Loom routes | M–L |
| 10.5 | Real-hardware boot (`normalize_crt.py` is automatic) | S |

**M10 status (2026-10-14).**
- **10.1 one cart is out:** an all-rooms probe cart overflows before costumes
  or music.  Wide rooms are stored raw per column (1496 columns, ~33 banks)
  and each masked single room takes a ROML slot of its own (its mask is welded
  $1400 after its view).  Found on the way: `convert_room.py` writes a
  z-plane for every Loom room, and 23 of them are empty; `build_room.py` now
  emits no mask for an empty one, so those rooms pack into ROMH holes like
  MI1's maskless rooms (MI1 has none: unchanged).
- **10.2 seam = the dragon (SC_70).**  `tools/convert/room_graph.py` (new) builds the
  room graph from the original bytecode with the endgame flag Bit[3451]
  evaluated per phase (without it, the endgame's exits back to the Island,
  Crystalgard and the Forge make everything reachable from everywhere):
  `--seam 70 --phase-bit 3451 --phase1-scripts 104 --check cart1 cart2`.
  The dragon is the one-way break with the best balance: nothing after it
  leads back to the Island, Crystalgard or the forest before the endgame.
  The tool's first-hop endgame leaks were reviewed by hand: room 7 (the
  endgame path 50 -> 7 -> 9 -> 8), 11 / 14 / 18 / 20 / 2 / 23 (cutscene
  views: SC_89, SC_104, SC_99, the ending montage SC_106), and room 8's
  council scene SC_46, which marks its own trigger (obj 255) untouchable after
  the opening.  SC_104 (casting the unmaking draft on the Loom) counts as
  endgame-only: the player learns that draft there.
  - `game.json` carts: **cart1** (34 rooms, default blob, Loom's own SC_1:
    difficulty room, intro, Island, Crystalgard, forest) and **cart2**
    (49 rooms, `global_scripts_cart2boot`: dragon, cave, Forge, castle,
    endgame + its revisits, room 1 for the verb binding).  Free: cart 1
    ~348 KB, cart 2 ~189 KB, before M6 costumes and M8 music.
  - `patches.json` `global_script_appends`: cart 1 plays SC_70's meadow
    part, ends its cutscene, saves slot 0, verifies, halts on "Insert
    cartridge two" (MI1's SC_128 seam, `unless: cart2_boot`).  Cart 2's
    SC_1 runs its init, visits room 1 (LS_211 binds the distaff verbs, which
    are not saved and rebind only while Bit[3424] is clear), loads slot 0
    state-only, zeroes Var[100] (distaff redraw), parks the ego in room 0
    (followCamera would chase him to room 24), and starts SC_70, which on
    that blob re-opens the cutscene and resumes at its own load_room(27).
    So room 24 stays on cart 1.  Two generic executor additions in
    `build_global_scripts.py`: an `unless` gate, and a `{"to_hex": H}` jump
    target (the one occurrence of a byte pattern, asserted unique).
  - Save mailbox enabled: `limits.saveload_req_var` / `res_var` = Var[243] /
    Var[244] (free per `check_global_space.py --propose`); +34 B MAIN
    (Loom MAIN free 70 -> 36 B).
  - **VICE-verified:** `cart1.crt` boots Loom's real SC_1 through the
    difficulty room and the full intro (1 -> LOOM title -> 2 -> 53 -> 2) into
    play.  A scratch cart whose SC_1 stub starts SC_70 in room 24: the meadow
    plays, the save lands on the disk (`mi64.sav0`), the halt text shows.
    `cart2.crt` on that disk: room 1, prompt, load, the flight (27), the cave
    (28) with the distaff and its learned notes, hover live.  Not verified:
    walking in the cave (one click did not move Bobbin; untested further).
- **10.2b seam moved to the cave (SC_72), 2026-12-11.**  Cart 2 ran out of
  space, so rooms 27 (the flight), 28 (the lair) and 79 (the dragon
  close-up) moved to cart 1.  Cart 1 now plays SC_70 in
  full and halts at SC_72, Bobbin climbing into the hole once the dragon has
  gone, before its branch to room 65 or 30.  Cart 2's boot starts SC_72,
  which re-opens the cutscene with argument 1 and jumps to that branch; its
  tail ends the cutscene with 1, so SC_3 draws the distaff.  With 0, SC_2's
  Bit[3438] keeps the entry hook SC_14 from drawing it and Bobbin had none.
  Objects 507 (room 30) and 827 (room 65), the only ways back (SC_77), are
  cut by source patches.  `room_graph.py --seam 72 --phase-bit 3451
  --phase1-scripts 104 --check cart1 cart2`: OK.  Free after the move: cart 1
  11.8 KB (with `pool_exclude` 103/104/112/121/130/156/158/172, 22.5 KB of
  costumes only cart 2 dresses), cart 2 ~81 KB.  Headless-verified: the seam
  save in room 28, cart 2 loading it into room 65 with the distaff.  Replay
  chains re-cut 2026-12-17: `cart2-1.jsonl` events 0-50 became cart 1's
  `cart1-flight.jsonl` (flight, lair, hole; it writes the seam save,
  `cart2-seam-sc72.d64`), and cart 2's chain starts at `cart2-2_to35.jsonl`.
  Cart 1 to the hole and cart 2 to the credits (615/615) pass; the commands
  are in `docs/debugging.md` "Loom chains".
- **10.3:** nothing new needed.  SAVE_MAP_HASH is computed per game (and per
  cart id-space) by `gen_game_limits.py`, actor rooms are in the save since
  v6, and Loom's drafts are plain globals.
- **10.4 / 10.5 open:** a playthrough needs M6 (actors) and M8 (audio); real
  hardware is untested (`normalize_crt.py` runs automatically).  The halt
  and prompt texts sat on the view's top rows, like all Loom text before
  text position stage 1.

---

## 4. Dependency graph & schedule

```
M0 (now) ──► M2 dialect ──────────────┐
M1 extraction ─► M2                   ├─► M4 rooms + viewer cart ─► M5 UI ─► M6 actors ─► M10
              └► M3 engine core ──────┘                     └──► M7 effects
                                       M8 audio (needs Format B; parallel from M4)
                                       M9 patches (from M4; save hook after M5)
```

| Milestone | Est. | Cumulative |
|---|---|---|
| M0 shared fixes | 1–1.5 wk | (can run now) |
| M1 extraction | 1.5–2 wk | 2 wk |
| M2 dialect ∥ M3 engine core | 3–4 wk | 6 wk |
| M4 rooms + viewer cart | 3–4 wk | ~9 wk (first room on screen ~5–7 wk if M4.5 is pulled forward with shims) |
| M5 UI | 4–6 wk | ~15 wk |
| M6 actors | 2–4 wk | ~18 wk |
| M7 effects ∥ M9 patches | 2–3 wk | ~20 wk |
| M8 audio (parallel; gated on Format B) | 3–5 wk | — |
| M10 carts + playthrough | 3–4 wk | ~24 wk |

**Shortcut to an early demo:** M1 → M2.1–2.6 → M3.1/3.2 → M4.5 with the
prototype shims gives a booting room in ~5–7 weeks, before the full dialect
census is clean.

---

## 5. Decisions

| # | Question | Recommendation |
|---|---|---|
| Q1 | Distaff look: Loom's own font glyphs at pixel y, or converted staff art with colour-only updates? | Render from `CH_000` first (faithful, cheap to try); fall back to baked art if colour-cell clashes look bad |
| Q2 | Crowded scenes (up to 10 actors): curation choices per room | Same rules as MI1 — bitmap-plant static actors, sprite the movers |
| Q3 | The 9 runtime actor-colour sites (distaff note glow): sprite colour-register tweak or omit? | Register tweak for the ego's glow; omit the rest unless missed |
| Q4 | Save/load: SCUMM64's F5 menu instead of Loom's room-70 typed-name screen? | Yes |
| Q5 | Copy protection: patch out, keep room 69 as difficulty picker? | Yes |
| Q6 | Support all three difficulty levels? | Yes — Practice needs only verb 53 + glyph strip, already in M5 |
| Q7 | Music: drop rarely heard stingers 13–23 to save space? Accept 50 Hz vs 60 Hz `delay()` (~20% slower)? | Keep stingers (they're small); accept the slowdown, revisit if a scene drags |
| Q8 | Cart seam location | Decide in M10 from the room-graph cut |
| Q9 | Image verbs + drawBox in engine core now (reusable for Loom CD/Indy3/Zak) or inside the personality? | Core (principle 4) |
| Q10 | Room name list source for `roomnames.json` | Community/ScummVM names, hand-checked |

---

## 6. Risk register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Format B player never fits the driver region | Medium | No full score (both games) | Shared with MI1; fallback: Format A for a subset + stingers |
| Global-space allocator changes MI1 output | Medium | MI1 regressions | Byte-identical MI1 gate; allocator reproduces MI1's current placement as its first test |
| IR tier turns out load-bearing in many tools | Medium | M–L extra | Scope in M2.12 before committing to either option |
| Same-length/wrong-meaning opcodes (like `lights`) hide in the v3 table | Low–Medium | Silent misbehaviour | M0.8 parity test + name-by-name table review against ScummVM |
| Baked actor colourings look wrong under C64 colour limits, or variants cost more cart than expected | Medium | Taste / cart | Review by eye early in M6; per-costume overrides in data; count distinct (costume, palette) pairs first |
| MAIN budget exceeded by core additions before the Loom personality frees space | Medium | Blocks MI1 builds | Everything bitmap-touching in Bank 17/18; core additions ≤ ~50 B MAIN; HICODE for cold code |
| `chainScript`/freeze semantics differ subtly → starved input loop | Medium | UI dead | M3.5 verification; `make SLOTPROF=1` + `verify` harness |
| Stale index entries mislead conversion | Low | Wrong assets | Validation in M1.1; scummrp cross-check |

---

## Appendix A — Format conversion spec (v3old → MI1 `.dmp` shape)

### A.1 Index `00.LFL` (`resource_v3.cpp:32-96`)
`u16 0x0100`; `u16 nObj` (1000) then nObj × {`u24 class`, `u8 owner(lo)/state(hi)`};
then directories rooms(100), costumes(200), scripts(200), sounds(80), each
`u8 n`, n room bytes, n × `u16 offset`. No room names. Stale entries include
costume 21 (room 3 offset past EOF), script 116 (inside script 114),
costume 172 (garbage; scummrp mislabels 53:38130, which the index says is
CO_7). Validate every entry.

### A.2 Room (`room.cpp:655-880`)
`+04 u16 width`, `+06 u16 height` (144), `+0A u16 image offset`,
`+0C u16 zplane offset` (= image + smapLen), `+0E 3×u16` unused,
`+14 u8 nObj`, `+15 u16 boxes offset`, `+17 u8 nSoundPreload`,
`+18 u8 nScriptPreload`, `+19 u16 EX offset`, `+1B u16 EN offset`,
`+1D nObj×u16 OBIM offsets, nObj×u16 OBCD offsets`, preload lists, then local
scripts `{u8 id≥200, u16 offset}` 0-terminated. Payload order: boxes, image,
zplane, OBIMs, OBCDs, EX, EN, LS.

### A.3 Graphics
- SMAP: `u16 smapLen; u16 stripOff[w/8]` + EGA strips — identical to MI1.
- Z-plane: v3 `u16 offs[nStrips]` relative to plane start, no size word
  (`gfx.cpp:2607`) → prepend `len+2`, +2 to non-zero offsets; RLE identical.
- OBIM: bare SMAP + v3 zplane; shared offsets resolved by width match.

### A.4 Walkboxes (`boxes.h:29-33`)
18-byte record (8×int16, mask, flags) → append `ff 00` (scale). Matrix
`{from,to,dest}` + 0xFF terminators, identical; extends to the image offset.

### A.5 OBCD (`object.cpp:1028-1070`)
v3: id +4, unk +6, x/8 +7, y/8|parentflag +8, w/8 +9, parent +10,
walk_x +11, walk_y +13, height&0xF8|dir +15, name off +16, verbs +17.
v4 = all +2. Insert 2 bytes, add 2 to name/verb offsets.

### A.6 Costumes (`costume.cpp:708-1115`)
v3: numAnim res[4], format res[5], palette 1 byte res[6] (that index draws
with pal[0]), animCmds off res[7], limb tables res[9], anim offsets res[41];
limb entries u8 (0xFF stop); cel origin −72/−100. Rebuild: re-encode anim
defs as u16, copy animCmds/limbs/pictures, shift offsets, subtract 72/100
from rel_x/rel_y, identity palette with the v3 colour byte → 0.

### A.7 Sounds (`sound.cpp:2060-2200`)
`wa = f[o : o+u16(o)]`, `ad = f[o+len(wa) : …+u16(o+len(wa))]` (guarded).
Both halves get 6-byte headers. Loom/Indy3 AD goes raw to Player_AD.
MT-32 variants (ids 43–61 in rooms 82/83, data byte 2 = 0xA0) skipped.

### A.8 Charset (`resource_v3.cpp:101-120`)
`99.LFL` plain: `u16 size`, byte4 nChars (0x80), byte5 height (8), 128-byte
width table, 1-bit 8×8 glyphs.

## Appendix B — Dialect tables

### B.1 Opcode slots (`script_v3.cpp:29-40`)

| Slot | v4 | v3 | Loom uses |
|---|---|---|---|
| 0x30/0xB0 | matrixOps | setBoxFlags(box var-or-byte, val byte) | 138 |
| 0x3B/0xBB | — | waitForActor (no-op in Loom) | 0 |
| 0x4C | — | waitForSentence | 0 |

### B.2 Shared-handler deltas (`script_v5.cpp`)
roomOps two words before sub-op (`:2350-2405`); print sub-op 6 one word
(`:3524`); actorOps scale 2 args (`:604`, unused); cursorCommand 14 two
bytes (`:910`, unused); cursorCommand no Var[52]/[53] mirror (`:934`);
setClass(actor,0) clears flags (`:681`); walkActorToObject box snap
(`:3383`); verbOps New hicolor 14 (`:3214`); resourceRoutines room >0x7F
mapper (`:2248`); bit vars alias (`script.cpp:764-790, 943-958`); `FF 07`
variable (`string.cpp:1947`); override rules (`script.cpp:1023, 1852`);
input click code 0 (`verbs.cpp:666`).

### B.3 Reader bugs found (repo `tools/convert/re/scumm_disasm.py`)
`0x70` lights (`:2447`), saveLoadVars (`:2019`), print 3/8 (`:2703`,
`:2709`), cursorCommand 10–13 (`:2082-2098`), getName escape (`:1468`).
All are M0.

### B.4 Boot values (`vars.cpp:783-799, 899`)
VAR_VIDEOMODE 13, VAR_SOUNDCARD 3, Var[39] 80, VAR_CHARINC 4 (SC_1 sets 5),
heap 1400. Loom sets VAR_VERB_SCRIPT 5, cutscene hooks 2/3, entry/exit hooks
14/15, VAR_CUTSCENEEXIT_KEY 27, VAR_PAUSE_KEY 32.

## Appendix C — Global-space collisions (Loom native use vs MI1-tuned SCUMM64 reservations)

| SCUMM64 reservation | Slots | Loom uses |
|---|---|---|
| Cursor/userput (engine) | 52, 53 | inside drafts 50–81 |
| Save/load mailbox | 62, 63 | inside drafts |
| High-local pool | 64–71, 91, 98, 99 | all 11 |
| Prep overlay | 73, 74 | both |
| Arg staging | 20–24 | 20, 21, 24 |
| Bit-pack window | 140–175 | 142–174 (arrays at 142, 152) |
| Engine slots (2026-10-05: 193, 194, 205 + mouse mirror 72/112) | 198, 199, 205 (old) | 198, 199, 205; **112 (26 refs)** |
| MI1 personality writers | 107–110, 134+ | native (only matters if compiled in) |
| `_global_remap` targets / sources | — | 26 / 19 collide |

Free for allocation: 76 slots; one contiguous run 222–255.

## Appendix D — Prototype inventory (`tools/v3_proto/`, since removed)

| File | What |
|---|---|
| `unpack_v3_proto.py`, `v3index.py` | Normalizer prototype: raw LFLs → MI1-shaped tree in ~2.5 s (basis for M1.1) |
| `v3reader.py` | v3 overlay for the repo reader (basis for M2.1/2.2) |
| `xcheck3.py` | descumm offset-parity checker (basis for M0.8) |
| `mkfake.py`, `run3.py`, `blobs3.py`, `vars3.py`, `raw_v4.py` | Converter end-to-end shims and analysis helpers |
| `hist_diff.txt` | Opcode/sub-op histogram: Loom EGA vs MI1 vs Loom CD |
| `toolchain_inventory.md` | Every reader of `unpacked/`, file:line |
| `engine_findings.md` | Full engine/UI/audio/limits research with ScummVM evidence |
| `loom_cd_vga_decoder.py` | VGA strip decoder from the Loom CD audit (not needed for EGA) |

Prototypes referenced scratch paths; they were reference implementations,
not drop-in tools, and are no longer in the tree: their work lives on in
`tools/unpack/unpack_v3.py`, the reader's v3 dialect and `check_reader_parity.py`.

## Appendix E — Bobbin without the distaff (2026-11-27)

Loom's SC_017 dresses the ego from Bit[3425] (Bobbin holds the distaff):
costume 1 with Init/Walk/Stand/TalkAnimNr 1/2/3/4,5, or the same costume with
8/9/10/14,15 while he has no distaff (from the start until room 9's
OC_0271 pickup, and again whenever a script clears the bit).  SCUMM64 bakes a
costume's standard chores, skips those actorOps, and the v3 converter drops
the variable `Costume(Local[1])` (warning census actor_ops_var_other), so he
carried the distaff from the first room.

- **Costume 171** (patches.json `costume_variants`): costume 1 with chores
  1-5 pointing at its 8/9/10/14/15 anims.  tools/lib/game_paths.py
  `costume_files()` writes it to data/loom-ega/costume_variants/ (untracked)
  on first use; every costume lookup goes through it.  Pooled for the ego
  (actor_overrides ego.pool_costumes), with the ego's ink (animation_overrides
  co171.sprite spr 10: an auto-picked ink would differ).
- **SC_017** (source patch, whole file): for plain Bobbin (`Local[1] == 1`) a
  literal `ActorOps(1,[Costume(171)])` without the distaff (and Local[1] =
  171 for Var[125]), else `ActorOps(1,[Costume(1)])`.
- Not handled: SC_096 (room 45) puts him back in costume 1 directly; whether
  he has the distaff there was not checked.
