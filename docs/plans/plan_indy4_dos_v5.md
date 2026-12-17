# Plan: Indiana Jones and the Fate of Atlantis (DOS floppy, SCUMM v5), first stub

**Status:** M0-M3 done (§7-§10), and M5 (§13: the verb panel and inventory on
the `ny` test cart) done. M4 (§11-12) reaches room 3; room 3 -> office ->
New York is not played yet. M6 (a stub end at the fight) not started; the
§13.4 cosmetic follow-ups are open.

The scoping numbers below came
from a scratch unpack, the repo's `ScummV5Reader`, `descumm -5`, and a headless
ScummVM trace; M0 reproduced them from `make GAME=indy4-dos unpack`. This plan follows the shape of `plan_mi2_boot_slice.md`
(the same container and dialect) and reuses what `plan_zak_fmtowns_v3.md` added.

**Constraints (2026-12-04):**
- The stub **stays clear of fight scenes**; they come later (§5).
- The priority is **finding the gaps that make the game hard to bootstrap**, not
  the size of the slice. §2 is the core of this document.
- The opening uses a different interface: no verbs, a hover label on some things,
  and a click triggers the action. That is MI1 EGA's room-85 style (full screen,
  `fs_hover`). Confirmed in the scripts (§1.3).

Input: your copy of the game (`ATLANTIS.000` + `ATLANTIS.001`,
XOR 0x69, v5 block format; `ADLIB.IMS` etc. are iMUSE driver files and are not
read). `ATLANTIS.000` md5 `c63ee46143ba65f9ce14cf539ca51bd7` = ScummVM `atlantis`
"Floppy", DOS EN (`GID_INDY4`, version 5). Banner in `SC_1`: "Indy Atlantis, V1.0
4-30-92".

---

## 0. Summary

Indy4 is **MI2's twin as far as the toolchain is concerned**: same container,
same v5 dialect, same EPAL/CLUT costume trick, the same mixed text+image verb
panel. `unpack_v5.py` read the whole game on the first try. The reader had **two
real v5 decode bugs** that MI2 never hit (fixed in scratch, 0 desyncs after).
The parity tool that should have caught them **is vacuous for v5** (§2.1).

The engine gaps worth worrying about before a stub boots:

1. **A room changes mode at run time.** Rooms 1–7 are 320×200 and run full
   screen with no verbs during the opening. Room 1 (and probably the others)
   later becomes a normal 144-row room with the verb panel. SCUMM64 decides
   full screen **per room at build time** (§2.3).
2. **Inventory icons come from a verb-91 handler** (`startObject(item, 91)` →
   `Var[161]` = icon object), not from a fixed object-to-icon mapping (§2.4).
3. **Capacity is the size of MI2's or a bit larger**: 333 globals, 522 bits,
   1372 objects (ids up to 1391), 240 costumes, Local[16] (§2.6).

Everything else is either existing machinery (fullscreen + `fs_hover`,
`mixed_verbs`, `sound_kludge: relay`, pseudo-rooms, setBoxFlags) or something that
can be dropped for a stub (palette effects, IQ-point file, copy protection).

## 1. Ground truth (measured 2026-12-04)

### 1.1 Shape, compared with MI2

| | Indy4 | MI2 |
|---|---|---|
| Rooms | 96 (37 are 200 rows tall, 59 are 144) | 110 (25 tall) |
| Global scripts / local scripts / verb handlers | 163 / 1070 / 2686 | 167 / 612 / 2285 |
| Objects / object images | 1372 / 946 (max id 1391) | 1145 / 595 (max 1160) |
| Costumes (fmt 58 / 59 / d8 / d9) | 240 (154 / 58 / 24 / 4) | 162 (115 / 37 / 7 / 3) |
| Charsets | 4 | 8 |
| Rooms with 2 / 3 z-planes | 32 / 16 | 21 / 6 |
| Widest room | 1280 (room 75, world map) | 792 |
| Max objects / LS per room | 126 (room 98, icons) / 36 (room 40) | 140 / 28 |
| Globals used (≥256) / bits (max) / max local | 333 (193) / 522 (734) / **16** | 286 (195) / 422 (787) / 15 |
| Instructions (reader) | 111,722 | 69,732 |
| roomOps / drawObject / stringOps | 1787 / 1479 / 3450 | 380 / 948 / 1111 |

Strip codes are all ones `unpack_v5.py` already decodes (one code-1 raw strip).
One stale index entry (CO_182 listed in room 32). `parent_state > 1` and
`IMHD != CDHD`: 0.

### 1.2 The boot path (SC_1, traced in ScummVM)

| Step | Room | Script | What happens | Stub |
|---|---|---|---|---|
| 0 | — | SC_1 | Strings, verbs (SC_18), PseudoRoom table, actors 1 Indy (CO_2) and 2 Sophia (CO_28) | Keep |
| 1 | 81 `lockrock` | SC_1 | Copy protection, **skipped when `Local[0] == -7873`** (what ScummVM passes as boot param with copy protection off) | **Cut** (boot arg) |
| 2 | 68 `logo` | SC_74 | LucasArts logo, RoomIntensity fade in, `SetScreen(0,200)` → `(0,144)` | Keep (T1) |
| 3 | 4 `col-attic` | EN → LS_206 → LS_201..215 | The opening, full screen: credits run, Indy searches, falls through floors (5, 6, 7) | **T2** |
| 4 | 1 `col-offic`, 2, 3, close-ups 8, 9, 74 | room 1 LS_200..220 | Still full screen: the office scene with Marcus and Kerner ("Stranger"); the close-ups (wallet, newspaper, microfilm) are scripted beats that `loadRoom(1)` back | T3 |
| 5 | 10 `sop-theat` | room 1 LS_220: `VAR_VERB_SCRIPT = 4`, Indy CO_1, `loadRoom(10)` | New York, 640×144: **the first room with the verb panel** (room 10 EN `SetScreen(0,144)`). Room 10's LS_200 can start SC_72 (Biff, the first fight) | **T4**, stub ends here |

**Correction (M1, 2026-12-04):** the panel does NOT come back at Barnett. No
script in rooms 1–7 sets `SetScreen(0,144)`; only close-up EXs, room 10's EN and
later rooms do. The whole Barnett opening runs full screen and the panel first
appears in New York. Barnett is revisited later from the world map (room 2's
`Var[224] == 75` branch), then with the panel over 200-row art (§2.3).

