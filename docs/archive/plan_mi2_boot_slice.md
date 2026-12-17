# Plan: MI2 boot slice (original files to Scabb Island)

**Status:** DONE. The slice grew into the Scabb hub cart, and MI2 plays end to
end since 2026-11-23; `docs/plans/plan_mi2_hub_carts.md` has what is left.

Goal: boot Monkey
Island 2 on SCUMM64 and reach Scabb Island, super basic, with as few engine changes
as possible. No iMUSE, no fades, no inventory icons, no scale tiers, no z-plane
work. Builds on an earlier v4→v5 delta study for MI2 and corrects it in places (§6).

Source: your copy of the game, `MONKEY2.000` md5
`3686cf8f89e102ececf4366e1d2c8126` = ScummVM `monkey2` DOS EN, SCUMM v5.

**How this was measured:** a headless ScummVM trace (`--boot-param=10001`,
`--debugflags=SCRIPTS,RESOURCE`), a `scummrp` dump with `descumm -5`, the repo's
`ScummV5Reader` run over all of MI2 and over the three converted games, and a
throwaway 8bpp strip decoder through retropixels. **Not done: no unpacked tree
was built and the converter never ran on MI2**, so §3 is a lower bound.

## 1. The boot path (traced)

| Step | Room | Script | What happens | Needed? |
|---|---|---|---|---|
| 0 | 108 `copycrap` | SC_130 | Copy-protection wheel, then difficulty choice | **Cut** (`SC_1`) |
| 1 | 87 `dinky-hol` | SC_92 | Elaine, Guybrush on the rope; 2 actors talk | Keep (cheap talk test) |
| 2 | 3 `sky`, 103 `open-cred` | SC_52, LS_200/201 | Credits, 18 object images, music-synced | Keep (MI1's end-credits text machinery already handles this much text) |
| 3 | 109 `long-shot` | SC_52 | "Deep in the Caribbean / Scabb Island" caption | **T1** |
| 4 | 5 `campfire` | EN, LS_200..205 | Fink and Bart scene, 3 costumes plus the fire | **T2** |
| 5 | 4 `shore` | LS_204 | Cutscene: ego walks, camera pans, monologue | **T3** |
| 6 | 1 `part1` | SC_93 | Part One title | T4 |
| 7 | 7 `woodtick` | SC_93 `loadRoomWithEgo(43,7,696,49)`, LS_203/207 | First real player control | **T4** |

Room 5's LS_202 ends with `CursorShow`, but the shore immediately enters a cutscene
(`Bit[164]` → LS_204 → SC_93). **The player gets no real control until Woodtick.**

Slice content:
- **Rooms (8):** 87, 3, 103, 109, 5, 4, 1, 7.
- **Globals (23):** SC 1, 2, 4, 5, 6, 7, 9, 11, 12, 14, 16, 17, 18, 21, 22, 36, 51,
  52, 85, 92, 93, 107, 108.
- **Costumes (14):** 1, 16, 27, 32, 33, 63, 103, 142, 148, 149, 159, 160, 161, 162.
  (Rooms 94 and 9 are touched only for inventory and
  the `pickupObject(76,9)` setup, which the `SC_1` patch can remove.)

## 2. Three levers that shrink the job

**`VAR_VIDEOMODE` = 13.** 87 script sites test `== 19`, and the non-19 branch is
the shipping EGA path: instant `RoomIntensity`, no ramps. Example: room 5's LS_205
fire flicker is an endless loop when `== 19` and a plain stop otherwise.

**`VAR_SOUNDCARD` = 1, `VAR_SOUNDRESULT` 0 on a cart with no driver.** The slice has
66 result reads: 29 `if (> 0)` and 3 `if (< 1)`, 30 `Local[8] =` under those guards, and
4 `Local[0] =`. The polling loops (`SC_52 $16D3`, `$176D`) exit at once on 0. **The
study's per-callsite result table is not needed for this slice.** The 4 `Local[0]` sites
are polls too: `SC_50` and `SC_93` (`[13,169]`, behind `Var[597] == 1`), LS_204 in room 4
(`[13,108]`, behind `VAR_SOUNDCARD >= 3`) and LS_202 in room 87 (`[279,0]`); each exits on
0. `OP_SOUND_KLUDGE` now answers these queries: sound status truthfully, `get_param` and
`query_queue` with 0.

**`EPAL` and CLUT give costumes an EGA palette.** Every room has `EPAL`, which maps
256 colours to an EGA dither pair (the first 16 map to themselves), and CLUT 0..15
is exactly EGA in all 110 rooms. So the unpacker can rewrite each costume palette
to EGA indices, and the existing EGA-index sprite pipeline runs untouched.
Caveat: costumes use room-dependent colours. CLUT 16..191 differs per room and
192..255 matches room 5 in only 42 of 110 rooms, so each costume needs a declared
home room. The result is approximate, which is fine here.

## 3. What has to be built

### Extraction: `tools/unpack/unpack_v5.py` (new, the Loom/Indy3 pattern)
Reads `MONKEY2.000/.001` (XOR 0x69, 8-byte big-endian headers) and writes the
MI1-shaped `unpacked/` tree, so the 71 tools that read that tree stay as they are.

| Output | From | Conversion |
|---|---|---|
| `SC_`, `EN`, `EX`, `LS_` | `SCRP`, `ENCD`, `EXCD`, `LSCR` | Header swap only |
| `CO_` | `COST` | Header swap; offsets stay valid (v5's +2 base = v4's 6-byte header). Palette → EGA via EPAL |
| `OC.dmp`, `OBHD.xml` | `OBCD` (`CDHD`, `VERB`, `OBNA`) | Flatten; `CDHD` already in 8-px units; re-base verb offsets |
| `BX.dmp` | `BOXD` + `BOXM` | Concatenate; 20-byte boxes and the run-length matrix match; count is u16 → u8 |
| `SA.dmp` | `SCAL` | Header swap (check the reader at build time) |
| `BM.ppm` | `RMIM` + `CLUT` | **New 8bpp strip decoder** (below) |
| `zplane.png/.pbm` | `ZP01` | First plane only (room 4 also has `ZP02`, ignored) |
| `OI.ppm`, `OI.dmp` | `OBIM` (`IMHD`, `IMnn`) | **Open:** read the `OI` consumers first for multi-state layout. Rooms 87, 103, 4, 7 |
| `dobj.xml`, `roomnames.xml` | `DOBJ`, `RNAM` | As `unpack_v3.py` |
| Sounds | | Skipped (`audio: false`) |

Strip decoder, already prototyped: codes 14-18/34-38 (Basic V), 24-28/44-48
(Basic H), 64-68/104-108 (Complex), 84-88/124-128 (Complex, transparent) cover
every strip in all 110 rooms, about 100 lines. Rooms 5, 109 and 87 rendered
correctly and quantized acceptably on retropixels' defaults (orange goes brown,
the existing `-c yuv` per-room knob applies). The 11 `BM.dmp` references must be
audited: they expect 4bpp and must not read 8bpp data.

