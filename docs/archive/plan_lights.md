# Plan — `lights`: dark rooms and the flashlight (Loom room 30, Indy3)

**Status:** Phases 1-5 done for Loom: the dark modes, the flashlight, and
room 65's ego silhouette (§4.8 is Phase 2 as built, §4.9 Phase 3, §5 the
silhouette). Phase 6 (Indy3) waits until Indy3 play reaches those rooms; it
is tracked in `docs/plans/plan_indy3_ega_v3.md` (M3.3). The earlier scoping's
4×7-cell window was wrong: the window is 7×7 cells, see §2. Loom plan row:
M7.1.

**Trigger:** play reached Loom room 65 on cart 2. Its SC_78 enters the
dark tunnel maze, room 30, with `lights(12)`. The recording that gets there
is `scenarios/loom/cart2-1.jsonl`, which ends in room 65.

---

## 1. What the games do

`lights(a, b, c)` with `c == 0` is `Var[VAR_CURRENT_LIGHTS] = a` (ScummVM
`o5_lights`), followed by a full redraw. VAR_CURRENT_LIGHTS is Var[9] in
v3-v5 (`vars.cpp:168`). Nobody uses the `c == 1` size form.

| a | ScummVM bits (`scumm.h:131-153`) | Screen |
|---|---|---|
| 11 | base_palette \| room_lights_on \| actor_use_colors | normal (boot default, `vars.cpp:618`) |
| 12 | flashlight_on \| actor_use_colors | room black; a window that follows the ego shows the room; actors drawn |
| 8 | actor_use_colors | room black, actors drawn |
| 0 | none | everything black, actors in the dark palette (Indy3 room 73 only) |

### Loom census (descumm over every .dmp, 2026-11-16): 21 scripts

| Where | Values | Role |
|---|---|---|
| room 30: EN, EX, LS_200, OC 503-505 and 511-516 (9 objects), SC_81 | 12 / 8, EX 11 | **The only persistently dark room.** EN: 8 if arriving from room 33 or obj 828 is untouchable, else 12. LS_200 polls Bobbin's walk box: box 45 + obj 828 class 24 → 12, box 51 → 8. Each tunnel-mouth OC: `lights(8)`, teleport Bobbin (`putActorAtObject`), `delay(60)`, `lights(12)`, walk on |
| SC_72 (room 28 → 30), SC_78 (room 65 → 30) | 12 | enter room 30 lit |
| SC_80/82/84 (into rooms 31/32) | 8 | blackout just before `loadRoom` |
| SC_14 (ENTRY_SCRIPT2, every room entry) | 11 unless VAR_ROOM == 30 | resets lights on every other room |
| room 54 EN | 11 | |
| room 5 EN | 11 | missed by the first census; found by the Phase 1 regen A/B |

So only **room 30** (wide, 960 SCUMM px = 120 C64 columns, cart 2) ever
renders dark or flashlit. The `lights(8)` before rooms 31/32 is a blackout
that lasts until SC_14 resets it on entry. Rooms 28/65 only lead in.

### Other games (from the October scoping, not re-verified)
- **Indy3:** 10 sites. Catacombs rooms 47/60/66 (11/12, 184 px tall, which
  needs M3.1 viewport work too); room 73 light switch (0/11); room 91 and
  SC_5 (11).
- **MI1:** 4 sites, all `lights(11)`. MI1 must stay byte-identical.

### Related, but not `lights`: room 65's silhouette
Room 65's LS_200 swaps the lit patches (`drawObject` 830/831) by walk box and
recolours Bobbin as he passes through shadow:
- SC_32 `[actor, colour]` sets all 16 palette entries to one colour (a
  silhouette);
- SC_33 `[actor]` restores identity.

Both are variable-form `ActorOps Palette` loops: the "runtime glow" sites of
Loom plan M6.3. While Loom actors are the generic white sprite this is
cosmetic. It belongs with the actor work (Phase 5 below), not with `lights`.

## 2. ScummVM behaviour to match (`gfx.cpp:1837` `drawFlashlight`)

