# UI panel: proportional font, original arrows, verb spacing

**Status: SHIPPED** for MI1 and MI2, with accented letters for the
translated releases.  Still open: the follow-ups at the end.  Three goals for
the MI1 panel: (1) replace the hand-made scroll arrows with the game's own,
(2) stop the verb columns overlapping ("Walk tose"), (3) a font closer to the
original.  The multicolour route (zero CPU per frame) was chosen over a
hi-res raster split of the panel rows: a prototype of that worked, but the
split cost 3.7% of pan speed, and scrolling has no spare CPU.

## Why a font alone does not fix the overlap

The original draws charset 1 (901.LFL) at 320 px: "Walk to" is ~40 px, and
the third verb column starts at x=100, 52 px after the second.  SCUMM64's panel
is part of the 160-px multicolour bitmap.  Halving charset 1 leaves letters
1-2 px wide, which is not readable, so a readable letter needs about 4 fat
pixels: "Walk to" is 26 fat px against a 26 px pitch.  So the font got
proportional AND column 3 moved from x=100 to x=112 (cell 14):
`data/mi1-ega/patches.json` `source_patches` on `LF_010/SC_022.dmp`, a
same-length rewrite of the eight `setXY(100, y)` (main grid and the unused
alternate set).  Drawing and `verb_at` hit-testing both read the verb table,
so both follow with no engine change.

## The font

- **Source:** `data/mi1-ega/recipes/reference/ui_font.txt`, a text font (8 rows of `#`/`.` per
  glyph, `adv=` override).  It was hand-drawn after charset 1;
  `tools/graphics/gen_ui_font.py draft --lfl 901.LFL` prints the halved original to
  compare against.  Caps/digits sit on rows 0-6, x-height on rows 2-6,
  descenders on row 7.  Ink is 1-5 px and the advance is ink + 1, so m/w/M/W
  advance 6.  `@` is SCUMM's name padding: blank, advance 0.
- **Arrow pieces:** glyphs `$11-$1A` are charset 1's codes 1-10, halved.
  They are kept 10 codes higher because `$01` is bmptext's number escape and
  `$02/$03` are verb-label templates.  SC_022 names verb 107
  `\1\2 / \5\6 / \7\8` and verb 108 `\9\10 / \5\6 / \3\4` (three lines of two
  pieces), and SC_017 uses the same strings for the dialogue arrows.
- **Build:** game.json `"ui_font"` → `GAME_UI_FONT` / `GAME_UI_FONT_TXT`
  (`tools/build/gen_game_limits.py`).  `gen_ui_font.py compile` writes
  `src/game/ui_font.inc` (row-planar: row R of glyph k at
  `ui_font_bits + R*105 + k`).  It is 945 B, in Bank 4.
- `gen_ui_font.py measure --font F --strings FILE` reports the widest strings
  against their strlen×4 budget.

## The renderer: `src/gfx/proptext.s` (Bank 4, function 1)

`rom_bmptext_string` (romcall_asm.s) sends every `bmptext_string` call there
when `GAME_UI_FONT` is set.  That covers verbs, the sentence line, the
inventory, dialogue options, the pause menu and PRINT_AT labels.  A string
containing the `$01` number escape still goes to Bank 18's fixed renderer,
which expands it.

**Talk text** (function 2, `_proptalk_impl`): `rom_bmptext_segment` keeps
everything it did before.  That is the copy, the word wrap, SUBST of the
number escapes, page breaks and the object-image guard box.  It now calls
Bank 4 instead of SEGMENT for the draw.  The line is measured in fat pixels
and placed from `MSG_ANCHOR` by `seg_place`'s rule, but in cells of the
drawn width.  The ink is centred inside those cells with a starting pen
offset.  It leaves `BT_CX`/`BT_LEN` for the guard box, so the black box
behind a line is only as wide as its text.  The wrap is still "first space
past column 25" (characters), so lines look shorter than the original's.
Pixel wrap is a follow-up.

**Bank 4:** the HITAIL tail image that sat in its top 512 B moved to bank 3
ROMH `$BE00` (above the ego costume region; `util/hitail_tail.s` copies it
in 16K mode, `build_crt.py` HITAIL_TAIL_BANK/OFF).  That left the whole ROML
to the module, which now ends at `$9EC1` (318 B free).

**Cell contract:** it writes `max(strlen, cells the pen reached)` whole cells
(bg `$AA`, screen 0, colour) and returns the count.  Callers that clear or
recolour behind a string use that count: the inventory clears its tail from
it, and `ui_put_string` now returns it into `dlg_row_len` for the dialogue
hover.  Over MI1's text the font averages 3.45 px a char.  No line of 25+
chars is wider than strlen×4, so the cell-based dialogue wrap stays safe.
Only short m/w-heavy words ("mushroom", "memo") take one extra cell.

