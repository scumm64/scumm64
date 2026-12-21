# Recipes: the format

A **recipe** is a named set of curation decisions layered over a game's
**input** (your original files) and its **port profile** (what SCUMM64 needs to
run that game at all). This document specifies the format as the tools read
it today, so a recipe can be written by hand, with SCUMM64's GUIs, or by any
other tool.

Background and the design rationale: `docs/archive/plan_vanilla_and_recipes.md`
(milestones M0-M8). How to build with recipes: `docs/getting_started.md`.

## 1. The three layers

| Layer | Where | What | Applies |
|---|---|---|---|
| **Input** | `data/<game>/unpacked/` (from `make unpack`) | your original files, extracted | always; identified by fingerprint |
| **Port profile** | `data/<game>/game.json`, `patches.json`, `actor_obj_map.json`, `actor_pins.json`, `convert.json`, `post_patches/` | memory layout, cart layout, engine-gap workarounds | every build, vanilla included |
| **Recipes** | `data/<game>/recipes/<name>/` | curation: planted figures, palettes, music, fonts, wording | the active stack only |

A rule of thumb for which layer a decision belongs to: if SCUMM64 cannot run the
game correctly without it, it is port; if a reasonable person could want it
differently, it is a recipe. The port profile marks each of its source
patches with a `retire_when` saying what engine feature would make it
unnecessary.

## 2. The stack

```
make RECIPES="reference de"      # lowest first; default "reference"
make VANILLA=1                   # no recipes at all
make WITHOUT="slug1 slug2"       # leave curation items out
```

The same settings come from `SCUMM64_RECIPES`, `SCUMM64_VANILLA`, `SCUMM64_WITHOUT`.
Every tool reads the stack through `tools/lib/game_paths.py` (`GamePaths`), so no
converter knows about layering itself.

`make derived` writes the stack, and the input id when the unpacker recorded
one, to `data/<game>/.derived_stack`. `make` refuses to build carts from
derived data made for another stack.

## 3. A recipe directory

```
data/<game>/recipes/<name>/
  recipe.json              manifest (required)
  items.json               the curation items the recipe's entries name
  game.json                overlay merged over the port profile's game.json
  source_patches.json      byte patches on the original scripts
  actor_obj_map.json       rows merged over the port profile's
  actor_animations.json    planted figures (curate.py)
  actor_overrides.json     per-actor sprite and scale decisions (curate.py)
  animation_overrides.json frame-level edits, keyed by source hash (curate.py)
  bg_curation.json         per-room background conversion settings (curate.py)
  limb_compositor.json     multi-cell limb compositing (curate.py)
  music_curation.json      per-track music arrangement (music_curate.py)
  music_downmix.json       AdLib -> SID voice downmix choices (music_curate.py)
  sfx_overrides.json       sound-effect waveform and priority
  room_names.json          room directory names
  ui_font.txt              the panel/talk font (an external asset)
  ui_font_glyphs.txt       glyphs layered over the font below
  assets/rooms/<room dir>/view.png    a hand-painted room view
```

Every file is optional except `recipe.json`. A missing file means "no
decisions here".

### 3.1 `recipe.json`

```json
{
 "schema": 1,
 "id": "de",
 "title": "Loom EGA German: the release's own text drawn with its umlauts",
 "authors": ["..."],
 "version": "2026.12.08",
 "game": "loom-ega",
 "applies_to": ["loom-ega-de"],
 "layers_on": ["reference"],
 "files": {"source_patches": "source_patches.json"},
 "assets": {"font/panel+": "ui_font_glyphs.txt"}
}
```

| Key | Meaning |
|---|---|
| `id` | the directory name; what `RECIPES=` names |
| `applies_to` | the input ids it was authored for (§5). On another input its entries are still tried one by one, and `recipe.py check` notes it. |
| `layers_on` | the recipes it was authored on top of (documentation; the stack order is `RECIPES=`) |
| `files`, `assets` | an inventory of what the recipe carries (documentation; tools find files by their fixed names, §3) |

## 4. How each file combines across the stack

| File | Rule |
|---|---|
| `game.json` | **Deep merge**, recipe over port profile, in stack order: objects merge key by key; a list of objects whose items carry `id` (carts) or `scumm_id` (rooms) merges item by item on that key (an item that matches nothing is an error: a recipe adds knobs, never carts or rooms); anything else is replaced. |
| `source_patches.json` | **Concatenated**: the port profile's entries first, then each recipe's in stack order. Each one sees the bytes the previous ones produced. |
| `actor_obj_map.json` | **Merged by row**: per room, a recipe row for an actor the port file lists updates that row; any other row is appended. |
| `items.json` | **Union**, to validate `WITHOUT=` slugs. |
| `ui_font.txt` | **Topmost wins.** With no recipe font, the font drafted from the game's charset (`build/<game>/ui_font.txt`) is used. |
| `ui_font_glyphs.txt` | **Layered**: applied over the font from the recipes below it, glyph by glyph (later wins). The merged font is written to `build/<game>/recipe_view/ui_font.txt`. |
| `assets/rooms/<dir>/view.png` | **Topmost wins**, replacing the converter's view of that room. |
| everything else | **Topmost wins**: the copy in the highest recipe that has the file. |

`WITHOUT=` filters by item: source patches with that `item`, actor_obj_map
rows with that `_item`, and `actor_animations.json` entries with that `item`
(served filtered from `build/<game>/recipe_view/`).

## 5. Inputs and fingerprints

The port profile lists the releases it knows in `game.json`
`extract.inputs`:

```json
"inputs": {
  "mi1-ega-en": {"000.LFL": "1d05cd189e4908f79b57e78a4402f292", "lang": "en"},
  "mi1-ega-it": {"000.LFL": "477dbafbd66a53c98416dc01aef019ad", "lang": "it", "charset": "cp437"}
}
```

