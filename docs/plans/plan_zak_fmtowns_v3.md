# Plan — Zak McKracken and the Alien Mindbenders, FM-Towns (SCUMM v3) as SCUMM64's fifth game

Status: **playable on three hub carts (`sanfran`, `world`, `mars`; `viewer`
is a dev cart).** Done: M0-M5, M7 (travel and Give), M8 (the CD-status
stub), and M9 (packing and seams); M6 was superseded by full-size characters
(`tall_sprites`). Open: a recorded playthrough to the credits, lights and the
mouse flashlight, the SFX table (all carts are `audio:false`), verifying the
dolphin/bird ego, the warning-allowlist trace, and a recheck of the wet-suit
sprite. Decisions in §5.
This plan follows the
shape of `plan_indy3_ega_v3.md` and `plan_loom_ega_v3.md`. It reuses what MI2
added since then: globals above 255, 256-colour sources, pseudo-rooms, a
variable viewport, and the generic text-verb personality.

Input: your own FM-Towns files (`00.LFL`, `01..59.LFL`, `98/99.LFL`,
`Track*.fla`). ScummVM detection: `GID_ZAK`, version 3,
`GF_OLD256 | GF_AUDIOTRACKS`, built as **`ScummEngine_v3`, not `v3old`**
(`metaengine.cpp:464`).

---

## 0. Executive summary

Zak sits between the games SCUMM64 already runs:

- **Script dialect:** Loom's v3. `descumm -3 -z` decompiles every global
  script, local script and object script cleanly. Unlike Indy3, Zak has no
  per-game operand quirks.
- **Container:** the v4-style small-header LFL, the same block framing as
  MI1 EGA, but **not XOR-encrypted** and with no LE/LF wrapper. `unpack_v3.py`
  (v3old) does not fit; a variant of `unpack_v4.py` does.
- **Graphics:** 256-colour, like MI2, but through the **FM-Towns strip
  codecs** (`unkDecode8..11`, codec ids 1/2/3/4/7). MI2's v5 codecs do not
  cover them. Costumes are the classic 0x58 format with 16 palette indices,
  so MI2's 256-colour costume path should fit.
- **Screen:** 320×240 Towns. The room view is 128 px at y=16 (`SetScreen(16,144)`),
  the same shape as Indy3. The UI below it runs to y=208, so it needs
  ScummVM's 200-line trim: the inventory drops from 10 slots to 6 and verb
  116 moves up 18 px.

**The one new engine feature is switching between the four kids.**
Everything else either exists already or is a converter/data
job. The switch, however, is **large**, not a patch, because SCUMM64's "ego" is a
built-in object welded to actor 1 (§2).

**Audio is the other real decision.** Zak FM-Towns has no sequenced music: 22
music resources are CD-audio track references, 98 are Towns PCM sound
effects, and 1 is a Euphony track. None of it maps onto the SID players.
Vanilla is silent (or effects only). Music would be a recipe: hand-made SID
arrangements (§5, Q1).

**Estimate:** about 3–4 focused months to an end-to-end vanilla
playthrough. The kid switch is 3–5 weeks of that. The cart split is settled
(three carts, built 2026-11-24), and the seams between them are built.

---

## 1. Ground truth (measured 2026-11-23 on the FM-Towns files)

### 1.1 Shape

| Item | Count / size |
|---|---|
| Rooms | 58 real rooms + **88 pseudo-room ids ≥ 128** mapped onto 20 real rooms (20 PseudoRoom ops in SC_002) |
| Room heights | 128 px (one room 136); widths 320–960 |
| Backgrounds / object images | 2.32 MB / 642 KB (8-bit source) |
| Global scripts | 169, 63.9 KB; `47.LFL` holds 128 of them and no room |
| Local scripts | 320, 38.2 KB; entry/exit scripts 12.5 / 2.8 KB |
| Objects | 770 (OC blocks 44.1 KB including names); 1000 directory slots |
| Costumes | 40, 94 KB, all format 0x58 |
| Sounds | 121: 98 Towns PCM (≈1.03 MB), 22 CD-track refs, 1 Euphony |
| Charsets | `98.LFL`, `99.LFL` (v3 font, u16 size prefix) |

For comparison, Loom EGA has 72 art rooms on 2 carts, and MI1 has 3 carts.

### 1.2 Format deltas the converter meets

- **Container:** 6-byte block header (u32 size + 2-char tag). `00.LFL` holds
  the 0R/0S/0N/0C/0O directories (room byte + u32 offset). Each `NN.LFL` is
  an RO block followed by top-level SC/SO/CO blocks.
- **BM:** u32 z-plane offset, then u32 strip offsets. Codec 7 covers 3325
  of the 4010 strips (`gfx.cpp:4250–4330`; RAW256 is `drawStripRaw`,
  `gfx.cpp:4231`). Object images (OI) use the same codecs.
- **Palette:** a per-room PA block (u16 count = 256, then 768 RGB bytes). The
  existing 256-colour → C64 reduction (MI2, `bg_curation.json` knobs) applies.
- **Boxes:** 18-byte v3 boxes plus the matrix, the same as Loom.
- **Costumes:** `ClassicCostumeLoader`; under OLD256, limb codes ≥ 0x79 are
  skipped (`costume.cpp:907`).

### 1.3 The interface (all script-driven)

- **Verb script:** SC_011 (`VAR_VERB_SCRIPT = 11`, set by SC_007). Verbs 30–41
  are instant sentences, and a click walks `walkActorTo(VAR_EGO, VIRT_MOUSE)`
  from SC_011 itself. "What is" (verb 13) is a hover loop in SC_011 calling
  SC_022.
- **Sentence script:** SC_015.
- **Inventory script:** SC_020. It reads
  `getInventoryCount(VAR_EGO)` / `findInventory(VAR_EGO,n)` into
  `Var[102..111]` and shows them as verbs 101–110, with arrows 115/116.
- **Layout:** the sentence line (verb 100) is at y=144; three verb rows at
  y=152/160/168, columns x=0/48/104/176/256; the inventory is 2×5 at y=176–208.

This is the Indy3 model: the generic text-verb personality
plus saveVerbs/restoreVerbs. It should run the interface with
data changes only.

### 1.4 How a kid switch works in the scripts

Re-checked 2026-11-24 against full descumm dumps. To regenerate them:
- scripts: `descumm -3 -z <file.dmp>` on the files in
  `data/zak-towns/unpacked/**` as they are. descumm reads the small header
  itself; stripping it and passing `-u` misaligns the dump;
- object handlers: `descumm -3 -z -o <OC.dmp>`.

- **Actors.** The playable ones are 1 Zak, 2 Annie, 3 Melissa and 4 Leslie,
  plus 5 (the dolphin, "Swim to", SC_116) and 6 (the bird, "Fly to",
  SC_119/SC_097); verb 31 "To Zak" returns. Melissa and Leslie start on
  Mars (`putActorInRoom(3/4, 26)`).
- **`VAR_EGO` writes: 65, in about 31 scripts** (not 14). By value:
  - 1 ×14, 2 ×2, 5 ×1, 6 ×2;
  - **non-playable actors** 7 ×14, 8 ×3, 9 ×2, 12 ×1;
  - the rest restore a saved value (`Local[n]`, `Var[301]`, `Var[280]`,
    `Var[172]`, `getObjectOwner(57)`).

  The NPC writes are cutscene devices. An NPC becomes the "ego" so that
  `printEgo` speaks as it, then the script restores the kid:
  - the Caponians, actor 7: SC_062/063/066/067/068/070/078/080/082/098/100;
  - the stewardess, actor 9: room 11 LS_201/202;
  - the Katmandu fire, actor 8: SC_148/152/153.

  About 530 further reads.
- **`actorFollowCamera`: 70 uses.** 45 are `(VAR_EGO)` and 25 name an actor:
  1 ×4, 2 ×2, 7 ×8, 8 ×1, 9 ×1, 10 ×4, 12 ×1, plus `Var[301]`/`Var[280]`/
  `Local[0]`. **21 of them follow a non-playable actor while no kid is in
  the room** (SC_060/062/063/066/067/070/079/080/082/098/125/148/152/158/159,
  room 11). The scripts then return with `actorFollowCamera(VAR_EGO)` or a
  literal kid.
- **Ego-relative ops run on the NPC during those cutscenes.** For example
  SC_153 does `putActorInRoom(VAR_EGO, 18)` while `VAR_EGO = 8`.
- **Verb 36 "Switch"** (SC_015 `Local[0] == 36`): `freezeScripts(127)`,
  then `startScript(23,[3])`. SC_023 mode 3 saves verbs 1-19/101-116 and
  draws verbs 37-40 with the kid names. A kid's name shows while its bit is
  **0**: `Var[144 Bit 15]` (Zak), `Var[145 Bit 0..2]` (Annie, Melissa,
  Leslie). SC_024 turns verb 36 on when `Var[152 Bit 4]` and `Var[250]` are
  set.
  - `Var[152 Bit 4] = 1` is set once, in SC_073: Annie arrives at the San
    Francisco bus stop. That is started from room 5's object 169 "drop
    slot".
  - `Var[250]` is toggled per room: off in rooms where switching is not
    allowed.
- **Choosing a kid** (verbs 37-40, SC_015 `0x0087-0x01F7`):
  1. `Local[5] = verb - 36`.
  2. `startScript(28,[3])`, `startScript(24)`, then the sentence line
     (verb 100) off.
  3. If the new kid differs and the old ego is not in the current room:
     stop the music (`Var[305]`, `startMusic(254)` status).
  4. If `Var[308+Var[1]] != Var[308+Local[5]]`, `startScript(38,[region])`.
     `Var[308+kid]` is **each kid's region**. SC_038 only preloads
     resources, so a port can skip it, but the region is the natural cart
     signal (R1).
  5. `startScript(23,[2])` restores the verbs.
  6. Buy/Sell (verbs 15/16) are turned off when leaving room 7.
  7. **`VAR_EGO = Local[5]`.**
  8. The verbs 1-14 enable loop: per-kid disable bits exist only for Zak
     (`Var[147 Bit 9+n]`) and Annie (`Var[148 Bit 7+n]`).
  9. `Var[120] = 3` (Walk to), SC_018/019 rebuild the sentence,
     `freezeScripts(0)`.
  10. **`actorFollowCamera(VAR_EGO)`.**
- **No `loadRoomWithEgo` or `putActorInRoom` is involved in the switch.**
  The room change is inside `actorFollowCamera`. ScummVM's
  `setCameraFollows` (`camera.cpp:62-86`):
  1. if the actor is in another room, `startScene(actor's room)` (the exit
     and entry scripts run);
  2. the camera goes to the actor's x;
  3. every actor in the room is marked for redraw;
  4. **`runInventoryScriptEx(0)`**, which redraws SC_020's inventory for
     the new ego.

  `VAR_EGO` itself is a plain variable in ScummVM. Writing it moves
  nothing.
- **Off-screen kids keep their room and x/y and are not simulated.** Global
  scripts poll their rooms: `getActorRoom` appears in 70 scripts, including
  `getActorRoom(1)` 39 times, `(2)` 16 and `(VAR_EGO)` 12. Cutscenes can
  move several kids (SC_122 walks actors 3 and 4).
- **Inventory is per actor (owner = actor id).** Give between kids
  (SC_015, verb 11, `Local[2] <= 12`) is `walkActorToActor`, then
  `startObject(obj, 11, [actor])`, then `setOwnerOf`. SC_062 parks the
  artifacts on owner 7. Owner 15 = in the room.

### 1.5 Zak-only engine behaviour (ScummVM `GID_ZAK`, Towns)

| Where | What | For the port |
|---|---|---|
| `script.cpp:772` | Copy protection: `Var[151 bit 8]` reads 0 | Source patch on SC_009 (Loom M9 precedent) |
| `script_v5.cpp:2770` | `startMusic` is a CD status query; `startMusic(254)` = current CD sound; intro waits on `VAR_MUSIC_TIMER` | Answer from the audio stub; the intro must not hang (§4 M8) |
| `scumm.cpp:2971` | 50 Hz timer while CD sound 93 plays (intro sync) | Intro timing |
| `actor.cpp:1367` | Locked box is `flags == kBoxLocked` (equality, not a bit mask); 253 `setBoxFlags` uses | Walkbox flag test as a per-game dialect fact |
| `script_v5.cpp:674/1506`, `script.cpp:1793` | Room 185, SC_205: setClass / classOfIs on obj 465 act on state; endCutscene underflow tolerated | Converter source patch (game-breaking without it) |
| `script_v5.cpp:2917` | `startScript(171)` ignored (there is no SC_171; caller room 25 obj 426) | Source patch |
| `script_v5.cpp:805/2125` | Room 182 animate 246; room 42 `putActor(6,136,0)` flicker | Quality patches |
| `resource.cpp:1773`, `script_v5.cpp:3181` | 200-line trim: SC_020 inventory 10 → 6, verb 116 −18 px | Source patches (required) |
| `gfx.cpp:1862` | Flashlight follows the **mouse**, not the ego (2 uses) | `lights` already exists (Loom); add a mouse anchor |
| `scumm.cpp:3002` | Timers `Var[39..41]` | No reads found; skip |
| `input.cpp:979`, `scumm.cpp:3395/3416` | Room 50 = the scripted save/load room | SCUMM64 keeps its own save UI; skip the room |
| `verbs.cpp:646` | F1–F4 switch kids | ScummVM addition; not wanted (Q4) |