It runs in the music-IRQ window (IDs < 15).  It uses ZP `$A5-$A8` only, not
`$FB/$FC`, which belong to the Format-B player.  Its scratch is `$09C0-$09C7`
(bmptext's idle working block); `$09CD+` is live message state.

## Layout (MI1 personality + core dialogue)

- Verbs: cells 0 / 6 / 14 (script x 2 / 48 / 112).
- Inventory arrows: cells 22-23.  Up (107) on rows 19-21, down (108) on rows
  22-24, in the verbs' own colours with hover hi-colour.  That is between the
  verbs and the items, as the original's x=149.  Items: cells 25-39 (15
  cells, was 13).  `pers/mi1/ui_sentence.s` / `ui_click.s`.
- Dialogue (core, `GAME_UI_FONT` only, ui.h `DLG_TEXT_COL`/`DLG_WRAP`/
  `DLG_ARROW_HIT`): arrows in cells 0-1 (up rows 19-21, down 22-24) and
  options from cell 2, wrapping at 37 chars.  That matches SC_017, which puts
  the arrows at x=0 and the options at x=16.  Games without a UI font keep
  the 1-cell arrows in col 39.

## In-bitmap labels (print(254), converter: scumm2mi64/ls.py)

These apply to UI-font games only.  `game_config.ui_text_width()` reads the
font's advances.
- **Centring** uses the drawn width, not 8 px per character.
- **Rows round** to the nearest cell, where they used to floor.  Flooring
  put every line 0-7 px above the original, and room 36's poodle notice rode
  into its frame.  A row another label of the page holds at a different y
  keeps the floor.  8-px rows cannot keep the original's 11-px leading, so
  some sentence pairs get a gap.
- **Same-row overlap:** a label that would start inside the previous one
  starts after it.  Room 36's "." at x=180 blanked the G of the centred
  "SLEEPING" and left "SLEEPIN.".
- **Wrap** at 160 fat px (was 40 characters).

## No-background labels (patches.json "label_no_bg")

`"label_no_bg": {"scripts": ["room:script", ...]}` makes that script's
print(254) labels keep the picture.  The converter sets bit 7 of the
OP_PRINT_AT colour, and `proptext.s init_cell` handles it per cell.  Glyphs
are still drawn as `%11`, so colour RAM must become the text colour without
recolouring the picture:
- If colour RAM is already the text colour, or the cell has no `%11` pixel,
  it just sets colour RAM.
- Otherwise it moves the picture's `%11` pixels to a pair value the cell
  does not use (`%01` = screen high nibble, `%10` = low nibble) and gives
  that nibble the old colour.
- If all four values are used, the cell is drawn solid, as before.

MI1 enables `36:201` (the poodle notice), `63:EN` (the dance map) and
`84:EN` (the recipe).  The script part is a local script number, or the
`.dmp` stem for scripts without one (`EN`).  The recipe keeps SCUMM64's white
ink by choice, though the original is black.  The previews were made from real
RAM dumps composited offline, and the compositor reproduces the engine's
own results:
- Rooms 63 and 84 on their original dithered parchments: the text drowned.
- On rebuilt plain parchments: the dance map reads
  cleanly (0 fallback cells).
- The recipe was also previewed in its original black ink, which the
  converter forces to white because of the black cell background.  White
  was kept.  Its last line is wider than the parchment.

## LOVE (SC_059, the old sot)

`print(255, Color(4), Center, Pos(155,95), "LOVE")` converts correctly
(text slot + narrator `$E2`).  It IS shown, for about 1.3 s: ScummVM's 60 +
4*4 jiffies.  Two things differ from the original:
- It is dark red on its black box.
- It sits one row above Guybrush's face.  The 255 branch floors y=95 to row
  11; row 12 would be the face.
Sprites draw in front of the bitmap, so on row 12 his face sprite would
cover the text.  The original draws text above actors.  Left as is.

## Text fixes found on the way (all games)

- `\xFA` is SCUMM's hard space.  `_parse_text` stripped it with the other
  unknown escapes, so the credits read "AaronMuszalski".  It is now kept as
  byte `$FA`: both renderers draw it as a space and no wrap breaks at it.
- `` ` `` is MI1's double-quote glyph.  The converter's `strip('`')`, left
  over from the descumm-text era, ate closing quotes (`Cameron as \`Bucky`).
  It is gone.  Regenerating every room changed only three rooms' messages
  (12, 20, 34), and only by these quotes.