- Each key that names a file holds that file's md5; all must match.
- `make unpack` records the match as `input_id` in
  `unpacked/unpack_report.json`. An unknown release is refused unless
  `UNPACK_ARGS="--input-id NAME"` names it.
- `charset: cp437` marks a release whose text prints CP437 accented letters
  (0x80-0xFF; German sharp s is 0xE1). The converter keeps each one the
  resolved font has a glyph for, renumbered to compact runtime codes, and
  folds the rest to plain letters. Without the key, the converter's
  historical folding applies. The compiled glyph table (Bank 4 ROMH) holds
  only the letters the font has, 9 B each.

## 6. Source patches

`source_patches.json` holds `{"source_patches": [entry, ...]}`. Each entry
edits one original script file, as bytes, before conversion. The unpacked
tree on disk is never modified: the converters read every script through
`source_patches.dmp_bytes()`.

```json
{
 "tag": "recipe item",
 "item": "room48-chicken-pulley",
 "applies_to": ["mi1-ega-it"],
 "retire_when": "...",
 "desc": "what it does, why, and who decided it",
 "file": "LF_048/RO/scripts/LS_203.dmp",
 "find_hex": "...", "replace_hex": "...", "count": 1
}
```

| Key | Meaning |
|---|---|
| `file` | path under `unpacked/DISK*/LE/`; `fnmatch` patterns allowed (`LF_019/RO/objects/0265_*/OC.dmp`). A pattern that selects no file is an error. |
| `find_hex` + `replace_hex` + `count` | same-length replacement; the build asserts exactly `count` hits in every file selected. Same length keeps every offset and SCUMM's relative jumps valid. |
| `expect_hex` + `file_hex` | whole-file replacement, applied only when the file is byte-for-byte `expect_hex`. Use it when the length changes (re-target the jumps yourself). |
| `applies_to` | input ids; on any other input the entry is skipped |
| `tag` | `port` (only in `patches.json`), `recipe item` (with `item`), or `recipe editorial` |
| `item` | the curation item slug (must be in `items.json`) |
| `retire_when` | port entries: the engine feature that would make the patch unnecessary |
| `desc` | free text; say what changes, why, and whose decision it is |

The content key (`find_hex` + `count`, or `expect_hex`) is what makes a
recipe portable across inputs. `python3 tools/lib/recipe.py check` replays the
stack's patches in build order on the active input and reports each entry:

| Outcome | Meaning | Build |
|---|---|---|
| applies | the key matches | applied |
| not applicable | the input has no such file, or `applies_to` excludes it | skipped |
| stale | the file is there, the key does not match | **error** |

To port a stale entry to a new input, write its equivalent for that input's
bytes with `applies_to: [<new input>]`, and add `applies_to: [<old input>]`
to the original. `recipe.py check` should then report no stale entries.
(The Italian release's four were handled this way; see the M8 worklist in
the plan.)

Only source patches carry a content key today. `animation_overrides.json`
entries carry `expect_src_hash`; the other recipe files are keyed by ids and
are not checked against the input.

## 7. Items

A curation **item** is one decision spread over several files, for example
a planted figure: an `actor_animations.json` entry, the source patches that
trigger its chores, and the `actor_obj_map.json` row that hides its sprite.
Each entry names its item (`item`, or `_item` in actor_obj_map rows), and
`items.json` describes it:

```json
{"items": {"room25-cannibals": {"_why": "..."}}}
```

`python3 tools/lib/recipe.py items [slug]` lists the files each item spans;
`make WITHOUT=slug` builds without it.

## 8. External assets

| Slot | Format | Check |
|---|---|---|
| room view | PNG at the view's size, 2-pixel fat pixels, at most 3 colours per 4x8 cell besides the room background | `tools/graphics/import_view.py <room> <png>` checks and installs it; `--fix OUT` writes the nearest legal image |
| panel font | `ui_font.txt` text format (`tools/graphics/gen_ui_font.py` docstring): 8 rows of `#`/`.` per glyph, ink up to 5 pixels; codes 32-126, the arrow pieces 0x11-0x1A, optionally 0x80-0xA5 | `validate_recipe.py glyphs` |
| music | PSID + `<file>.sid.json` sidecar (schema in `tools/audio/sid2stream.py`) | `validate_recipe.py sid` |

`make export-slot SLOT=room/<id>/view | room/<id>/objimg | font/panel` writes
the value the build uses now to `build/<game>/export/`, as a starting point.

## 9. Validators

```bash
python3 tools/lib/recipe.py stack            # the active stack and its files
python3 tools/lib/recipe.py check            # every patch against the input
python3 tools/checks/validate_recipe.py all     # glyphs, verbs, sid, budget
```

- `glyphs`: every character the game prints has a glyph in the resolved
  font.
- `verbs`: every verb label fits its column of the panel, up to `game.json`
  `verb_grid_right`.
- `sid`: authored PSIDs have valid sidecars.
- `budget`: each built cart's free space.

## 10. Making a recipe

1. Create `data/<game>/recipes/<name>/recipe.json`.
2. Put it on top of the stack: `make RECIPES="reference <name>" derived`.
3. Edit with the GUIs (`tools/curation/curate.py`, `tools/curation/music_curate.py`; they write
   into the top recipe), drop in assets, or write files by hand.
4. `python3 tools/lib/recipe.py check` and `python3 tools/checks/validate_recipe.py all`.
5. `make RECIPES="reference <name>" derived && make RECIPES="reference <name>"`.

A recipe is the directory: copying it to another checkout of the same game
and naming it in `RECIPES=` is all it takes to share it.