The ScummVM trace sat in room 4 at the first interactive wait (SC_79 hover loop)
with no input, after ~45 s, as expected.

### 1.3 The interface

- **Opening (rooms 4–7):** `SC_19([3])` turns all 128 verbs Off; EN sets
  `SetScreen(0,200)`. `SC_79` is the hover loop: each frame `findObject(mouse)`,
  then `print(255, [Color(Var[307]), Pos(x, y-10), Text(getName(VAR_ME))])`.
  That is MI1's SC_024 shape, which SCUMM64 already replaces with
  `game/fs_hover.s` in `room_fullscreen` rooms. `SC_139` is a second hover loop
  of the same shape (rooms 85–88, the Atlantis "tops").
- **Normal play:** `SC_18` builds 9 text verbs (Give/Open/Close, Pick up/Talk
  to/Look at, Use/Push/Pull) with keys, at MI1-like positions in a 56-row strip
  at y=144. Walk to is verb 10 off-screen; the sentence line is verb 100 at
  y=144, centred. Prepositions are verbs 129–132.
- **Panel background:** verbs 1, 2, 50, 51, 52 are **image verbs** bound to room
  98 objects 1262–1264, 1352, 1353 (`SetToObject(id, 98)`). This is the button art
  behind the text, the equivalent of MI2's object 955, which MI2 left out
  (`image_exclude`).
- **Inventory:** `SC_132` lays out verbs 101–110 as a 2×5 grid of 32×24 cells at
  x=160, y=152, with keys 1–0. Arrows are verbs 111/112. `SC_10` fills them
  (§2.4).
- **Fight/IQ strip:** verbs 53–55 ("None", "0", "0" at x=261) and 52 belong to
  the fight UI (`Bit[21]` = fighting). Out of scope.

### 1.4 Fight scenes: what to keep out

The entry is `SC_72(actor, ...)`, called from rooms 10, 32, 33, 41, 65, 67, 93,
97 and `SC_185`–`SC_191`. It runs `SC_46` (freezeScripts, doSentence STOP), which
starts `SC_47`–`SC_50`, then `SC_51`, `SC_52`, `SC_25`, `SC_53`, `SC_54`, `SC_29`.
Keyboard fighting is `Bit[107]` (`SC_4`, key 102) and reads PC scancodes
(ScummVM `verbs.cpp:621` remaps the number keys). `getActorElevation` (the 53 new
uses) lives in the fight/chase scripts `SC_167`–`SC_169` and rooms 31, 46, 50,
51, 57, 67, 80, 96. **None of these is in the stub's rooms.** For the stub, the
global prune simply leaves out `SC_25`, `SC_29`, `SC_46`–`SC_54` and `SC_72`, and
the cart stops before room 10.

## 2. Bootstrap gaps, ranked

### 2.1 Tooling: the v5 reader-parity gate is vacuous (affects MI2 too)

`check_reader_parity.py` hands `descumm -5` the unpacked `.dmp` files. Those carry
the **v4 small header** (`u32 LE size + 2-char tag`), and `descumm -5` rejects
them ("ERROR: Unknown script type!"). It prints no offsets, the comparison set is
empty, and the tool reports `0 desynced` for any v5 game. Measured: Indy4
"3758 segments, 0 desynced" while 19 segments really desync. Fix: for v5, write
each segment behind a synthetic `SCRP` + big-endian size header (what the scratch
`parity5.py` does). With that, **MI2 still checks clean** (2937 segments, 0
desynced, 0 empty), so nothing shipped regressed through this hole. Add an
"empty descumm output" counter so a format mismatch can never pass silently again.

### 2.2 Reader: two v5 decode bugs (19 segments)

| Opcode | Reader says | ScummVM `script_v5.cpp` | Where in Indy4 |
|---|---|---|---|
| `0x6B` / `0xEB` | `get_verb_from_xy` (result + x + y) for v5 | `o5_debug` (one var-or-word), the same as v4 | 33 sites, error branches ("Wrong platform command!") |
| `0x7F` | `is_actor_in_box` | `o5_drawBox` (`0x3F/0x7F/0xBF/0xFF`) | SC_49, SC_50 (fight HUD) |

`scumm_disasm.py:2114` (`0x7F` in the isActorInBox list) and `:2656` (the v5
branch of `0x6B`). The comment there is wrong: getVerbFromXY is not a v5 opcode.
With both fixed: **Indy4 0 / 3758, MI2 0 / 2937.** Before committing, rerun
parity on MI1, Loom, Indy3 and Zak (their v3/v4 parity does work) and rebuild
MI2 byte-identical.

### 2.3 Engine/converter: a room that is full screen first, then has a panel

**Demoted (M1):** this does not affect the stub (§1.2 correction), only the
later Barnett revisits from the world map. The rest of this section stands for
that case.


SCUMM64 sets full screen per room at **build time**. `ls.py:1176` marks a room
`fullscreen` when **any** EN instruction is `setScreen(_, >=200)`, and
`game.json` can force `fullscreen_layout` / `fullscreen_ui`. At run time,
`OP_SETSCREEN` only toggles `_room_fullscreen` (`handle_input.s` §3). Indy4 rooms
1–7 are 200 rows of art. In the opening they show all of it; in normal play
(from room 1's `startScript(19,[2])`) rows 144–199 sit under the panel. Room 1's
EN has both a `SetScreen(0,200)` branch and the `SC_19([2])` branch, so the build
heuristic would freeze it full screen and the panel would never show.

What to find out (M1): does a room built with 25-row columns behave when
`OP_SETSCREEN` switches it to panel mode (column load, mask, `room_y_max`, the
panel redraw over rows 18–24, hotspot grid)? MI1's intro rooms never come back
in panel mode, so this path is untested. Two options:
- **(a) runtime switch on a 25-row room:** the view stays 25 rows and the panel
  paints over the bottom 7 rows. The cost is RAM/ROM per column (250 vs 180 B)
  for 7 rooms.
- **(b) per-room `game.json` override** that makes the opening rooms 144-row in
  panel mode and accepts a cropped opening.

Recommendation: try (a) first, since it is the faithful one, and fall back to
(b) per room. Either way, **replace the "any EN setScreen" heuristic** with an
explicit `game.json` declaration for Indy4 (`dialect` or per-room flag), so
rooms 2–7 are not mis-flagged.

### 2.4 Inventory icons resolved by running a verb handler

`SC_10` (inventory refresh) per slot: `findInventory(ego, i)` →
`if classOfIs(item,[30])` → `VAR_RESULT = getVerbEntryPoint(item, 91)` → if
present, `startObject(item, 91, [])`, then **`Local[3] = Var[161]`** (the handler
wrote the icon object id) → `VerbOps(101+i, [SetToObject(Local[3], 98), On()])`.
Default icon 1261. MI2's icon inventory (plan_mi2_boot_slice §13) binds icons
the same way (`mixed_verbs`, `image_rooms`), but the id comes through a
**synchronous `startObject` of verb 91 on a carried item**. That works only if:
- the item's OC handler 91 is reachable off its home room (orphan scripts, the
  Zak `stateful_pins.carried` path), and