---

## 2. The kid switch: design (M5)

Rewritten 2026-11-24 from a fresh audit of the code. File:line references
are as of that date; re-grep before editing, lines move.

### 2.1 The semantics to reproduce (ScummVM)

Three things that SCUMM64 currently welds together are separate in SCUMM:

| Concept | ScummVM | Effect of changing it |
|---|---|---|
| `VAR_EGO` (`Var[1]`) | a plain variable | nothing moves; `printEgo`, the verb scripts' `walkActorTo(VAR_EGO, ...)` and ego-relative ops read it |
| the camera target | `camera._follows`, set by `actorFollowCamera(a)` | if `a` is elsewhere: `startScene(a's room)`, camera to `a`'s x, every actor redrawn, `runInventoryScriptEx(0)` (`camera.cpp:62-86`) |
| the actors | all equal | the kid you play is just an actor the verb script walks |

Zak relies on that separation. Cutscenes point `VAR_EGO` at an NPC so
`printEgo` speaks as it, and follow non-playable actors (7, 8, 9, 10, 12)
into rooms with no kid at all (§1.4). In SCUMM64 the "ego" is a built-in
object with its own sprites, walker and position (`_actor_x/_actor_y`),
hard-wired to actor 1.

### 2.2 The binding rule (the heart of M5)

Keep SCUMM64's ego object, but **bind it to a playable actor** and never to
an NPC. Introduce one engine byte, `EGO_BOUND`: the actor id the ego object
currently represents. Every actor dispatch that today asks "is this actor
1?" asks "is this actor `EGO_BOUND`?". `game.json` declares
`ego.dynamic: true` and `ego.playable: [1,2,3,4,5,6]`. The playable list
is data; the engine never names an actor id.

| Event | What happens |
|---|---|
| `VAR_EGO = x` | **Nothing but the variable.** Ops whose operand is `VAR_EGO` get its runtime value, and then dispatch on `EGO_BOUND` like any other id, so `putActorInRoom(VAR_EGO,18)` with `VAR_EGO = 8` moves actor 8 as an NPC. |
| `actorFollowCamera(a)`, `a == EGO_BOUND` | today's behaviour (camera on the ego; cross-room → room change) **plus** start the inventory script after the room change, as `runInventoryScriptEx(0)` does |
| `actorFollowCamera(a)`, `a` playable, `a != EGO_BOUND` | **hand-over** (§2.3 step 3): park the bound kid, bind `a`, then as above |
| `actorFollowCamera(a)`, `a` not playable | **no rebind.** The camera follows NPC `a`. Cross-room: change to `a`'s room, as `conv_vmops.c:70-85` already does for any actor. The bound kid stays parked in its own room and is hidden, because `ACTOR_ROOM[EGO_BOUND] != current room` (`ego_sprite.s:116` does this today for `ACTOR_ROOM[1]`). In the room, the camera must track `a`'s x, not `_actor_x` (gap: `cam_gate.s:198` reads only `_actor_x`). |
| `loadRoomWithEgo` / `putActorInRoom(VAR_EGO,…)` with `Var[1]` playable and `!= EGO_BOUND` | hand-over first, then the usual op (room 15's LS_202 does `VAR_EGO = Local[3]` then `loadRoomWithEgo`) |
| user input re-enabled with `Var[1]` playable and `!= EGO_BOUND` | **do not rebind silently.** Log it (debug ring / census) so a missed trigger shows up in testing |

Why not rebind on every `VAR_EGO` write (this plan's earlier idea): 14
writes of 7 alone would hand the Caponians the kid's sprite, walker and
inventory for a line of dialogue, and churn sprites and costume loads.

### 2.3 Work breakdown, in order

Each step lands separately, with its gate (§2.4).

1. **`EGO_BOUND` + the dispatch sweep, behaviour-neutral.**
   - Add the byte, initialised to the first `ego.playable` entry (1).
     Page `$CF` is full: use `check_mem_collisions.py`, and remember that
     ROM-side code may only STORE to `$E000-$FFFF` (no read-modify-write
     under the KERNAL).
   - Add an assembler macro, e.g. `EGO_CMP`: `cmp #1` when
     `GAME_EGO_DYNAMIC` is 0, `cmp EGO_BOUND` when it is 1, with a C
     equivalent. Non-dynamic games then assemble byte-identical code.
   - Sites (35, from the 2026-11-24 audit):
     - **put / walk / stop:** `drain_putact.s:209` (putActor →
       `@set_ego`), `:339` (putActorInRoom → `EGO_POSITIONED`), `:609` (NPC
       slot seeding skips actor 1: `cpx #2`); `npc_walk.s:419` (walk_start
       → walker 0), `:286` (stop-walk); `main_loop.s:722`
       (walkActorToObject landing); `vm_rom.c:1749` (`OP_WALKSPEED` →
       walker 0); `vm_fetch.s:3131` (actorOps StepDist patches walker 0).
     - **wait:** `vm_rom.c:2272` (WAIT_ACTOR), `vm_msg_tick.s:242` (queued
       walkActorToObject).
     - **queries:** `vm_queries.s:308` (X/Y), `:378` (box), `:455`
       (moving), `:490` (costume); `face_actor.s:166` (getActorFacing).
       getActorRoom (`:362-376`) is already per actor.
     - **face / dist:** `face_actor.s:91`, `:223`, tables `:275-278`;
       `main_loop.s:395` (`ACTOR_FACING[1]`); `resolve_getdist_pos.s:21`,
       `:83` (object owned by 1 → ego position).
     - **actorOps:** `vm_fetch.s:3089` (Init clears `EGO_ELEVATION`),
       `:3159` (Elevation), `:3193` (Costume → `VM_EGO_COSTUME_PENDING`),
       `:3241` (Palette/silhouette).
     - **talk:** `vm_fetch.s:2807-2809` (`OP_DLG_PRINT_EGO` sets
       `VM_MSG_ACTOR = 1`; it should be `Var[VAR_EGO]`, the printEgo
       semantics, see `vm_rom.c:2156`); `ego_sprite.s:265` (talk frames
       when `VM_MSG_ACTOR == 1`).
     - **planted rows / compositor:** `sprite_rom.s:1832` `EGO_ACTOR = 1`
       (used at `:1572/1618/1886/2387`), `game.c:343`, `lc_draw.s:140`.
       Zak's vanilla build uses neither; route them through the macro
       anyway.
     - **ego room:** `ACTOR_ROOM_TABLE+1` at
       `game_change_room.s:1255/1332/1717/1878`, `ego_sprite.s:116`,
       `conv_vmops.c:82/165`; and `game_change_room.s:1014-1015`,
       `1807-1808` (a room change resets `VM_CAMERA_FOLLOW = 1`).
     - **owner / inventory:** `obj_state_val.s:237` (`OWNER_PLAYER`),
       `objects.h:20`, `vm_rom.c:502` (`VM_OWNER_PLAYER`), `boot_inv.s:37`,
       `vm_queries.s:549/589` (invcount/findinv fast paths for actor 1 →
       the C cache).

     Not actor dispatch, so leave them: snd, verb_dispatch, dlg_cmd,
     objimg, ui_verbimg, `lc_draw:437`, `actor_pos.s:361`,
     `vm_queries:753/870`, `sprite_rom:1987`, `face_actor:65`,
     `game_change_room:2281`, `obj_class:1169`.
   - `walkbox_asm.s:1470`: box_locked isPlayer compares against
     `VAR_EGO_LO`, a literal `$CC22` defined at `:270`, and is compiled in
     for every game. Make it read
     `VAR_EGO_ADDR` (Loom declares none: keep its current behaviour).
2. **Converter un-fold, only when `ego.dynamic`.** MI1, MI2, Loom and
   Indy3 keep the fold, so their bytecode does not move.
   - Stop folding `Var[1]` to literal 1:
     - `opcodes.py:1068` `VAR_EGO = 1`, used as an owner byte at
       `util.py:1630`;
     - `ls.py:2555` (`_resolve_actor`), `:2585` (`_classify_operand`),
       `:4738`/`4781-4786` (setWalkSpeed → `OP_WALKSPEED` only for actor
       1), `:5254` (set_owner), `:5827-5833` (loadRoomWithEgo with a
       variable room: `OP_PUTACTINROOM 1` + `OP_FOLLOWCAM 1` hardcoded),
       `:5905-5921` (wait_actor on a local assumed to be the ego);
     - `oc.py:635, 1194, 1552, 1655, 1737/1741-1747, 1981, 2537, 2591,
       2870, 2890, 3246`;
     - `costume_placements.py:1109-1115` (curation tooling).
   - **New opcode `OP_FOLLOWCAM_V`** (actor from the eval stack or a
     variable). Today `ls.py:5953-5962` and `oc.py:2591` **drop** the
     var-actor form, with a warning in ls.py and silently in oc.py.
     Un-folding without it deletes the switch's own
     `actorFollowCamera(VAR_EGO)`.
   - Every new or resized opcode: update `OPCODE_SIZES` in
     `tools/convert/scumm2mi64/util.py` and the VM handler together (CONTRIBUTING.md
     "Critical Converter Invariant").
   - Expect bytecode growth (R4); check the global-script bank count on all
     three carts.
3. **The hand-over** (the engine routine behind the rule in §2.2).
   - Park the old kid: x/y into the per-actor position table, plus room,
     costume, facing and elevation into the per-actor tables.
   - Load the new kid into the ego object: `_actor_x/_actor_y`,
     `_ego_costume`, `_ego_facing`, `EGO_ELEVATION`, the walk speed into
     walker 0.
   - If the new kid held an NPC sprite slot, release it.
   - Set `EGO_BOUND`, mark the ego sprites dirty, and set `VM_INV_DIRTY`.
     That rebuilds the C cache and starts `GAME_INVENTORY_SCRIPT` (SC_020)
     with `Var[20] = 0` (`main_loop.s:662-685`), which matches
     `runInventoryScriptEx(0)`.
   - Gaps found by the audit:
     - `ACTOR_POS_*` (`actor_pos.s:14-25`, `$FFA0/$FFAE/$FFBC`) covers
       actors **2..15 only** (`APOS_XLO = base-2`). It must cover 1 too,
       because Zak gets parked.
     - y is one byte. Zak's rooms are ≤ 136 px tall, so that is fine.
     - **Slotless actors have no stored facing.** `ACTOR_FACING` `$FA40`
       is only a pending mailbox, and `_npc_facing` is per sprite slot.
       Add a 16-byte per-actor facing table.
   - The costume: `ACTOR_COSTUME_BASE` `$FFC3[16]` exists, and the ego's
     lives in `_ego_costume`.
4. **The camera follows a non-bound actor.**
   - `cam_gate.s:198` (`_cam_select_x`) and the shadow/snap reads at
     `:95/126/242` take `_actor_x`. When `VM_CAMERA_FOLLOW != EGO_BOUND`,
     take the followed actor's x instead: its NPC slot position, else
     `ACTOR_POS`.
   - `VM_CAMERA_FOLLOW` is only tested for zero today (`:222`), and room
     changes reset it to 1 (`game_change_room.s:1014/1807`). Reset it to
     `EGO_BOUND`, or keep the followed id across a follow-triggered room
     change.
5. **Inventory owner = `EGO_BOUND`.**
   - `inv_rebuild()` (`pers/indy3/ui_pers.c:188`) scans for owner ==
     `OWNER_PLAYER`.
   - Zak's SC_020 builds the panel itself from
     `getInventoryCount(VAR_EGO)` / `findInventory(VAR_EGO,n)`. Those read
     `Var[1]`, which with the un-fold is the right kid, and the general
     path already handles any owner. So the fast path only has to stop
     claiming actor 1's items for another kid.
6. **Per-actor persistence in the save** (behind `ego.dynamic`, with a
   version bump).
   - Saved today: `ACTOR_ROOM_TABLE` ×16 (since v6), talk colour, actor
     class, and the header's `_current_room/_actor_x/_actor_y` lo
     (`saveload.s:261-269, 331-417`).
   - **Not saved:** `ACTOR_POS`, which a load resets (`main_loop.s:220`
     `_apos_reset`), the costume table, facing, elevation, `_ego_costume`
     and `EGO_BOUND`.
   - A parked kid must come back where it was after a load, so add them.
     This also closes "NPC positions lost on load" for every game, but
     enable it per game: MI1/MI2 saves must not change.
7. **The other kids' costumes.** CO_002 (Annie) and the others go through
   `ego.pool_costumes`, the MI1 CO_079 precedent. Bank 3's primary ego
   costume region stays Zak's.
8. **Sprite budget for kids together:** M6 (full-size characters, since built), not M5. M5 only needs one kid
   on screen plus at most two NPCs (2 NPC sprite slots, `NPC_SLOT0/1_ACTOR`
   `$02D8/9`).

### 2.4 Brief for implementing M5

**Read first:** CONTRIBUTING.md (engine/game separation, the converter and
cart-packer invariants, the regression triage order),
`docs/architecture.md`, `docs/cc65-gotchas.md`, and §1.4 + §2 of this
plan. ScummVM is at `scummvm/engines/scumm` (`camera.cpp`,
`actor.cpp`, `script_v5.cpp`).

**Build:**
- Zak: `cd src && make GAME=zak-towns CART=sanfran` (also `world`,
  `mars`). After converter changes, run
  `bash data/zak-towns/regenerate_scripts.sh` first; it must end with
  "warning census (zak-towns): OK". A new diagnostic needs an allowlist
  entry in `data/zak-towns/warning_census.json` with its retiring
  milestone.
- Run `python3 tools/checks/check_mem_collisions.py` after any address change.
- Never run two `make` invocations at once in the same tree.

**Gates, per step:**
- **Steps 1 and 2 must leave MI1, MI2, Loom and Indy3 byte-identical.**
  That is the whole regression gate for a byte-identical step: no replays
  are needed. §3's "replay-gated" applies to steps that change another
  game's cart.
  - **Baselines first.** Every build overwrites `build/<game>/<cart>.crt`,
    so copy the baselines out (to a scratch directory) from THIS tree
    before the first edit. Derived files that are not tracked (global
    scripts, recipes) are part of the build, so a clean HEAD may not match.
  - **Carts:** build each with `cd src && make GAME=<game> CART=<cart>`
    and `cmp` it against its baseline.

    | Game | Carts |
    |---|---|
    | `mi1-ega` | `cart1`, `cart2min`, `cart2`, `cart3` |
    | `mi2-dos` | `part1`, `woodtick`, `phatt`, `booty`, `finale` |
    | `loom-ega` | `cart1` first (a bare `make` first fails), then `cart2`, `viewer`, `tour` |
    | `indy3-ega` | `viewer`, `tour` |
  - **One tree, several games.** `src/game.lbl` and `src/game/game_limits.*`
    are shared and overwritten by each build. Rebuild Zak last before
    reading labels. Builds are sequential: never run two `make`s at once.
  - **Converter changes.** Changing a converter file makes the Makefile
    regenerate that game's scripts. Indy3 does not regenerate at HEAD
    (`getName(Local[3])` with no `int_scratch`; see M2 "Open"), so for
    step 2 either give Indy3 an `int_scratch` first, or record that its
    gate is the unchanged derived files plus a link check.
- **Replays, when a step changes another game's cart** (debug carts
  `make GAME=mi1-ega DEBUG_RNG=1 DEBUG_STEP=1 CART=…`; run the A/B on the
  parent commit before blaming the change):
  - MI1 cart 1: `tools/emulator/replay_part1.sh`.
  - MI1 cart 2 chain:
    `python3 tools/emulator/replay_play.py scenarios/part_2_ship.jsonl
    scenarios/part_3_getting_the_oars.jsonl
    scenarios/part_3_getting_to_the_big_monkey.jsonl
    scenarios/part_3_under_monkey_island.jsonl --launch
    build/mi1-ega/cart2.crt --launch-args "-trapdevice8 -drive8type 1541
    +drive8truedrive" --warp --step-gate --step-grace 30 --frame-indexed`.
    It needs `mi64.sav0`/`mi64.sav1` in the repo root (the cart-2
    handshake). It is known to be flaky (hell maze, off-screen click
    fallbacks).
  - MI1 cart 3: `scenarios/part_4.jsonl` with the same flags and
    `--launch build/mi1-ega/cart3.crt`.
  - MI2: part-1 take 3 (`docs/debugging.md`, "Record with --gated-boot",
    the `part_1_take3` command; it needs a `DEBUG_STEP=1 DEBUG_RNG=1`
    build of `part1`).
  - Stagger launches by 30 s; at most two VICE instances under warp.
- **Zak:** the census stays OK, plus the VICE checks below.

**Testing Zak in VICE.** Run headless, with a scratch copy of the .crt:
`$VICE +easyflashcrtwrite -drive8type 0
+drive8truedrive -remotemonitor -remotemonitoraddress 127.0.0.1:<port>
-console cart.crt`. That is the canonical build; a bare `x64sc` is a
different install.
- Check nothing else holds the port first (`ss -ltnp`): a relaunch on a
  busy port silently talks to the old VICE. Stop VICE with the monitor's
  `quit`, or kill its exact pid, never `pkill -f`.
- Drive it by poking the cursor (`$1BE4/$1BE6`, screen x+24 / y+50) and
  the click latch (`$1BE2 = 1`).
- Read state from RAM:
  - `Var[n]` is at `$CC20+2n` **after Zak's remap**: see
    `data/zak-towns/global_map.json` `global_remap` (e.g. 20→254, 21→255,
    22→161, 23→88, 24→89, 280→90, 301→83, 305→85) and `array_members` /
    `ram_regions` for RAM arrays (`Var[254..275]`, `308..314`,
    `316..319`).
  - Bits are identity: `Var[152 Bit 4]` is bit 4 of the word `Var[152]`.
  - `VAR_ROOM` = `Var[4]`; `ACTOR_ROOM_TABLE` is `$CEE6 + actor`.
  - Object state at `$1DF4+2*id` holds only for objects with a compact id
    (the 89 owned ones). Zak's 0/1 objects keep their state in the
    object-state bitset (`limits.object_state_bits`; `game/objbits.s`).
  - `_actor_x` and the other labels: `src/game.lbl`, from a Zak build.
- Zak's click rules: "Walk to" runs on the first click. Other verbs need a
  second click on the object or the sentence line. Re-clicking a verb
  returns to "Walk to". Wait for idle before the next verb.

**Test scenes, in order:**
1. **Annie playable next to Zak.** In the game this is mid-game. SC_073
   (Annie arrives at the bus stop) starts when Zak puts an artifact
   (class 143) into room 5's drop slot (object 169), once the slot is
   unlocked (class 6). Don't play to it. Instead, make a test cart, the
   way the viewer cart replaces SC_002 with its own setup block
   (patches.json + the `viewer` cart's `global_blob`):
   - its setup puts Annie in room 1 (`putActorInRoom(2,1)`, `putActor`,
     her costume as SC_073 sets it);
   - sets `Var[152 Bit 4] = 1` and `Var[250] = 1` (Switch on; SC_024 shows
     verb 36 when both are set);
   - leaves the kid-name bits as they are: a name shows while its bit is
     0.

   SC_073 itself is the later end-to-end check. It flips `VAR_EGO`
   between 1 and 2 several times and moves both kids to room 6. Then:
   - Switch → Annie → Switch → Zak, in the same room and in different
     rooms;
   - check positions, costumes, the inventory panel, the room-change
     entry/exit scripts, and that the parked kid is hidden and comes back
     where it was.
2. **An NPC-ego cutscene:** room 2's SC_078 Caponian cutaway (`VAR_EGO = 7`,
   room 16), already working at HEAD. It must still work with the kid
   parked and unchanged afterwards. Then an `actorFollowCamera(7)` one
   (SC_062/063/066), and room 11's stewardess (actor 9, LS_201/202).
3. **Save and load with a kid parked:** both kids restore.

**Out of scope for M5:**
- A switch to a kid on another cart. With M5, Melissa and Leslie are on
  `mars`. That is the cart handshake work. Until then, **don't let
  them be picked.** A refused room load is not harmless: SC_015 has already
  set `VAR_EGO` by the time `actorFollowCamera` asks for the room, and a
  refused load is what left SC_078's cutaway hung when room 16 was missing
  (M3 room exits). Hide their names with a port patch (`patches.json`)
  that treats `Var[145 Bit 1/2]` as set in SC_023's mode 3, tagged
  `retire_when` the handshake lands.
- Indy3's Henry. Indy3 stays non-dynamic in M5 (its carts are part of the
  byte-identical gate). Turning `ego.dynamic` on for Indy3 is a later,
  separate step with its own replays.
