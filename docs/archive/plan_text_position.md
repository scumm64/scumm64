# Plan: speech and narrator text position (X, Y, centring)

Status: **shipped.** Stages 1 (Loom, `"pos"`), 2 and 3 (MI1) are
implemented, and stage 4's row rule is the `"overhead"` mode, which MI1 (and
later MI2 and Indy4) use by default after a side-by-side comparison; Loom,
Zak and Indy3 use `"pos"` (`game.json` `text.position`).
VICE: Loom's opening nymph close-up prints at its Pos(100,48), left of her
face. Still open: the `bmptext_save` clip fix (§6), checking the other Loom
close-ups (§7), and the §4.4 per-message wrap. Implementation changed the
design in three places, marked **[impl]** below.

The problem: dialogue text could only be placed by row, never by column. In Loom's close-ups the text lands on the
characters' faces; MI1 has the same gap less visibly.

## 1. What SCUMM64 did before this plan

Speech and narrator text both end up in `bmptext_message_color(msg, row,
colour)` (`src/gfx/bmptext.c`), which knows only a row. The layout in
`rom_bmptext_segment` (`src/rom/romcall_asm.s`, copy and wrap) and
`bmptext_segment_impl` (`src/gfx/bmptext_rom.c`, Bank 18, "Step 2:
Calculate centered X") always centres every line on the 40-column screen:
`cx = (40 - len) / 2`.

Each kind of print reaches it differently:

| SCUMM print | Converter (`tools/convert/scumm2mi64/ls.py`, `oc.py`) | Runtime (`game.c`, message dispatch ~2660) | X | Y |
|---|---|---|---|---|
| `print(actor, …)`, `printEgo(…)` | `OP_PRINT_BASE` / `_VAR` / `OP_PRINTEGO_SCUMM` / `OP_PRINT_DYN_VAR`; **every Pos / Center / Left / Overhead part is dropped** | `msg_type == 2`: row 1, the actor's talk colour | screen centre | **always row 1** |
| `print(255, …)` | `OP_PRINT` (row 1) or `OP_PRINT_AT` with col `0xFF` (`PRINT_AT_CENTERED`) and a row the converter tracked **statically** (`narrator_row`, the `saveDefault` model in the actor-255 branch) | `MSG_TYPE_PRINT_AT` with col `0xFF` | screen centre | row from Pos Y, if the converter could resolve it |
| `print(254, …)` labels | `OP_PRINT_AT` col/row (MI1), or `OP_PRINT_GLYPH` (`label_font` games) | `bmptext_string` / `svc_glyph` | yes | yes |

Labels (254) already work and are out of scope. The table's first two rows
are the problem: for actor speech SCUMM64 ignores **both** halves of Pos. That is
what puts Loom's close-up text on faces: Loom asks for y=152 (below the room
view) or for the side of the screen, and gets row 1 in the middle.

## 2. What SCUMM does (ScummVM, the reference)

- **One shared text slot.** `decodeParseString` (`engines/scumm/script_v5.cpp`
  ~3443) maps actor 252 to slot 3, 253 to slot 2 and 254 to slot 1, and
  **everything else to slot 0**: every actor, `printEgo`, and the narrator
  (255).
- **Sticky defaults.** Each print starts with `loadDefault()` and applies
  its parts in order:
  - `SO_AT` (Pos) sets x and y, and clears `overhead`.
  - `SO_CENTER` sets `center` and clears `overhead`.
  - `SO_LEFT` clears both.
  - `SO_OVERHEAD` sets `overhead`.

  `saveDefault()` runs **only when the parse ends without a text part**:
  `SO_TEXTSTRING` returns early. A text-less print therefore sets the
  position for every later print; a print with text positions only itself.
- **Initial defaults** (`scumm.cpp` ~2111): v3 has x=0, y=0; v4+ has x=2, y=5.
  For all versions, center=0, overhead=0 and right = screen width − 1.
- **Overhead placement** (`string.cpp` ~1055, `CHARSET_1`), with the talking
  actor `a`:
  - x = `a.x − camera xstart`.
  - v4 y (MI1): if `VAR_V5_TALK_STRING_Y` (Var[54]) < 0, then
    y = Var[54] + `a.y` + elevation; otherwise y = Var[54].
  - v3 has no Var[54] rule: y = `a.y − elevation − screenTop`.
  - Clamps: y ≥ 1, and 80 ≤ x ≤ 240.