## MI2

MI2 uses the same font: game.json `"ui_font": "ui_font.txt"`, the file in
MI2's first recipe, `data/mi2-dos/recipes/reference/` (a copy of MI1's).
Talk text, dialogue choices, the pause menu and labels go proportional, as
in MI1. The verb panel does not: game.json `"ui_font_verbs": false`
(`GAME_UI_FONT_FIXED_VERBS`) keeps the verbs and the sentence line in the
fixed font, because the original's verbs are larger than its dialogue text.
MI2's `verb_color` (pers/mi2/ui_sentence.s, the colour of both) sets colour
bit 6, and `rom_bmptext_string` sends such a string to Bank 18's fixed
renderer and clears the bit. (MI2's inventory is images, `verb_images`.) Cost on the finale
cart: MAIN 440 -> 389 B free, HITAIL 289 -> 97, Bank 4 ROML 279 B free.

Room 80's bone song needed `x` moved: in this font its longest line is 156
fat px, so from the original x 42 (cell 5) it ran off the right edge. A
source patch sets the verse block's `Local[0]` to 8 (cell 1). Its labels
are placed by variables and filled from templates (game.json dialect
`label_var_pos`, `docs/plans/plan_mi2_hub_carts.md` 10.2). `label_no_bg` is wired into
that path too, but room 80 keeps its black cells: the dithered parchment
swallowed the text when tried.

## Accented letters: compact codes, table in Bank 4 ROMH

A translated release prints letters past ASCII. MI1 EGA IT and Loom EGA DE
use CP437 codes. A language recipe adds them as a glyph layer
(`ui_font_glyphs.txt`, `GamePaths.ui_font_path`). The font file names each
letter by its **source** code, anything in `0x80..0xFF` (`: 0xe1` is the
German sharp s).

- **Compact runtime codes.** `gen_ui_font.ext_code_map` numbers a font's
  accented letters `0x80, 0x81, ...` in ascending source order. The compiled
  table holds only those letters (9 B each), and the converter rewrites the
  text the same way (`game_config.cp437_text`, for an input whose
  `extract.inputs` entry says `"charset": "cp437"`). A source code the font
  lacks folds to its plain letter(s) (`CP437_FOLD`, sharp s -> "ss"). At
  most 38 letters, so runtime codes stay in `0x80..0xA5`, below the PETSCII
  capitals and the `0xFA`/`0xFE`/`0xFF` text controls. The old scheme kept
  source codes and allocated every slot up to the highest one. MI1 IT's
  eight letters took 34 slots (306 B), and that no longer fitted Bank 4: it
  overflowed by 233 B.
- **Where the table lives.** A font without accented letters compiles
  exactly as before, in Bank 4 ROML. MI1 EN, MI2, Loom EN and Indy4 carts
  are byte-identical. A font with them moves the whole table (base glyphs +
  accented + advances, `9 * (105 + n)` B) into segment `UIFONTH`, which
  `rom/romcode.cfg` places at Bank 4 ROMH `$A000`. ROM calls run in 16K
  mode, so `proptext.s` reads it with unchanged code. The ROML it vacates
  (about 945 B) is free on those builds.
- **Packing.** `ui_font_cfg.inc` carries `UI_FONT_ROMH` (the table's size).
  `build_crt.py ui_font_romh_size()` reads it in both passes and seeds
  Bank 4 ROMH with that footprint (a placeholder in `--gen-room-table`, the
  real bytes in the full build), as Bank 18's persist page is seeded. The
  room packers place their data above it.
- Cost per language build: Bank 4 ROMH `9 * (105 + n)` B of cart pool
  (about 1 KB), no ROML. German has 7 letters, Italian 8, French or
  Portuguese about 16, Spanish about 12.
- Not covered: strings that still go to Bank 18's fixed renderer (a `$01`
  number escape, MI2's fixed verbs) draw the runtime code with the fixed
  font, which has no accents. The engine's own strings (pause menu,
  save/load, cart-swap prompt) are English.

## Follow-ups (not done)

- **Pixel wrap for dialogue:** 180 of MI1's 40+ char lines would fit one
  156-px row.  This needs a width measure, and the advance table lives in
  Bank 4.
- **Talk wrap by pixel width:** the original breaks at its pixel width.
- **Long item names** still clip at column 40 ("300 pieces of eigh").
- **Arrow colour:** verb 107/108 colour 1 maps to dark blue, which is faithful
  but dim on black.
