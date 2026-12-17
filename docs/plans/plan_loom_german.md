# Loom EGA German: test build (2026-12-08)

**Status:** test build. Cart 1 builds and boots on the German release
(game.json input `loom-ega-de`) and was played through the opening, with
German text, umlauts and ß in MI1's proportional font. Open: splitting long
messages (163-char truncation), German object images and z-planes, cart 2,
the engine strings, and a reproducible rooms regen.

## What a German build is

The reference recipe, plus `recipes/de` on top: `make RECIPES="reference de"`.

- **Input.** `game.json extract.inputs.loom-ega-de` lists the 00.LFL md5,
  `lang de` and `charset cp437`. `unpack_v3.py` now fingerprints the
  release and records its `input_id` in `unpack_report.json`.
- **Letters.** `recipes/de/ui_font_glyphs.txt` has seven glyphs: ä ö ü Ä Ö Ü ß.
  The converter renumbers them to runtime codes `$80-$86`, and the font
  table moves to Bank 4 ROMH (1008 B). The table holds only the font's
  accented letters (9 B each, `9 * (105 + n)` B in all) in segment
  `UIFONTH`; text with a CP437 code the font lacks folds to plain letters
  (ß -> "ss"). Capitals with dots are squeezed (the dots on row 0, the
  letter on rows 1-6), so the art is still open.
- **Source patches.** `tools/convert/port_source_patches.py` carried the 25
  patches whose bytes include English text, or are whole-file English
  rewrites, over to the German scripts:
  - 4 port fixes went to `patches.json`.
  - 21 editorial close-up patches went to `recipes/de/source_patches.json`.
  - The originals now carry `applies_to: ["loom-ega-en"]`.

  The tool has three strategies: a code window around the edit; a
  whole-file prefix (room 28 LS_200/201); and alignment plus jump-offset
  deltas (SC_047). Each whole-file port is accepted only when it
  disassembles to the patched English instruction stream.
- **SC_051.** It is a German index bug that the port profile fixes. In
  English, scripts 51 and 52 share one block. The German room 11 grew by
  11 bytes and its index moved 52 but not 51, so 51 decoded from 11 bytes
  early. A German-only whole-file patch gives 51 the block 52 has.
- **Census.** `warning_census.json` buckets take `by_input` overrides
  (`check_warning_census.py`). German truncates 11 messages over the
  163-char limit, where English truncates 7. German has no room-55
  exit junk because the German tree is a fresh unpack: `unpack_v3` reads an
  exit offset 0 as "none", as ScummVM does. The English
  tree predates that, so re-unpacking it changes room 55's exit and the
  English cart.

## Procedure (scratch tree; the main tree keeps the English input)

1. Copy `src/`, `tools/`, `tests/` and `data/loom-ega` (without
   `unpacked/`) to a scratch tree.
2. `make GAME=loom-ega unpack UNPACK_ARGS="--src <your German Loom files>"`.
3. Rooms: **do not take a fresh `regenerate_rooms.sh` as is.** It does not
   reproduce the main tree's curated rooms: it resets the baked `.objimg`
   planted frames (room 81 then fails the build), and room 61's view comes
   out different from identical input. Instead:
   - start from the main tree's `rooms/`;
   - copy in the German regen's `objects.json` for every room (they differ
     only in names, except room 70's save buttons);
   - copy in the German `view.png` of room 64 (Lady Cygna's gravestone,
     translated) and room 70 (the save screen).
4. `SCUMM64_RECIPES="reference de" bash tools/build/regenerate_scripts.sh`, then
   `python3 tools/curation/gen_animation_catalog.py`.
5. `make GAME=loom-ega CART=cart1 RECIPES="reference de"`.

## Open

- **Truncated text:** 4 more German messages lose their tails at the
  163-char limit. Split long messages in the converter.
- **Object images that differ in German, still drawn from English:**
  room 10 obj 301, room 15 obj 341, room 17 obj 354 (cart 1); rooms 51
  and 70 (cart 2). Check whether they are localised or just re-encoded,
  and re-bake them from the German input if needed.
- **Graphics:** room 14/42/44/51 z-planes and room 44's NL differ in
  German.
- **Cart 2** is not built yet.
- **Engine strings** (pause menu, save/load, cart-swap prompt) are English.
- **Rooms regen** is not reproducible against the curated rooms (step 3).
  Language builds need it, so it should become the provenance pipeline
  (`provenance.json`), as MI1's.