### Converter and reader fixes
Measured by comparing reader output for the slice with all of MI1, Loom and Indy3.

| Item | Status | Work |
|---|---|---|
| Reader vs descumm | 999 files, 61,993 instructions, **1 desync** | Read verbOps sub 0x17 BackColor (`SC_21`) |
| `pickup_object` (v5 form) | **Silently dropped**: no case in `ls.py`/`oc.py` | Lower to `OP_PICKUP` (room arg ignored); check the ownership-walk code in `util.py` |
| Costume format `0x59` (32 colours) | `render_costume.py` raises; 3 slice costumes use it | 32-entry palette, 3-bit run / 5-bit colour RLE; check the other costume readers |
| `get_object_state` | Lowered in `ls.py` and `oc.py`, never exercised | Test it |
| `draw_object` v5 forms | Not in other corpora | Check they reach the set-state path |
| actorOps 18/19 zclip | New | Confirm they are ignored cleanly |
| roomOps 8/10/11 intensity, effects | New or Indy3-only | Confirm they are dropped cleanly |
| verbOps 22 `SetToObject`, 23 BackColor | New | Drop for the slice: inventory has no icons |

### Data: `data/mi2-dos/`
- `game.json`: `scumm_version` 5, `boot_vars`, carts (`viewer`, `boot`), `audio: false`.
- `patches.json`, plus `regenerate_{rooms,scripts}.sh`.
- `source_patches` for `SC_1`: skip SC_130 and the ~4 KB debug warp table; set the
  difficulty explicitly. `SC_1` also fills strings 21/22/30/42/44 (289
  `SetStringChar`); those are copy-protection data unless a reader turns up.
- `global_remap` for the 33 slice vars ≥ 256.
- `global_space`: bit window grown to 50 words, because 4 slice bits are ≥ 576
  (`Bit[726,728,781,782]`). Placement from `check_global_space.py --propose`.
- `sentence_vars` scan of `SC_4`/`SC_22` (needed for T4 only).
- **Prune globals to the 23 above.** The whole game does not fit (§5).

### Engine: expected near zero
No VM opcode is known to be needed. Expected touch points:
- UI personality: start from `pers/indy3` (generic text verbs) for T4.
- Actor overrides so the campfire fits the sprite budget (5 actors put in the room;
  the fire likely goes).
- Ego in other costumes (63 at the campfire, 149 on the rope), through the existing
  ego pool or planted paths.

Unverified limits to check early: costume ids above 127, room ids above 99, object
ids to 1159 through the compact table.

## 4. Milestones

Each one builds on the last and has a visible check. Sizes are relative.