- Multi-kid sprite budgets (M6), the dolphin/bird verbs and Give between
  kids beyond the basic path (M7), and colours (curation).

**Open questions to settle early (record answers here):**
- Where `EGO_BOUND` lives: MAIN BSS, HIRAM, or a freed low byte.
- Whether WAIT_ACTOR / getActorMoving on a parked (slotless) kid needs
  anything: such a kid is never walking.
- How SC_073's `putActorInRoom(2,5)` + `putActor(2,368,72)` reaches Annie
  before she is bound. It is an NPC putActor (drain → `ACTOR_POS`), so the
  hand-over must take her x/y from `ACTOR_POS`, or from her NPC slot if one
  was bound.

---

## 3. Principles

- **Engine/game separation holds.** No kid ids, verb ids or script numbers
  in the engine. The switch is `EGO_BOUND` + `actorFollowCamera` + the
  inventory script, all generic SCUMM semantics; the playable actors are
  `game.json` data. Zak-only behaviour
  goes in `data/zak-towns/patches.json` and `game.json`.
- **Vanilla first.** The first goal is a playable vanilla build. Curation
  (palettes, planted chores, SID music) comes after, as a recipe.
- **Regression-gated.** An engine change in §2 that leaves the other games'
  carts byte-identical needs no replays. One that changes them runs their
  replays before it lands (§2.4).

---

## 4. Milestones

| # | Milestone | Size | Notes |
|---|---|---|---|
| M0 | **Unpack + reader parity.** `unpack_v3towns` (small-header, no XOR, RO + top-level blocks, `47.LFL` global bundle); `make unpack` fingerprints in `game.json`; disassembler parity against `descumm -3 -z` for all scripts | ~1 wk | Container is close to `unpack_v4.py` |
| M1 | **Graphics.** Towns strip codecs + z-planes (done in M0's unpacker); room views through the existing 256-colour → C64 path; costumes in v4 form; v3 charsets | ~1.5–2 wk | **Done 2026-11-23** (below). Object images and the viewer cart moved to M2: they need the global placement |
| M2 | **Scaffolding + converter dialect.** First: `global_space` + global map (Var > 255) so `gen_object_patches.py` can bake `.objimg`, then the viewer cart (first Zak room on screen); `data/zak-towns/` port profile, `GAME=zak-towns`, viewer/tour carts; global map for Var > 255 (`Var[305]`, `Var[308+]`); pseudo-rooms ≥ 128 (MI2 jungle precedent); box-locked equality as a dialect flag; source patches from §1.5 (copy protection, SC_205/obj 465, startScript(171), 200-line trim) | ~2 wk | |
| M3 | **Interface.** Generic text-verb personality on SC_011/015/020; 128-px view at y=16; sentence line + 3 verb rows + 6-slot inventory inside 200 lines; hover loop (SC_022) speed | ~1.5 wk | Mostly data |
| M4 | **First slice: Zak alone.** *Mostly there on `sanfran` (intro → bedroom → street), 2026-11-24.* Boot → intro → Zak's opening rooms, before the other kids are playable. Copy protection off, CD-status answers stubbed | ~1.5 wk | Proves M0–M3 end to end |
| M5 | **Kid switch (§2, brief in §2.4).** *Working 2026-11-24, result below.* `EGO_BOUND` + dispatch sweep; converter un-fold + `OP_FOLLOWCAM_V`; the hand-over on `actorFollowCamera`/`loadRoomWithEgo` of a playable actor; camera following an NPC; inventory owner; per-actor persistence in the save; kid costumes in the pool | **3–5 wk** | MI1/MI2/Loom/Indy3 carts byte-identical as the gate (§2.4); Indy3's Henry is a later consumer |
| M6 | **Sprite budget for kids together.** *Replaced 2026-11-25 by full-size characters (built): ego + two NPCs, three sprites + two each.* More than two NPCs in a scene still needs planting or the multiplexer | done | |
| M7 | **Remaining features.** Dolphin/bird egos (5/6), flashlight on the mouse, Give between kids, the Mars/airport sequences | ~2 wk | |
| M8 | **Audio (vanilla).** A `startMusic` CD-status stub that keeps the intro and SC_009 from hanging; `isSoundRunning` truthful for the stub; the SID sound table, now from the C64 release's own sounds in the reference recipe: design in [plan_zak_sound_table.md](plan_zak_sound_table.md) (replaces "from fan-made MIDIs", Q2) | ~1–2 wk | stub done; table: M8.1-M8.5 there |
| M9 | **Carts + playthrough.** Pack, seam (R1), full replay recording | ~2–3 wk | |

Dependencies: M0 → M1 → M2 → M3 → M4; M5 after M3 (it is engine work,
tested on `sanfran`); M6/M7 after M5; the cart handshake after M5; M9 last.

---

### M0 result (2026-11-23): done

- **`tools/unpack/unpack_v3towns.py`** (`make GAME=zak-towns unpack`; game.json
  `extract.tool` now picks the unpacker, else `unpack_v<version>.py`). It
  writes the MI1-shaped `unpacked/` tree in 1.4 s, deterministic (two runs
  hash-identical):
  - 58 rooms, 770 objects (585 with images), 169 global + 320 local
    scripts, 40 costumes, 120 indexed sounds, 2 charsets, 346 boxes;
    0 stale index entries; 47.LFL is the one file without a room.
  - The FM-Towns strip codecs are ported from ScummVM (`draw_strip`): codes
    1/2/3/4/7 = 350/251/390/351/6149 strips. BM.ppm, OI.ppm and the
    z-planes were checked by eye (rooms 1–12, room 1–5 objects).
  - Images follow MI2's model (`.ppm` through the room's PA palette, no EGA
    `BM.dmp`). Costume palettes map to the nearest EGA colour under the
    storing room's palette; the original 256-colour indices are kept in
    `unpack_report.json` `costume_palettes` for a later curation pass.
  - Sounds are kept raw (`SO_NNN/TOWNS.dmp`), with no consumer yet (M8).
