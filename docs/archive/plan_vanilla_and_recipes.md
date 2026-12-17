# Plan: vanilla builds and recipes

**Status:** complete: M0-M9 done (M0 2026-11-16, M9 2026-11-17); each
milestone in §6 records what was built. Small leftovers: object images and
SFX are only built by `make derived`; there are no generated defaults for
`actor_obj_map` and `sid/tracks.json`; the old "Part One hang" was never
reproduced. M0 in brief:

- png2prg is patched for deterministic output (`tools/third_party/png2prg_build/`).
- Write-time stamps are gone: ImageMagick PNG chunks (`convert_room.py`
  `PNG_NO_STAMP`) and the freemap's mtime signatures (`build_crt.py` now
  uses sha1).
- Running the full cart-1 pipeline twice from one snapshot gives identical
  carts.
- `tools/checks/verify_repro.py` + `data/mi1-ega/provenance.json`: every tracked
  MI1 file is classified, every derived file is deleted, rebuilt and
  compared, and all three carts are rebuilt and compared.
  - 0 new residuals. 64 known residuals, each tagged with the milestone that
    resolves it.
  - The rebuilt carts have more free space than the committed state:
    +1,167 / +405 / +583 B.
- cc65 `.o` files embed input mtimes; they are excluded from comparison
  because the link is identical.

The plan was written 2026-11-15 from two experiments run on worktrees of
that day's tree (both described in §2):

- an Italian MI1 EGA input pushed through today's pipeline;
- a "newcomer" rebuild of cart 1 starting only from the original game files.

**Goal:** people can insert any of the 5 or 6 games
SCUMM64 will support (engine-wise) at one end of the pipeline, in whatever
version they own: EGA or VGA, any language, with or without the work of more
skilled artists.

**Agreed principle (2026-11-15):** *the contract is file formats at defined
entry points, not our tools.* Our GUIs (`curate.py`, `music_curate.py`, the
Backgrounds tab) are one way to write those files. They are not the only way.

---

## 1. Vocabulary

These terms are used with exactly these meanings in the rest of the document.