| # | Deliverable | Done when | Size |
|---|---|---|---|
| M0 | `unpack_v5.py`, manifest, reader fix | `check_reader_parity.py --game mi2-dos` reports 0; tree is deterministic | M |
| M1 | Room art and objects, viewer cart | Rooms 87, 3, 103, 109, 5, 4, 1, 7 display on VICE; the Loom/Indy3 viewer stub | M |
| M2 | Costumes: EPAL palettes, `0x59`, actor config | Contact sheets correct; Guybrush walks in the viewer | M |
| M3 | Script conversion, `SC_1` patch, boot vars | **T1:** boots through room 87 and the credits to the Scabb caption | M-L |
| M4 | Talk and actor scenes | **T2:** the campfire plays to the end | M |
| M5 | Walk, camera, walkboxes | **T3:** the shore cutscene runs to SC_93 | S-M |
| M6 | Verb panel, sentence, Woodtick | **T4:** control in Woodtick, walk and Look work | M |

M3 carries the most uncertainty: it is the first time the converter meets MI2.

## 5. Deliberately deferred, and the debt it hides

- **Global capacity is a whole-game problem.** About 226 non-engine globals (176
  above 255) + 39+ engine vars + ~50 bit words + reserved slots is well over the
  256-entry table at `$CC20`. The slice uses only 67 vars and 30 bits, so pruning
  hides this. It needs a real answer before MI2 goes past a demo.