- **Reader parity vs `descumm -3 -z`: 0 desynced segments** (1361
  segments, 21,087 instructions). The 8 desyncs found came from three
  reader gaps, all fixed in `tools/convert/re/scumm_disasm.py`:
  1. `0x02` startMusic is a CD-status query that stores a result on
     FM-Towns v3 → dialect flag `towns_start_music_result` (6 sites);
  2. resourceRoutines sub-ops are `& 0x3F` and FM-Towns uses 35/36/37
     (sound/CD volume, extra operands; 5 sites);
  3. `0x66` getClosestObjActor exists in v3/v4 too (ScummVM's v4/v3 tables
     do not override it; 4 sites).
  MI1, Loom, Indy3 and MI2 still report 0 desyncs, and none of them uses
  any of the three (an opcode scan confirmed it), so their conversions do
  not change.
- `make check-reader` for Zak needs the M2 port profile (`check_prereqs`
  asks for `patches.json`); until then run
  `python3 tools/checks/check_reader_parity.py --game zak-towns`.

### M1 result (2026-11-23): done

- **Rooms:** `data/zak-towns/regenerate_rooms.sh` (copied from Indy3's,
  limited to LF dirs with a room) runs `convert_room.py` on all 58 rooms
  in 48 s: view.png, zplane.png, walkboxes.json, objects.json, room.json.
  The views go through the same retropixels quantizer as MI2's; contact
  sheets of all 58 look like vanilla MI2 rooms (no per-room curation).
  Room heights are 128 (57 rooms) and 136 (1).
- **Object images (`.objimg`) do not build yet:** `gen_object_patches.py`
  needs game.json `global_space`, and placing Zak's globals (about 52
  above 255) is M2's global-map work. The script reports the failure and
  carries on.
- **Costumes:** all 40 render (847 pictures) in `render_costume.py`. Zak
  (CO_001) in four facings and walking looks right under the nearest-EGA
  palette. Two unpacker fixes made that possible:
  1. v3 anim definitions use a one-byte animCmds index (0xFF = stop;
     `costume.cpp:1046`). `costume_defs_to_v4` re-encodes them as v4 u16s
     and shifts every later offset. Unlike v3old, there is no
     (+72, +100) position bias (`base-costume.cpp:49`).
  2. GF_OLD256 draws nothing for limb codes ≥ 0x79 (`costume.cpp:907`);
     the 139 reachable 0x7C..0x7F codes become 0x7B, the v4 "nothing to
     draw" every SCUMM64 costume tool understands.
- **Charsets:** CH_000 (99.LFL) and CH_001 (98.LFL) are v3 fonts, 226
  glyphs × 8 px, the same layout `gen_game_limits.py` already reads for
  Loom. They differ from each other (checked); which one the UI uses is
  M3.
- `data/zak-towns/patches.json` exists with every section explicitly
  empty (game_config bans missing sections).

### M2 result (2026-11-23): done, the viewer cart boots into room 1

Done:
- **Global placement** (`data/zak-towns/global_map.json`, generated by
  `tools/convert/gen_global_map.py` from patches.json `global_map`):
  - Bits stay where ScummVM's v3 puts them (`bits_identity`, new). SC_167
    builds `Var[175]` bit by bit and then copies the word, so MI2's squeezed
    bit window would break it. The window is `Var[56..175]`; its 13 bit
    words are roles, the rest are holes.
  - Per-kid tables that chain and overlap (`254+kid` … `271+i`) move to RAM
    as one block with their original layout (`Var[254..275]`), plus
    `308..314` and `316..319`. The audited extents are in
    `_ram_arrays_note`.
  - The table is full: 48 globals overflow to 162 B of RAM in MAIN after
    VMSTATE. That needed `overflow_any` (new: global-script scalars may
    overflow, and so may rarely used globals below 256) and
    `keep_in_table` (new: actor and sound ids the converter only reads
    from a table slot).
  - Two generator fixes for every game: a `pinned` target slot is now
    exclusive, and the registry check skips RAM-array members. MI2's map
    is unchanged (`--check`).
  - Roles are in game.json `global_space`: 7 class-bit globals (85 pairs),
    one `int_scratch`, mouse mirror 254/255, `VAR_ROOM_RESOURCE` on 161.
- **Object ids:** `compact_identity` + `stable_needs_cart` as MI2. That is a
  CAPACITY DEBT: 220 stable objects against 216 compact slots, to repay with
  the cart layout (M9).
- **Object images** bake for all 58 rooms.
- **Scripts:** all 169 global scripts (60 KB) and all 58 rooms convert.
  - `getName(Local[n])` in a print is now staged through `int_scratch`,
    only for games without dialect `print_getname`, so MI2 is unchanged.
  - Pseudo-rooms: 20 hosts, 88 aliases. `extract_pseudorooms.py` used to
    feed the reader each script's block header; MI1/MI2/Loom/Indy3 outputs
    are identical after the fix.
- **Warning census** baselined: 131 diagnostics in 15 buckets, each with
  its retiring milestone (`data/zak-towns/warning_census.json`).
- **Patches:** SC_9 (copy protection) becomes `Var[151 Bit 8] = 0`, as
  ScummVM forces. The viewer stub replaces SC_2 (the intro) with its own
  setup block + `chainScript(7)`, which lands Zak in room 1.