- sync startObject returns before `SC_10` reads `Var[161]` (SCUMM64's
  startObject is synchronous).

Check M4: pick up the first Barnett item and confirm the icon. Fallback: a
build-time table item → icon (read each item's verb-91 handler, which is
presumably a single `Var[161] = N`), applied by a converter rewrite of `SC_10`.

### 2.5 Things the stub can cut or answer with a constant

| Item | Where | Stub answer |
|---|---|---|
| Copy protection room 81 | `SC_1`: `if (Local[0] == -7873)` skips it | Boot arg `Local[0] = -7873` (source patch, or SC_1 start arg) |
| IQ points file | `SC_1` `loadString(31,"iq-points")`; roomOps 13/14 (SO_SAVE/LOAD_STRING) | Converter drops them; string 31 stays as SC_1 filled it |
| Heap/memory warning | `SC_1`: `VAR_HEAPSPACE < 345` → "ALERT!" | Only on the non-skip path; the boot arg skips it |
| Palette effects | roomOps 8 RoomIntensity (fades in every opening room), 4 setPalColor (var form, `SC_178`), 11 rgbIntensity, 12 shadow, 15 palManipulate, screenEffect | Drop (cut transitions), as MI2 did; list per room for later |
| iMUSE | `soundKludge` 262/269/270/271/272 in rooms 1, 4 etc.; `isSoundRunning` polls | `sound_kludge: relay` (MI2) + `audio: false` for the stub |
| `debug(N)` | 33 error branches | No-op |
| restart (`systemOps 1`), resource 7/12/16 | 3 + 3 sites | No-op / existing |
| PseudoRooms | 30 mappings in `SC_1` (rooms 20, 46, 50, 51, 72, 92–95) | Not in the stub; MI2/Zak pseudo-room machinery later |

### 2.6 Capacity (whole game; the stub hides it with a prune, like MI2)

- **Globals:** 333 used, 193 of them ≥ 256, bits up to 734. That fits the same
  `global_map.json` remap MI2 uses; run `check_global_space.py --propose` on the
  stub's scripts only.
- **Locals:** room 75 (world map) `LS_202`/`LS_203` use `Local[16]`. MI2's
  `max_local` is 15 and frames cover 7+. Not in the stub. Later, raise
  `max_local` or rely on `compact_high_locals`.
- **Objects:** 1372, ids up to 1391. MI2's `object_ids: per_cart` +
  `object_id_split` handles ids past 1160; room 98 holds 126 icon/panel objects
  that are baked as images (`image_rooms: [98]`), not live objects.
- **Costumes:** ids up to 240; formats 0x58/0x59/0xD8/0xD9 all already seen in MI2.
- **Room width:** room 75 is 1280 px (the travel map). Not in the stub.
- **Z-planes:** 16 rooms have 3 planes, so the box-mask rule (first plane or the
  mask the walkbox names) needs checking in the opening (rooms 6, 7).

### 2.7 Opening-specific features to check (rooms 4–7)

`ActorOps(..., Elevation(N))` with **fixed elevations** (Indy at 100/110 while
falling, CO_128 at 20); `IgnoreBoxes`, `SetZClip(1|2)`, `Scale(255,255)`;
`animateCostume(ego, 249)` (initial frame / standing animation numbers above
200); ego costume swaps (CO_10, CO_26, CO_136, CO_197); `loadRoomWithEgo(96,6)`
and `(78,5)`; `setBoxFlags` (35 in room 1; the converter lowers it, MI1 uses it) +
`createBoxMatrix` (13 in rooms 1–3; check how it is lowered). Costumes the opening locks: 2, 10, 138, plus 26, 56, 128, 136, 197, 230.
CO_2 (Indy) is 25 KB and CO_197 35 KB, so the ego will need MI2's ego-pool /
planted path for the falls.

## 3. Milestones

Each builds on the last and has a visible check.

| # | Deliverable | Done when | Size |
|---|---|---|---|
| M0 | `data/indy4-dos/` manifest (`file_stem: ATLANTIS`, extract fingerprint), the reader fixes (§2.2), and the parity tool fix (§2.1) | `check_reader_parity.py --game indy4-dos` = 0 with a non-empty descumm count; MI2 parity still 0 and the cart byte-identical; MI1/Loom/Indy3/Zak parity unchanged | S |
| M1 | Room art + tour cart: rooms 68, 4, 5, 6, 7, 2, 3, 10, 1, 8, 9, 74 | Rooms display on VICE. **Done (§8)**; §2.3 is not needed for the stub | M |
| M2 | Costumes: palettes, Indy (CO_2/CO_1), the movers; `actor_config` | Contact sheets OK; Indy walks in the viewer. **Done (§9)** | M |
| M3 | Scripts: `SC_1` boot arg, boot vars, `audio: false`, palette ops dropped | **T1:** boots through the logo into room 4. **Done (§10)**; no global prune and no relay needed (§10) | M-L |
| M4 | The opening: fullscreen + `fs_hover` for SC_79, clicks, elevations, falls | **T2:** the opening plays to room 1 | M |
| M5 | Verb panel + inventory (`pers/` choice, `mixed_verbs`, panel images 1262–1264, §2.4 icons), sentence vars | **T4:** control in New York (room 10): walk, Look at, Pick up, item icon shows | M |
| M6 | Stub end: room 10's fight branch (SC_72) and its exits blocked by port patches | A clean stop before the first fight | S |