- iMUSE and music, including interactive sync (Largo's theme and others). Some of
  these sites do not fall through on 0 and will need the study's §3 table.
- Fades, shake, colour cycling; multiple z-planes (room 4 ships 2, used by box mask);
  inventory icons from room 94; string slots; FL objects; scale tiers; save/load.

## 6. Corrections to the v4→v5 MI2 delta study

| Study says | Measured |
|---|---|
| §6: DOS floppy has no copy protection | **Wrong.** SC_130 in room 108 prompts, compares `Var[490]` with `Var[518]`, quits after 3 failures. ScummVM aliases 490 to 518 (`script.cpp:702`) so any answer passes |
| §1 item 1: iMUSE stub with result table is the top item | Not needed for the slice (§2) |
| §1 item 9: converter rewrite for v5 container is L | Reader is almost done; tree-shaped unpacker plus one strip decoder. Still M |
| §2: pickup needs only the room arg | The v5 form is not lowered at all and is silently dropped |

## 7. Verify before M3

The first trace ran with `VAR_SOUNDCARD` 3, `VAR_VIDEOMODE` 19, Easy Mode
(`Bit[567]=1`, from boot param 10001), and was stopped once it reached room 7. A
second run with `music_driver=pcspk` + `render_mode=ega` took the same room sequence
up to room 7 (it was stopped one script earlier). ScummVM's `VARS` channel does not
print values, so the seeds were **not read back**, only configured. Regular mode is
still unrun. The first C64 boot (M3) tests the real values directly.

## 8. M0 results and notes for M1

Built: `tools/unpack/unpack_v5.py`, `data/mi2-dos/game.json`, `make GAME=mi2-dos unpack`
(now picks the unpacker from `scumm_version`), reader fix.

| Gate | Result |
|---|---|
| `check_reader_parity.py --game mi2-dos` | 2937 segments, 69,732 instructions, **0 desyncs** |
| Same for mi1-ega, loom-ega, indy3-ega | 0 desyncs each |
| `--check-scummrp` | 110 rooms, 1271 blocks byte-identical, object-image ownership agrees |
| Two runs of `make unpack` | Byte-identical tree (59 MB, not committed) |
| Census | 1145 objects, 595 with images (1047 states), 612 LS, 167 SC, 162 CO; z-planes 35/48/21/6 as the study |
| Eyeball | Room 4, its 2 z-planes, room 103 objects correct |

Reader: verbOps 0x16 is assign-object (word + byte), previously read as one byte
and resynced only by the `$FF` scan; 0x17 is BackColor. Neither occurs in the other
three games.

For M1 (see the format notes in `unpack_v5.py`'s docstring):
- `OI.dmp` holds raw v5 blocks. `tools/graphics/gen_object_patches.py`, `census_object_images.py` (a one-off census, since removed),
  `re/decode_object_image.py` and `gen_actor_patches.py` (`clip_objects`) decode it as
  EGA RLE and **would misread it silently**. Make them read `OI*.ppm`, and fail loudly
  on a v5 `OI.dmp`.
- Multi-state objects: `OI_<n>.ppm` is new. The credits use state 2 (object 1119's is
  solid black, which erases the picture). The bake must key frames by state.
- `CO_*.dmp` palettes still hold room colour indices (M2). `render_costume.py` reads
  them as EGA indices and raises on `0x59`/`0xD9` (40 of 162 costumes).
- `charsets/CH_*.dmp` is the v5 layout; `gen_game_limits.py` must not parse it as v4.
- Credits fades are palette-range `RoomIntensity` (LS_200 in room 103), dropped under
  the plan. Pictures will cut rather than fade; check that nothing stays visible that
  the fade was hiding.

## 9. M1 results and notes for M2/M3

`make GAME=mi2-dos CART=tour` builds a 432 KB cart (27 of 64 banks) that shows all 8
rooms on VICE, both ends of the wide rooms included. Build in a scratch worktree:
a GAME switch leaves stale generated files in `src/`. On a fresh tree run
`SCUMM64_GAME=mi2-dos python3 ../tools/build/gen_game_limits.py --cart tour` before the first
`make`. **Set `SCUMM64_GAME`:** without it the tool writes MI1's limits, and `make` then
treats them as up to date.

Built: `data/mi2-dos/` manifest, patches and recipes; true-colour pixels in
`gen_object_patches.py` (off for EGA games: MI1, Loom and Indy3 test rooms bake
byte-identically); loud failures on a v5 `OI.dmp`; `limits.stable_needs_cart`.

Measured:
- **Scripts:** all 167 globals and the 8 rooms convert with 0 failures. All strip
  code, walkbox, BX/SA and OC conversions were accepted by the toolchain unchanged.
- **The real scripts already run.** Room 103's EN starts `SC_52` by itself, so the
  stub's tour raced the genuine credits: credit text and pictures, "You guys get out
  of here!", campfire dialogue and the Part I title all appeared. Treat this as
  encouraging, not as M3 done: stub and `SC_52` both change rooms, so what was seen is
  not the real boot order.
- **Credits text piled up** in that run (several credit blocks overlapping). It may be
  the race or a real `print(254)` clearing gap. Judge it at M3 without the stub.
- **Objects:** room 103 pictures and room 87 pillars and chest appear; state 2 is not
  implemented, and `drawObject(n, state 2)` must lower to erase (M3).

M2 (costumes): every actor currently draws as a small generic figure.

M3 inputs, from the converter's warnings:
- ~200 reads and writes of globals above 255 are dropped (`cond_eq` 99, `expression`
  58, `cond_lt` 32...) because `global_remap` is still a skeleton. Remap the 33 slice
  vars; the pruned whole-game remainder can stay dropped.
- `setClass` on classes with no storage: 28 literal + 35 variable-object sites.
- `Var[252+i]` overflows the table, so re-home it with `indexed_array_map` (this also
  clears the `print_capture` overlap with Var[255]).
- `SC_85` takes 8 args: set `arg_overflow` (3 slots) or `global_arg_overflow`.
- `getInt` text escapes with var index 0 collide with the string terminator (8 sites).
- 2 messages truncated; 5 recursive `startScript`s to check against ScummVM.
- `warning_census.json` does not exist yet, so that gate is off until M3 writes it.

Debt: `verb_slots` is shaped for the Indy3 personality at compile time (M6:
`pers/mi2`). `limits.stable_needs_cart` keeps most of the whole game's stable objects
in the pool, the same capacity debt as the globals (§5).

## 10. M2 results

The tour cart now starts in Woodtick, where Guybrush (CO_001) walks between boxes 26
and 24 with the camera following, on the real sprite path.

Built:
- `render_costume.py` reads format `0x59` (32-entry palette, 3-bit run / 5-bit colour).
- `unpack_v5.py` rewrites each costume palette to EGA: nearest colour under the CLUT
  of the room that stores the costume. **§2's `EPAL` idea was wrong:** its dither pairs
  tint skin pink.
- `data/mi2-dos/actor_config.json`, hand-written (MI2 has no IR for
  `gen_actor_config.py` to mine).
- `game.json ego.spr`, generated into `GAME_EGO_SPR`. It replaces a literal 10 in
  `game.c` and `build_crt.py`, and other games default to 10. MI2 uses 8 (orange).

Facts:
- CO_001's anim layout matches MI1 (stand a4-7, walk a8-11, heads a16-19), so the ego
  bake needed no change. Ego frame budget: the usual 4 dirs x 9 frames.
- Three inks cannot carry MI2's Guybrush: the blue coat goes black, so he reads as head,
  hands and legs on dark backgrounds. The hardware allows separate upper and lower
  colours ($D028/$D029) if this needs improving.
- **Baked:** CO_001, CO_016 (Largo), and for the ego CO_063, 159, 162, with 161 from the
  credits actors (6.6 KB).
- **Skipped by the pool (no stand/walk grid):** CO_032, 033 (campfire pirates), 103
  (Elaine), 148 (actor 10 in room 87), 149 (ego on the rope), 142, 160. They are single big poses and need M4's decision
  per scene: `chore_only_costumes` with curated `frames_keep`, or planted figures as
  MI1 does. Many exceed a sprite cell (rope figure 51x146).
- The campfire's fire (actor 7, CO_027) is deliberately not in the config.

## 11. M3 results

`make GAME=mi2-dos CART=boot` builds a 418 KB cart. **The real `SC_1` boots unattended
through the whole path: 87 → 3 → 103 → 109 → 5 → 4 → 1 → 7**, about 5 minutes to the
Woodtick verb panel. T1 is met, and T2 and T3 already play through (M4 and M5 are now
about quality, not reachability).

Build order in a fresh tree, serially: `make ... rooms`, then `make`. With `-j` alone the
room table can run before the bundles and report them stale.

Patches and lowering (`data/mi2-dos/patches.json`, all same-length source patches):
- **`SC_1` copy protection:** `if (Local[0] == 0)` compares against 32767, so SC_130 never
  runs. Regular mode: `Bit[567]` and `Var[98]` are already 0.
- **`Var[597] = 0`:** the scripts' own no-music timing. At 1 they poll a sound that never
  plays and skip their fallback delay; the Part One title lasted 2 s, now about 13 s.
  One writer, 14 sites in the whole game.
- **Credits pictures:** 18 `drawObject(n, state 2)` become state 0. State 2 equals the
  background, so it is an erase, and `.objimg` has one image per object.
- **Credits text:** 11 `CursorCommand` slots (dropped anyway) become `drawBox` over the
  previous block + `breakHere`. The game erased text with a palette fade.

Converter:
- **Plain v5 `drawObject(n)` was silently dropped** (no x, no state): now `STATE_DRAWOBJ`.
  Earlier "working" pictures came only from the state 2 sites, drawn at erase time.
- **v5 `pickupObject`** lowered in `ls.py` and `oc.py`.
- **`dialect.draw_box_cells`:** a black partial `drawBox` prints spaces over its cells.
- Unchanged for MI1, Loom and Indy3 by construction: `pickup_object` is v5-only in the
  reader, v3/v4 `draw_object` always has x, and the box rule is behind a flag. Not
  verified by a rebuild of those games.

Data: `global_remap` for the 33 slice vars; `Var[252+i]` moved to RAM at `$1DB0`
(`indexed_array_map`); `arg_overflow` [127,128,129] for `SC_85`; `sentence_vars` 108..110.

Diagnostics in the slice: only `getActorWidth` in `SC_2` among the global scripts. Rooms
report `setClass` on classes with no storage bit (rooms 4, 7, 87), a var-form
`startScript` and `get_actor_facing` in room 7, a non-literal actorOps in room 5, and
`loadRoomWithEgo` to rooms not on the cart (expected). **M6 must read rooms 4 and 7's.**
`warning_census.json` waits until M6, because the slice's warnings are still moving.

Known, not fixed:
- **Credits quality:** with no fades, new pictures overlap text, and text wipes clip
  pictures where they overlap. Readable, not pretty.
- **Text colours:** `print(254)` maps `Color(n)` through `EGA_TO_C64[n & 15]`, which is
  arbitrary for 256-colour indices, so credit colours are effectively random.
- **Actors:** the big-pose costumes (§10) show as generic figures (M4).
- **Verb panel:** labels overlap ("Pick urse") and it has no inventory (M6). Clicking is
  untested.
- **Regular-mode route** is now what runs on the C64, confirming §7.

## 12. M6 results: T4 reached

The player has control in Woodtick on the real boot path (M6 done before M4, by
decision). Verified on VICE with real clicks (cursor + click latch):
- **Walk:** a ground click walks Guybrush and triggers the game's own toll-bridge scene.
- **Dialogue:** the menu renders, a click picks a line, Largo answers, the conversation
  runs on through later menus and control returns.
- **Look:** Look at → shovel walks over and reads "THRIFTY-DIG -- For the treasure hunter
  on a budget."
- **Pick up:** the shovel reaches `Var[134]`, SC_9's inventory table (§13).
- **Scrolling and hover:** the wide room scrolls, verbs highlight, the sentence line
  follows the cursor through SC_22/SC_12.

Built:
- **`src/game/pers/mi2/`:** `pers/indy3`'s design with Center()ed labels in both drawing
  and hit-test. No inventory.
- **`dialogue_bridge` as data:** MI2's SC_14/SC_32 are MI1's with renumbered globals (MI1
  193/228/229 = MI2 175/176/177; verbs 120..128, 109/110). `verb_mailbox` is Var[175].
- **`prologue_free_scripts` {2: 3, 3: 2}:** this was emptied at M1, and every sentence
  ran with stale arguments and did nothing. Indy3's note describes the same symptom.
- **`Var[252+actor]` moved to 85..97 by `global_remap`,** replacing M3's RAM array:
  literal writes (`Var[252+9]`) fold to plain globals, so they never reached the array.
  Reads and writes now share storage. Actor hotspots are still untested in play: no
  slice script sets those entries before the test point.
- **`warning_census.json`:** the gate is on; a new kind of loss fails the recipe.
- **Test harness** (a local driver, not committed). Under `-warp` the boot
  reaches Woodtick in about 20 s.

Exits: paths to rooms not on the cart are refused at build time, so Woodtick is the end
of the slice.

Known, not fixed:
- **Close / Talk to touch** on row 23: one-column gap lost to the centring.
- **Big-pose actors** still generic (M4; §10). The Largo scene switches to CO_94/95,
  which are not in `actor_config`.

## 13. Icon inventory

MI2's inventory is image verbs bound to room 94's objects, and it now runs as the
game wrote it. Verified with real clicks: pick up, icon appears; hover fills the sentence
line; Look at, "Use shovel on", "Give shovel to" from the panel; scrolling with SC_9's page
rule; icons disappear during the dialogue menu and return afterwards; Largo's robbery
empties the riches through the game's own scripts.

(An interim text-name version came first. This replaces it and removes its
SC_22 source patches, so SC_22's own hover arithmetic runs.)

- **`verb_slots.mixed_verbs`** (`GAME_VERB_MIXED`): text and image verbs in one panel,
  reusing `game/ui_verbimg.s` (Loom). In this mode images bind from any room, the blit
  skips a hidden strip or a saved verb, text verbs keep C64 colours, and Dim lowers to On
  (Dim shares the IMAGE bit; a dead arrow is On with a blank image).
- **Reader:** verbOps 0x16 is the image op (`image` + `image_room`), the same path as
  Loom's sub-op 1.
- **Catalog:** `verb_slots.image_rooms` [94] bakes every object of the room, because SC_9
  reaches them through a local. 139 images, 20.6 KB. Room 94 ships on the cart although
  no script enters it. Converted with `-c yuv`: the default turns the blue backing lavender.
- **X above 255:** `VERB_TABLE_X` is a byte, so slot x=280 wraps to 24. `set_ci` reads
  x < 64 as wrapped, in mixed mode only (MI2's images all sit at x >= 144).
- **`pers/mi2`:** `ui_draw_inventory` repaints images after the strip is cleared;
  `inv_at` hit-tests SC_51's layout and applies SC_9's arrow rule.
- **`getInventoryCount` inside an expression** is lowered (SC_9's page count).

**Sentence reset (found here, affects all play):** `OP_DO_SENTENCE` stops SC_4 before its
`startScript(11)`, so the verb never returned to Walk to and later ground clicks did
nothing. `sentence_vars` now declares awaiting 111, default_verb 112, hover_obj 155,
remembered_verb 154: MI1's scheme one higher, so the engine's reset runs.

Known limits:
- **955, the blue button grid behind the verbs, is left out** (`image_exclude`):
  `bmptext` paints text on black cells, so text over it needs work. It is the original
  look, though.
- **Icons do not highlight on hover** (the sentence line does).
- **Use/Give against a real target** is untested: nothing in the slice wants the shovel.
- **Static prepositions only:** `preposition_overlay` is empty, and MI2's scripts
  `setClass` tiers 1..4 for a few objects (`set_class_no_bit` bucket).
- **MI1, Loom and Indy3 were not rebuilt.** `ui_verbimg.s` changes are behind
  `GAME_VERB_MIXED`, the reader change touches a sub-op they never use, and the new
  `ls.py` branches are v5 or flag-gated.

## 14. Part One on one cart

All of Scabb Island fits on one cart: `part1`, 27 rooms (the boot path, rooms 1..24, and
87, 103, 109), **54 of 64 banks**, with about 338 KB of free gaps inside the used banks
(freemap sidecar) and 10 banks untouched. No audio and no curated actors yet: those are
what will spend the rest. Part One originally ended at SC_101 with room 25 off the cart; rooms 25, 68, 74 and 82 are now on
it (2026-11-05, 57 banks), so it is the start of the Scabb cart in `docs/plans/plan_mi2_hub_carts.md`.

**Globals.** 76 vars above 255 were measured; about 36 scalars and the arrays really
matter. `global_remap` puts them in free low slots plus 17 unused words of the bit window
(`global_space.bit_vars.holes`). Arrays stay contiguous (252+i, 285+i, 334+i), and a
high indexed base now honours the remap (`_indexed_array_addr`).

**What broke, in the order it appeared:**

- **Room text.** Rooms 8, 9, 14 and 21 hold 259..286 messages and 16.5..19 KB of scripts
  and text. `limits.room_msg_wide` lists them: every message opcode there gets an
  `OP_MSGHI` prefix (hi 0 too, since handlers are rebased after their jumps are fixed), the
  table uses the global scripts' wide header, and a bundle over 16 KB keeps its table at the
  start of the **next** bank. `scripts_size` runs to the end of the first bank, so the table
  address comes out as `$4000`; the readers take bit 6 as "next bank" (`room_msg.s` rrc,
  `vm_rom.c`). `build_crt._place_16kb_bundle` finds two adjacent banks. setObjectName takes
  the prefix too, and reads the high byte at apply time: another slot printing in the same
  tick could clobber it (rare, accepted).
- **Literal compares rewritten as object ids.** SC_14's `Var[100] > 128` became `> 74` once
  object 128 was on the cart; 450+ sites did this. `limits.compact_identity` gives a stateful
  object its own SCUMM id as compact id, so the rewrite is a no-op below `max_objects`. 31
  sites remain, nearly all real object compares; SC_52 Local[8] and SC_100 Local[0] are on
  `literal_compare_no_remap`. Every stateful object on a cart is stable now, so a second cart
  needs this revisited.
- **Pool ids read as negative.** SC_2 opens with `if (Local[1] <= 12)` ("an actor?"), and
  40000+ is negative as int16, so every pool object was taken for an actor and no door ever
  fired. `limits.pool_base` = 16000 for MI2 (under `$4000`, bit 14 stays clear for
  `game_change_room.s`); MI1 keeps 40000.
- **Lone embedded query lost its store.** `Local[7] = <getActorX(..)>` left the value on the
  stack and never stored it (ls.py, oc.py). **Applies to every game on its next regen.**
- **IgnoreBoxes was a no-op, and box 0 was a snap target.** Room 20's frogs were snapped to
  (0,0), and LS_200's unyielding retry loop then never ended. v5 now sets actor class 22, and
  `GAME_FIRST_VALID_BOX` = 1 on v5 (ScummVM `firstValidBox`; box 0 is a sentinel).
- **Overlapping mask move.** Room 22's 1597 B ZX0 mask overlaps its own in-place forward
  `memcpy` (past about 1280 B), decodes garbage and floods RAM. `build_crt` keeps such a mask
  raw; it applies to every game, and no MI1 mask is known to reach that size.
- **Variable doSentence lost its operands.** SC_33's `doSentence(11,Local[2],0)` compiled to a
  bare `DO_SENTENCE`, so a map click walked and loaded nothing. v5 now stores the operands in the
  sentence globals first. A second doSentence right after one (SC_2's auto pick-up,
  `doSentence(L0,L1,L2); doSentence(9,L2,0)`) is still unreachable: the bare op stops the slot.
- **findObject locals compared raw.** LS_200's `Local[2] == 17` missed live 16017. A v5 local
  holding findObject's result now compares as an object id.
- **Leaving room 21 by coffin (room 20's LS_207).** Three bugs. `getActorX/Y(literal object)` took
  the object for an actor; v5 now resolves it from the room's walk point (`_object_xy_literal`, room
  scripts only). `VM_CUTSCENE_OWNER_HI` sat at `$CB20`, in the wide-mask write zone, so a slot 8-15
  cutscene lost its owner bit and the entry re-freeze froze its own script; it is at `$DF11` now
  (all games). And the room art has holes in the transparent colour where objects are always drawn;
  `unpack_v5.fill_room_holes` fills them with the object's first image. The flames do not flicker
  yet: `drawObject(obj, setImage(var))` is still dropped.
- **Untouchable class dropped everywhere.** v5's Untouchable is class 32, SCUMM64's machinery is keyed
  to class 24 (MI1's number; ScummVM's getClass translates by version). Every setClass(x,[32/160])
  was dropped, so room 20's shore stayed clickable over the path. The reader now maps 32 to 24 on
  v5 (`_untouchable_v5`, MI2 scripts use 24 nowhere) and `build_class_table` moves the static bit.
  Dropped class warnings went from 192 to 73.
- **Stale verb label.** SCUMM64 keeps one label per verb, so restoreVerbs does not bring text back:
  verb 11 stayed "Row to" after landing. `patches.json verb_delete_text` re-emits it.
- **Cross-room verb scan left the script window dirty (all games).** The scan in `vm_rom.c` reads the
  other room's bundle through GSCRIPT_BUF and only invalidated it when it found a handler. On a miss
  the caller ran foreign bytes: using the bucket (home room 14) in room 20 made SC_22 take a stray
  jump and stop, so hover died for good. The window is now invalidated before the scan.
- **Cross-room text latch stayed armed.** SC_9 runs each carried item's icon handler from its home
  room and they print nothing, so a room script's next line read the other room's table (the bucket
  scene's message 8 came from room 14). On v5 a print from the current room's bank clears the latch.
- **Dropped low verbs.** `oc.py` passed through only verbs >= $20, so door 123's verb 30, the bucket
  scene, vanished and the sentence fell to "That doesn't seem to work." v5 keeps them all.
- **Multi-image objects (`limits.objimg_state_images`).** v5 shows image N in state N; SCUMM64 drew the one
  image for any live state, so door 108 reopened on `setState(108,2)`. Images 2..15 are extra OG rows
  keyed `id | (state-1) << 12` with OG `flags_bank` bit 6 set (ids below 4096); an object whose
  runtime id is wider (a cart-foreign 16000+ id) keeps the old form, `id | (state-1) << 14`, unmarked,
  states 2..4 (build_crt `_objimg_rt_id`, 2026-11-19: the alley's door slot 358 flashes hand signs
  2..15 in the password game).  All images cover the union of their cells, a state change draws base
  then tagged, and the walkers skip tagged rows in other states.
- **Conversation option counter never reset.** The bridge replaces SC_32 with an opcode and kept only
  its literal bit resets; MI2's `Var[304] = 0` went with it. The count climbed for the whole game, so
  menus capped by it lost options: the voodoo lady's "How's business?", which opens the Largo and doll
  topics, could never appear. The prefix's other var writes are now inlined too.
- **MI1 regression for this batch (2026-11-05).** Cart 3 PASS 53, cart 2 PASS 627, cart 1 full chain stops
  at the known event 109. Cart 1 from the first trial on failed once at event 504 ("engine never parked
  within 60s", room 59 dialogue) while builds and other VICEs were running, then passed alone on the same
  cart. Cause of that one failure not established; event totals vary between runs (526 to 562).
- **Costume-0 actors and the rat trap.** Room 14's invisible marker (actor 5, costume 0) took a sprite
  slot and left the rat with none, and `getDist(4,5)` could not resolve a slotless actor, so `Var[165]`
  never set and the pulled string caught nothing. A costume-0 actor now binds no slot, and getDist reads
  the remembered position of any slotless actor in the room, as ScummVM does.
  MI1 replays run one at a time on this change: cart 3 PASS 53, cart 2 PASS 627, cart 1 from the first
  trial PASS 526, full chain stops at the known event 109.
- **Fullscreen views past 8 KB.** Room 82, the sea map, compresses to 9,051 B. The fullscreen loader reads
  in 8K mode, so it ran off ROML and flooded RAM with no build error. The packer now puts the tail at the
  start of that bank's ROMH, and the loader's default mode becomes 16K only on a cart with such a view.
- **`loadRoom` in a v5 local script.** The handler stopped local scripts by testing `bank == 0`, but two-bank
  rooms run them from their script bank, so `LS_202` survived `loadRoom(82)` and restored the verbs over the
  map. Gated on `GAME_XROOM_BY_SLOT_BANK`, as the text latch is.
- **Bundle moved off a fullscreen room's bank.** The fullscreen branch wrote through `single_romh`, which a
  column bank never emits, so room 82's bundle was lost and its entry script never ran. It uses `romh_put` now.
- **Sea map state (2026-11-05).** Sailing to Scabb works. Clicking Booty or Phatt runs `SC_97`, `SC_110` and
  `SC_111` and did not come back within the test window, with the cursor off: their rooms are not on this
  cart and the swap is not built. Fullscreen rooms are hard-wired to a black background in `build_room.py`
  and the engine, which repaints four-colour cells, so the map and Part Two card look harsh until curated.
- **MI1 regression for the Scabb batch (2026-11-05).** One at a time: cart 3 PASS 53, cart 2 PASS 627, cart 1 from
  the first trial PASS 526, full chain stops at the known event 109. The new ending was played through in VICE: green.
- **v5 timers (`script_timers` count 3).** `VAR_TMR_1..3` were off, as in MI1, so `SC_48`'s feeding loop waited on
  `TMR_2` forever. MI2 has no benchmark like MI1's that reads them.
- **`break_here` after a dialogue poll.** The one-shot suppression swallowed `SC_48`'s loop yield in the other
  branch, spinning the VM inside one tick. A `jump` now ends the suppression; MI1's scripts stay byte-identical.
- **Skip (SPACE), all games.** The flag now means "some slot holds an override". `endCutscene` and another
  script's `endOverride` no longer clear an outer one, a room change keeps a surviving script's, and the abort
  also takes a bare override with no cutscene.
- **Cursor at a menu under an override.** The invariant that keeps the cursor visible stood aside for any override,
  and the engine's menu replaces the `SC_32` that would show it. It now also applies with a menu up. MI1's `SC_116`
  hit this as soon as the flag stopped being cleared by accident; the replay caught it.
- **MI1 regression for this batch (2026-11-06).** Cart 3 PASS 53, cart 1 from the first trial PASS 562, cart 2 PASS 627,
  full chain stops at the known event 109. Cart 2 failed once in the policy-played maze (event 482, "no head target"),
  with builds and MI2 tests running alongside, then passed alone on the same cart with a different random route.
- **Smaller ones.** Exits walk off-screen (walk x -10..-25, clamped to 0). `build_name_bank`
  took a wide table's 0x00 for "stripped" and hung. Regenerated `object_defs` loses the person
  flag, so the recipe re-applies it.

**MI1 re-run for these fixes (2026-11-05):** cart 3 PASS 53, cart 2 PASS 627, cart 1 from the first
trial on PASS 526, full chain stops at event 109 as before. The class and label fixes came after
those runs; they are v5 or data gated, and an MI1 regen stays byte-identical to the replayed scripts.

**Icons** now sit on black: `verb_slots.image_black_pixel` maps the backing blue to black.

**Verified on the final cart:** the boot path to Woodtick, the Largo dialogue to verbs back,
Woodtick door 47 to room 15 by real click, deck door to room 22, and a Look at message 282 in
room 14 (16-bit id, table in the second bank). All 27 rooms load by forcing the room mailbox.

**Not verified:** a playthrough; most exits; puzzles. 192 `setClass` drops with no runtime bit
are in the census and some are puzzle state. Room 23's houseboat click walked but did not
change room (not traced). A frame of garbage can show during a room load. NPC colours and big
poses wait for M4.

**MI1 regression (2026-11-05, debug carts, these changes applied, MI1 data at HEAD).** After a
regen the global scripts are byte-identical and only room 21 changes (+2 B, the store fix).
Cart 3 `part_4` PASS 53; cart 2 chain PASS 627; cart 1 chain minus `part_1_prep_work` PASS 532.
The full cart 1 chain stops at event 109 (citizen menu 174.. vs recorded 175..), and a HEAD
control stops identically, so that is the older recording drift, not this work. About 30 events
of `part_1_prep_work` after 109 stay unreplayed until it is re-recorded.