- **Size:** `_flashlight.xStrips = yStrips = 7` (`scumm.cpp:558`), 56×56
  SCUMM px. One strip is 8 SCUMM px, which is exactly one C64 cell at x_scale
  0.5 (a cell is 4 SCUMM64 x units = 8 SCUMM px). So the window is **7×7 cells**.
- **Position:** centred on `VAR(VAR_EGO)`. x snapped `&~7` (to a cell), y
  `&~1`. Loom v3 (non-FM-Towns) offset is x+4, y−12. The window is clipped to
  the visible strips and the view height (`_screenStartStrip`: screen-relative,
  so it moves with the camera too).
- **Corners:** square on the C64 platform (ScummVM rounds them only off C64,
  Apple IIGS and NES).
- **Each frame:** erase the old window to black, blit the new one from the
  background buffer, redraw actors under it (`scumm.cpp:3992`
  `scummLoop_handleActors`).
- **Room drawing while dark:** strips draw into the back buffer and are
  cleared on screen (`gfx.cpp:2963`). Text restores also skip the back buffer
  (`gfx.cpp:1235/1297`). v<4 keeps the screen while a message banner is up in
  flashlight mode (`gfx.cpp:1304`).
- **Actors:** keep their colours in modes 8 and 12
  (`costume.cpp` `LIGHTMODE_actor_use_colors`).

## 3. SCUMM64 pieces (state on 2026-11-16)

| Piece | Where | State |
|---|---|---|
| Converter drops `lights` | `tools/convert/scumm2mi64/ls.py:7140` (unsupported list), `oc.py:3176` | to change (Phase 1) |
| Var[9] boot seed `POKE(0xCC32, 11)` | `src/game/game.c:2165` | a literal `$CCxx` in engine C; its comment ("no game script ever writes it") is false for Loom/Indy3. Replace with a generated `VAR_CURRENT_LIGHTS` constant (`gen_game_limits.py`, like VAR_EGO) |
| Wide-room view columns in ROM, 180 B each (144 bitmap + 18 screen + 18 colour), random access per cell | `gfx/scroll_rom.s` column loader; per-room tables `COL_BANK_TABLE $172E` / `COL_SLOT_TABLE $17AE` (expanded at room load); slot→offset `slot*180` (18-row rooms) | ready to reuse |
| Background colour `$D021` per room (`view_bgcolor`, written by `obj_class.s:193`) | room bundle byte | room 30 has no `bgcolor` key, so 0 (black) |
| Sprites drawn over the bitmap | engine | actors stay visible when the room's cells are blacked, as modes 8/12 need |
| Text writes its own cells' screen + colour RAM | `bmptext_font.s:348-359`, `proptext.s` | captions stay readable in the dark; the region save/restore (`bmptext_save_region.s`) restores whatever was there |
| Object images draw into bitmap + screen + colour RAM | `gfx/objimg_draw.s` | must be re-blacked outside the window when dark (§4.4) |
| Scroll: coarse shift (speedcode) moves screen + colour RAM, new column loaded from ROM | `scroll_coarse.s`, `scroll_rom.s` | black cells shift as black; the **new column** must be blacked (or windowed) when dark |
| Budgets (Loom debug cart1 build, `check_mem_collisions.py`) | | MAIN 1,209 B free (+335 B debug BSS in a release), HITAIL 1,063, Bank 4 2,211, Bank 17 1,582, Bank 8 540, Bank 18 ROMH 0 (tight). MI1: no room, so everything sits behind `#if GAME_LIGHTS` |

## 4. Design

**4.1 Converter.** Lower `lights(a, 0, 0)` to a plain `Var[9] = a` store,
literal and variable forms, **only for games that declare a `lights` section**
(4.2). A game without one keeps dropping `lights` exactly as today, so
**MI1 stays byte-identical** (decided 2026-11-16). Keep dropping the
`c == 1` size form with a WARNING (no game uses it). Update
`warning_census.json` for Loom and Indy3.

**4.2 Game gate.** game.json `"lights": {"flashlight": [7, 7], "loom_offset":
[4, -12]}` produces `GAME_LIGHTS`, `GAME_FLASH_W/H` and `GAME_FLASH_DX/DY` in
`game_limits.{h,inc}`. MI1 declares nothing and compiles nothing.
`VAR_CURRENT_LIGHTS` also comes from `gen_game_limits.py`.

