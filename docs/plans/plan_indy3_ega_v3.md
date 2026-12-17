# Plan — Indiana Jones and the Last Crusade EGA (SCUMM v3old) as SCUMM64's third game

**Status:** early. M0 and M1 done; M2 mostly (2.1, 2.2, 2.7 done; 2.3
getActorX/Y works only with an empty eval stack; 2.4 getStringWidth, 2.6
saveLoadVars and stopObjectScript not done); M3.3: the flashlight engine
exists (`docs/archive/plan_lights.md`; its Phase 6 is untested on Indy3); M4:
the viewer and tour carts boot, no playable boot yet; M5 and M6 partial (6.1-6.3
and 6.7 done); M7-M10 not started. No Indy3-specific work since 2026-10-19.
**Decision:** Indy3 next after Loom, chosen over Zak McKracken
FM-Towns (2026-10-15). Zak needs the "ego is not actor 1" refactor to go
all the way (four switchable characters with persistent cross-room state,
52 globals above 255). Indy3 needs only a contained first step of it. Zak
stays the natural fourth target: see §7.
**Source files:** your copy of the EGA release (`00.lfl`..`99.lfl`, lowercase names,
XOR 0xFF, plus `Indy3.exe`). `00.lfl` md5 `5fbe557049892eb4b709d90916ec97ca`
= ScummVM "indy3 EGA", EN, DOS (`scumm-md5.h:325`). This is **v1.0**: room
64 carries the known bad width 1793 (`room.cpp:699`).
**Not the target:** the **VGA** release (`indy256.exe`, md5 `1875b90f…`, `ScummEngine_v3` +
`GF_OLD256 | GF_FEW_LOCALS`, different container). It was scouted first, and
some numbers below come from it where marked "(VGA)".
**Scouting artefacts** (scratch, not kept): EGA unpack +
`descumm -3 -n` dump of all 539 code blocks; VGA scummrp dump + histograms.
Regenerate them with M1 below; nothing in this plan depends on the scratch
copies.

---

## 0. Executive summary

Indy3 EGA is the cheapest next game SCUMM64 can take on. Indy3 EGA and Loom
EGA run under the **same ScummVM engine profile** (`ScummEngine_v3old`,
flags 0, `detection_tables.h:174` vs `:181`). They share the container, the
opcode table, the costume/graphics/sound formats and every v3 semantic rule
Loom already taught the converter and engine.

- **Assets:** `tools/unpack/unpack_v3.py` unpacks the whole game with a **one-line
  change** (skip charset file `98.LFL`): 88 rooms, 928 objects (626 images),
  131 global + 232 local scripts, 100 costumes (2,114 pictures), 72 sounds,
  **all with an AdLib half**, 0 stale index entries.
- **Scripts:** 96 of 130 shared global scripts are byte-identical to VGA.
  `descumm -3 -n` (Indy3 mode) decodes all but 2 blocks, the junk exit
  scripts of rooms 7 and 8. Plain `-3` fails on 94 files, so Indy3 has real
  dialect quirks of its own.

The work is not formats. It is:

1. **Four Indy3-only operand rules**, all handled by ScummVM through
   `GID_INDY3` checks:
   - `0xAE` wait has no sub-op byte (492 sites);
   - getActorX/Y take a byte operand (106 statements + 109 in expressions);
   - `0x3B` waitForActor really waits (170 sites);
   - `0x4C` waitForSentence (18 sites).

   Each is small. Together they are a **silent-corruption hazard**: the
   reader desyncs without a build error, exactly like the `OPCODE_SIZES`
   invariant in `CONTRIBUTING.md`. They need a parity gate before anything else.
2. **A text-verb interface driven by the scripts.** It looks like MI1's
   interface: sentence line, a 15-verb grid, a 6-slot inventory, verb ids
   1–13 the same as MI1's. But every piece of it is built by script:
   - the inventory is `VerbOps(101..106, Text(getName(Var[83..88])))` in SC_12;
   - the input script (`VAR_VERB_SCRIPT`) is reassigned **91 times**: to 7
     global and 5 room-local scripts by number, and 23 times through a
     variable.

   So it needs a Loom-style personality (route clicks to the game's input
   script) that renders the script's text verbs, not MI1's C-side interface.
3. **Screen layout.** The normal view is `SetScreen(16,144)`: a 128-px room
   with a 16-px text band above. 59 of 88 rooms are 128 px high; 27 are
   176–200 px close-ups with their own SetScreen. SCUMM64 assumes a 144-px view
   at row 0.
4. **Dialogue choices** are text verbs 120–125 with verb script SC_18: 216
   choice texts, **98 longer than 40 columns** (max 63). They need wrapping,
   or lowering onto MI1's dialogue machinery.
5. **The ego is not always actor 1.** 12 scripts set VAR_EGO (to 1, 2, 3, 6,
   7, 8, 10 or a local). Most are short cutscene swaps restored to 1, but
   **Henry is playable**: the "To Indy"/"To Henry" verbs 33/34 switch
   VAR_EGO between actors 1 and 2 from the airport to the zeppelin (§2a,
   Measurement 3). Inventory reads `findInventory(VAR_EGO,…)`. This is the
   first (two-character) step of the ego generalisation Zak needs in full.
6. **Real-time sequences:**
   - fist fights: parallel scripts, digit keys in input area 4, drawBox
     health bars every frame;
   - the biplane: keys 1–9;
   - flashlight darkness: `lights(12,0,0)` in the catacombs, rooms 47/60/66.

   ScummVM has **no** C++ for fights, flight or the diary: it is all
   script. The risk is C64 speed, not semantics.

Audio is in better shape than for Loom: the Format B player shipped
(2026-10-13) and Indy3's AdLib data is the same raw Player_AD format as
Loom's (`sound.cpp:2188`).