| Term | Meaning | Example |
|---|---|---|
| **Input** | The original game files a user supplies. Never committed. | `DISK01-04.LEC`, `000.LFL`, `901-904.LFL` |
| **Fingerprint** | Hashes that identify an input: one for the whole release, one per resource. | MI1 EGA EN vs MI1 EGA IT |
| **Derived** | Anything a tool computes from inputs and/or decisions. Never edited by hand, never committed. The build regenerates it. | `unpacked/`, `view.png`, `.bundle`, `global_scripts.bin`, `animation_catalog.json` |
| **Port profile** | What SCUMM64 needs to know to run a game *at all*: dialect facts, global remaps, engine-gap workarounds. One per game family. Not taste. | `global_space`, `verb_remap`, `class_alloc`, the "costume sounds unsupported" startSound inserts |
| **Converter default** | What a converter produces when nobody has decided anything. | retropixels xyz quantisation, the auto music downmix, draft `actor_config` |
| **Vanilla** | Input + port profile + converter defaults. It must build with one command and play end to end. | The `VANILLA=1` cart (§6, M1) |
| **Decision** | One human choice, stored as a delta against what the converter would produce, together with its reason (`_why`). | One `bg_curation.json` room entry; one `animation_overrides` row |
| **Recipe** | A named, versioned set of decisions plus external assets. It states which inputs it applies to, and it can be layered on other recipes. | `recipes/reference/` (today's curation), `recipes/it/` |
| **External asset** | A file authored outside SCUMM64 that replaces a slot wholesale. It must be in an accepted format and pass the validator. | A PSID + `.sid.json`, a hand-painted `view.png`, `ui_font.txt` |
| **Entry point / slot** | A named place in the pipeline where an external asset or a decision may be inserted. | `room/<id>/view`, `music/<sound id>`, `font/panel` |

Every file in `data/<game>/` must end up as exactly one of:

- **input**,
- **derived**,
- **port profile**,
- **recipe** (decisions or external assets),
- **test config**.

Today many MI1 files are two of these at once. That overlap is the main
problem this plan fixes.

---

## 2. Evidence (what the experiments found)

### 2.1 The Italian input (MI1 EGA IT, `~/Downloads/monkey-1-ega-ITA/`)

| Finding | Detail |
|---|---|
| Extraction | ScummPacker (Python 2, run through `docker python:2.7-slim`) reproduces the committed English `unpacked/` byte for byte (4,464 files). For Italian it ran cleanly. |
| What differs from the English EGA release | Charset `903.LFL` (CP437 accents: 0x80 Ç, 0x82 é, 0x85 à, 0x8A è, 0x8D ì, 0x95 ò, 0x97 ù …), the backgrounds of rooms 95–98 (the title cards), and script text. |
| Patches that broke | 4 of 67 `source_patches` failed loudly, which is correct behaviour: LS_203 (the whole file differs), SC_057, the cannon nozzle OC (the only patch keyed by object *name*), and SC_022 (verb grid x=112). |
| Space | Cart 1 free space fell from 8.6 KB to 5.6 KB (longer text). |
| On screen | Accents were dropped (the panel font has no glyphs for them) and the verb panel overlapped (Italian verb labels are wider). |
| Hidden language coupling | `gen_object_defs_wholegame.py:976` `OPENABLE_KEYWORDS = {"door","gate","chest",…}` matches **English object names**. |

**Conclusion:** a translation is mostly a different *input*. It needs:

- fingerprinting;
- a glyph-coverage check;
- a layout check for the verb panel;
- a per-patch "does this apply to this input?" answer.

It needs very little new recipe content.

### 2.2 Newcomer exercise, phase 1: original files only, documented pipeline

The result builds and plays once object images are baked. Cart 1 free space:

- 381 KB without object images;
- 230 KB with vanilla object images and the draft `actor_config`;
- about 8.6 KB in main.

On screen the palette is uncurated (purple and cyan), the logo is missing
without object images, and NPCs show as white placeholders.

**`cart1_fresh.crt` hangs on the Part One card every time.** A sibling
build with object images and the pool passes. So does a build with no object
images but curated views, SFX and music. The SFX overrides (waveform and
priority only) and music are ruled out. The cause is still open; §6 M1.7
covers it.

Gaps, in the order a newcomer hits them:

| # | Gap | Where | Kind |
|---|---|---|---|
| G1 | No README or getting-started guide. The only clue is `game.json` `extract.invocation`, which says the step is "not currently runnable". | docs | DOC |
| G2 | ScummPacker needs Python 2 and an external checkout that is not vendored. **It emits no images**: the tool that wrote `BM.ppm`/`OI.ppm`/`zplane.png` into `unpacked/` is not recorded. Loom/Indy3 (`unpack_v3.py`) and MI2 (`unpack_v5.py`) have native, deterministic unpackers that do emit images. **MI1 (v4) is the only game without one.** | `src/Makefile:741-747` | EXTRACT |
| G3 | `make` reported "No rule to make game/pers//ui_pers.c" when the real error was a missing `patches.json`. | Makefile include of `game_limits.mk` | UX |
| G4 | `gen_game_limits` needs `box_matrix_rooms.json`, which the scripts stamp produces later. | Makefile order | ORDER |
| G5 | `convert_scripts.py:262-266` builds its set of global scripts from `global_scripts/index.json`, a make output. When the index is absent, **every startScript to a global script is dropped** with only a warning (`oc.py:1482`). A room-34 assert in `regenerate_scripts.sh` caught it by luck. | converter | ORDER (silent) |
| G6 | `regenerate_rooms.sh` and `rebake_room_images.py` iterate **existing** room dirs, so a fresh tree converts 0 rooms. Dir names come from `game.json` `carts[].rooms[].dir`; 13 of 81 are hand-named. Room 88 is converted but no cart lists it, so it gets no dir. Loom's `regenerate_rooms.sh` already derives its work list from `unpacked/`. | MI1 recipe scripts | BOOTSTRAP |
| G7 | `ir/` (1,711 committed files) is descumm-text IR. It is read by `extract_walkbox_layouts`, `extract_box_matrix_rooms`, `extract_position_targets` and about 15 music/audit tools. Its only generator is `src/deprecated/ir/parser.py`. When `ir/` is missing, walkbox layouts are silently "skipped" and room 39 then fails. Loom and Indy3 use the reader path instead (`extract_position_targets.py:40`: "the descumm-text IR is frozen MI1"). | `ir/` | DERIVED, NO GENERATOR |
| G8 | Object images (`gen_object_patches` + `rebake_room_images`) and SFX (`render_sfx_stream --emit-all`) are generated, but `make` never runs them. Their outputs are committed. | Makefile | NOT IN BUILD |
| G9 | `gen_animation_catalog.py` crashes when the decision files (`actor_animations.json`, `actor_config.json`, `part1_anim_budget.csv`) are absent. Absence should mean "no decisions". | tools | ABSENT ≠ EMPTY |
| G10 | `gen_object_defs_wholegame.py` keeps existing compact ids, so its output depends on its previous output. A fresh run gives 215 of 939 objects a different SCUMM64 id. | tools | GENERATED WITH MEMORY |
| G11 | `/usr/games/descumm` is a hard dependency of `gen_object_defs_wholegame.py`; retropixels must be on PATH (`tools/node_modules/.bin`). Neither is checked up front. | env | PREREQS |
| G12 | `ui_font.txt`, `actor_obj_map.json` and `sid/tracks.json` have no generator. A vanilla tree cannot start without them. | data | NO DEFAULT |

### 2.3 Newcomer exercise, phase 2: main's decision files restored, everything else rebuilt

Restored decision files:

- `actor_config`, `actor_animations`, `animation_overrides`, `actor_overrides`;
- `bg_curation`, `limb_compositor.json`;
- `music_curation`, `music_downmix`, `sid/sfx_overrides`;
- `part1_anim_budget.csv`, `scumm_scan`.

Result: cart 1 has 8,977 B free (main: 8,649 B) and plays the same as main
from the lookout through Part One to the dock.

| Reproduced exactly | Not reproduced (= hidden decisions or stale files) |
|---|---|
| 81/81 `scripts.json` | `object_defs.json`: 215 id differences and 59 flag differences (41 `pickupable` flags hand-added in main; the fresh run adds 15 `talkable` and 9 `person`), plus 17 names with `@@@` padding and 4 `initial_room`s |
| `mask.bin` and `zplane.png` | `room.json`: 31 hand-polished display names |
| 76/80 `view.png` | `view.png` for 79/81/82 (committed 320×200, rebuilt 144 high) and 96: stale, untouched since 2026-07-17 |
| SFX, including overrides | `walkboxes.json` for 85 and 96; `objects.json` room 30 `walk_x` |
| 55/74 `.objimg` | `.objimg` cells in 13 rooms (baked under older settings) and synthetic record 2825 in room 70, which only exists because the rebake chain **carries synthetic records forward from the old sidecar** |
| | `actor_config.json`: 104 hand edits tagged `_manual` on 77 actors, stored in the same file as the generated draft; synthetic id base 1500 vs 1526 |
| | `animation_catalog.json`, limb manifest, `name_bank.bin` (follow from the above) |
| | Debug and experiment files (overlays, `.bak`, `scripts_disasm`, `midi/` experiments) |

### 2.4 Where decisions hide today (MI1)

| Container | What it mixes |
|---|---|
| `game.json` (63 KB) | **Port:** `scumm_version`, `global_space`, `sentence_vars`, `boot_vars`, `verb_slots`, `script_timers`, `room_hooks`, `text`, `limits`.<br>**Recipe:** `carts[]` room lists with dir names, `pool_exclude`, `scale_tier_bake`, `gscript_cut`, `room_color_bake`, `ui_font`, `sprite_ink_pairs`; `ego.spr` is written by `curate.py:965`.<br>**Test:** `replay` (7 KB).<br>**History:** `planned_cart_split` (marked SUPERSEDED). |
| `patches.json` (91 KB) | **Port:** `verb_remap`, `global_remap`, `class_alloc`, `class_pins`, `stateful_pins`, `global_constants`, `dynamic_classes` (hardcodes SCUMM64 ids `obj_base: 24`).<br>**Recipe:** `anim_throttle`, `label_no_bg`.<br>**`source_patches` (49 KB, 67 entries):** all tagged "owner", but three intents are mixed: engine-gap workarounds (costume sounds unsupported, slotless walks dropped), patches coupled to a planted figure in `actor_animations`, and editorial changes (verb grid x=112, SC_125 punch flights). |
| `regenerate_scripts.sh` (1,522 lines) | Per-room converter arguments (`--exclude-object`, `--init-state`) plus **22 inline Python `PATCH_EOF` blocks** that edit *converted* bytecode by offset search. Some are port fixes (room 35 archway LDROOM), some are curation (SC_047 spawner removed by decision). |
| `actor_config.json` | Generated draft + 104 `_manual` edits. `actor_overrides.json` already exists as the right delta file, but `curate.py:1959` writes **both**. |
| `animation_catalog.json` | Says "GENERATED — do not hand-edit", yet `curate.py:896` rewrites it on every save. |
| `actor_obj_map.json` | Hand port fixes (actor → clickable object for GIVE) plus curation rows written by `curate.py:2074` (hidden actors). |
| `object_defs.json` | Generated, with memory (G10), plus hand flags. |
| `rooms/*` | Derived files plus hand edits (`room.json` names, the room-32 LeChuck hotspot removal) plus stale artifacts. |

### 2.5 The other games already have the target shape

| Game | Committed in `data/<game>/` |
|---|---|
| Loom, Indy3, MI2 | Only config and decisions: `game.json`, `patches.json`, the regen scripts, a few JSON files. `unpacked/` and `rooms/` are regenerated (`make GAME=… unpack`). |
| MI1 | 5,497 `unpacked/` files, 1,711 `ir/` files, 771 `rooms/` files, plus `global_scripts/`, `orphan/`, `sid/sfx/`, `name_bank.bin`, `class_table.bin`. |

Committing extracted MI1 resources also conflicts with CONTRIBUTING.md §Legal ("this
repository ships … no copyrighted game data"). Whatever else this plan does,
MI1 has to converge on the Loom/MI2 shape.

### 2.6 Determinism

`tools/third_party/png2prg` (a Go binary) is **nondeterministic**: Go randomises map
iteration order, so the bitpair colour slots are assigned differently from run
to run (`docs/toolchain.md` §Build Determinism). Same inputs, different
`.view.zx2` bytes, different bank packing.

- **"Rebuild and compare the cart" cannot be a test until this is fixed.**
- The Part One hang depends on which build you get, so it may be a
  *packing* bug that a nondeterministic packer only exposes sometimes.

---

## 3. Target architecture

### 3.1 Data flow

```
  user's original files                         (never committed)
        │  fingerprint ──► input id, e.g. mi1-ega-en / mi1-ega-it
        ▼
  [unpack_vN.py]  ──► build/<game>/unpacked/    derived
        │
        ▼
  [converters + port profile]  ──► converter output + vanilla defaults
        │                          build/<game>/vanilla/  (derived; inspectable)
        │
        ▼
  [resolver] for each slot: external asset > decision delta > converter default
        │   recipes applied in stack order: reference ← it ← artist-x …
        │   each entry is checked against the input fingerprint:
        │      applies / not applicable (skipped, reported) / stale (error)
        ▼
  [validators]  C64 limits: colours per cell, sprite budget, glyph coverage,
        │       cart budget, verb panel width
        ▼
  [bakers + packers]  ──► build/<game>/<recipe-stack>/cartN.crt
```

`make GAME=mi1-ega` builds the default recipe stack declared in `game.json`.
`make GAME=mi1-ega VANILLA=1` builds the empty stack. `make GAME=mi1-ega
RECIPES="reference it"` builds an explicit stack.

### 3.2 Directory layout (target)

```
data/mi1-ega/
  game.json              port profile: dialect, limits, global_space,
                         sentence_vars, boot_vars, verb_slots, cart partition,
                         accepted input fingerprints
  port_patches.json      remaps, class_alloc, pins, engine-gap source patches
                         (applied to EVERY build, vanilla included)
  convert.json           per-room converter arguments, from the shell scripts
                         (exclude-object, init-state, entry, colourspace defaults)
  recipes/
    reference/           today's curation, the reference recipe
      recipe.json        manifest (§3.4)
      bg_curation.json  actor_overrides.json  actor_animations.json
      animation_overrides.json  limb_compositor.json  music_curation.json
      music_downmix.json  sfx_overrides.json  object_overrides.json
      room_names.json  source_patches.json  carts.json  budget.json …
      assets/            external assets: ui_font.txt, sid/authored/*.sid(+json),
                         painted view.png files, if any
    it/                  Italian: font glyphs, verb panel layout, patch variants
tests/mi1-ega/replay.json  test config (moved out of game.json)
build/mi1-ega/…          everything derived (git-ignored)
```

`regenerate_*.sh` shrink back to thin dispatchers over `convert.json`, as
Loom's already are.

### 3.3 Resolution per slot

For each slot, the first source that exists wins:

1. **External asset** from the top-most recipe that supplies one. It is
   imported, normalised and validated.
2. **Decision deltas**, deep-merged in recipe stack order (later recipes win
   per key). Conflicts are reported in the build log, never silently merged
   away.
3. **Converter default.**

The slots, the formats they accept, and what checks them:

| Slot | Default producer | Decision file (delta) | External format accepted | Validator |
|---|---|---|---|---|
| `room/<id>/view` | `convert_room.py` (retropixels) | `bg_curation.json` knobs | `view.png` 160×H (C64 multicolour, ≤4 colours per 4×8 cell, shared $D021) | per-cell colour count, size = room width / 2 |
| `room/<id>/objimg/<obj>` | `gen_object_patches.py` | (knobs inherited from the room) | PNG per object state, same rules | cells, bank budget |
| `room/<id>/walkboxes` | `convert_room.py` (BOXM) | `walkbox_overrides.json` | — (delta only) | connectivity matrix |
| `room/<id>/name` | `roomnames.xml` | `room_names.json` | — | — |
| `object/<scumm id>` | `gen_object_defs` | `object_overrides.json` (flags, names, hotspot removal) | — | — |
| `actor/<room>/<n>` | `gen_actor_config.py` | `actor_overrides.json` | — | sprite budget |
| `anim/<row id>` | `gen_animation_catalog.py` | `animation_overrides.json`, `actor_animations.json` | later: SpritePad `.spd` / PNG sheet (§5 D4) | sprite and pool budget |
| `music/<sound id>` | auto downmix | `music_curation.json`, `music_downmix.json` | PSID + `.sid.json` sidecar (exists today: `sid/authored/`) | song, frames, voice steal |
| `sfx/<sound id>` | `render_sfx_stream --emit-all` | `sfx_overrides.json` | later: `.sfxmini` | — |
| `font/panel`, `font/talk` | `gen_ui_font.py` from `901.LFL` | — | `ui_font.txt` (exists), later PNG | **glyph coverage of the input's text** |
| `script/<file>` | converter | `source_patches.json` (content-addressed) | — | find/expect hash |
| `cart/layout` | port profile partition | `carts.json` (pool_exclude, scale_tier_bake, gscript_cut, cameo) | — | bank budget, gscript invariant |

### 3.4 Recipe manifest (`recipe.json`, versioned schema)

```json
{
  "schema": 1,
  "id": "reference",
  "title": "SCUMM64 reference curation",
  "authors": ["…"],
  "version": "2026.11.15",
  "game": "mi1-ega",
  "applies_to": ["mi1-ega-en", "mi1-ega-it"],
  "layers_on": [],
  "files": { "bg_curation": "bg_curation.json", "…": "…" },
  "assets": { "font/panel": "assets/ui_font.txt",
              "music/101": "assets/sid/SO_101__priority.sid" }
}
```

- **`applies_to`** lists input fingerprints (§3.5). A recipe built against
  `mi1-ega-en` can still be tried on `mi1-ega-it`: each entry then reports
  *applies*, *not applicable* or *stale* (below).
- **Every entry that edits source content carries a content key.**
  `source_patches` already do this with `find_hex` + `count`.
  `animation_overrides` already do it with `expect_src_hash`. This becomes the
  rule for every delta that edits a mined row: `bg_curation` keys on the room
  background hash, `object_overrides` on `(scumm id, OBCD hash)`, and so on.
- **Three outcomes per entry:**

  | Outcome | Meaning | Build result |
  |---|---|---|
  | *applies* | Key matches. | Applied. |
  | *not applicable* | The input does not contain the resource, or the entry's `applies_to` excludes this input. | Reported, build continues. |
  | *stale* | The resource exists but its hash changed. | **Error.** Allow-list it with `--allow-stale` while porting a recipe to a new input. |

  This is how the four Italian patch failures become a short worklist instead
  of a broken build.
- **`layers_on`** is the base the recipe was authored against. The recipe
  stack is given on the command line, or by `game.json` `default_recipes`.

### 3.5 Input fingerprints

`game.json` `inputs`:

```json
"inputs": {
  "mi1-ega-en": {"index": {"000.LFL": "<md5>"}, "lang": "en", "charset": "cp437"},
  "mi1-ega-it": {"index": {"000.LFL": "<md5>"}, "lang": "it", "charset": "cp437"}
}
```

- The unpacker computes the release fingerprint from the index file(s), and
  per-resource hashes for every block it writes
  (`build/<game>/unpacked/manifest.json`).
- An unknown fingerprint is an **error by default**. `--input-id NEW` accepts
  it as a new variant, and the build then reports every recipe entry's
  outcome.
- **MI1 VGA is a different port profile, not a variant of the EGA one.** It is
  SCUMM v5 (PA/CC/SP blocks, 256 colours), so it needs its own
  `data/mi1-vga/game.json`. Its recipes are separate too: the art is
  different, so EGA view decisions do not carry over. Music and object
  decisions might be shared. §5 D7.

### 3.6 Curation items are bundles

A *planted figure* is one decision spread over four files:

- an `actor_animations.json` entry;
- synthetic `.objimg` records;
- source patches that redirect walks and chores;
- an `animation_overrides` row.

The room-25 cannibals are 12 source patches plus their `actor_animations`
entries. Today nothing ties these together, so removing or porting one leaves
orphans behind.

**Rule:** every recipe entry may carry `"item": "<slug>"`, e.g.
`"room25-cannibals"`. A recipe-level `items.json` lists each item with its
`_why` and date. Tooling can then:

- list every item and the files it spans;
- disable an item as a unit (`--without room25-cannibals`);
- report an item as stale when *any* of its parts goes stale.

### 3.7 Tool contract

- **Converters** read: input, port profile and decision files. They write
  `build/` only. A missing decision file means "no decisions" (G9).
- **Curation GUIs** write only recipe files. They never write derived files
  (fix `curate.py:896` and `:1959`), never `game.json` (fix `curate.py:965`:
  `ego.spr` moves into the recipe), and they add `_why`, the date and an
  `item` slug.
- **Importers** (`tools/import_*.py`) convert foreign formats into a slot's
  canonical format, or reject the file with a reason.
- **Exporters** write a slot's current resolved value (vanilla or recipe) in
  the canonical external format, so an artist can start from it in any editor:
  `make GAME=mi1-ega export SLOT=room/33/view` → `view.png`.

---

## 4. Order of work and dependencies

```
M0 determinism ─┬─► M1 vanilla from inputs ─► M2 retire ir/ ─┐
                │                                             ├─► M5 stop committing derived
                └─► M3 object id stability ──► M4 split decisions from derived ─┘
                                                              │
                                     M6 recipe container ◄────┘
                                          │
                              ┌───────────┼──────────────┐
                              ▼           ▼              ▼
                     M7 importers/  M8 Italian      M9 docs +
                     validators     variant         getting started
```

M0 and M3 can start in parallel. M1.7 (the Part One hang) blocks the M1
acceptance test, but not the rest of M1.

---

## 5. Decisions

**Decided 2026-11-15:**

- All recommendations below are **accepted**.
- **D1** comes with a condition: derived MI1 data stops being committed only
  once it can be **restored in full from the original game**. M5 may not start
  until M1's `unpack_v4.py` and `verify_repro` prove that for every file
  removed.
- **D6:** object ids follow an **ironclad rule**: a pure function of the input
  plus the pins file, never of a previous run.

The original recommendations are kept below for the record.

- **D1. Commit policy for derived MI1 data.**
  - *Recommend:* converge on Loom/MI2: commit no `unpacked/`, `ir/`, room
    artefacts, `global_scripts/` or `orphan/`. The reproducibility gate (M0)
    becomes the guarantee instead of the committed bytes.
  - *Cost:* every developer must keep a copy of the original files, as for
    Loom/MI2 today.
- **D2. What stays in the default build.**
  - *Recommend:* `make GAME=mi1-ega` keeps building the reference recipe (no
    change in daily workflow); `VANILLA=1` is the new target, run in CI.
- **D3. Where third-party recipes live.**
  - *Recommend:* the reference recipe lives in-repo under `recipes/`; others
    are any directory passed as `RECIPES=path/to/dir`.
  - **Legal note:** knob and delta recipes contain no game data. A recipe
    that ships painted `view.png` files ships derivative art of the original.
    That is the recipe author's call, but our repo should only ship deltas
    plus original authored work (like the Pedro PSID, with its licence
    recorded).
- **D4. External formats beyond PNG and PSID.**
  - *Recommend:* start with what exists: PNG within C64 constraints,
    PSID + sidecar, `ui_font.txt`.
  - Add Koala (`.kla`, background art) and SpritePad (`.spd`, sprites) as
    importers only when an artist actually asks. Each is an importer to a
    canonical format, never a second internal format.
- **D5. Recipe layering.**
  - *Recommend:* an ordered stack, last wins per key, conflicts reported. A
    single base chain is simpler but cannot express "reference + Italian
    fixes + artist X's backgrounds".
- **D6. Object id policy** (M3).
  - *Recommend:* derive ids deterministically from the input (sorted by SCUMM
    id within each tier) **plus** an explicit `id_pins.json` in the port
    profile for the few ids that must stay put.
  - Retire "keep existing assignments".
  - `dynamic_classes.obj_base` and the boot-inventory hardcodes move to SCUMM
    ids, resolved at build time.
- **D7. MI1 VGA.**
  - *Recommend:* a separate game id (`mi1-vga`), port profile copied from the
    EGA one and adapted. Recipes are shared only for slots that are
    resolution-independent (music, objects, scripts). Not in scope until a
    curator wants it.
- **D8. Engine-gap source patches.**
  - *Recommend:* they belong to the port profile (`port_patches.json`), so
    vanilla gets them, because vanilla must play.
  - Each carries a `retire_when` note naming the engine feature that makes it
    unnecessary (e.g. "costume sound support", "slotless walkTo",
    `docs/plans/plan_slotless_walk_to.md`).
  - Patches that only exist because a figure is planted go with that figure's
    item in the recipe.
- **D9. Cart partition vs cart budget.**
  - *Recommend:* *which rooms go on which cart* (the part split) is port
    profile: it follows the game's structure.
  - *What is cut to fit* (`pool_exclude`, `gscript_cut`, `scale_tier_bake`,
    cameos) is recipe: a leaner recipe needs fewer cuts, a richer one more.
  - Vanilla leaves 230 KB free on cart 1, so it needs no cuts at all.
- **D10. Hand-polished room display names and the 13 hand-named dirs.**
  - *Recommend:* dir names are derived (`room_NNN_<roomnames.xml>`); display
    names are a recipe overlay (`room_names.json`). Dir names stop being an
    interface; build code finds rooms by SCUMM id.

---

## 6. Milestones

Each milestone lists what it delivers, how we know it is done, and the
risks.

### M0: Determinism and the reproducibility gate

M0 comes first because every later milestone is accepted by "rebuild and
compare", and that comparison is meaningless while builds are random (§2.6).

**Delivers:**

1. **Make png2prg deterministic.** Either patch it to sort its candidate
   palette, or pass an explicit `-bitpair-colors` computed by our own
   deterministic pass (`docs/toolchain.md` "Fix path"). Prove it: build the
   same room 10 times and get identical `.view.zx2` bytes.
2. **Sweep for other nondeterminism:** Python set or dict ordering in
   packers, timestamps in PNGs (`tIME`), `xargs -P` ordering in object-image
   jobs, and synthetic id assignment.
3. **`tools/checks/verify_repro.py`** (grow `tools/checks/verify_room_repro.py`):
   1. copy the repo into a scratch tree (copies, never symlinks: builds
      write through a symlinked `tools/` or `data/` into the main tree);
   2. delete every file classified *derived* (§7) and rebuild;
   3. diff decoded artefacts (pixels, JSON, bytecode), then the cart.

   Output: a per-file table with the same categories as §2.3.

**Accepted when:**

- two `make` runs from the same sources give byte-identical carts;
- `verify_repro.py` on main reports only the known residuals of §2.3, and
  each residual is either fixed or filed as a decision.

**Risk:** a deterministic png2prg may choose different (still valid) slot
assignments than today. That changes every view's bytes once. This is
acceptable: it is one data commit, checked by decoding pixels.

### M1: Vanilla from inputs with one command

**M1 progress (2026-11-16):**

- [x] 1 `tools/unpack/unpack_v4.py`: every ScummPacker `.dmp`/`.xml` byte-identical
  for the EN and IT copies (4,464 / 4,464 each), deterministic, ~2 s,
  `make GAME=mi1-ega unpack`. Images follow ScummVM. The committed images
  came from an older decoder: `decode_zplane.py` cut strips at the next
  strip's offset and dropped final runs (19 rooms), and the backgrounds had
  dither-phase flips (63 rooms). Switching to the new images was approved,
  and the derived tree regenerated from them.
  ScummPacker's +256 SO size patch never fired: a container ends where its
  last child ends.
- [x] 2 Room dirs from `tools/lib/room_dirs.py` (game.json carts +
  `extra_room_dirs`).
- [x] 3 `make derived` (`tools/build/rebuild_derived.py`, steps in
  provenance.json).
  - `make` builds the global-script index before the room scripts;
    `convert_scripts.py` refuses to run without it.
  - `box_matrix_rooms.json` has its own make rule.
- [~] 4 Object images and SFX run in `make derived`, not plain `make`
  (decided while derived data was committed; it no longer is).
- [x] 5 Stale `data/` defaults fixed (sfx overrides, pseudorooms,
  class_table, global_scripts).
- [~] 6 Missing means empty: `gen_animation_catalog.py`
  (actor_animations) and `limb_compositor.py emit` (no declaration). Still
  to do: generated defaults for `actor_obj_map`, `sid/tracks.json`,
  `ui_font.txt`; vanilla keeps the committed ones for now.
  `part1_anim_budget.csv` turned out to be a frozen measurement whose
  generator changed format: reclassified `no_generator`.
- [~] 7 Part One hang: not reproduced. A vanilla build from the original
  disks (`verify_repro.py --vanilla --unpack-src DIR`) boots through the
  Part One card to the dock. The hanging
  `cart1_fresh.crt` had NO object images at all; the pipeline no longer
  produces that configuration. Root cause still unknown: a latent bug with a
  sidecar-less room is possible.
- [x] 8 `tools/build/check_prereqs.py`, run once per game by `make`.
  `game_limits.mk` is now a strict `include`, so a failed generation stops
  the build with its real error (G3).
- [x] Vanilla carts 1-3 build from the original disks (`verify_repro.py
  --vanilla --unpack-src DIR`) and boot: cart 1 to the dock, carts 2/3 to
  their insert-disk prompt. Free space 166 / 235 / 463 KB. The prompt blinks
  through the save-load retry, visible about 40% of the time: sample a boot
  more than once before calling it blank.
- [x] Default UI font: `ui_font.txt` is a recipe asset. Without it,
  `gen_ui_font.py draft` derives one from `unpacked/charsets/901.LFL`
  (`ui_font_default` rebuild step). The draft keeps `@` empty with adv 0,
  as SCUMM never draws name padding.
- [x] Make could not see a DELETED wildcard prerequisite (removing
  `limb_compositor.json` / `music_curation.json` left `game_limits` /
  `snd_parts` stale). Fixed with `src/.optional_inputs.<game>`: the list of
  optional inputs that exist, rewritten only when the set changes, as a
  dependency of the scripts stamp, game_limits and snd_parts. Tested:
  delete regenerates, restore regenerates, no change is a no-op.
- [x] `build_global_scripts.py` is now a converter dep: room scripts import
  its prologue counts.
- [x] **Acceptance, cart 1 (2026-11-16):** the part-1 chain
  (`tools/emulator/replay_part1.sh`) PASSES on a vanilla debug cart built from the
  original disks with no recipe: 721 events, end state matches (one
  insult/retort short at two checkpoints, unscored). Carts 2/3 boot to their
  prompts; their chains need a part-1 save handed over (not run).

**Delivers:**

1. **`tools/unpack/unpack_v4.py`**, built from `unpack_v3.py` (v3-style 6-byte block
   headers, the EGA strip decoder `drawStripEGA` that already works on v4
   `BM.dmp` at `data[6:]`) and `unpack_v5.py` (XOR 0x69 container, LECF
   layout).
   - Writes `.dmp`/`.xml` byte-identical to ScummPacker (4,464 files; the
     comparison is ready from the Italian experiment).
   - Writes `BM.ppm`, `OI.ppm`, `zplane.png` itself, which closes G2 and the
     contamination of `unpacked/zplane.png` by hand-edited masks.
   - Writes the resource-hash manifest (§3.5).
   - `make GAME=mi1-ega unpack` then works the same for all four games.
   - ScummPacker stays only as a cross-check (`--check-scummpacker DIR`), as
     scummrp does for Loom.
2. **Bootstrap from `unpacked/`:** MI1's `regenerate_rooms.sh` takes its work
   list from `unpacked/` as Loom's does (G6). Room dir names are derived
   (D10).
3. **Ordering:**
   - `make` produces `box_matrix_rooms.json` before `gen_game_limits` (G4);
   - the global-script index is generated before scripts are converted;
   - `convert_scripts.py` **fails** when the index is absent instead of
     dropping startScripts (G5);
   - rooms are converted before scripts: room 39's script conversion runs
     `maze_oracle.py`, which reads `rooms/room_039_*/objects.json` and dies
     with a bare `StopIteration` when it is absent (found by `verify_repro`,
     2026-11-16);
   - the object-image rebake reads `animation_catalog.json`, while the
     catalog measures the baked sidecars (`baked_bytes`). Today that needs
     catalog → rebake → catalog; `make` should own the loop, or the
     measurement should move out of the catalog.
4. **`make` runs every generator:** object images and SFX become make targets
   with proper dependencies (G8), not steps a person must remember.
5. **Defaults that point nowhere:** `render_sfx_stream.py`'s
   `--overrides` defaulted to the pre-multigame `data/sid/sfx_overrides.json`,
   so a run without the flag silently rendered every SFX uncurated. Fixed
   2026-11-16; grep the other tools for `data/` defaults that predate
   `data/<game>/`.
6. **Missing means empty:** every tool treats a missing decision file as "no
   decisions" (G9). `gen_actor_config.py` output is used as-is in vanilla.
   `ui_font.txt` falls back to `gen_ui_font.py`'s draft from `901.LFL`.
   `actor_obj_map.json` and `sid/tracks.json` get generated defaults (G12).
7. **Root-cause the Part One hang** (see §2.2).
   - Rebuild phase 1's exact state with its *own* `.lbl` (the earlier dump
     used a mismatched one, `docs/toolchain.md` point 3).
   - Then follow CONTRIBUTING.md's regression triage. Suspects, cheapest first:
     1. a bank-packing collision of the gscript-invariant kind (check the
        packer's ROML self-check coverage);
     2. a room bundle over its 5,120 B buffer, which only uncurated sizes
        reach;
     3. a missing object image that a script waits on (the Part One card is
        room 96, which has no `.objimg` in vanilla).
   - After M0, the hang either reproduces on every build or proves to depend
     on the packing.
8. **Clear errors (G3, G11):** `make` checks its prerequisites first:
   `descumm`, retropixels, docker or the native unpacker, the input files and
   `patches.json`. Each missing one is reported in one line.

**Accepted when:**

- a scratch tree containing only the repo (no `data/mi1-ega/unpacked`,
  `ir`, `rooms` or generated files) plus the original files builds with
  `make GAME=mi1-ega VANILLA=1` and no other command;
- the cart boots and passes the Part 1 replay up to the dock;
- the same holds for carts 2 and 3 with their replays;
- Loom, Indy3 and MI2 still build (they already take this path, so this guards
  against regressions).

### M2: Retire `ir/` for MI1

**M2 progress (2026-11-16):** `ir/` is three things.

- [x] **Script-derived lists** move to the dialect reader (the IR is
  opt-in with `--ir` for comparison):
  - `box_matrix_rooms` and `walkbox_layouts` come out identical
    (walkbox_layouts via `maze_oracle.parse_layout_script` on the `.dmp`,
    with layouts numbered in selector order).
  - `position_targets` grows from 146 to 295 ids. The IR scan never read the
    object verb scripts, so 141 real targets were missing
    (`startObject(334)` inside object 328's verb, `loadRoomWithEgo`...),
    plus a few the descumm IR dropped (`getDist` on objects 902 / 441).
    Those objects shipped short rows although a script reads their
    position: a latent bug of the forest-crossing kind. Cost: 256 B on
    cart 1. The only IR-only id, 66, is a `walkActorToActor` distance in
    SC_103, not an object. The bundle rule now depends on
    `position_targets.json` (it did not, so a change rebuilt nothing).
- [x] **Sound IR** (`ir/sounds`, 20 files):
  `parse_adlib_sound.py --emit-music-ir` regenerates all 20 with identical
  content (only the source path in `metadata` was absolute), as the
  `music_ir` rebuild step. Reclassified as derived.
- [~] **Global-script prologue arg counts** read the reader for every game
  (`SCUMM64_PROLOGUE_IR=1` for the old rule). 10 MI1 counts rise, none fall
  (SC_024 2→3, SC_034 3→5, SC_035 1→4, SC_044 2→4, SC_061 1→3,
  SC_085 1→3, SC_098 4→5, SC_109 1→2, SC_130 2→3, SC_151 1→2). Each was a
  local the script reads that no caller zero-filled: a stale `Global[2x]`
  (the SC_098 class of bug). Needs the part-1 chain replay A/B before
  commit.
- `ir/sid_downmix`: the music curator's experiments, `no_generator`.
- [x] **The last script-IR readers in the build path** read the original
  scripts through the dialect reader for every game (2026-11-16). Each keeps
  its IR path behind an explicit flag, for comparison. Five were listed; the
  sweep found two more that `make` runs (`audit_person_classes.py --check`,
  `objimg_hide_mine.mine()` from build_crt). Every difference below traces
  to one of three causes: descumm dropped the operands of a variable-operand
  op (`walkActorTo(7,310,Local[3])` became a bare `{"op": "walk_to"}`), the
  reader sees `source_patches` (the IR is the unpatched original), or the IR
  snapshot lacks a script (room 90's EN/EX, room 28's LS_220).
  - `scumm2mi64/util.py` `callee_room_arg_indices`
    (`SCUMM64_CALLEE_ROOM_ARGS_IR=1`): the reader adds SC_106 Local[0] and
    SC_125 Local[3]. Both are `loadRoom(Local)` operands the IR dropped, and
    both are temporaries written before use. No caller passes a literal there,
    so the converted bytecode is unchanged.
  - `anim_object_recon.py` (`SCUMM64_ANIM_RECON_IR=1` or `ir_global=`): six
    more (LS, SC) starter pairs, all background `startScript`s whose script
    operand the IR dropped (71 of its 372 `call_script`s). Catalog rows gain
    `source` names, and r53.LS_210 changes its `trigger` from local to global
    (SC_099 starts it). The build reads neither field.
  - `costume_placements.py` (`SCUMM64_COSTUME_PLACEMENTS_IR=1`): the corpus
    (global + room scripts, the IR's coverage) is decoded, filtered to the
    reachable instructions and translated into the IR schema, so the miners
    are unchanged. With the flag the output is byte-identical to the old
    code. Build-relevant results:
    - `room_puts` loses (42,8) and (53,3..7): those puts are now dead code
      under the room-42 and room-53 source patches.
    - `room_costumes` changes only for the ego (ego rows are never
      costume-gated) and for those patched actors, none of which has a
      planted entry.
    - `actor_clips` gains ego AlwaysClip/NeverClip rooms from
      `setClass(VAR_EGO, ...)`, which the IR dropped. A rebake of room 64
      (now z-clipped, AlwaysClip) comes out byte-identical.
    The GUI-only outputs (placements, chores, facings) gain the dropped
    operands and the patched coordinates. Negative literal coordinates are
    sign-extended (Stan's x=-25).
  - `gen_actor_config.py` (draft; same flag, it shares the corpus): with the
    flag the output is identical to the old code. Without it, the
    `nonlit_walks`/`nonlit_places` counts fall wherever descumm had dropped
    operands. The patched rooms (18, 25, 42, 45, 53, 70, 76, 78, 83) change,
    and room 28 actor 3 gains `talk_anim` from LS_220.
  - `build_obj_table.py` (`--ir-objects DIR`): the Pick-up verb scan reads
    the OC verb tables. Result: 938 objects and 75 Pick-ups, identical, and
    obj_table output byte-identical for carts 1-3. It only adds the
    `pickupable` flag to `object_defs` entries (M3 territory, ids untouched).
  - `audit_person_classes.py` (`--ir-dir DIR`, run by `make`): the
    `setClass(obj, [133])` scan gives the same 5 persons with no variable
    sites. Adding the OC scripts finds none more.
  - `objimg_hide_mine.py` (`SCUMM64_HIDE_MINE_IR=1` or `ir_global=`; the
    additive global `setState(obj, 0)` pass): the hidden set is identical
    (157 objects), as are the 9 non-literal sites.

  Carts 1-3 rebuilt with the scripts regenerated: byte-identical `.crt` to
  HEAD's (so the free space is unchanged, and so is the converted bytecode).
  The part-1 chain replay passes: 721 events, end state matches.
  `ir/global|rooms|objects` move to the junk class: nothing in the build
  reads them. Research tools still do (`measure_anim_budget.py`).

**Delivers:**

- switch `extract_walkbox_layouts`, `extract_box_matrix_rooms` and
  `extract_position_targets` to the reader path Loom uses;
- for the ~15 music and audit tools that read `ir/`: port the ones the
  build needs; mark the rest as research tools that read an on-demand IR
  (`make ir`, regenerated, not committed);
- delete `src/deprecated/ir/parser.py`'s role as a build dependency.

**Accepted when:** `walkbox_layouts.json`, `box_matrix_rooms.json` and
`position_targets.json` are identical whether read from the IR or from the
reader.

**Risk:** `extract_walkbox_layouts.py:40` notes that descumm cannot decode
LS_200 and that the IR kept only the first test. The reader may produce
*more* layouts. Any difference is a decision to review, not a blocker.

### M3: Stable object ids

**M3 progress (2026-11-16):**

- [x] `gen_object_defs_wholegame.py` no longer reads its previous output. It
  reads the game data plus two per-game files:
  - `object_ids.json`: the frozen id assignment (compact + per-cart); an
    unpinned stateful object takes the next free id;
  - `object_overrides.json`: curated name / flags / initial_room, each
    with the `_scanned` value it replaces. One whose scan value differs on
    another input is reported STALE and not applied.

  Pins were frozen from the committed defs. All four games then regenerate
  byte-identical from nothing, twice:

  | Game | Compact pins | Per-cart pins | Overrides |
  |---|---|---|---|
  | MI1 | 215 | 0 | 87 |
  | Loom | 144 | 0 | 3 |
  | Indy3 | 96 | 7 | 12 |
  | MI2 | 41 | 349 | 115 |

  MI2's `object_defs.json` is untracked, so its pins are what make its ids
  reproducible at all.
- [x] Names come from the object's own OC block (true names), not the
  ScummPacker dir suffix, which drops `'`, `@` and accents. Directories
  are walked in sorted order (rglob order was filesystem-dependent).
- [x] The English-keyword "openable" flag is gone. Nothing reads it:
  `obj_get_flags()` was dead-stripped 2026-07-04, and only the object
  table's `initial_room` is used. Dropped from 49 / 4 / 48 / 70 entries.
- [x] **Language variants:** MI1's scan uses the dialect reader. The legacy
  `descumm-n` desynced at byte offsets the translation moves, so the
  Italian scan differed and overflowed. Decision 2026-11-16: per-cart
  ids. Measured first: per-cart alone did not fit (cart-local needs
  77–104 per cart against 48–93 slots). Rule B did fit, so no per-cart and
  no RAM: `object_scan.compact: "owner"` gives a compact id only to
  objects that need more than one bit (an owner written, a containment
  parent, a `stateful_pin`). Every MI1 literal state is 0/1 (0 multi-state,
  0 variable-state among 328 stateful objects), so the 0/1-only ones keep
  their state in the object-state bitset. Results:
  - Ids unchanged (all pinned). An id-walked run pinned to consecutive ids
    in order (the mugs 373..377 → 24..28) is affine and stays compact.
  - `object_defs.json` byte-identical. 82 overrides (the reader finds 8
    pickups the old scan missed). Objects 256 / 311 keep their committed
    flags via overrides: 311, the navigator's head, IS picked up
    (SC_001 / SC_101) yet lacks `pickupable`, and 256 has it without a
    visible owner write. Worth a look.
  - **Italian input** (source patches off): ids identical, flags identical,
    names in Italian ("il pezzo di carne"), 29 English name overrides
    correctly STALE and not applied.
- [x] Hardcoded SCUMM64 ids: `dynamic_classes` now names the mugs by SCUMM id
  (`objects: [373..377]`). `scumm2mi64/util.py` resolves them through
  `object_defs.json` and asserts consecutive SCUMM64 ids, since the runtime
  indexes the array by `id - base`. It resolves to 24..28, and all 81 rooms'
  scripts re-converted unchanged. The "boot-inventory hardcodes" the
  generator's comments mentioned no longer exist in the data.

**Delivers:**

- `gen_object_defs_wholegame.py` becomes a pure function of the input plus
  `id_pins.json` (D6);
- the "openable" heuristic moves from English name keywords to script
  evidence (an `open`/`close` verb handler, or setState on the object), so it
  works for any language;
- the 41 hand `pickupable` flags and the other flag differences move to
  `object_overrides.json` in the recipe, or into `port_patches.json` when they
  fix converter scan gaps. Each entry carries a `_why`; where the scan should
  have found the flag, it records why it didn't (then fix `scumm_scan`);
- move the hardcoded SCUMM64 ids (`dynamic_classes.obj_base`, the boot-inventory
  hardcodes the generator header mentions) to SCUMM ids.

**Accepted when:**

- a fresh run with the pins file reproduces main's ids exactly. Alternatively
  the ids change once and `verify_repro` plus all replays pass;
- the generator gives identical output on two runs with no previous file
  present.

**Risk:** the compact-id runs and the ownership-walk exclusions (header
lines 60–110) are subtle. Keep the algorithm and remove only its dependence on
its previous output.

### M4: Separate decisions from derived files

**M4 progress (2026-11-16):**

- [x] Room display names → `room_names.json` (31; cosmetic, never in a
  cart). `convert_room.py --display-name`; the room recipe reads the file.
- [x] `regenerate_scripts.sh` 1,523 → 59 lines. Per-room converter
  arguments → `convert.json`; the post-conversion steps (9 heredocs, 2
  inline snippets, the shared `nop_vultures`) → `post_patches/*.py`, run by
  `tools/convert/regenerate_room_scripts.py`. All 81 `scripts.json` byte-identical.
  Next: turn the post patches that only edit original bytes into
  content-addressed `source_patches`, and sort the rest into port vs recipe.
- [x] Object 256 (strong branch) is not pickupable (decided 2026-11-16: used
  with the rope, never picked up). Its committed flag was the old scan's
  error, and the override that kept it is gone. As a non-portable object its
  handlers now bind room 18's scripts directly (room 18 scripts +4 B).
  Object 311 (navigator's head) keeps no `pickupable`: it changes hands by
  script ownership (`_why` recorded).
- [x] Room 85 (Melee map, fullscreen) walkboxes regenerated: the committed
  ones were clamped at y 143 by a converter older than fullscreen support
  (fullscreen rooms clamp at 199), cutting off the bottom of the map.
- [x] `source_patches` tagged (reviewed 2026-11-16). Each entry now
  carries `tag`: 19 port, 44 recipe item (23 `item` slugs, e.g.
  `room25-cannibals`, `part4-room59-lechuck`), 4 recipe editorial.
  - Port entries carry `retire_when`: costume sound commands (7), seeding
    VAR_FIXEDDISK = 1 as ScummVM does (2), looping SFX (2), and one each for
    off-screen x, redraw-under, Init elevation, actorFollowCamera, talk stop,
    the verb grid, and the room 53 parallax decor.
  - Decisions: room 42's static plant is editorial (another curator may
    animate it); room 53's decor is port (parallax on the C64 would need
    large engine changes); the fireworks mute under the love theme is
    editorial; the verb grid is port. Per-language verb wording is language
    curation (a language recipe), not port.
  - No converter output changed (all scripts and global scripts identical).
  - A vanilla build drops them: with `SCUMM64_VANILLA=1` (set by
    `verify_repro.py --vanilla`) `source_patches.py` applies only `port`
    entries. Vanilla cart 1 with those 19 PASSES the part-1 chain (673
    events). A first run stalled at event 378, an insult-fight dialogue in
    room 49, on the replayer's extra-encounter path; the identical cart
    passed on rerun. Moving the recipe entries into the reference recipe's
    own file waits for the recipe container (M6).
- [x] `game.json` "replay" (test configuration) → `tests/<game>/replay.json`
  for MI1 (6.9 KB) and Loom (2.2 KB). `replay_state.replay_facts()` reads it
  there, falling back to game.json for a game not yet moved; the loaded
  facts are identical.
- [x] `game.json` split: the port profile stays in `data/<game>/game.json`;
  curation and budget knobs move to `data/<game>/recipes/reference/game.json`,
  an overlay `GamePaths.manifest()` deep-merges over it (carts by `id`, rooms
  by `scumm_id`; an overlay item matching no cart or room is an error).
  `SCUMM64_RECIPES` names the stack (default `reference`); `SCUMM64_VANILLA=1`
  skips every overlay.
  - Moved for MI1 (45 keys with their notes): `sprite_shared_inks`,
    `ego.spr`, `room_color_bake`, `ui_font`, `gscript_prune` (top and per
    cart), and per cart `pool_exclude`, `scale_tier_bake`,
    `scale_tier_scales`, `gscript_cut`; per room `objimg_drop`, `cameo`.
    `planned_cart_split` (superseded since 2026-07-22) was deleted.
  - Stays in the port profile (decided 2026-11-16): `actor_palette`,
    `sprite_ink_pairs`, `sprite_talk_anims`, engine capabilities a recipe
    may use.
  - Also recipe (decided 2026-11-16): `drop_mask` (room 10 on cart 1, a
    7.2 KB budget cut) and `scale_compress` (room 78 on carts 1 and 3: true
    scale, to match the planted part-4 figures).
  - `curate.py` writes `ego.spr` to the top recipe's overlay. The Makefile
    depends on `$(GAME_MANIFEST)` (game.json plus the overlays) and reads
    `gscript_prune` through `manifest()`.
  - Caveat: switching `SCUMM64_VANILLA` in the same tree does not trigger a
    rebuild; vanilla builds run in their own tree (`verify_repro --vanilla`).
- [x] Post-conversion and global-script patches tagged (reviewed
  2026-11-16). `convert.json` post steps and the patches.json
  `global_script_*` entries carry `tag` and `retire_when`.
  - Everything is port except `room_034.py` and `room_035_ambience.py`
    (editorial: the wandering NPCs SC_047 and room 35's window toggler
    LS_209). `room_035.py` was split so its archway Walk-to fix stays port.
  - The second bird (`nop_vultures.py`, the SC_041 patch) is port by the
    room 53 rule: without it the island-map monkey gets no sprite slot.
  - `room_051.py` (the amount "478" written into an English message) is
    port; a language recipe needs its own until message variable embeds
    render.
  - With `SCUMM64_VANILLA=1`, `regenerate_room_scripts.py` skips the
    non-port steps. No global-script patch is non-port. Normal output is
    unchanged (every room and global script identical).
- [x] `actor_config.json` is derived (decided 2026-11-16: the pins approach).
  `gen_actor_config.py` produces it from the mined draft, then
  `actor_overrides.json` (curation; vanilla drops it), then
  `actor_pins.json` last (339 ops, applied in every build). It no longer
  reads its previous output (the `_manual` carry-forward is gone).
  - Every `_manual` field already reproduced from the overrides. The curated
    sprite-size tier sections (`scale_tiered_costumes`, `scale_tier_poses`
    and their comments) moved into `actor_overrides.json`; a regeneration
    used to delete them.
  - The pins freeze 146 unmarked differences between the miner and the
    hand-maintained file across 33 rooms: 119 actor fields, 20 actors the
    miner finds that the file lacks, 7 the other way, and 56 render-class
    entries. Each is an unmarked hand edit or an older miner result. Review
    room by room: delete a pin when the miner is right, or move it to the
    overrides when it is curation.
  - `curate.py`'s enable action writes the overrides only, retires any pin
    on the field it sets (curation beats a pin), and regenerates.
  - The regenerated file is JSON-equal to the committed one (key order
    differs).
- [x] `animation_catalog.json` has one writer: `gen_animation_catalog.
  write_catalog`, called by the emitter and by `curate.py`'s save, so either
  tool produces the same file from the same decisions (tested: byte
  identical). The file no longer stores `budget_bytes` (the last build's free
  pool: a report figure nothing in the build reads, and it made the catalog
  depend on the previous build), and the GUI's display fields (`rooms`,
  `who`) stay in memory. All three carts build byte-identical.
- [x] `actor_obj_map.json` split. The port file keeps the clickable-actor
  rows: Herman and the monkey addressed by actor number, person flags,
  room 28's presence-gated tableau, the room 85 pirates, and room 85's
  actor 12, a `Costume(0)` marker SCUMM never draws. The 19 `hidden` rows
  move to `recipes/reference/actor_obj_map.json`, each with `_item`:
  - items: the cannibals, the bride, the room 59 crash, the room 70 crew,
    the church ghost guard, the dock ghost, Stan's plunge, the room 37
    door gag;
  - `editorial`: rooms 10, 42 and 87.
  - `GamePaths.actor_obj_map()` merges them (per room, by `actor_id`; no
    recipe rows in vanilla) for `build_room`, `build_crt`,
    `synthetic_objs` and `curate.py`.
  - `curate.py`'s hide/unhide writes the recipe file, and refuses to
    unhide an actor the port file hides.
  - All three carts build byte-identical.
- [x] `patches.json` split: the 48 recipe source patches (44 items, 4
  editorial) move to `recipes/reference/source_patches.json`; the 19 port
  ones stay in `patches.json`. `source_patches.py` applies the port entries,
  then each active recipe's. Three scripts (SC_159, SC_134, room 83 LS_204)
  now get their port patches first: applying both orders to the original
  bytes gives the same result. Every room and global script regenerates
  identical.
- [x] Room 30 safe group (objects 403-407): the July walk-to band-aid
  (walk_x 173 → 150) is dropped (decided 2026-11-16). The carts
  had shipped the original 173 since September and sprite scaling has
  landed; the room recipe now reproduces the committed `objects.json`.

**Delivers:**

| Today | After |
|---|---|
| `actor_config.json` (draft + 104 `_manual`) | generated into `build/`; the 104 edits migrate into `actor_overrides.json`, checked by a regenerate-and-compare pass |
| `animation_catalog.json` written by the GUI | generated into `build/`; the GUI writes `animation_overrides.json` only |
| `game.json` mixed | port profile stays; `carts[]` budget knobs → recipe `carts.json` (D9); `room_color_bake` and `ego.spr` → recipe; `replay` → `tests/mi1-ega/replay.json`; `planned_cart_split` deleted (superseded) |
| `patches.json` mixed | `port_patches.json` (remaps, alloc, pins, engine-gap source patches, D8) + recipe `source_patches.json` (curation and editorial, tagged with `item`) |
| `regenerate_scripts.sh` per-room arguments | `convert.json` |
| 22 `PATCH_EOF` blocks | content-addressed post-conversion patches (same `find_hex`/`count` contract, applied to converted bytecode), split into port and recipe |
| `room.json` names | recipe `room_names.json` |
| room-32 LeChuck hotspot removal, room-30 `walk_x`, walkboxes 85/96 | `object_overrides.json` / `walkbox_overrides.json`, each with `_why` |
| synthetic `.objimg` records carried forward by the rebake | baked only from their source decision files; no carry-forward. Record 2825 (room 70) traced to its decision or dropped |
| stale views 79/81/82/96, stale cells in 13 rooms | regenerated (accepted as changes after a visual check), or kept as explicit external assets with a `_why` |

**Accepted when:** `verify_repro.py` reports **zero** residuals. Every byte
of the cart is explained by input + port profile + decisions.

### M5: Stop committing derived MI1 data (D1)

**Progress (2026-11-16):**

- [x] Per-cart outputs out of `data/`: `name_bank.bin` and `class_table.bin`
  are written to `build/<game>/<cart>/` (`GamePaths.cart_build_dir()`, cart
  from `$SCUMM64_CART`), and their committed copies leave git. All three carts
  build byte-identical.
- [x] Synthetic object ids are a decision: `synthetic_ids.json` (47 ids,
  1500-1547). `gen_actor_config.py` used to read them from its own previous
  output, so the first fresh rebuild renumbered them, and the build stopped
  at room 28's presence check (1526 vs 1500). It now reads the decision file
  and flags any id that reaches the output unrecorded. Regenerating with no
  previous `actor_config.json` reproduces the committed file.
- [x] Known residuals resolved (2026-11-16): the fresh rebuild from the
  original disks matched every derived file except a handful, adopted as
  the committed state:
  - room 70's orphan synthetic record 2825 (the build flagged it; nothing
    references it);
  - room 96's walkbox (the original's one box; the committed file had been
    emptied by hand on a fullscreen title card);
  - room 88's placeholder `room.json` and bundle;
  - empty (4-byte) sidecars for the seven object-less rooms.
  The stale views of rooms 79/81/82 and the 11 rooms' object images
  already came back equal, as did the limb manifest and the catalog.
  `known_residuals` is empty. A third run left one byte-level difference that
  file comparison calls equal: room 83's sidecar held records 1688-1695 out
  of id order, which changes packing (carts 1 and 3). The re-bake writes
  sorted records; the sorted file is adopted.
- [x] Derived MI1 data leaves git: 8,035 files (5,507 input, 838 derived,
  1,690 junk). They stay on disk, ignored by `data/mi1-ega/.gitignore`. The
  decision and no-generator files stay tracked.
- [x] **Accepted (2026-11-17):** a fresh clone with only the
  original disks (`make unpack UNPACK_ARGS='--src DIR'`, `make derived`,
  then `make CART=cart1|2|3`) builds all three carts byte-identical to the
  ones rebuilt from the last commit that still tracked the derived files. The
  clone had no junk files, so no build step reads one. Not done from the M5
  list: `midi/` is ignored, not archived elsewhere.
  - **Correction (2026-11-17):** that cart 3 was not the reference. It lacked
    its 60 orphan object scripts (a Makefile ordering bug, fixed in M6), and
    the expected cart it matched came from the same flawed rebuild. Re-run
    on a later commit: a fresh clone builds all three carts byte-identical to the
    true reference, cart 3 orphan scripts included.

**Delivers:**

- `git rm --cached` of `unpacked/`, `ir/`, the derived room files,
  `global_scripts/`, `orphan/`, `sid/sfx/*.sfxmini`, `name_bank.bin`,
  `class_table.bin`, `class_bit_map.json`, `prep_overlay.json`, and the
  harvested lists (`box_matrix_rooms`, `position_targets`, `walkbox_layouts`,
  `pseudorooms`, `scumm_scan` once M3 settles it);
- `.gitignore` entries for all of them;
- `midi/` experiments archived out of `data/`.

Per-cart outputs that `make` writes into `data/<game>/` (e.g.
`name_bank.bin`: the committed copy is whichever cart was built last) move to
`build/<game>/<cart>/`.

**Accepted when:** a fresh clone plus the original files builds the
reference cart identical to the last committed one.

### M6: The recipe container

**Progress (2026-11-17):**

- [x] The decision files moved into `recipes/reference/`: `bg_curation`,
  `actor_overrides`, `actor_animations`, `animation_overrides`,
  `limb_compositor`, `music_curation`, `music_downmix`, `sfx_overrides`,
  `room_names` and `ui_font.txt`, beside the M4 overlays.
  - `GamePaths.recipe_file()` resolves each from the stack (topmost recipe
    that has it; a never-existing path in vanilla, which every reader
    treats as "no decisions"). `recipe_write_path()` is where the GUIs
    write.
- [x] `recipe.json` (schema 1) and `items.json` (63 items). Every
  `actor_animations` entry carries an `item` slug (58 slugs).
- [x] `make RECIPES=… VANILLA=1 WITHOUT=…`, each defaulting to its `MI64_*`
  environment variable.
  - The stack string is part of the optional-inputs stamp, so switching
    stacks rebuilds what depends on it.
  - `make derived` records the stack in `data/<game>/.derived_stack`, and
    `make` refuses to build carts for another stack from it.
  - `WITHOUT` drops an item's source patches and hidden-actor rows, and
    hands readers a filtered `actor_animations.json` under
    `build/<game>/recipe_view/`. An unknown slug is an error.
- [x] `tools/lib/recipe.py`: `stack`, `items [slug]` (the files an item spans)
  and `check` (each recipe source patch, simulated in build order: 48
  apply on the EN input).
- [x] Fix to M4: the `ui_font` key is port profile again. Moving it into the
  recipe had switched vanilla to the fixed panel font. The file resolves
  through the stack: the recipe's hand-drawn font, else the font drafted
  from the game's charset into `build/<game>/ui_font.txt`
  (`GamePaths.ui_font_path()`).
- [x] Fix to the Makefile: `ORPHAN_BUNDLE` was defined after the room-table
  rule that lists it, so it expanded empty there. MI1 cart 3 (no global
  script pruning) never built its bundle in a fresh tree, and the M5
  fresh-clone cart 3 lacked its 60 orphan object scripts. The M5
  "expected" cart 3 came from the same flawed rebuild; it was not the
  reference.
- All three reference carts build byte-identical to the true reference.
- [x] `WITHOUT=room25-cannibals` (in a fresh clone):
  - `make derived` and cart 2 build with the item's 12 source patches, 24
    animation entries and 3 hidden-actor rows left out.
  - A plain `make` on that derived data is refused by the stack guard.
  - Replaying `part_3_getting_to_the_big_monkey` reaches room 25 on both
    carts: the reference shows the two planted cannibals; without the item,
    one cannibal is a hardware sprite and speaks its line.
  - Both carts diverge at event 28, the first cannibal dialogue: the
    recording no longer replays standalone from its anchor, with or without
    the item, and is not repeatable from it (one run stopped at event 17).
    It passed on 2026-11-12 inside the cart-2 chain.
- [x] `VANILLA=1` M1 test after M6: vanilla cart 1 rebuilt from the original
  disks, drawing the panel with the font drafted from the game's charset
  (the M4 split had made it the fixed font), passes the part-1 chain (703
  events, end state matches).
- **M6 accepted (2026-11-17).**

**Delivers:**

- `data/mi1-ega/recipes/reference/` holding every recipe file from M4, plus
  `recipe.json` and `items.json`;
- the resolver (`tools/lib/recipe.py`): loads the stack, checks `applies_to` and
  content keys, prints the per-entry outcome summary, and gives every
  converter a merged view through `game_paths.py` (one place, so the tools
  don't each learn layering);
- `make RECIPES=…` and `VANILLA=1`;
- `curate.py` / `music_curate.py` write into a chosen recipe directory;
- the `item` tag backfilled for the existing planted figures (the cannibals,
  the cart-3 part-4 set, room 64 dig, room 48 pulley, etc.).

**Accepted when:**

- `make` (reference) gives a cart byte-identical to M5;
- `VANILLA=1` passes the M1 test;
- disabling one item (`--without room25-cannibals`) builds and plays room 25
  in its vanilla form.

### M7: Importers, validators, exporters

**Progress (2026-11-17):**

- [x] `make export-slot SLOT=room/<id>/view | room/<id>/objimg | font/panel`
  (`tools/graphics/export_slot.py`; not `make export`, a make directive). It writes
  the value the build resolves now to `build/<game>/export/`. The object
  images come out as a contact sheet, export only.
- [x] `tools/graphics/import_view.py <room> <png>`: checks an edited view and installs
  it as `recipes/<top>/assets/rooms/<room dir>/view.png`, which
  `build_room.py` uses in place of the converter's (the bundle rule depends
  on it).
  - Checks: same size as the view it replaces, fat pixels (2 px) one
    colour, and at most 3 colours per 4x8 cell besides the room background
    (room.json `bgcolor`, else black). The colour checks map each pixel to
    the nearest of the 16 C64 colours.
  - A failing image is rejected with its cell list and, per cell, the
    nearest legal fix; `--fix OUT` writes that image.
  - The installed image keeps every pixel's own RGB: normalising to one C64
    palette made `png2prg` pick different colours for retropixels' RGB
    values.
  - Objects keep their own baked cells, so an edit under an object's
    rectangle is hidden while it shows.
- [x] **Accepted:**
  - exporting room 33's view and importing it unchanged builds cart 1
    byte-identical to the reference;
  - a 5-colour stripe over three cells is rejected, listing exactly those
    cells;
  - a legal edit (a black rectangle in the sky) shows in VICE in room 33 on
    the rebuilt cart.
- [x] `tools/checks/validate_recipe.py glyphs | verbs | sid | budget | all`, on the
  resolved build of the active stack:
  - `glyphs`: every character the game draws (room and global-script
    messages, object names; the engine's control bytes skipped) has a glyph
    in the panel font. MI1 EN: 4,709 texts, OK. The converter still folds
    accented letters to plain ones (`ls.py` `_parse_text`), which M8 has to
    make per-language.
  - `verbs`: the verb table SC_022 sets up (source patches applied),
    measured in the panel font from each label's 8-pixel cell. Every label
    must end before the next column in its row. OK on the reference; with
    the original x=100 it reports "Walk to" 2 fat pixels over column 3,
    the bug the x=112 port patch fixed.
  - `sid`: every authored PSID has a sidecar following the schema now
    written in `sid2stream.py` (frames, loop_frame, timer_rate, steal_voice,
    song, comment). `sid2stream` now honours the sidecar's `song` (it read
    only `--song`); no build step runs its command line.
  - `budget`: each built cart's leftover from its freemap. Packing itself
    fails on overflow.
- **M7 accepted (2026-11-17).**

**Delivers:**

- `make export SLOT=…` for views, object images and the font;
- `tools/graphics/import_view.py` (PNG → validated `view.png`, with a report of the
  cells that break the 4-colour rule and the nearest legal fix);
- PSID import (exists; formalise the sidecar schema);
- the glyph-coverage validator: every character used by the input's text
  must exist in the resolved font;
- the verb-panel layout validator: label width vs column x;
- budget validators run before packing, with per-recipe, per-cart reports.

**Accepted when:** a hand-edited exported `view.png` round-trips into a cart,
and a deliberately broken one is rejected with a cell list.

### M8: The Italian variant as the first proof

**Progress (2026-11-17):**

- [x] Input fingerprints:
  - `unpack_v4.py` matches the release against `game.json`
    `extract.inputs` (file md5s) and records `input_id` in
    `unpacked/unpack_report.json`.
  - An unknown release is an error unless `--input-id NEW` names it.
  - `GamePaths.input_id()` / `input()` read it back; a tree unpacked before
    M8 has no report and counts as the first input (`mi1-ega-en`).
  - The derived-data guard (`.derived_stack`, the Makefile's
    `RECIPE_STACK`) gains `INPUT=<id>` when the report names one.
- [x] `applies_to` on any source patch, port or recipe: on another input the
  entry is "not applicable" and skipped. `recipe.py check` now reports the
  port profile's entries too, and notes a recipe tried on an input outside
  its `applies_to`.
- [x] The worklist, the reference build tried on the Italian input
  (`recipe.py check`): 4 of 67 entries did not apply. Each English entry
  now says `applies_to: ["mi1-ega-en"]`, beside an Italian twin:

  | Entry | On IT | Resolution |
  |---|---|---|
  | port SC_057 (training machine clank + chore 19) | stale (the line before it is 5 bytes shorter) | same rewrite at $1360, port, `applies_to` IT |
  | port cannon nozzle OC (stopSound(30)) | not applicable (the pattern names the English object) | pattern by id (`0265_*`); the two bytes come from "Ehi! Il cannone non ha sparato!" -> "Ehi!  Il colpo non è partito!" (wording to confirm) |
  | port SC_022 verb grid (x=100 -> 112) | stale (Italian grid: x=0/30-36/78-88) | 4 entries put it on the English grid (x=48, x=112); see the verbs item below |
  | reference LS_203 (room48-chicken-pulley) | stale (whole file; only the last line differs) | same 5-byte insert at $DE, jump +5, size +5; reference recipe, `applies_to` IT |

  On IT: 70 apply, 4 not applicable, 0 stale. The reference recipe's
  `applies_to` is now both inputs.
- [x] Accented letters (generic engine/converter support, off for EN):
  - The panel/talk font may carry glyphs for CP437 0x80..0xA5
    (`gen_ui_font.py`).
  - `UI_FONT_EXT` (`game/ui_font_cfg.inc`) switches on `proptext.s`'s
    mapping for them; a font without them compiles exactly as before.
  - For an input whose `game.json` entry says `"charset": "cp437"`
    (`mi1-ega-it`), the converter keeps each accented letter the resolved
    font draws and folds the rest to plain letters
    (`game_config.cp437_text`): vanilla IT, whose drafted font has none,
    shows "citta", not "citt ".
  - The English input keeps its old folding ("Melee").
  - Object names (raw bytes from the OC blocks) fold the same way at the
    name bank and room name tables.
- [x] `recipes/it/`: `recipe.json` plus `ui_font_glyphs.txt`, the 8 accented
  letters the Italian text uses (é à ê è ì ò ù í).
  - A glyph *layer*: `GamePaths.ui_font_path()` merges it over the
    reference font into `build/<game>/recipe_view/ui_font.txt`, so the
    reference font is not copied.
  - The extension costs 34 glyph slots (306 B) in Bank 4.
- [x] `validate_recipe.py verbs` measures the last column against
  `game.json` `verb_grid_right` (MI1: the inventory arrows at fat pixel
  88), not the screen edge.
- [x] `replay_play.py` is input-aware for dialogue:
  - The Italian release numbers some rooms' messages differently (room 35
    +1, room 28 -1, the swordmaster's menus -2).
  - A live menu with the recorded slots and the recorded ids shifted by one
    constant is accepted as the recorded menu, and the recorded option
    position is chosen (`menu_renumbered`).
  - The insult fight's reordered menus still select by message id.
- [x] **Results:**
  - `make RECIPES="reference it"` on the Italian input builds all three
    carts; cart 1 has 1,096 B free.
  - `validate_recipe.py glyphs`: 4,719 texts, every drawn character has a
    glyph.
  - The part-1 chain passes on the Italian cart 1 (673 events, end state
    matches).
  - The dialogue menu draws "Sarà un regalo stupendo." with its accent.
  - English A/B (HEAD vs these changes, one clone, fresh derive): all three
    carts byte-identical.
- [x] **The verb wording (decided 2026-11-17)**, in `recipes/it/source_patches.json` (recipe editorial):
  - The labels in the second person singular: Apri, Chiudi, Premi, Tira,
    Vai, Prendi, Parla, Dai, Usa, Guarda, Accendi, Spegni. SC_022 is a
    whole-file replacement over the port grid move: names 38 bytes shorter,
    its two jumps re-targeted.
  - The widest column-3 label ("Accendi") now ends at fat px 82, before the
    arrows at 88; `validate_recipe.py verbs` passes.
  - The sentence line keeps the dropped particles: SC_012 gets two
    branches, verb 10 -> "{verb} verso {object}", verb 13 -> "{verb} con
    {object}" ("Vai verso il pirata"). The full 4-part template plus
    " verso" would exceed the converter's 15-byte label store; walk and
    talk never take a second object anyway.
  - The part-1 chain passes on that cart (715 events, end state matches).
- **M8 accepted (2026-11-17).**

**Delivers:**

- `inputs.mi1-ega-it` fingerprint;
- `recipes/it/`:
  - the accented glyphs added to the panel/talk font (CP437 code points from
    `903.LFL`);
  - verb panel columns re-laid for Italian label widths (replacing SC_022
    x=112 for this input);
  - Italian versions of the 4 broken patches, or explicit not-applicable
    entries with reasons;
- the reference recipe's per-entry outcome report on the IT input becomes a
  committed worklist.

**Accepted when:** `make RECIPES="reference it"` with the Italian input plays
Part 1 with correct accents and no verb overlap, and the replay passes once
the replay is input-aware (inputs of different text lengths shift timing).

### M9: Documentation

**Done (2026-11-17):**

- [x] `README.md` (new): what SCUMM64 is, no game data, quick start, vanilla and
  recipes, a documentation index.
- [x] `docs/getting_started.md` (new): prerequisites (what
  `check-prereqs` checks and how to install it), the known releases and
  their fingerprints, `make unpack` / `make derived` (about 75 min, most of
  it the object-image rebake) / `make` for the three carts, the disk
  hand-over between carts, `VANILLA=1` / `RECIPES=` / `WITHOUT=` and the
  stack guard, the Italian build, `recipe.py check` outcomes, making
  changes, troubleshooting.
- [x] `docs/recipes.md` (new): the format as the tools read it today: the
  three layers, the stack, the recipe directory and `recipe.json`, how each
  file combines across the stack, inputs and fingerprints, source patches
  and their outcomes, items, external assets, validators, making and
  sharing a recipe. Where the code is still short of §3 (content keys only
  on source patches; no `--allow-stale`, no `default_recipes`), it says so.
- [x] `docs/toolchain.md`: the three build stages and what each reads;
  `make unpack` / `unpack_v4.py` replace the ScummPacker sections (external
  tools table, source assets, extracted structure with the decoded images,
  charsets and `unpack_report.json`); `verify_repro` compares with the
  current tree, `--vanilla`.
- [x] The provenance audit that started this plan: a status block closing
  every item against M0-M5.
- [x] `CONTRIBUTING.md` "Key Locations": the `data/<game>/` layout by class
  (input, port profile, recipes, derived) and the stack settings.
- **M9 done; the plan is complete.**

- `README.md` / `docs/getting_started.md`: prerequisites, where to put the
  original files, `make unpack`, `make VANILLA=1`, `make`;
- `docs/recipes.md`: the format specification (manifest, slots, delta rules,
  content keys, outcomes, items, layering) and how to make a recipe without
  our tools;
- update `docs/toolchain.md` (determinism section, MI1 extraction),
  the provenance audit (close the items M0–M5 resolve) and
  CONTRIBUTING.md "Key Locations" (`data/<game>/` layout).

---

## 7. Appendix: every MI1 data file, classified

| Path | Today | Target | Milestone |
|---|---|---|---|
| `unpacked/**` (5,497 files) | committed extraction (ScummPacker + PPM/PNG of unknown origin) | derived, `build/` | M1, M5 |
| `ir/**` (1,711) | committed, no generator | retired, or on-demand derived | M2 |
| `rooms/*/scripts.json`, `objects.json`, `walkboxes.json`, `view.png`, `zplane.png`, `.mask.bin`, `.room`, `.wide`, `.bundle`, `.view.zx2`, `walkboxes_overlay.png` | committed derived, some hand edits | derived; hand edits → recipe overrides | M4, M5 |
| `rooms/*/room.json` | derived + 31 hand names | derived + `room_names.json` | M4 |
| `rooms/*/*.objimg` | derived, with carry-forward memory and stale cells | derived from decisions only | M4 |
| `global_scripts/*`, `orphan/*` | committed make output | derived | M5 |
| `name_bank.bin`, `class_table.bin`, `class_bit_map.json`, `prep_overlay.json` | committed derived (two say "GENERATED") | derived | M5 |
| `box_matrix_rooms.json`, `position_targets.json`, `walkbox_layouts.json`, `pseudorooms.json` | committed, harvested from IR/scripts | derived | M2, M5 |
| `scumm_scan.json` | treated as a decision in phase 2; is a scan | derived; hand additions → `object_overrides.json` | M3 |
| `object_defs.json` | generated with memory + hand flags | derived + `id_pins.json` (port) + `object_overrides.json` (recipe) | M3 |
| `actor_config.json` | draft + 104 `_manual` | derived | M4 |
| `actor_overrides.json` | decision (written alongside actor_config) | recipe | M4, M6 |
| `actor_animations.json`, `animation_overrides.json`, `limb_compositor.json`, `part1_anim_budget.csv` | decisions | recipe | M6 |
| `animation_catalog.json` | derived, rewritten by the GUI | derived | M4 |
| `limb_compositor/*` | derived (emit) | derived | M5 |
| `actor_obj_map.json` | port fixes + GUI curation rows | port part → `port_patches.json`; curation rows → recipe | M4 |
| `bg_curation.json` | decision (good pattern) | recipe | M6 |
| `music_curation.json`, `music_downmix.json` | decisions (good pattern) | recipe | M6 |
| `sid/tracks.json` | manifest, hand-made | default generated; recipe adds and changes | M1, M6 |
| `sid/authored/*.sid(+json)` | external asset (good pattern) | recipe asset, licence recorded | M6 |
| `sid/LF_*/SO_*.sid(+json)` | curator renders of the downmix | derived from `music_curation` or recipe asset (check which) | M4 |
| `sid/sfx/*.sfxmini`, `sfx_manifest.json` | committed derived (make never runs it) | derived | M1, M5 |
| `sid/sfx_overrides.json` | decision (good pattern) | recipe | M6 |
| `ui_font.txt` | hand-drawn asset | recipe asset; vanilla uses the `gen_ui_font.py` draft | M1, M6 |
| `midi/**` | experiments | out of `data/` | M5 |
| `music_previews/` (untracked) | derived | `build/` | M5 |
| `game.json` | port + recipe + test + history | port profile + `inputs` | M4 |
| `patches.json` | port + recipe | `port_patches.json` + recipe `source_patches.json` | M4 |
| `regenerate_scripts.sh` (1,522 lines), `regenerate_rooms.sh` | shell as config, 22 `PATCH_EOF` blocks | thin dispatcher + `convert.json` + content-addressed patches | M4 |

## 8. Things this plan deliberately does not do

- **No change to the engine.** Every milestone is pipeline and data.
  Engine-gap patches retire only as the engine grows features, tracked by
  `retire_when`.
- **No replacement of our GUIs.** They become recipe writers.
- **No promise that a recipe made for one input applies to another.** The
  promise is that the build *tells you* entry by entry.
- **No MI1 VGA or MI2 recipe work.** Their port profiles exist or will exist.
  This plan only makes sure the container fits them.