**4.3 Engine watcher (MAIN or HICODE, once per pass after the VM tick and
before sprites).** It keeps `LIGHTS_LAST` (the mode) and `FL_COL/FL_ROW` (the
window's top-left cell in screen coordinates, or $FF = none).
- Mode change, or room entry: run the full light update.
- Mode 12 and the window cell moved (ego moved a cell, or the camera
  scrolled a column): move the window.

The ego's position comes from `_actor_x/_actor_y` (SCUMM64 units). The window's
cell column is `((x*2 & ~7) + 4 − 28) / 8 − camera_col`, clipped to
0..40−7. Its row is `((y & ~1) − 12 − 28) / 8`, clipped to 0..18−7. The
VSP build (`VSP=1`) shifts screen columns. Handle it or gate it off (VSP is
default off).

**4.4 Darkness (modes 8, 0, and 12 outside the window).**
- Zero screen RAM and colour RAM for the 720 view cells ($0400/$D800, 40×18),
  and keep `$D021 = 0`: a cell with colours 0/0/0 is black whatever its
  bitmap bytes are, so the bitmap is never touched.
- Mode 0 also hides the actor sprites, or uses the dark palette (Indy3
  only; a decision to make).
- Re-black after anything that writes view cells:
  - room entry (the loader blits the whole view; run the watcher right after);
  - a coarse scroll's new column;
  - object image draws (`objimg_draw`);
  - the text background restore.

  The simplest robust rule is "after any of these, if dark, re-black
  everything outside the window". 720 cells × 2 bytes is about 10k cycles,
  and these events are rare.

**4.5 Flashlight window (mode 12).**
- Cells entering the window: fetch their screen and colour bytes from ROM.
  For screen column `c` and row `r`, wide column `w = camera_col + c` and
  `src = COL_BANK_TABLE[w] / slot_off(COL_SLOT_TABLE[w]) + 144 + r` for
  screen RAM, `+162 + r` for colour RAM. That's 49 cells × 2 bytes, with one
  bank switch per column (7).
- Cells leaving the window: zero them.

The bitmap stays as loaded (the room's real pixels), so a window move costs
about 100 fetches across 7 bank switches. The fetch belongs next to the column
loader (Bank 8, 540 B free). If it doesn't fit there, it can go in Bank 4
(2.2 KB free) with its own copy of the slot math.

**4.6 Lights on (11).** Re-fetch screen and colour RAM for all 40 visible
columns from ROM (the column loader's non-bitmap part) and restore `$D021`
from the room's byte.

**4.7 Object images and the dark.** Room 30 draws objects 519/520 by box.
In ScummVM they land in the back buffer and appear only inside the window.
Here they write to the screen. When dark, re-black the cells they touched
outside the window (§4.4). A draw that falls inside the window shows, which
matches.

**4.8 Phase 2 as built (2026-11-16).**
- **LIGHTS_MASK** (`$0AC1`, rom/romcall.h): the byte between the wide-column
  helper and MASK_HELPER. `$FF` = the view shows the room lit, `$00` = dark.
  The column helper (`gfx/scroll_rom.s` `h_bytes`) and `gfx/objimg_draw.s`
  (its four screen/colour stores) AND each byte with it. So a column scrolled
  in, a room repainted, or an object drawn in the dark arrives black, with no
  hooks and no lit flash. This replaces §4.4's "re-black after anything"
  list. The helper went 190 -> 193 B of its 194 B slot (asserted).
- **The mask follows Var[9] at paint time:** `_scroll_install_helper`
  (run by every `load_wide_view`) sets it from bit 1 (room_lights_on).
  Entry scripts (game_change_room SECTION C, SC_14 among them) run before
  the wide view loads (C.6), so a room paints with its final lights mode,
  as in ScummVM: room 30 comes up black, rooms 31/32 come up lit after
  SC_80/82/84's `lights(8)`, with no double paint. Verified in VICE.
- **`game/lights.s` `_lights_watch`**, top of every main-loop pass
  (catches script stores and monitor pokes): lit->dark clears the 720 view
  cells' screen + colour RAM (~8.4k cycles); dark->lit is a full repaint
  (`load_wide_view` + objimg room/live + planted frames), as `setCameraAt`
  does. §4.6's "re-fetch screen/colour from ROM" would be wrong: it drops
  the colours of object images drawn over the background. The caption region
  is cancelled before the repaint (its saved cells are the dark ones).
- **Wide rooms only.** A single-screen view cannot be repainted outside the
  room change (`load_view` uses room-change scratch), so single-screen rooms
  ignore lights and their room-change path forces the mask to `$FF`. No Loom
  room needs it (30/31/32 are wide); Indy3 room 73 does (Phase 6).
- **VSP=1:** `GAME_LIGHTS` is forced to 0 (the helper budget and the screen
  layout differ). The Var[9] stores remain; every room draws lit.
- **Phase 3 consequence:** §4.5 has the same object-colour problem as §4.6.
  A window cell over an object image needs the object's screen/colour, not
  the background column's. Options: repaint the window's columns through
  the scroll column path (helper + `objimg_draw_column`) and then clear the
  rows outside the window; or a per-row mask in the helper.
- Cost: MAIN about +120 B (Loom release cart 2: 1,613 B free). MI1 cart 1
  stays byte-identical (everything is behind `GAME_LIGHTS`).
- Verified (VICE, Loom debug carts): room 5 poked 8/11, dark scroll over
  31 columns, relit pixel-identical (except the cursor); `cart2-1.jsonl`
  PASS with `--no-state` (its anchor is the pre-seam room-1 state; the seam
  save comes from the boot); room 30 entered (SC_78's tail, poked: spawn
  620,46 + pending room) with EN's 8: black, Bobbin + UI shown; 11 lit, 12
  dark, 13 columns scrolled dark; 8 + room 31 entry lit. Not yet seen: a
  caption in the dark, and the real SC_78 cutscene (Loom's double-click
  did not reach the input hook).

**4.9 Phase 3 as built (2026-11-16): the flashlight.**
- **The lit rectangle replaces the lit/dark byte:** world columns
  `[FL_WC0, FL_WC1)` x rows `[FL_R0, FL_R1)` at `$0B3C-$0B3F`
  (rom/romcall.h). Lit = `0,$FF,0,25`, dark = empty, mode 12 = the window.
  The helper install sets all or nothing from Var[9] bit 1. Bank 8's column
  loader derives LIGHTS_MASK per column (world column inside?) and writes
  only the rectangle's rows lit (below). `objimg_draw` tests every cell
  (`lights_cell`: oid_sc + camera column, oid_row). World columns keep the
  rectangle right across a coarse scroll: a column scrolled in mid-pass is
  judged where it stands in the room.
- **Window placement** (ScummVM `drawFlashlight`):
  - column = `(ego x >> 2) + GAME_FLASH_COL_OFF - camera col`, clipped to
    0..40-W;
  - row = `(ego y + GAME_FLASH_ROW_OFF) >> 3`, clipped to 0..18-H.
  
  Loom: COL_OFF -3, ROW_OFF -36 (from `lights.flashlight` and
  `flash_offset` in game.json, `gen_game_limits.py`). The window snaps to
  whole cells vertically (ScummVM moves it in 2-px steps).
- **Window moves** (`game/lights.s`):
  - columns leaving the window are cleared;
  - columns entering it (all 7 when its rows moved) are lit as one run.
  
  Lighting a run takes:
  - per column, its screen + colour bytes only, from Bank 8 function 14
    `SCROLL8_FUNC_LIGHT_COL` through a 16 B RAM stub at `$0B00` (it maps
    the column's bank and runs the scroll helper's byte loop over rows
    `[FL_R0, FL_R1)` only; the bitmap on screen is always the room's,
    since dark cells only lose their colours);
  - `anim_repaint_column` for each column;
  - `objimg_draw_column` and `objimg_redraw_positioned_col` once over the
    run (`_objimg_col_w`, the column-filter width, 1 everywhere else).
  
  So object images inside the window get their own colours: the window
  matched the lit room pixel for pixel at every position tested.
- **No transient spikes** (fix for thin columns that flickered
  above/below the window while walking):
  - a column used to be copied whole and its rows outside the window
    cleared afterwards, so for an instant it was lit full-height. Now a
    partly lit column is never written lit outside the rectangle: a
    colour-only load copies just the window's rows (the stub runs the
    helper's byte loop from row R0 with HELPER_ROWS = R1 meanwhile), and
    a full scroll load writes the column black (LIGHTS_MASK 0), then
    copies the lit rows the same way;
  - on a row move, `lights.s` first clears the band of rows the window
    leaves in every old column, then relights; before, the columns not
    yet relit showed their stale row sticking out for up to ~2 frames.
  
  Checked with breakpoints on the stub and helper while walking (row
  changes included) and with a forced partial rectangle on scroll loads:
  no lit cell outside the window rows at any stub entry, and the copy
  always covered exactly the window's rows.
- **Messages:** while `MSG_GUARD_LO` shows a message, the window holds (a
  column relight would garble the text's colours). When the message
  ends, the view is cleared and the window relit (the text restore may have
  put back old window cells).
- **Cost** (VICE stopwatch, Loom cart 2 debug, room 30):
  - idle pass: 217 cycles;
  - one-column move: ~16.7k cycles (0.85 frame);
  - row move or full relight: ~50k (2.5 frames; it was 141k before the
    colour-only fetch and the one-scan object passes).
  
  About half of a one-column move is `objimg_redraw_positioned_col`'s
  obj_state scan (8.4k), paid even when no positioned object is live. A
  per-room "no positioned objects" gate is the next lever if walking in the
  dark feels slow.
- **New fixed RAM:** `$0B00-$0B1F` stub, `$0B3A` FL_COLONLY, `$0B3B`
  FL_TMP, `$0B3C-$0B3F` rectangle (past the 59 B mask helper and MW_VARS,
  below the `$0B40` sweep; `mask_wide_rom.s` asserts its helper ends by
  `$0B00`).
- **Verified in VICE** (room 30 via the §6 poke route):
  - window centred per the formula; walks left/right with scrolling and up
    a slope: window == lit room;
  - 12 -> 8 -> 12: black, then the window back exact;
  - message hold (simulated with `MSG_GUARD_LO`): the window holds while
    Bobbin walks, then relights in place.
  
  Not seen yet: a real caption in the dark, and the real SC_78 cutscene
  and the tunnel mouths' own OCs (left for Phase 4's recording).

**Cost estimate:** 300-450 B of 6502 plus about 16 B of RAM state. Runtime:
one byte compare per pass, about 100 ROM fetches per window move, about 10k
cycles per full re-black.

## 5. Phases

| # | Work | Gate |
|---|---|---|
| **1** ✅ | Converter: `lights` → Var[9] store (§4.1); `VAR_CURRENT_LIGHTS` generated; `game.c` seed uses it; `lights` game.json section + `GAME_LIGHTS` | Loom/Indy3 regen: the only script diffs are at the 20 / 10 `lights` sites. MI1 regen + cart byte-identical. `audit_eval_depth`, `check_mem_collisions` OK |
| **2** ✅ | Dark modes 8/0: watcher + full black/unblack (§4.3, 4.4, 4.6), the re-black hooks (room entry, scroll column, objimg, text restore) | Loom room 30 entered with `lights(8)` (SC_81 path or a poke of Var[9]): view black, Bobbin's sprite visible, captions readable; a tunnel mouth's 8 → 12 → 8 flicker; leaving restores the room. Room 31/32 entry blackout shows and clears |
| **3** ✅ | Flashlight mode 12 (§4.5): window fetch, follow ego + camera, clipping, Loom offset | Room 30: a 7×7-cell window follows Bobbin while walking and scrolling, matching ScummVM (compare screenshots against ScummVM Loom EGA at the same spots); no stray lit cells after a scroll, an object draw or a caption |
| **4** ✅ 2026-11-17 | Replays + docs | Room 30 recorded on cart 2 (continuing `cart2-1.jsonl`); chain replays PASS; MI1 part-1 chain PASS; `docs/architecture.md` (lights, column table addresses), `docs/known_limitations.md` (mode 0's dark palette, if not done), Loom plan M7.1 → done |
| **5** ✅ 2026-11-17 | (with the actor work, Loom M6.3) Room 65 silhouette: variable-form `ActorOps Palette` loops (SC_32/33) on the actor's sprite colours | Room 65: Bobbin darkens in the shadow boxes and recovers in the light |
| **6** | Indy3: room 73 switch (mode 0/11), catacombs 47/60/66 (12; needs Indy3 M3.1 for the 184 px height) | Indy3 viewer cart room 73: switch toggles black / lit |

Phases 1-4 are what Loom cart 2 needs. 6 can wait.

**Phase 5 as built.** game.json `ego_silhouette.colours` lists the ego
costume's EGA colours that matter (Loom: 1, 3, 6, 7, 8, each over 2% of
CO_001's opaque pixels); `gen_game_limits.py` emits `GAME_EGO_SILHOUETTE` and
the bit mask. The converter keeps Palette ops for such a game. Bank 17
`ao_ego_palette` (`vm/vm_fetch.s`) tracks, for actor 1 only, which listed
colours are mapped to one target (`VM_EGO_SIL` $4171: mask, target, and
`$80 | C64 colour` once all listed colours share it). MAIN
`_ego_silhouette` (`game/sprite_rom.s`, after `load_ego_frame`) then turns
every opaque multicolour pixel of both ego sprites into the sprite's own ink
(`b' = ((b | b>>1) & $55) << 1`) and sets `$D028/$D029` to that colour, and
restores the latched inks when the flag clears. Verified on room 65: shadow
boxes 2/3 show a solid dark-grey Bobbin, box 1 his colours; cart-2 replay
passes. The original keeps white (colour 15, 1% of the figure) unmapped;
SCUMM64's silhouette is solid. MI1 sets no `ego_silhouette`: all of it is
compiled out.

## 6. Test recipe

- **Reach room 30 on the cart-2 debug build:** load the seam save, replay
  `scenarios/loom/cart2-1.jsonl` with `--keep` (it ends in room 65), then
  walk Bobbin into room 30 (SC_78). The seam save comes from replaying
  `pre-flight-dock.jsonl` + `pre-flight-2.jsonl` on a VICE launched with
  `-trapdevice8 -drive8type 1541 +drive8truedrive`; `mi64.sav0` lands in
  VICE's working directory.  As run 2026-11-16: from a directory holding
  the Loom seam save (map-hash byte 13 = `$D2`; the repo root's
  `mi64.sav*` are MI1's, `$6A`), `replay_play.py --launch <cart2.crt>
  --launch-args="-console -trapdevice8 -drive8type 1541 +drive8truedrive"
  --keep --warp --step-gate --frame-indexed --no-state cart2-1.jsonl`
  (PASS, 51 events). `--no-state` matters: the anchor is cart 2's
  pre-seam room-1 state, and restoring it undoes the seam load.  Into room
  30 without the cutscene: write spawn x 310 / y 46 to `$CF61-$CF64`, then
  30 to `VM_PENDING_ROOM` `$CF60`.  Read `current_room` from the debug
  build's own label file (`src/game.lbl` is shared and is overwritten by
  any later build in `src/`).
- **Quick pokes:** Var[9] lo byte at `$CC32`: 8 / 12 / 11. The watcher must
  react to a poke alone.
- **ScummVM reference:** Loom EGA, same room and same Bobbin positions, for
  window placement.
- **MI1:** full regen + cart diff (§5 phase 1 gate) and the part-1 replay
  chain.

## 7. Open questions

1. ~~MI1 delta~~ DECIDED 2026-11-16: MI1 stays byte-identical (`lights` is lowered only for games with a `lights` section, §4.1).
2. Mode 0 actors (Indy3 only): hide the sprites, or a dark palette?
3. The message-banner exception (`gfx.cpp:1304`, v<4 keeps the screen while a
   banner is up in flashlight mode): does Loom room 30 show a caption while
   lit? Check during Phase 3.