M3 and M4 carry the most risk: §2.3 is the one structural unknown, and the
opening is a long chained cutscene (LS_201 → SC_94/93/107/129 per credit beat).

**Personality:** start from `pers/mi2` (mixed text + image verbs, image
inventory, the `inv_at` hit test). Indy4's verb layout is MI1-like text, but
the panel and inventory are MI2's model. `sentence_vars` from a scan of `SC_2`
/ `SC_4` / `SC_14` (`Var[107]` verb, `Var[108]`/`Var[109]` objects, `Var[110]`
preposition, `Var[120]` hover, `Var[123]` remembered verb: provisional reading).

## 4. Principles

- No engine constant may name an Indy4 script, room, object or global
  (CONTRIBUTING.md). The §2.3 mode switch, the §2.4 icon path and the boot arg go
  through `game.json` flags and port patches.
- MI1/MI2/Loom/Zak carts byte-identical after each engine change unless the
  change is meant for them (§2.2 is the only planned shared change, and it is a
  reader fix MI2 never exercises).

## 5. Deliberately deferred

- **Fights** (§1.4): SC_72/46–54/25/29, keyboard fighting, `getActorElevation`,
  the fight HUD verbs 52–55, `drawBox` HUD. Later, by decision.
- **The three paths** (Team / Wits / Fists, chosen after Monte Carlo/Plato) and
  the cart split they imply. Measure after the stub, with `seam_census.py`.
- Travel map (room 75, 1280 px, Local[16]), the balloon/submarine/car/camel
  sequences, Atlantis pseudo-rooms, palette cycling and intensity fades, IQ points,
  save/load, music.

## 6. Evidence (scratch, 2026-12-04)

- Unpack: `GamePaths('indy4-dos', root=<scratch>)` + `unpack_v5.unpack(src,
  'ATLANTIS', gp)`, 6.7 s, deterministic as for MI2.
- Parity: per-segment `descumm -5` on `SCRP`-wrapped bytes vs
  `make_reader(...).disasm_all()` offsets; before the fixes 19 desyncs (17 after
  `0x6B`, 2 after `0x7F`), after 0. MI2 0 both ways.
- Opcode census (reader types × sub-ops), Indy4 minus MI2, after the fixes:
  stringOps var forms (1329 in SC_167), getActorElevation 53, debug 33,
  roomOps setPalColor-var 24 / palManipulate 3 / save+loadString 3 /
  rgbIntensity 2 / shadow 1, systemOps restart 3, resource 7/12/16, printEgo
  xy/center 3, setStringChar var 2. Everything else MI2 already converts.
- ScummVM 2.x headless trace (`SDL_VIDEODRIVER=dummy`, `--debugflags=scripts,resource`,
  `scumm:atlantis`): SC_1 → 75, 18 (→132), 74 (room 68) → room 4 (EN → LS_206 →
  LS_201 → SC_94/107/93, LS_207–215, SC_129, SC_21, LS_217, SC_79), idle at the
  first player wait.

## 7. M0 result (2026-12-04): done

- **`data/indy4-dos/game.json`**: v5, `file_stem: ATLANTIS`, `extract.inputs`
  `indy4-dos-en` (`ATLANTIS.000` md5). `.gitignore` has `data/indy4-dos/unpacked/`.
- **`unpack_v5.py` identifies the release** (`identify()`, unpack_v4's rule on
  the `<stem>.NNN` files; `--input-id NEW` for another variant) and records
  `input_id` in `unpack_report.json`, so the Makefile's `INPUT_ID` sees it. MI2
  declares no `inputs`: its check is skipped and its report is unchanged.
  `make GAME=indy4-dos unpack`: 7 s; two runs gave identical md5s over all 8357 files.
- **Reader** (`tools/convert/re/scumm_disasm.py`, §2.2): `0x6B/0xEB` is `debug(N)` in
  v4 and v5; `0x7F` is `drawBox`. Fixed the same way in the legacy text decoder
  `ScummDisasm` (no callers; its `0x6B` branch read a `self.version` it never
  sets).
- **Parity tool** (`tools/checks/check_reader_parity.py`, §2.1): v5 segments go to
  `descumm -5` one at a time behind an `SCRP` header; a segment descumm prints no
  offsets for is reported as NOT COMPARED and fails the run.

Results (all games, new tool):

| Game | Segments | Instructions | Desynced |
|---|---|---|---|
| indy4-dos (v5) | 3758 | 111,722 | 0 (19 with the old reader: the tool catches them) |
| mi2-dos (v5) | 2937 | 69,732 | 0 |
| mi1-ega (v4) | 1936 | 40,109 | 0 |
| loom-ega (v3) | 1371 | 25,358 | 0 (+6 known descumm -3 SO_HEIGHT) |
| indy3-ega (v3) | 1323 | 20,202 | 0 |
| zak-towns (v3) | 1361 | 21,087 | 0 |

**Other games unaffected:** the full decoded instruction stream (every segment,
`make_reader(...).disasm_all()`, hashed) is identical between the old and new
reader for MI1, MI2, Loom, Indy3 and Zak. The converter only consumes this stream
and no converter code names `get_verb_from_xy`, so their carts cannot change.
For that reason the carts were not rebuilt.

## 8. M1 result (2026-12-04): done, the tour cart shows every room

`make GAME=indy4-dos CART=tour` builds `build/indy4-dos/tour.crt` (550 KB, 67
banks). Its SC_1 stub (`patches.json` `global_script_replacements[1]`, generator
below: put the ego in R, `loadRoom(R)`, `SetScreen` as the game sets
it, delay 1200, right edge of the wide rooms) sets `Bit[69]` first, so rooms 1–7
take their after-the-opening entry branch. Order 68, 4, 5, 6, 7, 2, 3, 10, 1, 8,
9, 74: the close-ups last, because each runs its scripted beat and loads room 1
back. In VICE (headless, `-console`, screenshots through the monitor's
`screenshot` command) every room shows, room ids read from `_current_room`
($E1D7); room 2 and room 10 pan to their right edge. **The real room scripts
already run:** room 8's wallet beat prints "Good Lord, Indy, the man's some sort
of agent from the Third Reich.", room 9's "my first real job.", and the hover
label names objects under the cursor in the full-screen rooms. Actors are
SCUMM64's generic figure (costumes are M2); the logo room is black (its logo is
object 939, drawn by SC_74, which the stub skips).