- **Line layout.** With `center`, each line's left edge is x − width/2,
  clamped at 0. Without it, the left edge is x.
- **Wrapping.**
  - v3 has no automatic wrap; it clamps at the screen edge (done for Loom in
    M5.9, `game.json` `"text"`).
  - v4+ wraps with `addLinebreaks(maxWidth)`. maxWidth = right − x − 1; for
    centred text it is `min(that, x) × 2`, so a centred line fits around x
    on both sides.

## 3. How the two games use it (descumm census, all scripts)

**Loom** (v3):

| Prints | Shape | Meaning |
|---|---|---|
| 683 | actor, `Center()`, no Pos, with text | position comes from the slot-0 default |
| 134 | actor, `Center()` + Pos, with text | positions only itself |
| 90 | actor, `Center()` + Pos, **text-less** | sets the default, e.g. `print(1,[Center(),Pos(160,Var[166])])`; **Y is a runtime variable** (48/96/112/120) |
| 74 + 42 | narrator (255) with Pos | 87× `Pos(160,152)` overall: under the room view (`SetScreen(0,144)`), above the distaff |

The close-ups use `Pos(24,48)`, `Pos(16,48)`, `Pos(24,24)`, `Pos(140,24)` and
`Pos(152,40)`, meaning text beside the face. Sites: SC_046, SC_047 (rooms 8
and 9), SC_069, SC_086, SC_090/SC_091 (Bishop Mandible, rooms 42/43), SC_098
and SC_104.

**MI1** (v4):

| Prints | Shape | Meaning |
|---|---|---|
| 1520 | actor, no parts | default |
| 99 | actor with Pos | e.g. `printEgo([Pos(240,8)])`: left/right speakers |
| 150 | narrator with Pos | e.g. 47× `Pos(80,8)`, 31× `Pos(240,8)`, 11× `Pos(220,8)`; SC_088 and SC_089 are the Scumm Bar pirates' left/right exchanges, SC_116, SC_135 |

The default comes from a text-less narrator print: SC_007 does
`VAR_V5_TALK_STRING_Y = −80` then `print(255,[Color(15),Pos(160,8),Center(),Overhead()])`.
So **plain MI1 speech is overhead and centred over the speaker, 80 px above
their feet**. Room 25's entry sets Var[54] = 14, a fixed row. SCUMM64 shows all of
it at row 1, screen-centred.

## 4. Design

### 4.1 Runtime slot-0 state (engine, generic)

There are two records, `cur` and `def`, each holding x (u16, SCUMM px),
y (s16 or s8, SCUMM px), and flags (center, overhead). There is also one
`cur_valid` byte. That is about 11 bytes of RAM; place them with
`check_mem_collisions.py`, outside page $CF (full). Bank 17 reads and writes
them (§4.3), so they must be in RAM that is visible while the cart is mapped:
not under the KERNAL (HIRAM, `$E000+`). `$1FD0-$1FDF` is a candidate if
`SLOTPROF` moves. `def` must survive a save,
so add it to the engine-state save window and bump the save format if the
layout changes.

The initial `def` comes from the dialect: v3 0,0; v4+ 2,5. `gen_game_limits`
reads `scumm_version`.

### 4.2 New opcode `OP_TEXT_SLOT` (converter + Bank 17)

The converter emits it in front of a slot-0 print **only when that print has
Pos / Center / Left / Overhead parts**. The 1520 plain MI1 prints and their
`OPCODE_SIZES` stay as they are.

```
[push x] [push y]   OP_TEXT_SLOT flags          ; $BA, 2 bytes + pushes
flags: bit0 = x,y pushed (Pos; literal or var, like OP_PRINT_GLYPH)
       bit1 = set center      bit3 = clear center
       bit2 = set overhead    bit4 = clear overhead
       bit5 = save x,y to the default (v3, see below)
       bit6 = no print follows (do not mark cur valid)
       bit7 = save default (the parse has no text part)
```