- **Viewer cart builds and boots** (`make GAME=zak-towns CART=viewer`,
  17 of 64 banks): VICE shows Zak in his bedroom (room 1), placed by SC_7,
  with the sentence line and the verb grid. Getting there took:
  - **The text-verb personality now reads its game facts from game.json**
    `text_verb_ui` (sentence verb, first inventory verb, rows, cells per
    column, arrows; decided 2026-11-23). Indy3 declares
    100/101/6/19/107/108 and its personality objects compile to identical
    code (checked by listing). Zak: 100/101/6/19/115/116.
  - **6 inventory rows** (decision Q3): source patches on SC_020's
    five literal 10s and verb 116's SetXY(152,208) -> (152,190), as
    ScummVM's 200-line trim does.
  - **32 verb labels** (the store's maximum): grid 1..16, 31..34, 36..40,
    100, 115/116, 129..132. 17 "Teleport to" is not labelled yet.
    The converter drops '@' padding from labels, as ScummVM's renderer
    skips it. "Finished drawing" (16 characters, SC_167) becomes
    "Done drawing" by an equal-length port patch.
  - **object_names** {255 B, saved} as MI2: Zak renames a lot, and it moves
    the old name slots out of HIRAM's BSS, which the 512 B of labels left
    45 B short.
  - **limits.persist_min_id 236**: the persist table's threshold was MI1's
    old object space (58). With `stable_needs_cart`, objects whose room is
    on no cart are deferred, as gen_object_defs already does: 85 ids,
    which counts toward the capacity debt.
  - **objimg_bg_strip false**: SC_32 hides an object passed by variable
    from room 11, so no background half can be proven unused (cart space,
    measured at M9).

Open (for M3):
- ~~The verb grid overlaps~~ fixed in M3 (SetXY x saturates). Zak lays its verbs out at pixel x 0/48/104/176/256
  for a proportional font; SCUMM64's 8-px cells give 6 cells per 48 px, so
  "Turn on" runs into "Open". MI2's proportional UI font (`ui_font`) is the
  likely fix.
- Room 3's `Var[316]` actor ops (census `actor_operand_ram`).
- Indy3 no longer regenerates at HEAD: its print templates meet
  `getName(Local[3])` with no `int_scratch` (pre-existing, not this work);
  giving Indy3 an `int_scratch` slot is the fix.

### M3 progress (2026-11-23): first full interaction works

VICE (headless): Zak walks; "Pick up" + the fish bowl -> he walks to it,
says "Come with me, Sushi." and "Sushi in fish bowl" appears in the
inventory row. Fixes on the way:
- **Verb grid overlap was not a font problem.** The converter stored
  SetXY's x as `x & 0xFF`, so the last column (x 256) wrapped onto the
  first. x >= 256 now saturates to 255: cell 31 instead of 32, and every
  label fits in the fixed font. This only touches Indy3 (5 sites, same
  latent bug) and Zak (10); MI1/Loom/MI2 have no such literal.
- **Zak's click model is the original's:** the first click on an object
  fills the sentence, and a second click (or a click on the sentence line)
  runs it (SC_011 `Local[6]`).
- `prologue_free_scripts` {15: 3}: SC_015 is VAR_SENTENCE_SCRIPT and the
  engine writes its locals (Indy3's SC_002 lesson).
- `compact_id_base` 14 (Zak's lowest object; actors are 1..12): every
  object id is identity, so no compare literal is rewritten as an object
  id. With 20, SC_015's `getDist > 16` became `> 22`.
- `verb_remap` identity 1..31: empty, `convert_oc_binary` dropped every
  verb handler below 0x20, and 31 of room 1's 33 objects had no verbs.
  Now 489 of 770 objects carry handlers.
- Census: 158 diagnostics in 20 buckets. New `oc_jump_out_of_handler`
  (M3): 18 handlers jump outside their own bytes and get clamped; each
  needs checking against ScummVM.

Open (M3):
- ~~Picking the bowl up does not erase its picture~~ fixed. The bowl is
  painted into the background, and object 14's state-1 image is the EMPTY
  dresser that covers it. pickupObject's putState(14,1) set the redraw bit,
  but `objimg_dirty.s` scanned from a hardcoded id 20 (MI1's compact base),
  so Zak's objects 14..19 were never redrawn. The drain now starts at
  COMPACT_ID_BASE, which assembles to the same code for games at 20.
  (Object 93, which LS_210 sets to 0, is the bowl's lid.)
- ~~Clicking the sentence line~~ done: `text_verb_ui.sentence_clickable`
  (GAME_TV_SENTENCE_CLICK, pers/indy3 ui_click.s; Indy3 off) sends verb 100,
  and SC_011 runs the sentence. (The "Pick up window shade" seen once was
  the SC_022 stale-argument bug below.)
- ~~Clicks get lost~~ found and fixed (dialect `prologue_clamp_to_callers`,
  Zak only). SC_011 resolves a scene click through `startScript(22,[])`
  (the object under the cursor). The converted SC_022 prologue copied
  THREE staging globals into Local[0..2], because the script reads Local[2]
  on a path that never wrote it, while callers only zero-fill Global[20..21]
  (22/23 are the engine's verb channel). So Local[2] inherited a stale 2,
  findObject was skipped, and `Var[114]` = 2 made Pick up clear the
  selection: 1 of 10 bowl clicks selected the bowl. A global script's
  prologue now copies at most the most args any literal call site passes
  (engine-started scripts excluded); unpassed locals read 0, as in
  ScummVM. After the fix the first click selects the bowl within 0.35 s,
  and the earlier "window shade" was the same stale value. What looked
  like further losses in the harness were Zak's own rules: an empty-floor
  click keeps the selection (so the next object click executes), and a
  second click on the selected verb toggles it back to Walk to.
- ~~Zak hidden at the back-left of room 1~~ not a bug: box 1 (between the
  bed and the dresser) has mask 1 and room 1's z-plane is only the bed, so
  he stands behind the bed with his legs hidden (checked at 4x zoom).
- ~~18 object handlers' jumps clamped~~ fixed (dialect `oc_shared_code`,
  Zak only). SCUMM verb handlers in one OC block share code: room 1's
  object 19 verb 14 ends in `goto` into verb 8's code. `oc.py` now widens
  a handler's slice to cover every jump target, and enters through a JMP
  when the slice starts above the entry. The census bucket is gone (142
  diagnostics in 19 buckets). Candidates elsewhere, left as they were until
  a replay checks them: MI1 room 75's glowing crate (verb 8), Indy3 x10.

### M3 room exits (2026-11-24)

The viewer cart now carries rooms 1, 2, 3 and 16 (24 of 64 banks). Checked
in VICE, step by step with each state verified:
- "Open" + the bedroom door (select, then execute) opens it: object 84
  goes to state 1 and the open-door image draws. "Walk to" + the open door
  runs its verb-3 handler `loadRoomWithEgo(111, 2)` and room 2 loads, with
  Zak at door 111's walk point.
- Room 2's EN starts SC_078: after delay(600) it plays the "Meanwhile, in a
  secret room" cutaway (VAR_EGO = 7, room 16, the two Caponians), then
  restores VAR_EGO = 1 and room 2. Without room 16 on the cart the load was
  refused, the cutaway never ended, and every click went to actor 7: hence
  room 16 on the viewer cart.
- Zak walks in room 2. He looked "invisible" there because his sprite
  (ego `spr` 10, light red, MI1's default) is pink against room 2's pink
  wall and dense carpet, and in profile he is only a few multicolour
  pixels wide. Colour choice for the kids' sprites: an open decision.

Test-harness rules (poked cursor + click latch), worth keeping:
- Wait ~45 s after boot (Zak's opening speech ignores clicks).
- "Walk to" executes on the FIRST click; other verbs need a second click
  on the same object (or the sentence line).
- An action that is still running resets the verb when it ends, so pick
  the next verb only once Zak is idle. Re-clicking the selected verb
  toggles it back to "Walk to".
- Verify each step from RAM (Var[116..119] at $CC20 + 2n, object state at
  $1DF4 + 2*id, VAR_ROOM = Var[4]) before the next click. The positions
  in `vice_drive.py dump` are MI1's and stale here; the ego position is
  `_actor_x/_actor_y` in game.lbl.

### M3 street + capacity probe (2026-11-24)

- Ego sprite ink light blue (by decision): Zak is visible against room 2.
- Room 2 -> street: "Open" + door 112 (far right of the 640-px room, so
  the camera scrolls), "Walk to" it, and room 3 loads with Zak in his
  building's doorway. The Caponian cutaway can fire mid-sequence (10 s
  after entering room 2), with its dialogue rendering; the game resumes
  afterwards.
- **Whole-game cart probe** (all 58 rooms on one cart, removed again):
  - **Objects:** `gen_object_defs` runs out of compact ids, i.e. the
    capacity debt is now due. Facts: every literal setState in Zak uses
    only states 0/1 (288 objects, 207 of them with id >= 236), and all 61
    pickupable objects have ids < 236. So the high objects need neither an
    owner byte nor more than one bit. The whole-game bitset (`objbits`,
    limits.object_state_bits) already stores one bit per identity id >=
    MAX_OBJECTS, but only syncs them for the CURRENT room (EXT2 at room
    exit/entry). A global script's getState of an object elsewhere goes to
    the 48-entry persist table. Proposed engine change, gated per game:
    setState/getState of an identity id >= MAX_OBJECTS outside the current
    room reads and writes its objbits bit (and the persist table stops
    being needed for them). Then the stable objects above 236 keep their
    own ids and the compact space only holds ids < 236.
  - **Rooms:** about 680 KB raw (bundles + zx0 views + masks + uncompressed
    object images), plus 96 KB of global scripts and the engine's fixed
    banks against 1 MB. One cart is tight but not ruled out (object-image
    sidecars compress; MI1's per-cart gscript prune also applies); two
    carts collide with the kid switch (R1). *Superseded: three carts are
    built (below).*

### Cart layout study (2026-11-24): geography grouping

Premise: a location-based multi-cart split is a proven tool (MI2's hub
carts auto-save and ask for the swap), not a last resort.

**Places**, from an exit graph of every literal loadRoom/loadRoomWithEgo,
with pseudo-room aliases as places of their own:

| Place | Rooms |
|---|---|
| San Francisco | 1 bedroom, 2 living room, 3 street, 4 phone company, 5 bus stop, 6 pawn shop, 7 store; 16 the Caponians' room |
| Travel | airports 8, 9 (one pseudo-room alias per city), plane 10, 11, 40 |
| Seattle | 12, 13 (+ an alias of host 14) |
| London | 44 |
| Bermuda (dolphin) | 31, 41 |
| Katmandu | 17-19 |
| Mexico / Peru / Kinshasa | 39 + host 53; 42, 43; 38 (jungle paths: host 37) |
| Egypt | 20-22 + aliases of host 23 |
| Mars | 15 (the Mars map), 26-30, 32, 33, 34, 35, host 36 |
| Shared art hosts | 14, 23, 24, 25: pseudo-room aliases serve both an Earth and a Mars place |
| Script-only rooms | 45-59: intro, save room 50, cutscenes |

*Superseded in part by "Three carts" below: the two-cart layout did not fit,
and owner mode is now in use, with the persist filter built.*

**Object state is not the main driver of the split, but it is not free
either.** MI1's existing mode fits
Zak on any layout: `object_scan.compact: "owner"` +
`limits.object_state_bits`. Only owned objects take compact ids (the 61
pickupables + containment parents). The 0/1 objects live in the
whole-game bitset, and the 42 objects read from outside their own room
(30 of them only by global scripts) ride the 48-entry persist allowlist.
Trying the mode on the viewer cart (reverted again for now) found:
- The save format had no bitset + saved-name-table variant: now v11 =
  v10 + NAME_TABLE_SAVED (saveload.s; MI1 stays v10).
- HIRAM BSS goes 4 B over once the bitset (95 B) is carved off;
  `max_inventory` 64 (Zak has 61 pickupables) frees 16 B.
- The persist allowlist takes EVERY GETSTATE target that is not compact.
  For the viewer's 4 rooms that is already 38/48, with 82 more deferred,
  so the whole game would overflow. A build_crt filter to objects read
  outside their own room (42 in all; in-room reads are covered by EXT2 and
  the bitset) or a bigger table is needed.
- *Still open (2026-11-24):* the rope's box (x 288-311, y 72-127) covers the
  lower part of the door's (x 296-319, y 32-127), neither has a parent, and
  both start in state 0 (dobj.xml uses ScummPacker's swapped owner/state
  labels, as MI1's does). ScummVM's findObject returns the first touchable
  object in the room's object order, so which one wins depends on that order
  and on whether something makes the rope untouchable (it has a class-24 bit).
  Compare the hit-test order with ScummVM before changing anything.
- Room 1's door click then selects "rope" (object 110, whose state gates
  the door: "I'll remove the rope first"). Its state is now seeded from the
  index rather than an empty compact slot. Check against the original
  (the viewer stub skips the intro) before switching modes for good.

**Size drives it.** The all-rooms probe cart fails in the bank packer
("No free banks for columns"). Room data is about 1,046 KB: 536 KB of
wide-room column data (34 wide rooms, stored raw for the scroller), plus
bundles, masks, zx0 views and object images (gzip as a stand-in for zx0).
On top of that come about 10 fixed engine banks and 6 global-script
banks, which leaves about 768 KB of rooms per cart.

| Layout | Cart contents (rooms KB, estimate) |
|---|---|
| **2 carts** | A: San Francisco, travel, Seattle, London, Bermuda, Katmandu, the three jungles, script rooms (685); B: Egypt + the pyramid hosts + Mars + travel (485) |
| 3 carts | A: San Francisco, travel, Seattle, London, Bermuda, script rooms (482); B: Katmandu, jungles, Egypt + pyramid hosts + travel (410); C: Mars + pyramid hosts (345) |

The 2-cart layout keeps the art hosts shared between Egypt and Mars (23,
24, 25) on ONE cart, so they are not duplicated. Swaps happen on a kid
switch across the seam (Earth kids vs Mars kids) and on flights to or
from Cairo. Cart A at about 685 KB is close to the limit; per-cart global
script pruning (MI2's `gscript_prune`) is the margin.

### Three carts (decided 2026-11-24): built

Two carts did not fit. Wide rooms store their picture as columns, and
columns only use the ROML half of a bank (45 a bank), so a cart holds
about 512 KB of columns: the Earth cart alone needed about 43 column
banks. Three carts were chosen over teaching the scroller to read
columns from ROMH.

| Cart | Rooms | Banks |
|---|---|---|
| `sanfran` | San Francisco 1-7 + 16, the airports and plane 8-11, 40, 54, Seattle 12-14, London 44, Bermuda 31, 41, the intro and credits 46, 49, 51, 55-59, the save room 50, and 45, 48, 52 | 55 / 64 |
| `world` | Katmandu 17-19, the jungles 37-39, 42, 43, 53, Egypt 20-22 + the pyramid hosts 23-25, the airports and plane, 45, 48, 52 | 53 / 64 |
| `mars` | Mars 15, 26-30, 32-36, the hosts 14 and 23-25, 45, 48, 52 | 43 / 64 |

Rebuilt after the class-24 fix below: the same bank counts.
`limits.object_cart_plan` carries the same room lists. Swaps (travel
saves and the handshakes on the destination carts) are the next step.

**What it took:**
- **Object ids:** `object_scan.compact: "owner"` +
  `limits.object_state_bits` (MI1's mode). 89 objects need a compact id,
  291 keep 0/1 state in the bitset; per cart 78 / 66 / 72 of 222 ids.
  Even with two carts, "stateful" ran out of ids.
- **Persist allowlist:** `limits.persist_cross_room_only` (new, build_crt)
  keeps only objects read from outside their own room. 38/48 instead of
  101; 63 in-room-only reads are left to EXT2 + the bitset. The scan stays
  whole-game, so every cart lists the same ids in the same order (the
  values are positional and cross swaps). `persist_min_id` 236.
- **Save format:** the bitset + the hub object store + the saved name
  table in one file. The store stages after the bits (`OBJSTORE_STAGE`);
  the version is 10 + store + names, so MI1 stays v10 and MI2's line is
  unchanged.
- `max_inventory` 64 (61 pickupables in Zak) to keep HIRAM's BSS inside
  its cap with the bitset carved off.
- **Class-24 store (152 bits, full):**
  - `class24_targets` now counts setClass(obj, [0]) (clear every class,
    untouchable included);
  - with `object_scan.cl24_var_me` (Zak only), it counts setClass(VAR_ME,
    ...) in an object's own handler (room 35's large key 544);
  - actor ids (below compact_base with no home room: Zak's 5 and 10) are
    no longer objects in the store; they had wrapped onto real objects'
    bits.
  MI2's object_defs.json is unchanged. MI2 has two VAR_ME sites too
  (room 13 object 121, room 56 object 656). Counting them would shift its
  saved class-24 bits, so that is left for a deliberate save-format break.

### M5 result (2026-11-24): the kid switch works on one cart

Built as §2 describes, with these choices and differences:

- **Gate.** MI1 (4 carts), MI2 (5) and Loom (4) rebuild byte-identical from
  the same sources. Indy3's two carts are identical from its unchanged
  derived files (it does not regenerate at HEAD).
- **`VM_EGO_BOUND`** is the first byte of a block at the end of VMSTATE
  (MAIN's lower half, so every bank reads it), address generated by
  `gen_game_limits.py`. Behind it: position, facing and the save stage of
  costume and elevation, per actor (`src/game/ego_bound.inc`). Other games
  get none of it. HIRAM had 1 byte free.
- **Macros** `EGO_CMP/CPX/LDA/...` (`ego_bound.inc`), `EGO_ACTOR_ID` in C.
  Sites the audit had missed: `npc_walk.s` ego walk speed, `_ego_adjust_pos`
  and `walk_ignores_boxes` (both read `VAR_EGO_ADDR`; the ego object's class
  is the BOUND actor's).
- **Converter.** No `OP_FOLLOWCAM_V`: the literal-only actor operands
  (FOLLOWCAM, WAIT_ACTOR, GETACTROOM, GETACTWALKBOX, the owner of SETOWN_VAR)
  take `$FF` = "pop it from the eval stack", as GETINVCOUNT already did. Sizes
  do not change. This also makes `waitForActor(Local[n])` wait for the actor
  it names, not "the ego". The 3 `actorFollowCamera(Var)` sites the converter
  dropped (SC_060, SC_067, room 11) now convert.
- **Hand-over** `game/ego_bind.s`, called synchronously from OP_FOLLOWCAM and
  from loadRoomWithEgo (MAINCALL 7, Y = 7). The old kid, if it is in the new
  kid's room, takes an NPC slot at once.
- **Not done:** the `putActorInRoom(VAR_EGO, ...)` trigger of §2.2. A put on
  an unbound kid is a normal NPC put and needs no binding. The "input
  re-enabled with the wrong kid bound" log is not in the engine either: the
  test harness prints `Var[1]` beside the bound actor. SC_029, the cutscene
  end script, always does `actorFollowCamera(VAR_EGO)`, which answers R7.
- **Camera.** A change queued by `actorFollowCamera` keeps its target across
  the room load (`VM_LDROOM_PRESERVE_ACTORS` = 2), and the camera's x comes
  from the followed actor (`cam_follow_x`).
- **Save** v13 = v12 + the ego block, last region. An older file loads
  without it. `ACTOR_POS` is no longer reset by a load in this game.
- **Hidden names:** Melissa and Leslie (SC_023 source patches, until the
  handshake).

**Found on the way and fixed** (Zak only, each behind a game.json fact):
- `verb_slots.save_restore` was off: SC_023's kid names were drawn over the
  verb grid. `text_verb_ui.saved_verbs_repaint` redraws the strip on
  saveVerbs/restoreVerbs (43 census entries gone).
- `dialect.verb_new_existing_noop`: FM-Towns v3 skips `New()` on an existing
  verb. Without it "Push" moved to the top-left corner after a switch.
- `dialect.do_sentence_continues` + `wait_sentence_in_cutscene`: SC_073
  queues a sentence and waits for it inside its own cutscene.
- `render_costume.py`: costume sound code 0x78 was read as a frame
  (fixed for `towns256` games only); Annie's CO_002 did not render at all.
- `actor_config.json` (new, hand-made): `ego.pool_costumes` 1 and 2. CO_001
  is there for Zak seen beside another kid.

**Checked in VICE:** Switch Zak/Annie in different rooms and in the same
room (8 switches, each followed by a walk); the panel shows each kid's own
items; save and load with the other kid in the same room and in another one;
SC_078 and SC_080 (actor 7 and 12 as `VAR_EGO`, camera following actor 12)
with the kid parked; the intro; SC_073 on `sanfran` from the bus stop to the
end.

**The cases left over, tested later the same day:** SC_070 (camera follows
actor 7 into room 4, then into 16), SC_060, SC_066 (both kids released from
the cell, `VAR_EGO` restored, Annie on screen in the street) and room 11's
LS_202 and LS_201 (camera follows the stewardess, same room) all leave the
bound kid untouched. Still not tested: a switch by `loadRoomWithEgo` alone
(room 15's LS_202, `mars`).

**Open:** a walk in progress stops at a switch (`known_limitations.md`).

### M7: Give between kids (2026-11-24)

Works through the interface in both directions, and SC_073 hands Zak the
crystal (54) and his artifact (79). Give was broken in five places:

- **Sentence stack** (`dialect.sentence_stack`). SC_015 pushes Give, then
  Pick up, for an object still in the room; ScummVM runs the last pushed
  first, and only when no unfrozen sentence script runs. SCUMM64's one-entry
  mailbox lost the Give. Five entries in VMSTATE under the mailbox
  (`_vm_sent_push`, `verb_dispatch.s`). doSentence(STOP) and a room change
  clear it, and waitForSentence waits for it.
- **doSentence with variable operands** re-sent the live sentence globals
  (the v3/v4 converter rule). It now pushes its own operands:
  `OP_DO_SENTENCE_ARGS` with verb `$FF`.
- **getActorWidth** (`dialect.actor_width_default`) = 24, ScummVM's default:
  no Zak script has an actorOps Width. `walkActorToActor(.., 255)` uses it
  too, so the giver stops beside the other kid.
- **Actor class 133** (`actor_classes_from_scripts`, MI2's mechanism). Zak's
  objects start at id 14, so `build_class_table.py` bounds the actor rows by
  `compact_id_base`.
- **SC_022's classOfIs with a variable class**: a same-length port patch to
  the literal 133 (every caller passes 0 or 133).

Found while testing and fixed: SC_070's `Local[n] = 1000` sentinels were
X-scaled on one side only (`ls.py`, `dialect.xcoord_literal_tests`; Zak only,
since the rule also changes MI2's room 79 LS_209).

**Found and not fixed:**
- ~~The bedroom door does not open on `sanfran`~~ **Fixed 2026-11-24.** The
  shared open/close scripts take the object as an argument
  (`startScript(31,[84])`), and the converter left a startScript literal that
  maps into the object pool raw (`_remap_nonpool`: in MI1 it is usually a
  coordinate). SC_031 then tested and set slot 84 while the door is pool
  object 40084. `dialect.callee_object_args`: an argument the callee uses as
  a state/class operand takes the full id map
  (`util.callee_object_arg_indices`). 22 sites in rooms 1-7 (doors, mailbox,
  drop slot), nothing else changes. VICE: open, walk to room 2 and back,
  close, blocked, reopen.
- **chainScript of a room script keeps the old script id.** Room 11's LS_209
  chains to LS_201, whose `stopScript(209)` then kills LS_201 with its
  cutscene open: the flight cannot land.
- **X-unit locals.** Room 11's LS_203 (`Local[0] == 520`, `-= 88`), SC_125,
  rooms 35 and 42 use a local as a walk X and compare or step it by literals
  that are not scaled. LS_203 never serves the meal, so the flight waits
  forever.
- Once or twice the first disk operation after a boot answered "no device"
  and worked on a retry (VICE trap device; not looked into).

### Cart seams: census (2026-11-24)

`tools/checks/seam_census.py --game zak-towns [--verbose]` (new) lists, for every
literal scene load (`loadRoom`, `loadRoomWithEgo`, `putActorInRoom`;
preloads excluded) and every cart that carries the script, the target rooms
the cart lacks. Pseudo-room aliases resolve to their host.

**Room and object scripts never leave their cart**, apart from two cart-plan
gaps:
- Room 27's pyramid (Mars) enters alias 183, whose host is room 21: Egypt
  (alias 135) and Mars share room 21's art, like 23-25. Room 21 must also
  go on `mars`.
- Room 14's tunnels lead into the Mars maze (36). Room 14 is on `sanfran`
  for Seattle. Check whether the tunnels are reachable from Seattle's
  alias.

**Cart-plan fixes applied (2026-11-24):** room 33 on every cart, 16 on
`world` and `mars`, 21 on `mars`, 14 on `world` (room 14's alias 130 is
Mexico's chamber, whose door leads to the temple 53). Banks after:
`sanfran` 55, `world` 57, `mars` 45 of 64.

**The regions** (`Var[308+kid]`, written only by SC_038 from its
argument) map to carts:
- 1-6, 9, 19, 21 → `sanfran`;
- 7, 8, 15, 18, 20 → `world`;
- 10-13 → `mars`;
- 16, 17 (pyramid hosts) → `world` + `mars`.

Region 7 (Mexico) preloads room 14, which `world` does not carry: check
whether Mexico enters it.

**Global scripts** (by static callers; inventory items run anywhere, so a
caller room is only a hint):
- **Caponian cutaways in room 16.** SC_060/061 are reached from rooms 4,
  10, 14 and 16; SC_080 from the airport (8); SC_079/082 from 14 (Mars).
  They play from all three carts' contexts, so carry room 16 (400 px,
  about 2.2 banks) on `world` and `mars`.
- **Host 33's aliases 153/154 are close-ups.** SC_164 is the cashcard
  bill, an inventory item usable anywhere, so carry room 33 (160 px) on
  every cart.
- **Flights.** SC_141 (the airport desk, rooms 8/9) does
  `loadRoom(Var[59])` and `loadRoomWithEgo(604, 131)`. The destination is
  a variable; the city is reached through the arrival airport's door
  (rooms 8/9: `loadRoomWithEgo(Var[314], Var[315])`). The plane's
  parachute jump SC_107 lands in Bermuda (31), which is on `sanfran` only.
- **The teleport.** SC_165 (the crystals) does `loadRoom(Var[172])` and
  `loadRoomWithEgo(Var[134], Var[247])`: any region, from any cart.
- **Variable-target room loads** (also the desert `Var[56/57]`, the jungle
  `Var[61]`, room 37's `Var[63/64]`, room 11's `Var[59/60]`) cannot be
  listed statically. The maze doors (`Var[314..325]` in rooms 23/36/53)
  stay inside their host.
- The intro, credits, save room and SC_007 run on `sanfran` only.

**Decision (2026-11-24): MI2-style per-script seams, not the engine
seam below.** Losing the vignettes (the rest of the script after the room
load, e.g. "A completely miserable flight later") is not acceptable. Each
travel script gets a prologue or patch that saves and prompts at a point
where its vignette has played, or the destination's handshake replays the
vignette. It is more scripts to patch and slower, by choice.

*Rejected:* an engine seam on any off-cart room load.
- Every crossing (flight, teleport, desert, a kid switch to another region)
  ends in a room load that this cart refuses: `game_change_room.s:400`
  "Refuse a room this cart does not carry". That is one generic point, with
  no game knowledge.
- Instead of staying put, a game that declares travel would:
  1. store the pending load (room, ego object, x, y) in declared globals;
  2. save to a travel slot through the existing mailbox;
  3. show "insert the cartridge for ..." (a room → cart table generated
     from `game.json` carts, plus cart names).
- Each cart's SC_1 handshake (a `global_script_appends` entry, as MI2's)
  does a state-only load, then replays the stored `loadRoomWithEgo` from
  those globals.
- The cost: the rest of the script that issued the load is lost (SCUMM64
  saves no script slots). A door exit loses nothing. SC_141 loses the
  "miserable flight later" lines; a per-script patch can move them before
  the load if wanted.
- MI2's per-script prologues needed one entry per travel script. Zak's
  variable targets (teleport, airports) would need many. A cutaway to an
  off-cart room would trigger a swap too, which is why the
  carry-everywhere rooms above come first.

### Cart seams as built: the flights (2026-11-24)

`tools/games/zak_seams.py --write` generates everything below (in SCUMM v3 bytes,
converted like the game's own code); `--check` fails if patches.json or
game.json drift from it.

- **The seam script is SC_030** (dead in the game: never started), one
  variant per cart (`unless` world/mars boot, `world_boot`, `mars_boot`).
  `startScript(30, [obj, room])`:
  - this cart carries the room: `loadRoomWithEgo(obj, room)`, the original
    line;
  - otherwise: `Var[401]` = the destination cart (1 sanfran, 2 world,
    3 mars), `Var[314]`/`[315]` = obj/room. Then save to slot 9, verify with
    a probe ("Please put a formatted save disk in drive 8." and retry on
    failure), "Your game has been saved.", and "Insert the <name> cartridge,
    then switch your C64 off and on." reprinted until power-off.
- **Call sites (source patches, same length):** the two airport exits, room
  8's door 191 and room 9's "outside" 218.
  `loadRoomWithEgo(Var[314],Var[315],-1,-1)` →
  `startScript(30,[Var[314],Var[315]])`. A flight's vignette ("A completely
  miserable flight later") plays in SC_141 before the arrival airport
  loads; both airport hosts ride `sanfran` and `world`. So the crossing is
  the arrival airport's exit, and nothing follows it.
- **Boots (SC_002 variants):**
  - `sanfran` keeps the intro. After its setup block it ends the cutscene
    (the mailbox refuses requests inside one) and probes slot 9. A trip
    bound here runs the skip path's actor setup and SC_007's quiet path,
    then a state-only load, deletes slot 9, and replays the door exit. No
    trip: `cutscene([1])` again and the intro.
  - `world`/`mars` run the setup + SC_007's quiet path, then the same trip
    handshake. With no trip they ask for a save disk. A trip bound for
    another cart asks for that cart.
- **The mailbox** (`limits.saveload_req_var` 80 / `res_var` 87,
  `save_delete`):
  - The seam code names those slots through ids the game never uses,
    `Var[400]`/`[401]`/`[402]` → slots 80/84/87
    (`patches.json global_map.pinned` + `port_aliases`).
  - The game's own `Var[80..89]` are RAM array members, which frees the
    slots. They were first declared `sink_vars` ("never read"), which was
    wrong: SC_036 reads `Var[79 + 1..10]` as the inventory rows' X
    (`Var[90 + i]` their Y), and every Zak cart drew an empty inventory
    until this was undone (2026-11-24).
- **Tool fixes for every game:**
  - `gen_global_map` applies a pin to an unused id (MI2's map unchanged);
  - `global_registry` does not count `port_aliases` as remap targets;
  - `build_global_scripts` sizes a `scumm_hex` replacement's prologue from
    its own bytes, not from the original script. MI2's Woodtick blob is
    byte-identical with and without it.
- **Verified in VICE** (trap drive, a blank d64):
  - `sanfran` boot (no trip: intro, room 1);
  - Cairo's airport, walk out: saved, slot 9 on disk, prompt;
  - `world` boot with that disk: Zak in Cairo (room 20) with the verbs, and
    slot 9 deleted;
  - the San Francisco airport, walk out: saved, "Insert the San Francisco
    cartridge" on screen;
  - `sanfran` boot: Zak on the street (room 3) with the verbs, and slot 9
    deleted.
- **Not yet:**
  - the other crossings (task list below);
  - the boot load menu for ordinary saves, with a cart id in the header
    (MI2 section 9);
- **With M5 (2026-11-24):** the travel save carries the bound ego and the
  parked kids' positions. VICE: Annie as ego, Cairo's airport, walk out on
  `sanfran`; `world` boots with Annie in Cairo, Zak parked at the same place
  in room 1, Zak's item still Zak's, slot 9 deleted. The same trip as Zak.

**The parachute (2026-11-24, built and verified):** SC_107's fall
("Geronimo!!!" / "OH NO", room 132 on both carts) plays on `world`; at
0x0129 (`loadRoom(0)` before Bermuda) `world`'s SC_107 calls
`startScript(30, [0, 107, 1])`: SC_030's script mode (Var[314] = 0,
Var[315] = the script, DEST = the cart). The handshake then starts
`Var[315]` with [1], and `sanfran`'s SC_107 jumps to its Bermuda tail when
Local[0] == 1 (a 7-byte prefix; SCUMM jumps are relative). VICE: jump on
`world` (no parachute) -> saved -> `sanfran` boot -> room 31, the splash,
then SC_106's "fell to his death!" and the credits, as the original. The
seam retries quietly on ERR_BUSY (a cutscene) instead of asking for a disk.
Also fixed: the clamp's caller count now includes active scumm_hex
replacements (`world`'s SC_107 passes SC_030 three args).

**The kid switch across carts (2026-11-24, built and verified):** SC_015's
`actorFollowCamera(VAR_EGO)` at 0x01F7 (`D2 01 00`) becomes
`startScript(93)` (`0A 5D FF`, a same-length source patch; SC_093 is dead in
the game). SC_093, one variant per cart, reads the new kid's region
`Var[308 + VAR_EGO]`:
- a region this cart carries: the original `actorFollowCamera(VAR_EGO)`;
- otherwise: `startScript(30, [0, 93, cart])`, a trip.

A cart carries a region when it holds as many of the region's SC_038
preload rooms as any cart (`REGION_ROOMS` in the tool). The destination's
handshake starts SC_093 with [1]: `actorFollowCamera(VAR_EGO)`, then
SC_015's own verb loop for that kid (bytes 0x0140..0x01F7: verb enables,
Walk to, SC_018/019, `freezeScripts(0)`), since the quiet boot set Zak's.
M5's stopgap hiding Melissa and Leslie (two SC_023 patches) is retired.

VICE: Switch → Melissa on `sanfran` → "Insert the Mars cartridge" →
`mars` boot → room 26 with `VAR_EGO` = 3. Room 26's entry then chains
SC_122, the "The landing site on Mars" opening. It pans to x=720 (the room's
right edge) and waits for `VAR_CAMERA_POS_X == 720`. That looked like a hang
in a 30-second test window, but it completes: the pan takes about 20 s
(160 → 720), then the scene moves on to the hostel (room 185). The pan
speed is SCUMM64's scroll rate, slower than the original's. That is
polish, not a blocker.

**Remaining crossings** (each to be designed so its vignette plays):
- the teleport (SC_165: `loadRoom(Var[172])`,
  `loadRoomWithEgo(Var[134], Var[247])`);
- the desert (`Var[56/57]`);
- Mars travel;
- a kid switch across regions. **Reachable now and wrong:** following a kid
  whose room is not on the cart (checked on `world` with Annie in Cairo and
  Zak in room 1, by SC_029) refuses the room load but still binds the ego,
  so Zak appears in Annie's room. The game stays playable but Zak's recorded
  room is room 1. SC_023's Melissa/Leslie patches do not cover this case.

### Playtest bug: the plane never lands (fixed 2026-11-25, to confirm in play)

From a playtest snapshot (verbs hidden, flight stuck): cutscene counter 1
with no owner, override active, and none of room 11's scripts running.
`Var[322]` = 2 showed the landing had started. The flight timer LS_209 ends
with `chainScript(201, [VAR_OVERRIDE])`, converted to `CHAIN_LOCAL`, which
only rewrites the PC: the slot kept script number 209. LS_201 (the
landing) then does `stopScript(209)` to stop the timer and stopped ITSELF,
before its `endCutscene` and the arrival `loadRoomWithEgo`. ScummVM's
chainScript puts the new number in the slot. New `dialect.chain_local_renames`
(Zak, `GAME_CHAIN_LOCAL_RENAMES`): `OP_CHAIN_LOCAL` looks the target offset
up in the bundle's LS table and renames the slot. Bytecode is unchanged;
other games compile none of it.

The lavatory "It's occupied" (fixed 2026-11-25, to confirm in play): the
sign (248) was really at state 0 in the playtest snapshot, but every room-11
object in EXT2 read $10. Bit 4 is conv_set_state.s's "redundant hide" tag:
LS_200 zeroes the sign, door and bins while they are already hidden, so
they get tagged. `obj_get_state_val` masked $1F, older than that tag, so
scripts saw 16 and the door's LS_217 answered "It's occupied". New
`dialect.state_read_nibble` (Zak): `STATE_READ_MASK` $0F, ScummVM's 0..15.
MI1/MI2/Loom keep $1F, the same latent bug, until their replays gate the
change (deferred by decision).

### Next steps and open items (2026-11-25)

Priority, agreed direction ("a graphically minimal Zak that functions
end to end" before lights):
1. **Trace the rest of the warning allowlist** (`warning_census.json`, 82
   diagnostics in 16 buckets) against the readers of what each drops. The
   blockers of 2026-11-25 all sat in allowlisted buckets with a reason
   nobody had checked.
2. **A full walkthrough on the three carts, recorded as replays** per cart
   segment (MI2's model). No one has played Zak to the credits on these carts.

Open:
- Zak's sprite stays plain after "Put on wet suit" on `world`
  (Var[227] = 37 is set). Recheck now that the unpacker no longer corrupts 21
  costumes; else check costume 37 is baked for that cart.
- Globals get no variable-object class candidates
  (`convert_scripts.py` only scans rooms), so `setClass(VAR_ME, ..)` in a
  global script is dropped. For Zak only SC_075/SC_129 mattered (ported).
- Lights deferred: dark rooms 6, 14 (single screen), 15, 23/220, 24, 53;
  SC_162's flashlight size form (3x3 lighter, 9x7 flashlight).
- MI1/MI2/Loom getState $0F mask (Zak has it): later, replays first.
- Room 26 SC_122 camera pan ~20 s; off-cart kid switch (in progress separately).

### Dropped class writes and unownable pawn-shop items (2026-11-25)

A trace of every class write the converter drops (warning census buckets
`setclass_var_object` / `setclass_no_storage`), read against every test of
the same class. NOTE: dobj.xml `<id>N>` holds object N-1 (build_class_table.py).

Fixed:
- **Wet suit (39) "worn" (class 6).** SC_075 (shared item verbs) sets it
  through VAR_ME, which a global script cannot resolve to a class bit
  (globals are converted with no var-object candidates). Seven scripts test
  it: Mars survival (SC_131, SC_008), room 31's dive, the parachute fall.
  Port patch: SC_075's VAR_ME sites become the literal id; each sits under
  `if (Var[50] == N)` and SC_015 sets VAR_ME to that object. Same for the
  **tool kit (34)** open/closed (DOBJ starts it closed; Close never stuck).
- **DAT recorder (71) class 7** (SC_129, same VAR_ME patch).
- **Class pins** (no other pair's bit moves): 34.6, 14.7 (fish bowl), 71.7,
  57.1. 57.1 is the **yellow crystal's** preposition grant near object 428
  (room 25 LS_202): Zak's preposition_overlay has no free global, but
  SC_021's literal-class tests on a variable object read class bits through
  the converter's classOfIs override.
- **Pawn-shop items could not be owned.** LS_209 buys with
  pickupObject(Var[55]) and the tool kit's contents with pickupObject(Local[1]),
  invisible to the literal owner scan: the tool kit and wet suit were pool ids
  (vm_set_owner16 cannot store their owner), the monkey wrench, duct tape,
  wire cutters and guitar cart-local on sanfran (wiped at a seam).
  `stateful_pins.carried` (gen_object_defs_wholegame.py) makes them
  pickupable: one id on every two-way cart. **Saves made before this are
  refused** (SAVE_MAP_HASH: 12 cart-local objects moved off ids 34..41).

Harmless, left dropped: class 5 (133) on actors (baked statically by M7),
class 23 (never tested), class 1 on the lights 455/465 (clears a clear bit),
class 23 on the ego in room 4.

VICE (sanfran, new game, SC_075 run with Var[50]/Var[52]): Put on wet suit
-> worn, costume 37; Take off -> not worn, costume 1; Open tool kit -> open,
35..38 to Zak; Close -> closed, contents back inside; Open again works.

**Orphan scripts (2026-11-25).** An item whose home room is not on the
current cart had no verb handler there (the wet suit's room 7 is on sanfran
only). All three carts now set `orphan_scripts` (Zak's carts are two-way, so
any cart can be entered carrying another's items), and
`build_orphan_scripts.py` counts `stateful_pins.carried` as ownable. Bundles:
sanfran 20 objects / 1.6 KB, world 52 / 4.0 KB, mars 47 / 3.8 KB (one bank
each). VICE: new game on sanfran, Zak given the wet suit and tool kit, flown
out of Cairo's airport to `world`; both still in the inventory, and "Put on
wet suit" in room 20 runs the room-7 handler from the bundle (worn,
Var[227] = 37). Zak's sprite did not change to the wet-suit costume there:
not checked yet whether costume 37 is baked for `world`.

### Playtest bug: "Use tree branch" never offered "with" (fixed 2026-11-25)

SC_021 picks the preposition an object takes by looping
`classOfIs(Local[0], [Local[1]])` over classes 129..132. SCUMM64's class test
is compiled per literal class, and the converter froze the loop on class 1.
The tree branch's preposition is class 2 (DOBJ 0xc42), so Use ran as a
one-object sentence. A port patch (`tools/games/zak_seams.py sc021_variant`)
unrolls it into four literal tests, same order and last match wins. SC_022
is the only other variable-class test; its class comes from callers (133,
Give) and M5 already handled it. VICE: "Use tree branch with" in room 12.

### The desert and Mars travel (2026-11-25)

There is no new crossing. Earth and Mars connect only through the teleport
and the kid switch (both seamed); each lands the kid on the cart that
carries the destination region. The desert and the pyramid hosts' exits
then stay in their region: room 21's desert goes to Cairo (20) from
Egypt's alias 135 and to 184 from Mars's 183; SC_133's sand-pile scene
borrows host 21's alias 183 for its art on `world`.

As guards, the four variable-target exits that can name a room only some
carts carry go through SC_030's door mode (same-length source patches, as
the airports):
- room 14's door 297 (`Var[56]/[57]`: 13, 166, 197);
- room 21's desert 396 (`Var[56]/[57]`: 20, 184);
- room 23's doorways 403 (`Var[314]/[315]`) and 408 (`Var[324]/[325]`).

On the right cart they load as before; on a wrong one they make a trip
instead of a refused load. Room 24's stairs (`loadRoomWithEgo(...,16,120)`,
explicit x/y, 15 bytes as a seam call) are left: they lead only within the
Mars side. Regression: the teleport test passes with the guards.

### Playtest bug: falling through the bedroom floor (fixed 2026-11-24)

Walking near room 1's door dropped Zak into the secret room: a click on
the strip the rope (110) covers ran the rope's Walk to handler ("Down we
go!", LS_209). In the original the rope starts untouchable (DOBJ class 24;
LS_215 clears it once Zak ties the rope in the hole). SCUMM64's
`_obj_seed_untouchable` deliberately never seeds pool ids (a hold for
MI1's 462 DOBJ class-24 objects), and owner mode made most of Zak's
objects pool ids. New `limits.seed_pool_untouchable` (Zak only,
`GAME_SEED_POOL_UNTOUCH`): a pool id seeds from its pool row of
class_table.bin. Other games assemble none of it. VICE: the same click
leaves Zak in room 1.

### Playtest bug: the bus left without Zak (fixed 2026-11-25)

Paying the fare (room 3's LS_211, the CashCard in the reader) sets
`Var[144 Bit 8 + VAR_EGO]`, and SC_059 moves the kids whose bit is set to
the airport (145). Since M5, `VAR_EGO` is a runtime value, so that write is
an `OP_STBITVAR_V`. Its handler (vm_fetch.s) indexed the packed bit array
with the low byte of the byte offset only. That is fine for the window
games (MI1's bits start at Var[140], offsets < 72). Zak's identity bits
span the whole table, though: 2313 / 8 = 289 wrapped to 33, and the flag
landed in Var[16]'s byte. The bus left, Zak stayed. New generated
`PACKED_BIT_WIDE` (bits-identity games only): the runtime-indexed bit
read/write select the second page. VICE, from a playtest slot-1 save
(loaded through the new boot menu): kazoo, CashCard in the reader, airport
in 5 s.

### Boot menu (MI2's model, built 2026-11-25)

`limits.save_cart_id` + `boot_menu` (as MI2 section 9; `viewer` is an
alias of `sanfran` in the plan). Each cart's SC_002 boot runs the quiet
setup, then:
- a trip in slot 9 for this cart: the arrival;
- otherwise the engine's load menu: `$11` with New game on `sanfran`
  (New game closes the window shade the quiet setup opened, then plays the
  intro), `$10` (Load only) on `world`/`mars`.

A load is a full one (state + saved room), then SC_018/019. VICE: the
playtest slot-1 save loads on `sanfran` at the bus stop. Test drivers use
the menu's own hook (`$0277=')'`, `$0278` 1 = load, `$0279` slot, `$C6`
1): the menu reads the fire button from `$DC00`, not the click latch.

### The teleport (built and verified 2026-11-25)

SC_165 (the crystal with a map; Zak only):
- The departure (float up, sounds) plays where Zak is.
- The arrival load at 0x02B9 is `loadRoomWithEgo(Var[134], Var[247])`;
  it becomes `startScript(30,[Var[247]])` + 3 breakHere (same length; the
  if/else around it jumps across it).
- SC_030's teleport mode (one arg) compares the destination's region:
  - here: the original load, and the arrival continues;
  - elsewhere: stop SC_165 and save a script trip that resumes SC_165 with
    [1]. Its 7-byte prefix jumps to the load, which is local on the
    destination, so the arrival plays there.

Destinations (room 33's map objects): 129 Seattle (6), 130 Mexico (7),
137 Peru (8), 25 the pyramid (17), 193 the Mars face (13). Region → cart
is now weighted (`region_cart`: a preload room counts 1/carts carrying
it), which also corrected the kid switch for region 13.

The trip is saved inside SC_165's cutscene([1]): stopping the script does
not release it, and the mailbox refuses saves in a cutscene. New
`limits.trip_save_in_cutscene` (Zak): the request `$90|slot` (trip save)
and `$C0|slot` (probe) skip the ERR_BUSY rule; an ordinary `$80` save keeps
it. The destination never resumes that cutscene, and the resumed script
rebuilds its own.

VICE, from the playtest slot-1 save on `sanfran`: the map close-up, Mexico,
the departure, "Insert the World cartridge" → `world` boot → room 130
(Mexico's chamber) with Zak, his inventory and the verbs. To test: Zak, the
crystal 57 with class 6 (class-bit global Var[160] bit 10), the map
(object 17 owned, Var[245] set), `$19C1` = 165, then a map location in
the close-up.

### Intro on the `sanfran` cart (2026-11-24)

The intro stopped on the title (room 51): SC_002 waits for
`VAR_MUSIC_TIMER > 4` (and later `>= 24`). Zak FM-Towns' music timer is the
CD timer (ScummVM SoundCD, GF_AUDIOTRACKS). It counts one per frame from the
last track start and keeps counting with or without audio. SCUMM64 copied the
SID driver's song position into Var[14], which is 0 on a silent cart.

The fix is a new game.json `music_timer: "cd"` (default `"sid"`), giving
`GAME_MUSIC_TIMER_CD`. main_loop.s then adds `_frame_elapsed` (20 ms ticks;
ScummVM counts at 60 Hz, and the two waits only need it to advance) to
Var[14]. startSound already zeroes it, as a CD track start does. MI1, MI2
and Loom compile the old copy. Checked in VICE: title, Sphinx head, Mars,
the glasses, the Enquirer office dialogue, then Zak's bedroom (room 1)
with the verb panel.

### The C64 original as the sound source (study, 2026-12-16)

An option for Q1/Q2, not yet decided: the 1988 C64 release (SCUMM v1) has
its own SID music and effects, about 126 resources, and its game logic is
the same game, so its sounds can be paired with the Towns scripts' sound
ids instead of converting fan MIDIs.

- `tools/audio/zak_c64_extract.py` reads the user's `zak1.d64`/`zak2.d64` (path:
  `c64_source_local` in `local.json`; a port of ScummVM's `ScummDiskImage`)
  into `unpacked/c64/`: room files, scripts and object verb code ready for
  `descumm -1`, and the sound resources.
- `tools/audio/zak_c64_sound_match.py` pairs the ids. Room numbers and object ids
  are the same in both releases (global script numbers are not), and for
  most of 6..105 **Towns id = C64 id - 2**, down to arithmetic on ids: the
  Kinshasa dance plays its notes as `+80` on the C64 and `+78` on Towns.
  The airport devotee's tune is C64 96 = Towns 94; the Mars rover's tape
  C64 50/51 = Towns 48/49. The tool confirms each id from the call
  sites' texts, rooms and objects and writes a draft
  (`unpacked/c64/sound_match_draft.json`, 93 of 117 C64 ids) and a
  report; about 20 ids, mostly above 105, need listening. Towns' own room
  music (`Var[302]` = 111..140, CD tracks) has no C64 counterpart.
- `tools/audio/player_sid.py` is a port of ScummVM's `player_sid.cpp` (the
  Lucasfilm C64 driver) that renders any C64 sound to per-frame SID writes,
  then `.sidstream` / PSID / WAV through the existing pipeline. Default
  timing is as composed (NTSC 60 Hz ticks re-timed to 50 Hz frames, pitch
  scaled to the PAL clock); `--pal-original` is what a PAL C64 played.
  Music: theme 95 (85.5 s), ending 102, death 103, then 104 looped by g128.
- The mapping is applied on the resource side (Towns sound N plays C64
  data M), so the Towns scripts stay as they are, including the computed
  and variable ids (DAT recorder, dance notes). `ActorOps Sound(...)` is a
  second path that needs the same table.

- **The reviewed table is curation, so it lives in a recipe:**
  `recipes/reference/c64_sounds.json` (Zak's first recipe). Listening
  showed the C64 effects with no Towns id were not dropped but replaced,
  mostly by CD room music. Towns starts room music by sound id
  (`Var[302]` -> `startSound(Var[305])`), so those ids remap like effects:
  134 (Kinshasa village) -> C64 85, 122 (room 54) -> C64 110, 130 (room 35)
  -> C64 122. Two recipe source patches restore what Towns restructured:
  `c64-intro-snore` (SC_002: the snore as new id 5 in room 58, the theme
  93 moved to room 51 as on the C64) and `c64-jungle-loop` (room 37 LS_202
  plays all three jungle sounds again, new ids 6/7). Towns-only: 2
  (flight noise), 20 (toilet flush). No build consumer reads
  `c64_sounds.json` yet (M8).

  SC_002 is a `scumm_hex` replacement in `patches.json` (the intro plus
  the cart-trip probe), so `build_global_scripts.py` applies the stack's
  find/replace source patches for a replaced script to the replacement too.
  All three carts build with the recipe; not yet played.

Open: the driver's sound table indexes ids 0-127 only (`snd_rom.s`
`snd_start_id`), so room music 130 and 134 (set at run time through
`Var[302]`) are ignored as they stand: recipe patches on their
`Var[302] =` assignments to free ids, or a 256-entry table. Effects stay
single-voice: the C64 effects that use 2-3 voices are folded onto one
(decided 2026-12-16: Zak's audio is minimal). C64 117 (Mars tram) and 123
(keypad) are not placed; check the port against
ScummVM (or the real driver in VICE) beyond listening; decide between
Format A streams (exact, larger) and a register-stream -> Format B
converter for the music; the SID sound table that reads `c64_sounds.json`.

## 5. Decisions (answered 2026-11-23)

- **Q1, music: decided.** Vanilla is silent. Music comes later as a recipe
  of hand-made SID arrangements (the music curation GUI supports them).
  There is no sequenced source in the Towns files to convert.
- **Q2, sound effects: decided.** A small set of SID effects, probably
  converted from fan-made MIDIs; the Towns PCM (about 1 MB) is not used.
  This changes M8 from "silent" to "a small hand-mapped SID effect table".
  Superseded for the source (2026-12-16): the effects and music come from
  the C64 release, as recipe curation; the design proposes vanilla silent,
  to confirm ([plan_zak_sound_table.md](plan_zak_sound_table.md)).
- **Q3, inventory: decided (2026-11-23), 6 rows** as ScummVM's 200-line
  trim (source patches on SC_020 and verb 116, M2).
- **Cart layout: decided (2026-11-24), three carts** (`sanfran`, `world`,
  `mars`); see "Three carts" in §4.
- **Kid sprite colours:** Zak light blue for now; colours are curation work
  ("focus on colors later ... get to a play-testable game first").
- **Q4, F1–F4 kid hotkeys: decided, no.** Switching goes through the
  Switch verb only, as in the original.

---

## 6. Risk register

| # | Risk | Mitigation |
|---|---|---|
| R1 | **Cart split vs switching.** Kids stand in different places, and a switch can jump to any kid's room, which may be on another cart. | Three carts are decided and built. A switch to a kid whose room is on another cart is a swap (auto-save + prompt, MI2's hub mechanism). M5 is tested with kids on one cart; the cross-cart switch belongs to the handshake work after M5. `Var[308+kid]` (each kid's region, compared by SC_015 before SC_038) is the natural signal. |
| R2 | The dispatch sweep regresses MI1 polish (planted rows, ego reveal hold, z-mask) | The `EGO_CMP` macro assembles `cmp #1` for non-dynamic games: MI1/MI2/Loom/Indy3 carts must stay byte-identical (§2.4) |
| R7 | A cutscene path that changes `VAR_EGO` to a kid without `actorFollowCamera`/`loadRoomWithEgo` leaves the wrong actor bound | The "input re-enabled with `Var[1]` != `EGO_BOUND`" log (§2.2); census of the 65 writes in §1.4 |
| R3 | NPC sprite slots too few for multi-kid scenes | M6 (full-size characters) keeps ego + 2 NPCs; planted fallback; half-sprite multiplexer |
| R4 | Converter un-fold grows bytecode (Var[1] reads instead of literals) | Only for dynamic-ego games; measure the global script banks |
| R5 | CD-status polling (SC_009, intro on `VAR_MUSIC_TIMER`) hangs without CD audio | Intro: fixed (`music_timer: "cd"`, 2026-11-24). `startMusic` status answers: M8 |
| R6 | Towns codec 7 decoder bugs (3325 strips) | Compare decoded strips with ScummVM screenshots in M1 |

---

## 7. Evidence

- The scouting scripts and full `descumm -3 -z` dumps of every script were
  written to a job scratch directory (not kept). M0 rebuilds them as a real
  tool.
- The single-ego audit (file:line list, 2026-11-24) is in §2.3. It is
  reproducible by grepping `cmp #1` / `EGO_ACTOR` / `OWNER_PLAYER` /
  `ACTOR_ROOM_TABLE+1` in `src/` and `VAR_EGO` / `== 1` in
  `tools/convert/scumm2mi64/`; read each `cmp #1` in context (most are unrelated).
- Earlier scouting: `plan_indy3_ega_v3.md` §7 (VAR_EGO 63 writes / 711 reads,
  `getActorRoom` 127 uses, 262 owner ops, 52 globals above 255, 156 indexed
  bit vars).