The stub's bytes come from this generator (SCUMM v5, converted by the normal path):

```python
import struct, sys
def w(v): return struct.pack('<H', v & 0xFFFF)
out = bytearray()
out += b'\x1a' + w(19) + w(6)          # VAR_TIMER_NEXT = 6
out += b'\x1a' + w(1) + w(1)           # VAR_EGO = 1
out += b'\x1a' + w(0x8000 | 69) + w(1) # Bit[69] = 1: rooms take their after-the-opening branch
loop = len(out)
# (room, screen bottom, right-edge camera x or None)
# Close-ups last: rooms 8/9/74 run a scripted beat that loads room 1 back.
rooms = [(68,200,None),(4,200,None),(5,200,None),(6,200,None),(7,200,None),
         (2,200,392),(3,200,None),(10,144,480),
         (1,200,None),(8,200,None),(9,200,None),(74,200,None)]
for r, bot, camx in rooms:
    out += bytes([0x2d, 1, r])                       # putActorInRoom(1,r)
    out += b'\x01\x01' + w(160) + w(100)             # putActor(1,160,100)
    out += bytes([0x72, r])                          # loadRoom(r)
    out += b'\x33\x03' + w(0) + w(bot)               # SetScreen(0,bot)
    out += b'\x2c\x01\x2c\x03'                       # CursorShow, UserputOn
    out += b'\x2e' + struct.pack('<I', 1200)[:3]     # delay(1200)
    if camx is not None:
        out += b'\x32' + w(camx)                     # setCameraAt(camx)
        out += b'\x2e' + struct.pack('<I', 1200)[:3]
out += b'\x18' + w(loop - (len(out) + 3))            # goto loop
out += b'\xa0'                                       # stopObjectCode
sys.stdout.write(out.hex())
```

Built (the port profile, `data/indy4-dos/`): `game.json` (tour cart, provisional
`indy3` personality with `text_verb_ui`, limits, `global_space`, boot vars),
`patches.json` (every required section; the stub; the `global_map` inputs; one
port source patch), `global_map.json`, `regenerate_{rooms,scripts}.sh`,
`recipes/reference/` (`bg_curation.json`), `sid/tracks.json` (empty).

### 8.1 New gaps found (the plan's §2 was short of these)

- **Runtime class bits: 338 pairs = 22 class words** (MI2 needed 58 pairs,
  Zak 89). `class_alloc` ran out of its 64 slots. Solved for now through
  `gen_global_map.py` exactly as MI2/Zak: Indy4's own whole-game global map
  (bit window 192..226 = 35 words for 522 bits, class words 227..248,
  `overflow_any`: 140 scalars live in 410 B of RAM arrays). Cost to watch: those
  RAM-array scalars are bigger per access, and the MAIN RAM region now holds 228
  of its 512 B for Indy4.
- **Array extents** (`patches.json global_map.bit_arrays / ram_arrays`, all read
  from the scripts): Bit[0]+13 (per actor), Bit[7]+9 / Var[167]+9 (dialogue
  choice slots), Bit[37]+32, Bit[87]+9, Bit[111]+9, Bit[233]+10, Bit[244]+8,
  Bit[450]+10, Bit[510]+9, Var[141]+10 (inventory slots), Var[189]+20, one
  block Var[209..219] shared by rooms 19, 27 and 29, Var[419]+4, Var[453]+11.
- **Full-screen rooms load no z-mask at all** (`game_change_room.s` takes
  `@fs_reinstall` and never calls `mask_load_view`). Indy4's opening rooms have
  1–3 z-planes and Indy walks behind scenery in them. M4 must decide: accept it,
  or teach the full-screen path to load a 25-row mask.
- **Two rooms over 16 KB** (room 1, the office scene; room 10, New York): ~19 KB
  of bytecode each. `limits.room_msg_wide` [1, 10], MI2's mechanism.
- **Verb labels cannot expand `getString`:** SC_014 builds the sentence line from
  strings 32/33. Port source patch: the two escapes become `getName(Var[108])` /
  `getName(Var[109])`, the same length. Lost: object 933's special sentence name
  ("orichalcum"). Retire when labels expand string escapes.
- **SC_072, SC_121, SC_125, SC_126, SC_135, SC_164 take 6–7 args**; args past 5
  are dropped until `global_space.arg_overflow` gets slots (SC_072 is the fight,
  out of scope; the others are an M3 census item).
- **Full-screen views must be encoded against black** (the engine shows them on
  black). Unforced, png2prg put room 9's paper in bitpair 00 and it came out
  black and noisy. `bg_curation.json` sets `bgcolor: 0` on room 9 only: forced on
  the other full-screen rooms it repaired 100–540 cells and made rooms 6 and 8
  worse. Room 6 (the library) still has some blocky ceiling cells: a curation item.

### 8.2 Generic tool fixes (all games; MI1 cart1 and MI2 part1 byte-identical)

- `tools/unpack/extract_fl_objects.py`: a global script started only by other global
  scripts (SC_172 ← SC_169) finds its host rooms transitively. MI2's
  `fl_objects.json` unchanged.
- `tools/convert/gen_global_map.py`: `global_map.print_actor_not_escape` (opt-in, Indy4):
  a `print`'s literal actor byte 255 followed by `Center()` and a variable `Pos()`
  (`14 FF 04 C0 00`) is not a `getInt(Var[192])` escape. Opt-in because MI2's
  and Zak's committed maps were computed with these false escapes (`--check`
  still passes for both).