**[impl] Storage**. The DEFAULT record is 5 bytes of
engine RAM, `TEXT_SLOT_DEF` = `$1BF9` (x, y, flags; flags bit 7 = a current
record is pending), taken from the span under `VM_SCRIPT_WINDOW` (the 11 B below
it, `$1BEE-$1BF8`, were left free then; `$1BEE-$1BF3` now hold the walker's
`EGO_BOX_STAMP`). It is save region 6,
`SAV_VERSION` 7; v5/v6 files still load and keep the running default. The
CURRENT record is scratch in the name buffer (`$03C0`) from `OP_TEXT_SLOT`
to its print; a print held behind a `$FE` message drops it. The VM's boot
init seeds SCUMM64's classic layout (x 160, y 8, center + overhead). Stage 1
first kept both records in five reserved globals, but MI1 has no free
globals.

**[impl] The v3 rule.** ScummVM's `decodeParseStringTextString`
(script_v5.cpp ~3713) copies x/y (not centre, ScummVM bug #1588) into the
default after **every print with text** in v1-v3. Its comment names Loom:
without it, Bobbin's intro lines land at 0,0. Loom's 90 "text-less" prints
are really empty `Text()` prints, which set the position this way; the
census in §3 missed it. The converter sets bit5 on every v3 print with text,
and bit6 on the empty-text ones (no message follows).

**[impl] Narrator.** With positioning on, narrator lines with text are
emitted as `OP_PRINT_BASE 255` behind `OP_TEXT_SLOT` (white, no talk
animation, same message path) and `narrator_row` is not consulted. Loom's
close-ups are mostly narrator prints (SC_044's nymph is
`print(255,[Height(10),Center(),Pos(100,48),...])`), so stage 1 needed this;
the plan had it in stage 2.

The converter folds the parts' **order** into the final keep/set/clear
values: `Pos` clears overhead, a later `Overhead()` sets it again. That is
static. Only the x/y values can be runtime.

The handler goes in Bank 17, which has ~1.2 KB free:
- `cur = def`, then apply the flags.
- With bit7: `def = cur` and `cur_valid = 0`.
- Otherwise: `cur_valid = 1`.

Pick the opcode number with `tools/checks/check_opcode_map.py` (var-encoding
clusters). Add it to `OPCODE_SIZES` in `tools/convert/scumm2mi64/util.py` (see the
Critical Converter Invariant in CONTRIBUTING.md) and to `tools/convert/disasm_mi64.py`.

Text-less slot-0 prints currently become `OP_CLEAR_TEXT` (narrator) or
nothing (actors). They become `OP_TEXT_SLOT` with bit7, still followed by the
clear the scripts rely on (see the comment in the actor-255 branch).

The static `narrator_row` tracking in `ls.py` becomes redundant: it is the
compile-time model of this same state, and it cannot see defaults set by
another script. Retire it in the stage that moves narrator text onto slot 0
(stage 2), not before, since MI1's intro titles depend on it.

### 4.3 Placement: resolved in the VM at print time, drawn by Bank 18

(Revised. The first draft resolved the position in `game.c`, at
display time. That costs roughly 100–150 B of MAIN for `"pos"` and about 80 B
more for the two overhead stages. MI1 has 171 B of MAIN free and Loom about
70 B, so it did not fit, and Loom could not even pay for stage 1.)

The position is worked out in three places, and MAIN only passes it along.

**1. Bank 17, in the slot-0 print handlers** (`OP_PRINT_BASE` / `_VAR`,
`OP_PRINTEGO_SCUMM`, `OP_PRINT_DYN_VAR`, and from stage 2 the narrator's
`OP_PRINT` / `OP_PRINT_AT` col `$FF`). This is also where ScummVM does it:
the position is fixed when the print starts (`actorTalk` → `CHARSET_1`
setup), not when it is drawn.

When the game's `"text.position"` is not `"none"`, the handler:
1. Latches `p = cur_valid ? cur : def` and clears `cur_valid`.
2. Computes the **anchor column** and the **row**:
   - Not overhead: col = x >> 3, row = y >> 3.
   - Overhead: x = the speaker's screen x. Get it from the actor query
     service that getActorX already uses (it covers ego, NPC sprite slots
     and `ACTOR_POS` for slotless actors), minus `scroll_x` (`$CFEA`), and
     clamp it to SCUMM 80..240, i.e. col 10..30. y follows the dialect rule
     in §2.
   - Clamp the row to 0..24, as the `MSG_TYPE_PRINT_AT` branch in `game.c`
     does today, before `bmptext_save`'s offset math sees it.
3. Writes the row to `VM_PRINT_AT_ROW` (`$CFFA`), the mailbox the narrator's
   `PRINT_AT_CENTERED` path already uses.
4. Writes **`MSG_NEXT_ANCHOR`** = `col << 1 | left`, where left = !center.

All of the arithmetic is paid for in Bank 17 (1135 B free): about 60 B for
`"pos"`, plus roughly 40 B each for `"overhead_x"` and `"overhead"`.

**2. MAIN: about 25 B.**
- `bmptext_message_color` copies `MSG_NEXT_ANCHOR` into `MSG_ANCHOR`, then
  resets `MSG_NEXT_ANCHOR` to the default 40 (centred on col 20). That is
  10 B, and it consumes the anchor exactly once. Hover/name text, the
  dialogue menu and `ui_show_message` all go through this call, so they
  always get the default unless a slot-0 print set an anchor just before.
- The `msg_type == 2` branch reads the row from `VM_PRINT_AT_ROW`, as the
  narrator branch does, instead of hardcoding row 1.
- Boot initialises `MSG_NEXT_ANCHOR` to 40. Do not rely on cleared RAM: the
  Ultimax boot skips RAMTAS.

**3. Bank 18: `bmptext_segment_impl` steps 2–3 become hand-written asm**
(`seg_place`, about 87 B). The draft above has been measured:
- Step 2 (centred X) compiled by cc65 is 25 B.
- Step 3 rebuilds the line's screen/bitmap offsets from `MSG_LINE_CY` with a
  ×40 loop: about 108 B. That work is redundant: `_rom_bmptext_segment`
  already calls `bmptext_compute_offsets` for (0, `MSG_LINE_CY`) just before
  the SEGMENT call and leaves the results in `$CF02/3` (bmp) and `$CF0B/E`
  (scr). SUBST runs before that call, so nothing clobbers them.
- `seg_place` computes cx from `MSG_ANCHOR`:
  - centred: `cx = (2·col − len) >> 1`, clamped at 0;
  - left-aligned: `cx = col`;
  - both: clamped so the line ends by column 40 (ScummVM clips instead, but
    our wrap column is fixed, so clipping would lose text).

  It then writes `BT_CX` and `BT_SCR` / `BT_BMP` directly as the MAIN
  offsets plus cx, which also removes the `SEG_*` → `BT_*` copies.
- The default anchor (40) gives exactly the old result. py65 checked rows
  0–24 × lengths 0–47 against the old formula: 1200 cases, 0 mismatches.
- `MSG_ANCHOR` / `MSG_NEXT_ANCHOR` go in `$09DA` / `$09DB`. Those bytes were
  `SEG_BMP_OFFSET_LO/HI`; after this change nothing else uses
  `$09DA-$09DD`, and the `SEG_LINE_BUF` reservation over them in `romcall.h`
  is stale apart from `MSG_SAVED_I` at `$09D9`. Re-run
  `check_mem_collisions.py` anyway.

Left-aligned text is needed in MI1, not only Loom: about 60 narrator titles
use `Left()`, e.g. `print(255,[Left(),Pos(5,5),Text("Meanwhile^…`. Before
this plan they were centred.

**Measured Bank 18 ROML (MI1 source, test builds):**

| Build | ROML end | Free |
|---|---|---|
| Baseline (current source) | `$9FF6` | 9 B |
| + `seg_place` (anchor + step 3 reuse) | `$9FB5` | 74 B (+65) |
| + delete dead `bmptext_centered_impl` | `$9EE1` | 286 B (+212) |

`bmptext_centered_impl` (212 B, `$82CE-$83A1`) has no caller: the
dispatcher stopped routing `BMPTEXT_FUNC_CENTERED` to it ("CENTERED is now
handled entirely in RAM wrapper"), and nothing else references it.
Deleted: ROML went from 9 B to 221 B free, and every other engine binary stayed byte-identical.

The escape (`0x01` var) branches in segment steps 1 and 4 also look dead,
because SUBST rewrites every escape before SEGMENT runs. That has not been
verified, so it is not counted above.

### 4.4 Wrapping

Loom (v3) is already right: only lines over 40 cells are broken, at build
time (M5.9). For MI1, the v4 rule wraps to `min(x, 319 − x) × 2` px around
the anchor, and the runtime wrap column (`GAME_TEXT_WRAP_COL`, 25 today)
would become per message: `min(anchor, 40 − anchor) × 2` cells, never below
some minimum. That changes how every MI1 line breaks, so it is its own stage,
and a matter of taste.

### 4.4b Colour (shipped)

`_string[0].color` follows the same loadDefault/saveDefault rule as the
position, and ScummVM's `actorTalk` draws a narrator line (actor 255) in it,
an actor's line in `a->_talkColor`. MI1 voices its close-up speakers as
coloured narrator lines (the Scumm Bar pirates' `Color(12)`, Elaine's
`Color(13)`, the ghost guard's cyan snore), which SCUMM64 drew white, the same
as Guybrush. The converter now tracks the colour statically per script
(`text_slot.SlotColor`, the `narrator_row` model) and puts it in the print's
actor byte: `$E0 | C64 colour`; plain `$FF` stays the white narrator, so a
line without `Color()` keeps its bytes. `game.c` decodes it; every byte
`>= $80` is still "no actor" (no talk animation, no overhead anchor). A
default set by a different script falls back to white. Non-slot games ride
`OP_PRINT_AT`'s colour byte instead.

### 4.5 Per game, staged

A `game.json` `"text"` key (it already holds `wrap_column` /
`charinc_var`) gains `"position"`: `"none"` (the default), `"pos"` (Pos/Center/Left
honoured, overhead → screen centre at the slot's row), `"overhead_x"` (plus
the speaker's X) or `"overhead"` (plus the speaker's Y). That way MI1 can
move one step at a time and stay byte-identical until it opts in.

## 5. Stages

1. **Loom, `"pos"`.** Slot-0 state, `OP_TEXT_SLOT`, anchor + centring, Y
   from the slot (Var[166] works at runtime). This fixes the close-ups:
   Bishop Mandible's lines at Pos(160,152) go under the view, the Pos(24,48)
   family beside the face. MI1 builds no new code paths (flag off) and its
   scripts are unchanged (no `OP_TEXT_SLOT` emitted while its flag is off).
2. **MI1, `"pos"`.** Left/right speakers (`Pos(80,8)` / `Pos(240,8)`, Scumm
   Bar pirates SC_088/SC_089) stop overprinting each other. Retire the
   static `narrator_row` in the same change. **[impl]** Done:
   narrator lines go through the slot as actor-255 speech whenever
   positioning is on (`narrator_row` is only consulted with it off), and
   the replay settle gate ignores actor 255 so the Melee map label (SC_024,
   reissued every frame) still reads as settled.
3. **MI1, `"overhead_x"`.** Plain speech centred over the speaker's X at
   row 1. This is the closest look to the original that keeps text out of
   the scene. **[impl]** Done: `vm_text_slot_resolve` asks
   `svc_getactor` (MAINCALL, the getActorX query) for `VM_MSG_ACTOR`'s x,
   subtracts `scroll_x`, clamps to engine 40..120 (SCUMM 80..240). No
   speaker (255/0) or no answer falls back to the record's own x, as
   ScummVM does with no talking actor. Bank 17 +84 B.
4. **MI1, `"overhead"`** (Var[54] = −80: above the speaker's head) and **§4.4
   wrapping.** A taste call, because of the next section.
   **[impl]** The row rule is done as opt-in mode 3:
   ScummVM's `VAR_V5_TALK_STRING_Y` rule (var < 0 → y = var + actor y +
   elevation, else y = var), with the var's slot a dialect fact,
   `game.json` `text.talk_y_var` (MI1: 54) → `TALK_Y_ADDR`. Speaker y and
   elevation come from `svc_getactor` queries 2 and 8. Bank 17 +110 B, in
   that mode only. A/B carts from one source tree (VICE, lookout and the dock
   poster): lines drop toward the speaker; mid-scene lines sit on black
   cells over the art. A boot warp skips SC_007, so Var[54] stays 0 and
   lines land on row 0 (`poke CC8C B0 FF`). MI1 then switched to this mode;
   the py65 test now covers the row rule. Not done: §4.4
   per-message wrap.

## 6. Risks and things to decide

- **Hardware sprites cover text.** SCUMM64's actors are sprites with priority
  over the bitmap, so text drawn mid-view (MI1 overhead Y, Loom's
  Pos(24,48)) can be hidden behind a walking actor. The original draws text
  over everything. That is the main reason stage 4 is a taste call. Loom's
  close-ups are mostly static faces, so this matters less there.
- **Background save/restore** (`bmptext_save`, 5 rows from `cy`). A Loom
  message at row 19 saves rows 19–23, the distaff strip. Anything drawn
  there while the message is up (glyph prints, image verbs, drawBox) is
  undone by the restore. Seen in room 69 (a viewer build with
  the debug distaff): LS_205's `drawBox(0,144,319,199,0)` erased the distaff,
  then the "Select a Proficiency Level" message timed out and its restore
  (`bmptext_restore` → `dlg_bg_restore_region`) painted it back. **Still
  open:** stage 1 shipped without this fix, so Loom messages
  placed low on screen can now hit it in play. Fix (MAIN, unpriced): clip
  the save window to the message's real rows, and make a draw that overlaps
  the saved rows update the snapshot too (or drop the restore for the rows
  it covered). Tracked in docs/plans/plan_loom_ega_v3.md (M9, "Found on the way").
- **The page budget** in `_rom_bmptext_segment` (`MSG_MAX_ROWS` from
  `MSG_PAGE_START`, and the bottom-of-screen guard) assumes messages near the
  top. Re-check it for rows ≥ 20.
- **Hover/name text and the dialogue menu** also use bmptext. They must keep
  the default anchor (40). The consume-once `MSG_NEXT_ANCHOR` in §4.3
  ensures this.
- **Budgets** (at design time; MI1 measured, Loom estimated):

  | Region | MI1 free | Loom free | This plan costs |
  |---|---|---|---|
  | MAIN | 171 B | ~70 B | ~25 B |
  | Bank 17 | 1135 B | | ~80 B `OP_TEXT_SLOT` + ~60/+40/+40 B resolution by stage |
  | Bank 18 ROML | 221 B (9 B before the dead-code deletion) | | −65 B (net gain, see §4.3) |
  | RAM | | | 11 B slot state + 2 B anchors (`$09DA/B`) |
  | Save vector | | | `def` (~5 B): new region + save-format bump |

  Not yet priced: the `bmptext_save` clip fix above (MAIN, in
  `dlg_bg` / `bmptext_save_region`, perhaps 20–40 B), and the script growth
  from `OP_TEXT_SLOT` against the 5120 B room-bundle RAM cap. Loom's ~900
  `Center()` prints dominate that growth; make a per-room report before
  stage 1.
- **Replays.** Text position does not change script logic, so the MI1
  replay gate should pass unchanged. Message timing is untouched; that is
  the M5.9 `charinc_var`, a separate decision. Run the full gate anyway: the
  converter change touches every script that has a positioned print.

## 7. Verification

- **Converter:** `OPCODE_SIZES` entry; `tools/checks/check_opcode_map.py`;
  `tools/checks/audit_eval_depth.py`, since the new opcode pops pushes; the warning
  census for both games; unit tests for the flag folding (Pos then Overhead,
  Center then Left, text-less save).
- **MI1, while its flag is off:** every code binary byte-identical (the M5.9
  A/B recipe: two separate worktrees, compare `game_cc65.prg`, `vm_rom.bin`,
  `bmptext_rom.bin`, `ef_rom*.bin`), and the regenerated scripts identical.
- **Loom in VICE** (viewer or tour cart with the rooms added):
  - room 56 (Goodmold close-up, walk out of box 8 and back in room 17);
  - rooms 42/43 (Bishop Mandible, SC_090/SC_091);
  - one Pos(24,48) site (SC_046 / SC_047).

  Check that text sits where ScummVM puts it, and that the distaff survives
  the message's restore.
- **MI1 stages 2–4:** the full replay gate on all three carts, plus
  screenshots of the Scumm Bar pirates (SC_088/SC_089), a Sword Master
  exchange and ordinary overhead speech in a scrolling room (camera offset
  in the overhead x).