**Estimate:** ~3–4 focused months to a full playthrough on 2 carts (raw data
1.82 MB vs Loom's 2.15 MB). The interface and the real-time sequences carry
the uncertainty. First Indy3 room on screen: ~2–3 weeks in, because M1–M2
reuse the Loom pipeline almost unchanged.

---

## 1. Ground truth (measured 2026-10-15 on the EGA files unless marked)

### 1.1 Game shape

| | Indy3 EGA | Loom EGA (for scale) |
|---|---|---|
| Rooms | 88. Heights: 59 × 128 px, 2 × 136, 1 × 176, 10 × 184, 6 × 192, 10 × 200 | 76, all 144 px |
| Room widths | 57 × 320 (counting room 64, stored as 1793), then 480 (6), 640 (6), 960 (7), others up to 1280 | up to 960 |
| Objects | 928 (626 images); max 43 per room (VGA) | 832 (590) |
| Global scripts | 131 (130 shared with VGA + SC_134); 73.4 KB raw (VGA) | 114, 37.7 KB converted |
| Local scripts | 232; max 14 per room (VGA) | 479 |
| Costumes | 100 (2,114 pictures) | 159 |
| Sounds | 72, all with AdLib | 63 |
| Globals | 145 distinct, max **Var[253]**: fits 0..255, no remaps above 255 | 134, max 213 |
| Bit vars | 50 distinct, Bit[1429..1529] → alias **Var[89..95]**, plus computed `Bit[N + Local/Var]` indices | Var[214..221] |
| Locals | up to Local[15] (Local[12..15] in a handful of scripts) | up to Local[13] |
| Actors | VAR_NUM_ACTOR = 12 (VGA) | — |
| Est. carts | 2 | 2 |

### 1.2 Format deltas

None relative to Loom. `tools/unpack/unpack_v3.py` (v3old → MI1-shaped tree,
`plan_loom_ega_v3.md` Appendix A) handles everything after one fix:

- **Charsets live in `99 - no`.LFL** (`resource_v3.cpp:110`): `99.LFL` is
  charset 0 and `98.LFL` charset 1. The tool skips only 99 and crashes
  parsing 98 as a room. Fix: skip 97..99 and export `CH_001.dmp` too.
- **Lowercase file names.** The tool looks for `00.LFL`. Accept either case.
- **Exit scripts of rooms 7, 8 and 21 decode as junk.** In the VGA release
  ScummVM notes room 7's EXCD has no data at all (`script.cpp:1148`). The
  v3old extractor slices EX from its offset to the next mark, so an empty EX
  picks up neighbouring bytes. Verify these three and emit an empty EX.

### 1.3 Dialect deltas beyond Loom (measured, `descumm -3 -n`)

| Construct | Uses | ScummVM | SCUMM64 today |
|---|---|---|---|
| `0xAE` wait = WaitForMessage, **no sub-op byte** | 492 | `script_v5.cpp:3275` (`_opcode = 2` for INDY3 non-Mac) | reader always reads a sub-op (`scumm_disasm.py:1229`, `:2607`): **desync** |
| getActorX/Y `0x43/C3/23/A3` take a **byte** actor | 106 statements + 109 in expressions | `script_v5.cpp:1351`, `:1363` | reads a word: **desync** |
| `0x3B/BB` waitForActor really waits | 170 | `script_v3.cpp:58` (a NOP in Loom) | converter drops it |
| `0x4C` waitForSentence | 18 | `script_v3.cpp:67` | unused by Loom; same meaning as MI1's wait sub-op 4 |
| `0x67/E7` getStringWidth | 4 | `script_v5.cpp:170`, `:330` (not overridden by v3/v4) | reader decodes it as **setState**. A latent bug for every game; same length, so no desync |
| getActorX/Y, getActorWidth, getStringWidth inside expressions | 109+ | v5 expression sub-ops | `ls.py` drops some of these when the eval stack is non-empty (VGA analysis, `ls.py:5049-5093`). The fight AI computes `getActorX(a) - getActorX(b)` |
| `lights(12,0,0)` flashlight / `lights(11,0,0)` | 3 / 5 | `scumm.cpp:3993` flashlight | no flashlight mode — converter drops `lights`; planned in `docs/archive/plan_lights.md`, Phase 6 (room 73 switch uses 0/11 and is in the act-1 slice) |
| SetScreen | (16,144) ×28, (0,200) ×10, (16,200) ×8, (8,200) ×6, (16,152), (16,192), (32,168) | `initScreens` | only `setScreen(0, ≥200)` → fullscreen is honoured (`ls.py:853`) |
| saveLoadVars | 4 | `script_v4.cpp:183`, `:241` (IQ series file) | not implemented |
| VAR_EGO writes | 21, in 12 scripts | — | the converter folds `Var[1]` to literal 1 (`ls.py:2102`) |

Everything in Loom's Appendix B applies unchanged (setBoxFlags 99 uses,
roomOps operand order, bit-var aliasing, FF07, v3 override rules,
`setClass(actor,0)`, input click code 0).

**Not applicable to EGA:** `GF_FEW_LOCALS` (the `& 0xF` local mask) is a
VGA-only flag. The EGA scripts use plain local indices; the only
out-of-range locals come from the junk exit scripts above.

### 1.4 Engine variables and boot

From SC_1:

- `VAR_EGO = 1`, `VAR_VERB_SCRIPT = 8`, `VAR_SENTENCE_SCRIPT = 2`,
  `VAR_INVENTORY_SCRIPT = 12`;
- `VAR_TIMER_NEXT = 6`, `VAR_CUTSCENEEXIT_KEY = 27`, `VAR_PAUSE_KEY = 32`,
  `VAR_RESTART_KEY = 322`.

Engine variables read or written by script include:

- VAR_MACHINE_SPEED (42);
- VAR_VIDEOMODE (19) and VAR_SOUNDCARD (15), which scripts branch on, so
  boot them to EGA/AdLib values (`vars.cpp`);
- VAR_MUSIC_TIMER (10);
- VAR_TMR_1/2 (10);
- VAR_CURRENT_LIGHTS.

`VAR_VERB_SCRIPT` targets, with counts:

| Target | Writes |
|---|---|
| 4 | 22 |
| 18 (dialogue) | 18 |
| 28 | 7 |
| 97 | 3 |
| 10 | 2 |
| 19 (fights) | 1 |
| 8 | 1 |
| LS_200–206 | 14 |
| a Local or Var | 23 |

### 1.5 `GID_INDY3` special cases in ScummVM (86 hits; VGA scouting, re-checked for EGA)

- **(a) Engine semantics to implement:**
  - 0xAE / getActorX/Y / waitForActor (§1.3);
  - IQ series persistence (`script_v4.cpp:183,241`, `script_v5.cpp:2975`,
    `scumm.cpp:3648`);
  - save room 14 (`script_v4.cpp:414`), replaced by SCUMM64's F5 menu (as for
    Loom's room 70);
  - extra timers (`scumm.cpp:3001`; Var[39..41] have 0 script references,
    so these are droppable).
- **(b) Script fixes → `data/indy3-ega/patches.json`:**
  - Hitler meeting box matrix, room 46 (`boxes.cpp:788`), game-breaking;
  - IQ allocation (`script_v4.cpp:79`, `script_v5.cpp:2928`);
  - catacomb object name, room 59 (`string.cpp:1897`);
  - actor 2 costume 7 in room 12 (`actor.cpp:441`);
  - room 64 width 1793 → 320 (`room.cpp:699`, **this copy has it**).
- **(c) Platform only** (Mac GUI, Towns, Amiga, CJK, Steam): about 52.
  Ignore.
- **(d) Cosmetic:**
  - tapestry (`object.cpp:714`);
  - Grail animation restored content (`script_v5.cpp:1080`);
  - ScummVM's 'i' IQ dialog (`input.cpp:945`, not in the original).

  Optional.

---

## 2. Principles

1. **Reuse Loom's v3old pipeline verbatim.** Every Indy3 delta is a dialect
   flag in `game.json` (`"dialect": {"indy3_wait": true, …}`), never an
   `if game == "indy3"` in a tool. Per `CONTRIBUTING.md`, the engine must not name
   Indy3 scripts, rooms or objects.
2. **The interface belongs to the scripts.** Indy3 defines, names, places
   and switches its own verbs. SCUMM64 renders what the script asks for: the
   generic text-verb table, as for Loom's image verbs. It does not copy
   MI1's C-side grid.
3. **Generalise the ego once, in a way Zak can extend.** Indy3's needs
   (cutscene ego swaps, inventory by `VAR_EGO`) are the first step; design
   the data paths so four persistent characters are an extension, not a
   rewrite.
4. **Gate silent corruption first.** No Indy3 conversion work before
   `descumm -3 -n` offset parity passes on every block (Loom's `xcheck3.py`
   pattern, M0.8 there).

---

## 2a. First playable slice: act 1 (measured 2026-10-16)

Goal: the smallest build that is recognisably Indy3 and playable. SC_1
boots and the copy-protection quiz is bypassed. Indy walks and the verbs
work: look, pick up, open and talk reach the game's own scripts, and the
inventory shows what he carries. Room exits work from the locker room to
the flight to Venice. One cart, audio off. No fights, IQ score, flashlight,
music or Henry.

### Method

- The EGA files were unpacked into a scratch tree with `unpack_v3.py`,
  with the M1.1 fixes applied by hand: charset files 97..99 skipped, file
  names upper-cased. The repo tool is unchanged.
- Every code block was disassembled with `descumm -3 -n`. That covers 131
  globals, the local, entry and exit scripts, and the object handlers
  (`OC`, through `-4 -n`). All decode except room 8's junk exit script and
  one local script, LS_203 in room 14.
- A regex graph over `loadRoomWithEgo`, `putActorInRoom(1|VAR_EGO)`,
  `loadRoom` and `startScript`/`chainScript` gave the room transitions.
  Computed rooms (`loadRoom(Local[0])`) were checked by hand.
- `room_graph.py` was **not** used. It reads through `scumm_reader`, which
  still has the 0xAE and getActorX operand bugs (M0).

Counts differ slightly from §1.3 (WaitForMessage 525 vs 492, waitForActor
195 vs 170, waitForSentence 19 vs 18). This count includes the object
handlers. The M0 gate makes the exact number moot.

### Measurement 1: the rooms of act 1