- `tools/build/build_crt.py`, three latent packer bugs no earlier game reached:
  1. a full-screen room whose mask does not fit after its bundle is packed
     without it (nothing reads a full-screen mask) instead of failing;
  2. a full-screen room with a bundle over 8 KB no longer writes the whole bundle
     a second time into its dedicated bank's ROMH (`make_chip` refused 11122 B);
  3. `romh_high_water` honours the mask allocator's reservation: it inferred
     the end of data from the last non-`$FF` byte, so a column mask ending in
     `$FF` (room 10's) read as shorter and room 68's view landed on its tail (the
     read-back gate caught it).
  Verified: MI1 cart1 and MI2 part1 rebuilt with the old and the new
  `build_crt.py` on identical inputs are byte-identical (a scratch worktree;
  build twice after a GAME switch, the first build can reuse a stale ROM blob).

### 8.3 Notes for M2/M3

- Build in a scratch worktree (CONTRIBUTING.md, MI2 §9): run
  `SCUMM64_GAME=indy4-dos python3 ../tools/build/gen_game_limits.py --cart tour` before
  the first `make`, and build twice after switching GAME.
- `string_ops loadString` texts of 256 B are truncated to 95 B (SC_1's
  copy-protection/IQ strings 21/30/31): harmless for the stub, an M3 census item.
- The converter's warning census (`warning_census.json`) does not exist yet; the
  regen script's gate is off until M3 writes it.

## 9. M2 result (2026-12-04): done, Indy walks

The tour cart now draws Indy from his own costume. In room 10 (New York) the stub
walks him from (160,100) to (300,135) and back along boxes 28-25-26-2-3, and the
camera follows him across the 640-px street (verified in VICE, headless).

Built:
- **`data/indy4-dos/actor_config.json`**, hand-curated from
  `tools/graphics/gen_actor_config.py`'s draft (the miner works on Indy4 unchanged): the
  ego (actor 1) with **CO_2 as the primary bake** (fedora and leather jacket: 98
  of the game's ego `ActorOps`) and CO_1 (the suit, New York's start) in the pool;
  the literal walkers of the M1 rooms, at most 2 per room: room 1 Marcus CO_21 and
  Kerner CO_94, room 2 Sophia CO_28 and CO_78, room 5 CO_109, room 10 Biff CO_48
  and Kerner CO_94. 7 pool costumes, 18.7 KB.
- **`game.json extract.costume_clut_pins`** (new, `tools/unpack/unpack_v5.py`): CLUT
  index -> EGA index for costume palettes. Indy4's actor colours live in CLUT
  192..255, identical in every room, so the storing-room question MI2 had does
  not arise. But nearest-RGB sends the browns of the jacket and fedora
  (CLUT 197..201) to EGA 8 (dark grey) because EGA has no dark brown; pinned to
  EGA 6, which the sprite path turns into C64 9 (brown). CIELAB matching was
  tried and does not help (it also turns skin brown). A game without the key
  (MI2) unpacks exactly as before.
- **`game.json ego.spr` 9**: the ego's own ink. With the default 10 Indy drew
  light red.

Facts:
- All 13 costumes of the M1 rooms render (`render_costume.py --sheet`):
  formats 0x58, 0x59 and 0xD8 included. CO_1, CO_2 and CO_48 (Biff) follow MI1's
  layout: stand a4-7, walk a8-11, heads a16-19. Indy is ~65 px tall.
- gen_actor_config's draft for the 12 rooms: 7 sprite movers, 22 static figures
  (`bitmap`), 2 spills, 6 too wide for a sprite (room 4's CO_56 at 239 px: the
  title-credits figures; the logo actors CO_54/CO_75). Those are M4's per-scene
  decisions (planted figures as MI1, or `chore_only_costumes`).
- **Open:** a solid white generic figure stands by the theatre door in room 10.
  It is not Biff's bake (Biff is a black tuxedo); probably the placeholder for
  one of room 10's unconfigured actors (3, 11, 12). M4/M5 item.
- **Open:** the opening's ego costume swaps (CO_10 falling, CO_26, CO_136, CO_197
  ...) are single poses without a stand/walk grid; they need M4's per-scene
  decision as MI2's rope and campfire figures did.

## 10. M3 result (2026-12-04): done, T1 reached

`make GAME=indy4-dos CART=boot` builds the `boot` cart: Indy4's own global
scripts (no stub), the same 12 rooms as the tour cart, `audio: false`. It is now
the first cart in `game.json`; the tour cart stays for eyeballing rooms.

Seen in VICE (headless, a screenshot every 6 s with `_current_room`):
1. **The LucasArts logo** (SC_74, room 68): the logo object 939 and "LucasArts
   Entertainment Company", ~6 s.
2. **The attic (room 4) opening with the title credits**: "...and the FATE OF
   ATLANTIS", "story and design by", "programmed by: Ron Baldwin", "Sean Clark",
   Indy in his brown jacket, the guard's line "Alright, Jones".
3. **The first player wait**: Indy stands in the attic, the full-screen hover
   label names the object under the cursor ("logo-indy-IV"), nothing moves on
   without a click. This is exactly where ScummVM's headless trace idles (§1.2).

What M3 needed:
- **SC_001 port source patch:** the two `if (Local[0] == -7873)` tests compare
  with 0 instead (`48 00 40 3F E1` -> `48 00 40 00 00`). -7873 is the boot
  parameter the original passes when copy protection is off (ScummVM
  `scumm.cpp` sets it for GID_INDY4); SCUMM64 starts SC_1 with Local[0] = 0. Copy
  protection (room 81) and the memory warning are skipped.
- **Nothing else.** The boot vars from M1 (VAR_EGO 1, VAR_SOUNDCARD 1) were enough.

Decided against:
- **Global prune:** not needed for M3. Indy4's 163 global scripts are 95 KB, six
  banks; the fight scripts are only reachable from room 10's fight branch (M6).