The act runs from `SC_119` (start of play: `VAR_VERB_SCRIPT = 4`, Indy in
room 73) to `SC_091` (the flight-map cutscene, then room 15, the Venice
piazza). Over room exits only, Barnett College and Henry's house form a
closed set. Room 6's exit to 15 is the travel menu (verbs 90–92, LS_200),
the act's end.

**Playable rooms, all 128 px high:**

| Room | What | Width |
|---|---|---|
| 73 | locker room: boxing ring, bell, light switch; start of play | 480 |
| 1 | college corridor: trophy case, bulletin board, gym | 960 |
| 3 | classroom with the students | 320 |
| 2 | Indy's office: mail, package, the Grail-diary object | 320 |
| 4 | office back door | 320 |
| 6 | street outside Henry's house; travel menu, goons | 568 |
| 7 | Henry's house, ransacked: Chuck the plant, bookcase | 480 |
| 9 | Donovan's penthouse (cutscene, SC_073) | 640 |

**Cutscene-only rooms:**

| Room | Size | SetScreen | Role | In the slice |
|---|---|---|---|---|
| 76, 79 | 320×136, 1280×136 | (16,152), (32,168) | intro credits, SC_1 | 136 px, so they fit a 144 view; skippable through SC_1's override |
| 92 | 320×200 | (8,200) | copy-protection quiz | patched out (Measurement 2) |
| 68 | 320×200 | (0,200) | flight map, SC_091 | the slice's end; override skips it |
| 14 | — | — | save/load room (SC_9) | F5 menu replaces it (M9) |
| 8 | 320×200 | (0,200) | full-screen SC_83 screen (reached from the fights) | not reached in the slice |

**Consequence for the screen (M3.1/3.2):** every playable act-1 room is
128 px with the standard `SetScreen(16,144)`. The slice therefore needs no
viewport work:

- Pad each 128-px room with 16 blank rows at the **bottom**, so the
  converter emits the fixed 144-row format (`build_room.py:64`).
- Room coordinates then equal screen coordinates. No script, box, object
  or actor Y changes.
- Speech goes in the blank band through the text-position slots
  (`OP_TEXT_SLOT`).
- The room sits 16 px higher than in the original.

The real viewport generalisation (M3.1), and with it the 27 tall
close-ups, is only needed from Venice on. The first close-ups there are
the Grail diary (rooms 75/69/90, `LF_002_OC_0068`) and the catacombs.

**Other features act 1 touches:**

| Feature | Where | Slice? |
|---|---|---|
| fight engine (SC_35) | boxing coach, `LF_073_LS_203` → SC_111 | optional; leave it out |
| dialogue choices (verbs 120–125, `VAR_VERB_SCRIPT = 18`) | only SC_111 (the coach) | out |
| `lights(0,0,0)` | light switch in room 73 (`OC_0837`) | plain darkness; the existing `lights` path |
| `drawBox` | SC_1, SC_8 (blank a band when VAR_ROOM == 6) | cosmetic |
| `saveVerbs` / `restoreVerbs` | SC_021 and room 6's travel menu | **required**, see below |

Dialect ops in the act-1 code alone: WaitForMessage 60, waitForActor 30,
waitForSentence 4, getActorX/Y 13, getStringWidth 0. The act uses every
quirk, so M0 stays first.

### Measurement 2: the copy protection fires at boot

`Bit[1508]` is not a lock in the startup scripts; it is the **result** of
a quiz.

- **The quiz:** the last part of SC_1 (after "I need that translation you
  were going to do for me") loads **room 92**. That is the Grail-diary
  translation quiz: entry script `VAR_VERB_SCRIPT = 200`, local script
  LS_204 checks four answers against Var[99..102], three tries. On any
  failure it sets `Bit[1508] = 1`.
- **Two routes to it:** SC_1's override path and SC_8 (the intro verb
  script, the skip-intro key) both reach room 92. Skipping the intro does
  not skip the quiz.
- **A failure does not stop the game; it turns on "demo mode":**
  - SC_119 prints string 6, "Demo mode, Save/Load disabled.";
  - room 6 hides "To the Plane to Venice" (LS_200);
  - Donovan rejects the translation (SC_073 runs room 9's LS_200, not
    LS_201);
  - SC_024 also branches on the bit.

  So a failed quiz ends the game at the end of act 1.
- **Bypass:**
  - Patch out the room-92 visits in SC_1 and SC_8. `Bit[1508]` starts at
    0, so nothing else changes.
  - Alternatively, make room 92's entry script set `Var[57] = 1` and
    stop.

  Both are `patches.json` work. This replaces M2.7's "gate in
  SC_1/24/73/119 and room 6" reading.

### Measurement 3: VAR_EGO in act 1, and Henry

- **Act 1:** one swap, in SC_073. On the street, a goon "asks" Indy to
  come along:
  - `VAR_EGO = 10`, then `doSentence(1,127,0)` (verb 1, object 127), so
    the sentence script walks **the goon** to the door and opens it;
  - `waitForSentence`;
  - `VAR_EGO = 1` again before the penthouse.

  It is inside a cutscene. With VAR_EGO folded to 1, Indy opens the door
  himself: a cosmetic error that does not block anything. **The slice
  keeps the fold.**
- **Correction to M5: Henry is a playable character.** The plan called the
  12 VAR_EGO scripts "mostly short cutscene swaps"; one of them is not:
  - SC_096 defines verbs 33 "To Indy" and 34 "To Henry" in the same grid
    slot;
  - the sentence script SC_002 handles verbs 33..40 by
    `VAR_EGO = verb − 32` (followed by `startScript(113)` and
    `actorFollowCamera(VAR_EGO)`);
  - SC_113 shows the right one when Var[64] is set;
  - Var[64] is set in room 35 (the airport), rooms 39/41 (the zeppelin),
    SC_085 and SC_092, and cleared in room 25 (`OC_0363`) and room 41's
    entry script.

  From the castle escape to the zeppelin, input really does pass to
  actor 2:
  - SC_002 walks `Local[3] = VAR_EGO`, so whichever character is ego
    walks;
  - the inventory is read by `findInventory(VAR_EGO, …)`.

  M5 is therefore a real (two-character) switch, the first half of what
  Zak needs. It is still not part of act 1.

### A gap the measurements exposed: saveVerbs / restoreVerbs

The reader decodes `0xAB` (`save_restore_verbs`, `tools/convert/re/scumm_disasm.py`),
but `tools/convert/scumm2mi64/` never lowers it. MI1 does not need it because its C
interface hides and shows itself. Indy3 hides its whole interface through
SC_021, which nearly every cutscene starts:

- mode 1 saves verbs 1–13, 101–108, 32–34 and 100;
- mode 2 deletes 119–125 and 90–92, restores the rest and reruns SC_113
  and SC_12.

The act-1 travel menu in room 6 uses saveVerbs/restoreVerbs on verbs
90–92. That is 18 blocks in all. A script-driven verb renderer needs a
saved/hidden state per verb in `verb_table` and the two ops (ScummVM
`o5_saveRestoreVerbs`). This is an M6 item for the slice (6.7 below), not
a later one.

### The slice, in order

| # | Step | From | Notes |
|---|---|---|---|
| S1 | Reader dialect + parity gate | M0 (all) | non-negotiable; act 1 hits every quirk |
| S2 | Unpack fixes, `data/indy3-ega/`, global placement | M1.1, 1.2, 1.4 | the 1.1 fixes are proven in scratch |
| S3 | waitForActor, waitForSentence, boot engine vars, copy-protection patch | M2.1, 2.2, 2.7 (patch per Measurement 2), M3.4, 3.5 | VAR_EGO stays folded; getActorX in expressions deferred |
| S4 | 128-px rooms padded to 144 at the bottom; costumes; Indy + act-1 NPC curation | M4 (viewer cart → tour cart over rooms 73/1/2/3/4/6/7/9), part of M7 | intro rooms 76/79 (136 px) fit too, or override them |
| S5 | Interface personality: clicks → `Var[VAR_VERB_SCRIPT]`; text-verb renderer for verb_table (15 grid verbs at y152–168, sentence verb 100 at y144, inventory 101–106 via `Text(getName(Var[83..88]))` and the existing `VERB_TEXT_NAMEVAR`, arrows 107/108); saveVerbs/restoreVerbs | M6.1, 6.2, 6.3, 6.7 | the long pole; also unblocks retiring MI1's C interface |
| S6 | Room-6 travel menu (verbs 90–92 via LS_200, `VAR_VERB_SCRIPT = 201`) and the SC_073/SC_091 end-of-act cutscenes | — | proves a room-local verb script and save/restore end to end |
| S7 | Single cart: act-1 rooms + views 76/79/68 | M10 (subset) | audio off; heed the audio:false sound-table trap (2026-10-13) |

Deferred past the slice: M3.1/3.2 (tall rooms), M3.3 flashlight, M5 (Henry),
M6.4 dialogue choices, M6.5 fight keys, M7 fights/biplane, M8 audio, M9 IQ,
M10 seam.

---

## 3. Milestones

### M0 — Reader dialect + parity gate · ~1 week

| # | Item | Size |
|---|---|---|
| 0.1 | `scumm_disasm.py` dialect flag `indy3`: `0xAE` = WaitForMessage with no sub-op; `0x43/C3/23/A3` byte actor operand | S |
| 0.2 | Fix `0x67/E7` → getStringWidth for **all** games. Re-run the MI1 and Loom parity gates to prove neither uses it (if one does, it was silently misconverted) | S |
| 0.3 | Offset-parity checker vs `descumm -3 -n` over all 539 code blocks + OC handlers; wire into the Indy3 regen recipe | S |
| 0.4 | Update `OPCODE_SIZES` (`tools/convert/scumm2mi64/util.py`) for any new emitted forms (§ Critical Converter Invariant) | S |

**M0 status (2026-10-16): DONE. Reader parity is 0 desynced segments for
all three games:**

| Game | Segments | Instructions | Desynced |
|---|---|---|---|
| Indy3 | 1,323 | 20,202 | 0 (was 122) |
| Loom | 1,371 | 25,358 | 0 |
| MI1 | 1,936 | 40,109 | 0 |

- **0.1, dialect flags:** game.json `"dialect"` holds per-game operand rules
  that ScummVM keys on GID_INDY3, not on the version:
  - `wait_no_subop`: 0xAE is WaitForMessage with no sub-op;
  - `actor_xy_byte`: getActorX/Y take a var-or-byte actor;
  - `descumm_flags: ["-n"]`, used by the parity checker.

  `scumm_reader.make_reader` passes the reader flags to
  `ScummV5Reader(dialect=…)`, which rejects unknown names. The engine never
  sees the flags.
- **Two reader bugs that were not Indy3 rules** (MI1 and Loom never emit
  these opcodes, so their gates could not see them):
  - **0x73/0xF3 are roomOps** (script_v5.cpp:185/345). The reader routed
    them to actorOps. The opcode bits select var operands for v3's
    params-before-sub-op read. Indy3 has 13 sites (`SetPalColor(0,Local[0])`
    fade loops in rooms 69/74/75/80/90 and the diary close-up).
  - **0x6E/0xEE stopObjectScript** was not decoded at all. Indy3 has 7
    sites.
- **0.2, getStringWidth:** 0x67/0xE7 now decode as `get_string_width`
  (result + var-or-byte string slot), for all games. The plan's "same
  length, no desync" claim is wrong: **0x67** is 3 bytes, but read as
  setState it took 4. Only 0xE7 has the same length.
  - Indy3 has 4 sites.
  - Loom has 1, room 70 LS_201 (the save screen SCUMM64's F5 menu replaces),
    decoded until now as `setState(Var[167], Local[5])`. The converter
    dropped it either way, so room 70's `scripts.json` is byte-identical.
    The new "DROPPED get_string_width" diagnostic has a census bucket
    (`data/loom-ega/warning_census.json`).
  - MI1 has 0 sites.
- **0.3, parity gate:** `tools/checks/check_reader_parity.py` already existed. It
  now passes `descumm_flags` and runs on Indy3 through `make check-reader
  GAME=indy3-ega` and the `.reader_parity.$(GAME).ok` stamp that guards
  script regen.
- **0.4, `OPCODE_SIZES`:** nothing to update. The reader change emits no
  new SCUMM64 forms.
- **What the converter does with the new types today:**
  - `get_string_width` and the result-writing getActorX/Y sites are
    dropped with a "DROPPED" warning;
  - `stop_object_script` is dropped **silently** (it writes no variable).
    M2 must lower it or make the census see it.
- **Census of decoded sites (reachable code):**
  - Indy3: WaitForMessage 525, getActorX 82, getActorY 34.
  - Loom and MI1 decode identically to before, except Loom's one
    getStringWidth.
- **Offset parity limits:** it proves lengths, not meanings. Opcode names
  decoded at the right length but wrongly are invisible to it, as 0xE7
  was. No reader instruction or sub-op decodes as "unknown" in any of the
  three games.

### M1 — Extraction & scaffolding · ~1 week

| # | Item | Size |
|---|---|---|
| 1.1 | `unpack_v3.py`: skip charset files 97..99 and export each as `CH_00n.dmp`; case-insensitive `NN.LFL`; empty-EX detection (rooms 7/8/21) | S |
| 1.2 | `data/indy3-ega/`: `game.json` (scumm_version 3, `ScummEngine_v3old`, dialect flags, `ui_personality: "indy3"`, x_scale 0.5), `patches.json`, `regenerate_{rooms,scripts}.sh` | S |
| 1.3 | `--check-scummrp` cross-check (`scummrp -g indy3`, the EGA id in scummrp 0.6.0) | S |
| 1.4 | Global-space placement: `check_global_space.py --propose`. Indy3's bits alias Var[89..95] (base 0); MI1's placement collides with high-local pool slot 91, so allocate per game, as Loom's §M2.5 did | S |

**M1 status (2026-10-16): 1.1 and 1.3 done; 1.2 partial; 1.4 measured but
not pinned.**

- **1.1, `tools/unpack/unpack_v3.py`:**
  - **Rooms:** taken from the index's room directory (disk byte ≠ 0xFF),
    so charset files are never parsed as rooms.
  - **Charsets:** charset N = `(99−N).LFL`, plain (ScummVM
    `ScummEngine_v3::loadCharset`); Indy3 exports `CH_000` and `CH_001`.
  - **File names:** `NN.LFL` or `nn.lfl`.
  - **EN/EX offset 0:** means "none" (ScummVM skips a zero `_EXCD_offs`)
    and becomes a lone `stopObjectCode`. Indy3 rooms 7, 8 and 21 are the
    plan's three junk exit scripts. **Loom room 55** has it too, which was
    unknown: Loom's converted room 55 currently runs junk on exit (a stray
    `startSound(18)` sliced from the room header). Loom's next
    `make GAME=loom-ega unpack` + script regen picks the fix up; otherwise
    Loom's tree is byte-identical.
  - **Object-image ownership:** among objects of the image's width, the one
    whose height decodes every EGA strip to exactly its end now wins
    (`strips_fit`). Before, the last one won. Rooms 21 and 73 share one
    image between a 72/16-px object and a 128/24-px one; the scripts draw
    the short ones (obj 314, the mallet 836).
- **1.3:** `scummrp -g indy3` cross-check PASS in 88/88 rooms. Run it as:
  - copy the LFLs with upper-case names;
  - `scummrp -g indy3 -p DIR -d DUMP -o`;
  - `unpack_v3.py --check-scummrp DUMP`.

  Decoded room art checked by eye: rooms 73 and 2.
- **1.2:**
  - **Done:** `data/indy3-ega/game.json` (extract, provisional ego,
    boot_vars, dialect notes), a `patches.json` skeleton with only
    `source_patches`, and `data/indy3-ega/unpacked/` gitignored.
  - **No `ui_personality`:** the indy3 personality does not exist yet (M6).
  - **Missing `patches.json` sections are deliberate:** they are M2
    decisions, and the missing sections fail loudly.
  - **No `regenerate_{rooms,scripts}.sh` yet:** the rooms recipe depends on
    the 128→144 padding (§2a step S4), and Loom also added its recipes at
    M4.