- **`dialect.sound_kludge: relay`** (MI2's): it makes every `soundKludge` emit
  bytes, and room 10's scripts then grew to 16.6 KB, past the one-bank limit for
  a room's scripts. On an `audio: false` cart it buys nothing: the scripts'
  `soundKludge([13, n])` queries (rooms 2 and 10) are followed by polls on
  VAR_SOUNDRESULT that fall through on 0, which is what an unwritten Var[56]
  holds (MI2 §2's reasoning). **Debt for the audio milestone:** with iMUSE on,
  room 10 needs its scripts split across banks or a slimmer relay encoding.

### 10.1 Found for M4

- **Credits overprint and never leave.** The opening prints each credit in
  palette colours 11 and 159 and makes it appear and disappear by fading those
  colours with `RoomIntensity` (SC_093, started by SC_094 per credit beat);
  SC_129 ends the sequence by redrawing the background object `Var[308]` under
  them. SCUMM64 drops palette ops, so every credit stays and the next is drawn on
  top ("storyprogrammed by:by:"). Fix at data level: a `RoomIntensity` that takes
  the text colours (a declared list, 11 and 159) to 0 clears the printed text
  (or the converter lowers SC_093's fade-out to a text clear). The palette-fade
  table of §2.5 grows by this one, the only one that changes what the player reads.
- **The second figure in the attic** is SCUMM64's generic white placeholder: the
  attic's other actors (room 4 actors 5/6 CO_56, the 239-px credits figures, and
  8 CO_230) are not in `actor_config.json` yet (§9).
- **The first click.** The opening is interactive from here: SC_79's hover loop
  is replaced by `fs_hover.s` already; M4 checks that a click on an object runs
  the opening's actions (SC_4's scene-click path with no verb selected) and the
  falls through rooms 5, 6, 7.

## 11. M4 progress (2026-12-04): credits clear, the first click falls through to room 5

Verified in VICE on the `boot` cart: the opening's credits no longer overprint
("programmed by:" stands alone; the strip is empty once each group ends, in
room 4 and room 5), and a left click on the peculiar statue walks Indy to it
and plays LS_200, the fall through the trap door, into room 5, where the
credits continue ("background art by: James Alexander Dollar", "Mike Ebert")
and the game waits for the next click.

### 11.1 Credits: how they work, and the two fixes

The opening prints the credit headers with `print(254)` (drawn into the room
image, colour 159) and the names with `print(255)` (colour 11), and shows and
hides them by fading those colours with `RoomIntensity` (SC_093). The `print(255)`
names are replaced by SC_093's closing `print(255, [Text(" ")])`; the
`print(254)` headers are erased when SC_094 / SC_129 redraw the room's eraser
object, `drawObject(Var[308])`. Each opening room's EN stores its eraser:
rooms 1-7 -> objects 29, 39, 58, 73, 89, 110, 134. Two things stopped that:

1. **The eraser's image equals the background**, so the object bake (cells that
   differ from the background) gave it 0 cells. New `game.json
   objimg_full_objects` {room: [objects]} (`tools/graphics/gen_object_patches.py`): those
   objects keep every cell of their bounding box. Object 73 now bakes 280 cells
   (+1.8 KB compressed in room 4). Room 2's eraser (39) has no image at all, so
   its entry changes nothing; room 2's credits still to be checked.
2. **`Var[308]` held the raw SCUMM id** (73) while the engine knows object 73 as
   compact id 53. `patches.json objid_globals` `{"*": [308]}` declares it an
   object global, and the converter's store remap now also covers a declared
   global that the global map moved into a RAM array (`tools/convert/scumm2mi64/ls.py`,
   `_scumm_gid_of`: a lowered `{indexed, from_literal}` member counts by its
   SCUMM id). MI1/MI2/Zak/Loom/Indy3 declare no objid global in a RAM array, so
   their conversion cannot change.

### 11.2 The opening's input: SC_078