- **1.4:** the footprint is in game.json `_global_space_note`.
  - **Scan:** `descumm`, because the repo scanner desyncs on Indy3 until
    M0.
  - **Footprint:** 210 of Var[0..255] are used, plus bits at Var[89..95].
  - **Free slots ≥ 54:** only 189, 240, 254 and 255 are clearly free;
    96–98 are free only if the inventory array's index stays below 13.
  - **Consequence:** Loom's placement takes 14 slots, so Indy3 needs
    index-range proofs or engine-range slots. Pin after M0, with class_alloc
    sizing class_bits.

### M2 — Converter dialect · ~2 weeks

| # | Item | Size |
|---|---|---|
| 2.1 | Lower `0x3B` waitForActor to the existing wait-for-actor VM op (dialect flag; a NOP for Loom) | S |
| 2.2 | Lower `0x4C` waitForSentence to MI1's wait sub-op 4 | S |
| 2.3 | Expressions with embedded getActorX/Y, getActorWidth, getStringWidth on a non-empty eval stack: emit the real ops instead of dropping them. **Needed for the fight AI** | M |
| 2.4 | getStringWidth VM op (charset-width sum; the script uses it to centre text) | S |
| 2.5 | `VAR_EGO` stops being folded to the literal 1 where the script writes it (§M5) | M |
| 2.6 | saveLoadVars sub-op 2 (IQ series string): either fold into the SCUMM64 save slot or no-op with the episode IQ kept in the normal save. **Decision Q2** | S |
| 2.7 | patches.json: the 5 (b) fixes + copy-protection bypass. On EGA the quiz is room 92, visited from SC_1 and SC_8; failing it sets Bit[1508] = "demo mode", which blocks the flight to Venice. Patch out the room-92 visits (§2a, Measurement 2) | S |

**M2 status (2026-10-18): started. The converter configuration exists and
the global space fits; `build_global_scripts.py` runs end to end (131
scripts, 44 warnings for S3).**

- **Done:**
  - `game.json` `global_space` is pinned (2026-10-18): `class_bits`
    `[254, 44, 45]`, `arg_overflow` `[17, 18]`; `class_bit_map.json` is
    generated (45 pairs, 5 boot seeds); `check_global_space.py` passes and
    `global_registry` is disjoint. Free: 13, 27, 40, 41 — nothing ≥ 54, so
    `limits.saveload_*` is 0 (disabled) until M9;
  - `game.json` `limits` (`max_local` 15, `local_frames` 5, object
    capacities provisional as Loom's were) and `gscript_first_bank`;
  - **global scripts take > 5 args:** SC_89 (7, from SC_084/091/110) and
    SC_132 (6, from SC_131) get `arg_overflow` slots through
    `high_locals.global_arg_overflow()`; the old cap dropped the extra args
    silently (`plan_vm_high_locals.md` §0 step 5);
  - **S3 (2026-10-18):**
    - **2.1 waitForActor:** v3's own `0x3B` (reader `wait_for_actor`) is
      lowered to the VM's `OP_WAIT WAIT_ACTOR` when `game.json`
      `dialect.wait_for_actor_waits` is true (Indy3; Loom declares it
      false and keeps emitting nothing, as ScummVM's `o3_waitForActor`
      is a NOP there). Same operand rules as the 0xAE sub-op: literal,
      VAR_EGO, or a local assumed to be the ego. 90 `WAIT_ACTOR` pairs in
      the global scripts, 46 scripts changed.
    - **2.2 waitForSentence:** `0x4C` (`wait_for_sentence`) →
      `OP_WAIT WAIT_SENTENCE` in ls.py and oc.py (15 in the globals,
      SC_073's goon scene among them).
    - **stopObjectScript:** still no VM op; now dropped **loudly**
      (`WARNING: DROPPED stop_object_script`) in ls.py/oc.py. 7 sites:
      rooms 37/54 OC handlers stopping a sibling object's script, SC_049
      obj 572 — none in act 1.
    - **2.7 copy protection:** `patches.json` `source_patches` turn both
      of SC_1's `loadRoom(92); breakHere; unless (Var[57]) goto -6` and
      SC_8's `loadRoom(92)` + wait loop into `breakHere`s and a
      fall-through `unless … goto +0`. Room 92 is never entered, so
      Bit[1508] (demo mode) is never set. Reader parity stays 0 desynced
      with the patches applied; SC_1's converted bytecode has no
      `LDROOM 92`.
    - **3.4 VAR_MACHINE_SPEED:** seeded 200 in `boot_vars` (the middle of
      the scripts' three bands: no optional extras, animations and camera
      pans kept) and the intro's `VAR_MACHINE_SPEED = VAR_TMR_1` benchmark
      patched to a self-assignment so the seed survives (SCUMM64 ticks no
      timers: `script_timers` count 0, as MI1). PROVISIONAL on taste.
    - **3.5 keys:** untouched — the key → input-script path is S5's
      (`key_input`, M6).
    - Converter warning baseline for the global scripts: 45 (20
      recursive `startScript` collapses, 19 `setClass` drops, 3
      `saveLoadGame`, 2 `getActorWidth`, 1 `stopObjectScript`).
  - `patches.json` declares every section the converter requires, with the
    undecided ones marked PROVISIONAL;
  - `global_remap`: 20/21 (virtual mouse) → 46/47, 22
    (VAR_ROOM_RESOURCE) → 98, 24 (cutscene-exit key) → 15.
- **descumm's v3 variable names are not ScummVM's.** It prints raw Var[41]
  as `VAR_TALK_ACTOR`. The pre-M0 footprint in this plan used those names,
  so trust only raw ids (`check_global_space.py`). Var[39..41] are timers
  the original engine ticks for Indy3 DOS (ScummVM `scumm.cpp:3001`); only
  room 92's copy-protection seed reads one (41).
- **Global space (resolved 2026-10-18 by the VM frame pool; history
  below).**
  - Raw scan: 209 of 256 globals used. After the roles above, 5 slots are
    left: 13, 17, 18, 27, 40 (plus 44, 45 and, once room 92 is patched
    out, 41 — the 2026-10-18 scan of Var[0..59] against `src/` found them
    unreferenced by both the scripts and the engine).
  - **Class bits:** `class_alloc` places 22 runtime bits and runs out with
    23 pairs left, so ≈45 bits are needed (about two more globals beyond
    Var[254] and the 11 spare bits in the bit window).
  - **High locals:** 15 scripts use Local[7+]:
    - SC_2 and SC_4 (the sentence and verb scripts: they run on every
      click, so each needs its own dedicated slot);
    - SC_56 (Local[7..12]), **started twice in parallel** by SC_073 in
      act 1, so a shared-globals pool is wrong for it even with room to
      spare;
    - SC_89 (Local[7..15], the flight-map animator);
    - SC_9, SC_25, SC_35, SC_36, SC_63, SC_88, SC_110, SC_119, SC_131,
      SC_132, and room 70 LS_202.

    That needs ≥ 2 dedicated slots plus a ≥ 9-slot pool. 5 slots cannot
    hold it.
  - **Decision (2026-10-16):** hold the locals in the VM.
    Design: `docs/archive/plan_vm_high_locals.md`. **Built 2026-10-17:** a pool of per-instance frames at `$1D46-$1D9F` (no RAM
    eviction was needed), `OP_LOCALS` at the start of a script with
    Local[7+]; `high_local_pool` is retired and Indy3's globals are no
    longer needed for locals. Indy3's `limits` and `arg_overflow` landed
    2026-10-18 (step 5).
- **Engine/game coupling found (M3 audit):**
  - the engine writes MI1's globals by fixed address: Var[108]/[110]
    (sentence objects), [180]/[181] (remembered verb), [23] (verb target),
    [113] (room change), [255] (print capture). Re-measured 2026-10-18
    after verb-labels steps 4–5: [252]/[253] (walk coordinates) are gone;
    the rest remain in `vm_tick_phase1.s`, `verb_dispatch.s`,
    `obj_class.s`, `game_change_room.s`, `vm_rom.c`, `game.c` and
    `bmptext_font.s` (`pers/mi1/ui_pers.c`'s uses are MI1's own);
  - Indy3's scripts use 108, 110, 113, 180 and 181 as ordinary variables;
  - every such write must be MI1-personality-only or relocated through
    `global_space` before Indy3 runs.

  **Resolved 2026-10-18.** The addresses are game data now:
  - `game.json` **`sentence_vars`** (verb/obj1/obj2, awaiting,
    default_verb, hover_obj, remembered_verb) → `GS_SENT_*` in
    `game_limits.{h,inc}`; every engine write is `#if`/`.if`-guarded and a
    `null` slot compiles it out. MI1 declares 107–111/180/181; **Indy3
    declares 59–61** (its SC_004 does `doSentence(Var[59],Var[60],Var[61])`)
    and null for the rest (census question: whether its SC_2 wants the
    SC_011-style reset at all); Loom all null. The converter's doSentence
    lowering (bare `OP_DO_SENTENCE`, `doSentence(STOP)`) reads the same
    section (`game_config.sentence_var`).
  - `global_space.print_capture` → `PRINT_CAPTURE_ADDR` (was a hardcoded
    `$CE1E` = Var[255]). MI1 moved it to Var[67]: Var[255] is where its
    `global_remap` sends SCUMM Var[146], SC_037's table base, so every
    print had been clobbering it.
  - The sentence-line change detector left `game.c` for the MI1
    personality (`ui_sentence_poll`, a new `ui.h` hook; Loom stubs it).
  - Var[113] was already `GAME_PORTED_WALKTO_OBJ_ADDR` / `GAME_WALKTO_OBJ_ADDR`
    (the `$CD02` was a comment); Var[22]/[23] are the engine's arg-staging
    window (`ENGINE_FIXED_ARG_STAGING`), which Indy3's `global_remap`
    already keeps clear.
  - Gates: MI1 Bank 17/18 ROM images byte-identical with the old slots,
    and exactly the six address operands differ after the Var[67] move;
    MI1 script regen byte-identical; Loom builds with the writes
    assembled out. CONTRIBUTING.md "Engine vs Game Separation" documents the
    rule.
- **Engine must maintain VAR_ROOM_RESOURCE** (now Var[98]) at room change.
  SCUMM64 models it for no game today.

### M3 — Engine core · ~2–3 weeks (parallel with M2)

| # | Item | Size |
|---|---|---|
| 3.1 | **Viewport generalisation:** view top/bottom from SetScreen. The normal view is rows 2–17 (128 px at y16) with a 2-row text band at rows 0–1; full-screen close-ups at (0,200)/(8,200)/(16,200)/(16,192); odd ones (32,168), (16,152). Touches the bitmap row base, z-mask rows, sprite Y origin, the hotspot grid origin and the text band | M–L |
| 3.2 | Short rooms (128/136 px) in the room builder and column packer (Loom and MI1 are 144 everywhere) | M |
| 3.3 | Flashlight mode `lights(12)`: darkness except a box around the cursor/ego (`scumm.cpp:3993`). On C64: blank colour RAM outside a window, restore on move. Three catacomb rooms | M–L |
| 3.4 | Engine vars at boot: VAR_VIDEOMODE / VAR_SOUNDCARD to the EGA/AdLib values the scripts branch on; VAR_MACHINE_SPEED | S |
| 3.5 | VAR_RESTART_KEY 322 / VAR_PAUSE_KEY / cutscene-exit key mapping | S |

### M4 — Rooms, objects, first boot · ~2–3 weeks

Same shape as Loom M4: viewer cart with one 128-px room, then a tour cart
across room heights (128, 184, 200) to prove M3.1/3.2, then SC_1 boot to the
first playable room.

**S4 status (2026-10-18): the pipeline is in place up to the object-state
model, which is the first design decision.**

- **Rooms (4.1):** `data/indy3-ega/regenerate_rooms.sh` (Loom's recipe;
  no resource-only rooms, no yuv rooms yet, no verb-image step) converts
  the eight act-1 rooms (73, 1, 2, 3, 4, 6, 7, 9) through the unmodified
  `convert_room.py` path: `room.json`, walkboxes, objects, `view.png`,
  `zplane.png`, `.objimg` sidecars. 128-px rooms are padded to 200 rows at
  the top-left by the quantizer step, so the C64's 144-row bitmap holds
  the room plus 16 blank rows at the bottom — exactly §2a's plan. The
  locker room eyeballs fine (C64 palette, EGA blue/purple). `rooms/` is
  derived and untracked, as Loom's.
- **Scripts recipe:** `regenerate_scripts.sh` (Loom's), with a
  `warning_census.json` skeleton to author from `--propose`.
- **Engine-build manifest** (`game.json`): `ui_personality` **loom**
  (provisional: the no-C-interface personality, until the generic
  text-verb renderer of M6), `ui_strip script`, `text` (wrap 40,
  VAR_CHARINC 37, position pos), `object_scan` (reader; talk 13, give
  3), `input_script_fallback 0`, `inventory_script_var 34`, `room_hooks`
  (run; VAR_WALKTO_OBJ 38), `verb_slots` (40 verbs: 1–14, 32–34, 90–92,
  100–108, 119–125, 129–132; no labels yet), `carts` = one **viewer**
  cart (room 73, wide).
- **Viewer boot stub** (`patches.json` `global_script_replacements[1]`,
  `when viewer_boot`): SC_1's own init bytes `[0, 0x1AE)` + `startScript
  (118)` (the actor/engine-var wiring) + `SetScreen(16,144)` +
  `VAR_VERB_SCRIPT = 4` + SC_1's own arrival in room 73 (`[054C..055E]`)
  + camera, cursor, userput, follow, stop.
- **Unpacker fix:** room 27 object 403 is named "IndyWear\x10\x11 by
  Lucasfilm" (two glyph codes, the TM mark); XML cannot carry them, so
  `unpack_v3.py` writes control characters as `\ooo` text. One object in
  the whole game.
- **Blocker — 4.4 object-state model.** `gen_object_defs_wholegame.py`
  measures **281 stateful objects** (928 total; 60 by drawObject
  persistence, 50 containment gate parents, 10 by room 86's ownership
  walk, 41 id-walks evicted), highest compact id 300. The engine has
  `obj_state[MAX_OBJECTS]` at `$1DF4`, 2 B each, and the VM local-frame
  map sits at `$1FD0`, so **238 is the ceiling** (MI1 236). Room 17's EN
  walks SCUMM ids 229–238, so `max_objects` must also be ≤ 229 or ≥ 239
  (the affine rule). Options:
  1. **Per-cart compact id spaces** — the `id_by_cart` plumbing from
     §3c of `plan_save_load_and_cart_handoff.md` exists (`apply_cart_ids`,
     unused by MI1 since its object-model migration). Indy3 will be 3+
     carts regardless (88 rooms), and a cart's obj_table/name_bank/
     class_table are room-filtered, so each cart can reuse 20..235 for
     its own rooms' stateful objects. Needs a cart-aware pass in the
     generator. Act 1's rooms own only **25** stateful objects (room 73:
     2). **Recommended.**
  2. **Shrink the demand** — audit the 60 drawObject-persistence and 50
     gate-parent objects the way Loom's M4.4 asked (does the room's EN
     redraw them anyway?). Helps, but 281 → ≤ 216 is unlikely from
     this alone.
  3. More obj_state RAM — `$1DF4` is linker-pinned and `$1FD0` is taken;
     562 B has no home.
  **Decided and built 2026-10-18: option 1, as a stable/local split.**
  `game.json` `limits.object_ids: "per_cart"` turns it on;
  `gen_object_defs_wholegame.py` then classifies every stateful object:
  - **stable** — one id on every cart — if it is pickupable (an owner
    must survive the seam), referenced by a script outside its home room
    (`cross_room_refs`: global scripts run on every cart), pinned
    (`stateful_pins`), or its room is on more than one cart;
  - **cart-local** otherwise: `[GAME_STABLE_OBJECTS, max_objects)` reused
    by each cart for its own rooms' objects, carried as `id_by_cart`
    (`apply_cart_ids` resolves it; with no cart given a single-cart local
    resolves anyway, so a room's `scripts.json` converts once). Its
    whole-game id is a pool id: a stateless room object on any other
    cart. A stateful object in a room on no cart yet stays in the pool.

  The engine's state-only seam load clears the local range
  (`saveload.s`, `.if GAME_STABLE_OBJECTS < MAX_OBJECTS`, so MI1/Loom
  are byte-identical) and `SAVE_MAP_HASH` fingerprints the stable range
  only, so a cart-1 save loads on cart 2. What a cart's rooms kept in
  local state is gone once the cart is left — right for Indy's forward
  story; a hub a later game revisits from several carts goes on all of
  them and its objects become stable by the rule. `max_objects` is 229
  (room 17's walk). Indy3 today: 95 stable (max id 114), the viewer
  cart's one local at 115; MI1 and Loom `object_defs.json` regenerate
  byte-identical. The recipe runs end to end with the census
  (152 diagnostics in 15 buckets).
- **Viewer cart boots (2026-10-18).** `make -C src GAME=indy3-ega
  CART=viewer` → `build/indy3-ega/viewer.crt` (254 KB); in VICE the
  locker room (room 73) is drawn from the stub's SC_1, the camera sits at
  160 and Indy stands where SC_1 puts him. Costumes are uncurated (M7:
  the actor pipeline draws placeholder frames). Along the way:
  `build_room.py`'s gate-parent check now reads `limits.max_objects`
  (it hardcoded 236) and only warns for a room that is not on the active
  cart; the Loom personality's `verbimg_find` is linked only with
  `GAME_HAS_IMAGE_VERBS`; Indy3 gained an empty `actor_obj_map.json` and
  `sid/tracks.json` (M7/M8 inputs the build requires).
- **Tour cart (2026-10-18):** `make -C src GAME=indy3-ega CART=tour` →
  `build/indy3-ega/tour.crt` (402 KB): the `tour_boot` SC_1 stub cycles
  Indy through 73, 1, 2, 3, 4, 6, 7, 9 (delay 1200 each, ~27 s), spawn =
  the largest unflagged walkbox's centre (SC_1's own spot in 73). All
  eight rooms draw and the cycle wraps (VICE, one full cycle captured). With both carts declared, every act-1
  stateful object is on two carts and therefore stable; the viewer cart
  has no locals left. **Visual check pending** (colour space per room:
  `COLORSPACE_YUV_ROOMS` in `regenerate_rooms.sh`).
- **Next in S4:** a visual check of the eight rooms, then costumes (Indy +
  the act-1 NPCs, part of M7) — the actors draw placeholder frames today.

### M5 — Ego generalisation, step 1 · ~2 weeks

Scope is exactly what Indy3 exercises, laid out so Zak can extend it:

- `printEgo` speaks as `Var[VAR_EGO]`, not 1 (`vm_rom.c:2470`).
- Pickup owner = `Var[VAR_EGO]`; `OWNER_PLAYER` stops meaning "actor 1"
  (`objects.h:20`, `vm_rom.c:436`).
- getInventoryCount/findInventory: drop the actor-1 shortcut
  (`vm_queries.s:26-30`). The general owner scan already exists.
- Cutscene ego swaps (VAR_EGO = 3/6/7/8/10 then back to 1): the ego
  sprite path keyed to actor 1 must not break when another actor is
  temporarily ego.
- **Measured (§2a):** one feature hands input to a non-Indy ego: the Henry
  switch. Verbs 33/34 go through SC_002 (`VAR_EGO = verb − 32`), SC_113
  shows the right verb and Var[64] enables it, in rooms 35, 39–41 and
  SC_085/092. SC_002 walks and checks the inventory of `Local[3] =
  VAR_EGO`. So this milestone is a real two-character switch:
  - Henry walks and picks things up as ego;
  - the camera follows him;
  - the inventory shows **his** items while he is ego.

  It is the first half of Zak's four-character refactor.

**M5 audit (2026-10-18):**
- MI1 only ever writes `VAR_EGO = 1`; Indy3 writes 1, 2 (Henry), 3, 6, 7,
  8, 10 and two locals (12 sites) — the swap is real.
- **Done:** pickups (`OP_PICKUP`, `OP_PICKUP_VAR`) set the owner to
  `Var[VAR_EGO]` and `printEgo` speaks as `Var[VAR_EGO]`
  (`vm_rom.c` `VM_EGO_ACTOR`), for any game whose `boot_vars` declare
  VAR_EGO (`VAR_EGO_ADDR`; Indy3's `game.json` now does — it was missing,
  so the room-change ego lookup fell back to actor 1 too). MI1 keeps
  identical behaviour (its Var[1] is always 1); its Bank 17 image changes
  by the read. Verified in VICE: a pickup writes owner 1 and SC_012 lists
  the item.
- **Already general:** `getInventoryCount` / `findInventory` take the
  actor-1 fast path only for actor 1 and scan `obj_state` owners for any
  other actor (`vm_queries.s`), so Henry's inventory (SC_012 asks for
  `VAR_EGO`) needs nothing more; `setOwnerOf(obj, 0/14/15)` behave as
  ScummVM's `whereIsObject` (0 = nowhere, 15 = room, else an owner).
- **Still open:** the ego sprite path is keyed to actor 1 (`game.c`,
  `vm_rom.c` walk-speed cache, `WAIT_ACTOR` ego test), so with
  `VAR_EGO = 2` the sentence script walks and measures an actor that is
  not drawn; that is the actor pipeline (M7) and the real Henry test
  waits for it. The C inventory cache (`inventory[]`, `OWNER_PLAYER = 1`)
  is a fast path only.

### M6 — The Indy3 interface (personality) · ~3–4 weeks

| # | Item | Size |
|---|---|---|
| 6.1 | `src/game/pers/indy3/`: clicks → `ui_send_scumm_input(area, code)` to the **current** `Var[VAR_VERB_SCRIPT]` (it changes 91 times), Loom-style; no C-side pre-walk or sentence | M |
| 6.2 | Generic **text-verb renderer** from `verb_table` (New/Name/SetXY/On/Off/Color/HiColor/Dim/Delete/Key), including `Text(getName(var))` (inventory verbs 101–106, SC_12) and verb highlight under the cursor. Literal Name labels are already in place (MI1, 2026-10-16); MI1's inventory window, hit-test, highlight and sentence line (verb 100) have since moved onto the verb table too, which leaves MI1's personality only its geometry and click codes | M |
| 6.3 | Layout: sentence line y144 (row 18), 15 verbs 5×3 at rows 19–21, inventory 2×3 at rows 22–24 + arrows 107/108. **That is exactly MI1's rows 18–24 strip**: no 200-line squeeze needed | S |
| 6.4 | Dialogue choices (verbs 120–125, SC_18): wrap the 98 over-length texts to two rows, or lower the choice blocks onto MI1's `OP_DIALOGUE_*` scrolling menu (it already maps rows to options). **Decision Q3** | M |
| 6.7 | `saveVerbs` / `restoreVerbs` (`0xAB`): lowered by no converter today; SC_021 hides and restores the whole interface around cutscenes, and room 6 uses it for its travel menu (§2a). Needs a per-verb saved state in `verb_table` (ScummVM `o5_saveRestoreVerbs`) | M |
| 6.5 | Area-4 keys: digits 1–9 (fight moves, biplane), joystick → keypad mapping (C64-native fights); F5 replaces the room-14 save screen | M |

**M6 / S5 status (2026-10-18): the interface runs end to end on the viewer
cart.** `src/game/pers/indy3/` is the generic text-verb personality, a copy
of `pers/mi1` with every MI1 fact replaced by the verb table:

- `ui_draw_verbs` draws every labelled On verb at its SetXY in its colour
  (the 14-verb grid, Travel / To Indy / To Henry, the arrows as `^`/`v`);
  `ui_draw_inventory` draws the name-var verbs 101..106 at *their* SetXY
  (SC_096's 2×3 layout), 19 cells wide, padded; the sentence line is
  SC_016's template (`getVerb(Var[59]) getName(Var[60]) getVerb(Var[62])
  getName(Var[61])`), repainted by the relabel, nothing polled.
- Hit-test: `label_at` over every label but the sentence verb, `inv_at`
  over the inventory rows' SetXY ranges; every strip hit is SC_004's
  `(area 1, verb, 0)`, a scene click `(area 2, 0, 0)` (v3's
  `checkExecVerbs` passes mode 0; SC_020 finds the object itself, SC_004
  walks the ego to an empty click itself, so nothing is poked or walked in
  C). Indy3 executes a non-walk sentence on the **second** click on the
  object (SC_004: `Local[5] == Var[60]`), as the original.
- Generated per-label tables `GAME_VERB_LABEL_VERBS/SLOTS` (gen_game_limits).
- Viewer stub chains SC_119 (SC_096/015/016 run); `ui_strip` is `engine`
  (the table is the single source, as MI1); `verb_slots.labels` = 24 (the
  room-6 travel menu's labels exceed the 15-char store: S6).
- **Verified in VICE:** grid + "Walk to" at boot; Look click → Var[59] = 9
  and the line reads "Look"; bell click → "Look bell"; second click →
  Indy walks to the bell's walk point and the handler prints "It's a large
  bell used during fights."

Three defects it exposed, all fixed:
- **`SCUMM_TO_MI64_VERB`** was an MI1 constant in `opcodes.py` (SCUMM
  "Talk to" 13 → SCUMM64 12) that renumbered Indy3's verb 13 ("Talk") onto
  12 ("What is"): two labels in one slot. Now `patches.json`
  `verb_remap`, the player-verb map (membership matters: oc.py keeps an
  OC handler for a verb < 0x20 only if listed). MI1/Loom carry the old
  map verbatim; MI1 full regen byte-identical.
- **`VerbOps Dim`** was dropped (MI1/Loom never use it). New sub-op
  `VERB_DIM` ($11): On + `VERB_FLAG_DIM` (bit 2, the IMAGE bit of an
  image-verb game: a game has one kind of verb) — drawn in the dim colour,
  not clickable; On/Off clear it. Talk and Travel show dimmed, as SC_096
  and SC_113 intend.
- **`prologue_free_scripts`** needed Indy3's `{2: 3, 3: 1}` (the same
  shape as MI1's): SC_002's locals come from the sentence mailbox and the
  unconditional prologue replaced them with stale `Global[20..22]`.

**6.7 saveVerbs/restoreVerbs (2026-10-18): done.** `OP_SAVE_VERBS` ($9B,
`sub a b c`, 5 B) lowers `0xAB` sub 1/2/3 (save / restore / delete;
literal operands, which all of Indy3's 24 sites are). ScummVM's per-verb
`saveid` lives in the high nibble of the slot's hi-colour byte
(`VERB_TABLE_HICOLOR`; HiColor writes keep it, New clears it); the Bank 17
handler walks a..b through `vm_verb_slot_index`, and the personality
treats a tagged verb as hidden in every draw and hit-test path. Gated by
`game.json` `verb_slots.save_restore` → `GAME_VERB_SAVE_RESTORE`: the
handler is compiled only for games that use it — MI1's Bank 17 cannot
carry it (56 B over when it was unconditional), MI1's nine sites stay
dropped with a warning (replay-gated follow-up), and MI1's Bank 17 image
built from HEAD and from this tree are `cmp`-identical. Verified in VICE:
"Use mallet on boxing ring" runs a cutscene; during it every slot's
hi-colour byte reads `$27` (save id 2 from SC_022, colour 7 kept) and after
`endCutscene` SC_023 restores them to `$07`. ScummVM keeps a saved verb in
a second slot so a `New()` of the same id can coexist; SCUMM64 has one slot
per verb, so room 6's `saveVerbs(90..92)` + `New()` pattern replaces the
saved state and its EX `restoreVerbs` is a no-op there.

**Also seen (M5, not UI):** picking up the mallet (compact id 100 = SCUMM
836) listed "mallet" in the inventory row, but later `Var[83]` read 0 and
`obj_state[100].owner` 15 (room). **Not a bug:** the mallet's pick-up
handler starts LS_205, which does `setOwnerOf(mallet, 15)` and says "The
mallet's chained to the bell" — the game takes it back.

Open: 6.4 dialogue choices, 6.5 keys, the travel-menu labels (packed
store), glyph arrows, and folding `pers/indy3` and `pers/mi1` into engine
core (MI1 keeps its inventory geometry).

### M7 — Actors & real-time sequences · ~3–4 weeks

- Actor curation as for MI1/Loom (bitmap-planted statics, sprites for
  movers).
- **Fights** (room 8 scripts SC_35–46, SC_80–83; verb script 19):
  1. measure frame rate in VICE first;
  2. drawBox health bars → OP_DRAW_BOX (Loom M5.5) but only on change;
  3. budget the parallel scripts.
- **Biplane / zeppelin escape:** measure, then decide.
- **Whether fights may be simplified is an open decision** (Q4).

### M8 — Audio · ~2 weeks

72 AdLib sounds through the shipped Format B path. Raw AD like Loom's. No
MT-32 variants in this copy.

### M9 — Patches & polish · ~1 week

IQ display (in-game SC_125 / Var[244] path, VGA analysis), copy protection
off, the (b) fixes, save-menu integration (Var[58] / room 14 equivalents,
`saveload.cpp:126,201`).

### M10 — Carts, seam, playthrough · ~3 weeks

`tools/convert/room_graph.py` seam finder as for Loom. Indy3's natural acts
(Barnett/Venice/castle/Berlin/zeppelin/Grail) give phase bits; 2 carts
expected.

---

## 4. Dependency graph

```
M0 ─► M1 ─► M2 ─┬─► M4 ─► M6 ─► M7 ─► M10
          M3 ───┘     M5 ──┘   M8 ──┘
                               M9 ──┘
```

M3.1 (viewport) blocks M4's first boot. M5 blocks the inventory in M6.

---

## 5. Open decisions

| # | Question | Default if unanswered |
|---|---|---|
| Q1 | Ship from the EGA release only (v3old, this plan), never the VGA one? | Yes: EGA |
| Q2 | IQ "series" score across playthroughs: keep (an extra save record) or drop (episode IQ only)? | Drop series, keep episode |
| Q3 | Dialogue choices: wrap to two rows, or reuse MI1's scrolling dialogue menu? | Reuse MI1's menu |
| Q4 | Fights and biplane: faithful but possibly slow, or simplified (e.g. fewer bar redraws, coarser timing)? | Faithful first, then measure |
| Q5 | Flashlight rooms: true moving light window, or a static dimmed palette? | Moving window if under budget |

---

## 6. Risk register

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Silent desync from the 0xAE / getActorX quirks | High if skipped | Every later script corrupt | M0 parity gate before any conversion |
| Fights unplayable on the C64 VM (parallel scripts, per-frame bars) | Medium | One mandatory sequence | Measure in M7 first; Q4 |
| Viewport change regresses MI1/Loom | Medium | All games | Per-game view top from data; MI1/Loom keep 0/144 byte-identically; MI1 replays as the yardstick |
| Ego generalisation regresses MI1 (`OWNER_PLAYER`, sprite paths) | Medium | MI1 | Keep actor 1 as the MI1 default; MI1 + Loom replays as the yardstick |
| Dialogue text over 40 columns | Certain | 98 lines | Q3 |
| EGA-specific script differences not yet seen (34 globals differ from VGA by small edits) | Low | Local | M0 parity covers EGA directly; VGA notes only guide |

---

## 7. Relationship to Zak McKracken FM-Towns (scouted the same day)

Zak's FM-Towns release is `ScummEngine_v3` (not v3old): small-header
container, 256-colour Towns codecs, CD-audio music. Its script dialect is
Loom's, with no Indy3-style quirks. The cost is elsewhere:

- **four player characters**: VAR_EGO written 63 times and read 711;
- `getActorRoom` asked about off-screen characters 127 times;
- per-character inventory via `setOwnerOf`/`getObjectOwner` (262 uses);
- 52 globals above 255 and 156 indexed bit variables;
- a 240-line Towns screen to squeeze into 200.

Indy3's M5 is deliberately the first step of that refactor. After Indy3,
Zak needs:

- persistent per-actor room/position/costume for several controllable
  actors;
- getActorRoom for off-screen actors;
- more than 2 non-ego actor slots;
- a remap for globals above 255.