During the opening `VAR_VERB_SCRIPT` is **SC_078** (room 4 LS_206 sets it), not
SC_004. A scene click with an object under the cursor does
`walkActorToObject(ego, obj)`, `WaitForActor`, then `startObject(obj, 10)` when
the object has a Walk-to handler (else Look at). The objects' Walk-to handlers
start LS_200 while `Bit[69]` (opening not done) is clear; LS_200 is the fall
(walk to (81,131), trap door object 61 opens, costume CO_138, `putActorInRoom(1,5)`
+ `actorFollowCamera`, which SCUMM64's OP_FOLLOWCAM turns into the room change).
Each object's verb 90 handler stores its default verb in Var[123] for the
right button. LS_217 is the skip-intro handler (it waits on Var[209], which
LS_200 sets, or Escape) and jumps to the office.

SCUMM64 already does all of this: no engine change. One test-harness lesson: the
hover script SC_079 puts the object under the cursor into Var[108] each frame,
so an injected click must come a frame after the cursor is moved there (a
teleport-and-click in the same instant reads the old Var[108] and walks to the
floor).

### 11.3 Still open in the opening

- **The title logo (object 62) takes the hover and clicks.** Its DOBJ class is
  32 (untouchable, `0x80000000`); SCUMM64 maps v5's 32 to its class 24, but object
  62 is a pool object (40062) and pool objects start untouchable only with
  `limits.seed_pool_untouchable` (Zak's). Next: set it for Indy4 and check that
  nothing else in the opening was relying on touching a class-32 object.
- **The attic's second figure** is the white placeholder (§10.1).
- **Rooms 5, 6, 7 and the office:** the rest of the falls (room 5's LS_201 loads
  room 6; room 6's LS_203 `loadRoomWithEgo(78, 5)` puts Indy at object 78 back
  in room 5), the catacombs (7) and the office scene in room 1, which ends in
  New York.
- **ORPHANTRACE does not build** on main (`romcall_asm.s`: "MAINCALL vector 7 is
  startObject now: ORPHANTRACE needs a new OT_VECTOR"); not an Indy4 issue.

## 12. M4, continued (2026-12-04): rooms 5-7

Verified in VICE on the `boot` cart, driven by injected clicks (cursor moved,
then a click a second later, after each room's cutscene ends):

| Room | Click | What happens |
|---|---|---|
| 4 attic | the peculiar statue | walk, trap door, fall (LS_200) -> room 5 |
| 5 storeroom | the rope (Look at: no Walk-to handler, so SC_078 runs verb 9) | LS_201: the totem falls, Indy rides it -> room 6 |
| 6 archive | the books on statues | "These books don't look familiar.", LS_200 -> room 7 |
| 7 catacombs | coal chute | "Looks pretty slippery." (it leads to room 3 only after the opening, `Bit[69]`) |
| 7 | cat figurines 116-119 | each: walk, its own line ("An imitation of Bast...", "One of Tutankhamen's pets"...) |

Credits keep appearing and clearing in every room ("background art by:",
"original music and arrangements by:", "indiana jones theme music composed by:").

### 12.1 The title logo: `limits.seed_pool_untouchable`

Object 62 (pool 40062, DOBJ class 32 = untouchable) took the hover and clicks
over the statue. Zak's flag seeds pool objects untouchable from their class
rows (v5's 32 is SCUMM64's 24 in the class table): the logo no longer labels or
catches clicks. **Done** (`game.json limits`).

### 12.2 The figurines: `limits.object_id_walks` 116..119

Room 7's opening arms a puzzle once two figurines have been examined: LS_207
makes the second one the real figurine (class 145) and a neighbour the decoy
(146), sets `Var[212] = (Var[209] - 116) + 5`, and sets `Var[219]`, which ends
LS_216's wait. With compact ids (74..77) the arithmetic mixed compact and raw
ids (`Var[212]` came out -36; LS_216's skip path loops `Var[442]` from raw 116
to compact 77, one pass). MI2's mechanism for this (room 72's bone maze):
`limits.object_id_walks` [{116..119}] keeps the run at affine pool ids
(40116..40119) and the scripts' raw 116..119 arithmetic. Verified:
`Var[209]` = 117, `Var[210]` = 118, `Var[212]` = 6, `Var[219]` = 1.

### 12.3 How the opening leaves room 7 (found: §12.4)

After the figurines, LS_216 ends on its normal path without changing rooms
(only Escape's skip path assigns the figurines at random and loads room 1). The
figurines' other handlers are empty (Look at, Pick up), the coal chute waits
for `Bit[69]`, and room 7 has images named `real-cat-gone` (128) and
`fake-cat-1-gone` (129): a scene where figurines are taken is still to come,
triggered by something not yet found (a timer, an actor walk, or an object not
tried). Next: read room 7's remaining scripts (LS_201..206, 209..215) and the
global scripts they start for the trigger, or play the scene once in ScummVM
to see what the player does. Also unchecked: the four white figures are room
7's actors 5..8 (CO_128, the cats?), not in `actor_config.json` yet.

The test harness used for this round was not kept; the driver
is easy to rebuild (cursor `$1BE4/$1BE6`, click latch `$1BE2`, room `$E1D7`,
cutscene `$CFA5`, VM slot ids `$1688`, screenshots with the monitor's
`screenshot "file" 2` from a `-console` VICE).

### 12.4 Room 7's way out: `chainScript` in object handlers (`dialect.oc_chain_script`)

Each figurine's Walk-to handler, on the second figurine examined, does
`startScript(207, [obj]); chainScript(201, [])`: LS_207 picks the real figurine,
then LS_201 plays the cat ("PFFFFT!", "YOW!!") and moves Indy to room 3
(`putActorInRoom(ego, 3)` + `actorFollowCamera`). `scumm2mi64/oc.py` listed
`chain_script` among its silently skipped ops, so the chain was gone and the
opening sat in room 7. New `game.json dialect.oc_chain_script` (Indy4 only):
a literal `chainScript(N, args)` in an object handler is lowered to the
handler's start_script path plus a STOP (ScummVM `o5_chainScript`: run N now,
end this script); the synthetic STOP shares the offset but records no label.
Other games keep the old (dropping) output until their replays run with it.

Verified in VICE: two figurine clicks, the cutscene, room 3 (the basement)
with Indy in it. The rest of the opening: room 3 -> room 1 (LS_213), the office
scene, New York.


## 13. M5 (2026-12-04): New York with the full verb and inventory UI

Goal: the first scene with the real interface (room 10, New York), without
playing through the opening each time.

### 13.1 The `ny` test cart

`game.json` carts gain `ny` (same rooms as `boot`, `global_blob
global_scripts_nyboot`, audio off). Its SC_001 is a `global_script_replacements`
entry (`when: ny_boot`): SC_001's own init up to the copy-protection skip (both
-7873 tests compare with 0), its charset/cursor setup, then room 1 LS_220's exit
block verbatim (Bit[19], object 23 the magazine, SC_085, `VAR_VERB_SCRIPT` 4,
Indy's suit), `Var[224] = 1` (came from the office) and `loadRoom(10)`. Room
10's entry then runs `SetScreen(0,144)` + `startScript(19,[2])` as in the game.
Boot to New York: about 25 s.

### 13.2 The `indy4` personality (`src/game/pers/indy4/`)

A copy of `pers/mi2` with Indy4's facts: text verbs 3..12 (SC_018), sentence
verb 100 (SC_014 writes it), inventory image verbs 101..110 in SC_132's 2 x 5
grid of 4 x 3 cells from (20,19), and the page arrows 111/112 as TEXT verbs
(found by `label_at`, SC_004 pages). `game.json`:

- `ui_personality: indy4`; `verb_slots` ranges [1,12] [100,112] [120,132],
  `image_verbs` + `mixed_verbs`, labels [3,12] [100] [111,112] [129,132],
  `image_rooms [98]`, `image_exclude` the panel art 1262..1264/1352/1353.
  50..55 (panel-art variants, fight strip) get no slot: with mixed verbs the
  verb table has 5 arrays and holds 43 slots; the fight is out of scope.
- `sentence_vars` 107 verb, 108/109 objects, 110 awaiting, 111 default,
  120 hover.
- `ui_font` (MI1's proportional font, copied from mi2-dos): SC_018 spaces the
  verbs for the original's narrow font; in 8-px cells "Pick up" ran into "Use".
- `limits.visible_inv` 10; `regenerate_rooms.sh` builds the verb-image catalog
  again (140 images, 23.9 KB).

### 13.3 Two converter-data fixes

- `patches.json prologue_free_scripts` {2: 3, 3: 1}, as MI1/MI2: SC_002 is
  `VAR_SENTENCE_SCRIPT`'s target, whose locals the engine writes. With the
  plain prologue it reloaded Local[0..4] from Global[20..24] (where the
  dispatcher leaves objA), so every sentence ran with verb = the object.
- `literal_compare_no_remap` {"SC_004": [1]}: SC_004's Local[1] is the input
  code, but literals that are also object ids were rewritten to compact ids
  (keys 109/102, fight verbs 53/54, slot 110, arrows 111/112), so an inventory
  click fell through to `Var[107] = 102`. `limits.compact_identity` (MI2, Zak)
  would remove this whole class below `max_objects`; it renumbers every
  compact id, so it waits until the opening can be re-verified with it.

### 13.4 Verified in VICE (headless, `ny` cart)

Room 10 draws the panel, the sentence line and the magazine icon. Hover gives
"Pick up newspaper"; the click walks Indy over and the newspaper icon appears
(two icons). Look at + the newspaper icon: "It's today's paper."

Open, next:
- talk text is placed at the top-left, over the white placeholder actor, not
  over Indy;
- the white placeholder actors (CO_94 etc.) in room 10;
- a click in the 6-px gap between verb rows hits nothing (the original's verb
  boxes are 14 px tall);
- the real route to New York (room 3 -> office -> LS_220) is not yet played.
