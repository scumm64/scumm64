# Plan — Multi-Game Roadmap (MI1 → Loom)

**Status:** CARRIED OUT. Phases 0-4 are done: `data/<game>/`, `game.json`,
`make GAME=`, per-game converter config, generated limits (`game_limits.*`)
and the link-time UI personalities under `src/game/pers/`. Phase 5 became
`docs/plans/plan_loom_ega_v3.md`, which supersedes Phase 5 below and corrects
its input.cpp:446 and v3 var-map claims. Kept as the record of how the
repository became multi-game.
**Inputs:**
- An earlier Phase-1 plan (2026-06-08: namespace `data/`, parameterize the
  build), adopted verbatim as **Phase 1** of this roadmap, with the amendments
  listed in §Phase 1 below.
- An audit of the game knowledge in the converter (2026-07-16): its ranked
  debt list is the work items of **Phase 2**.

## Goal

Make the repository able to hold, convert, and build **more than one game**
through the same engine and toolchain, with Loom as the second target. This
roadmap covers the infrastructure (data layout, per-game configuration, cart
builder, converter, engine seams). It does **not** include the Loom conversion
itself (est. a couple of months of separate work) — Phase 5 only sketches what
that conversion will consume so the seams built in Phases 1–4 are the right
ones.

## Ground truth from the investigation (2026-07-17)

### Which Loom? — **DECIDED 2026-07-17: `loom-ega`**

The choice is **Loom EGA (v3old)**, accepting the container + dialect cost
for the period-correct 16-color/AdLib pairing with MI1 EGA. The analysis below
is kept as the record of the tradeoff; every "(if EGA)" branch in this doc is
now the active path. Decision + extraction facts recorded in
`data/loom-ega/game.json` (phase-0 draft).

**Phase 0 tooling verification (2026-07-17):**
- **Extraction: SOLVED, no custom unpacker needed.** `scummrp` (from the
  scummtr project, 0.6.0) natively supports `-g loom` (Loom EGA v3old
  OLD_BUNDLE). Verified against a Loom EGA install (78 LFLs): full export (2843 blocks), and a reimport round-trip differs only
  in ~12–14 unused header bytes per file (normalized to $FF) — export is
  faithful. Dump layout (`LFv3_NNNN/ROv3/{HDv3,IMv3,BXv3,ENv3,EXv3,LSv3_*,
  OCv3_*,OIv3_*}`…) differs from ScummPacker's MI1 layout, so Phase 5 needs a
  per-layout reader in the converter — but the block taxonomy maps 1:1 onto
  the v4 dmp set it already consumes.
- **MI1 bootstrap: two tiers, only one reproducible (investigated
  2026-07-17).** The earlier from-scratch success was the **2026-06-08
  reproducibility audit** (`regenerate_rooms.sh` + `verify_room_repro.py`): it
  proved **`data/unpacked/` → cart** regenerates cleanly. The rung below —
  **LEC → `data/unpacked/` (ScummPacker)** — was documented in that audit but
  NOT re-run then, and has never been re-run: nothing in the repo invokes the
  `tools/unpack/scummpacker` wrapper (provenance documentation only), ScummPacker
  is Python-2-only code, and per the audit's own caveat even a clean re-run
  would not reproduce the 30 derived `RO/zplane.png` files the converter
  prefers. Wrapper comment updated with this status; carry it into
  `data/mi1-ega/game.json` in Phase 1. ScummPacker has **no Loom EGA
  profile** (its v3 dispatchers cover the OLD256 family only).
- **Convergence option:** `scummrp` also has a `monkey` profile (MI1 EGA
  floppy). Long-term the project could standardize on scummrp for all
  extraction; not worth churning `data/unpacked/` for now.

#### The variant analysis (pre-decision record)

ScummVM's class hierarchy is inverted (higher versions are the base class):
`ScummEngine_v5 ← v4 ← v3 ← v3old`. The Loom variants land differently:

| Variant | SCUMM ver | ScummVM class | Container |
|---|---|---|---|
| **Loom EGA (DOS)** | **3** | `ScummEngine_v3old` | `NN.LFL` per-room files, **4-byte headers**, `GF_OLD_BUNDLE`, custom index (`resource_v3.cpp`) |
| Loom FM-Towns / PC-Engine | 3 | `ScummEngine_v3` | old256; irrelevant here |
| **Loom CD/VGA (DOS)** | **4** | `ScummEngine_v4` — *same class as MI1 EGA* | `%03d.LFL` rooms + `9xx.LFL` globals, 6-byte `GF_SMALL_HEADER` — the format the converter already parses |

Contrary to first intuition, **Loom EGA is the *farthest* variant from MI1
EGA**, not the closest — "EGA" matches the aesthetic, but the engine dialect is
v3:

- **Opcode delta is small**: v3 = v4 table + 3 opcodes (`0x30/0xb0`
  o3_setBoxFlags, `0x3b/0xbb` o3_waitForActor — a NOP in Loom, `0x4c`
  o3_waitForSentence; ScummVM `script_v3.cpp:29-69`). v4 *disables* those
  slots. Decode-wise the gap is trivial.
- **Container delta is the real cost**: 4-byte headers, `GF_OLD_BUNDLE`,
  `%02d.LFL` room files, custom `readIndexFile` — a whole new extraction path
  (ScummPacker's MI1EGA profile doesn't cover it; tool support must be
  verified for whichever variant is chosen).
- **VAR-map delta**: v3 *lacks* engine vars that v4 has and SCUMM64 seeds/uses:
  VAR_CURSORSTATE(52), VAR_USERPUT(53), VAR_SCROLL_SCRIPT(27),
  VAR_DEBUGMODE(39), VAR_MAINMENU_KEY(50), VAR_FIXEDDISK(51),
  VAR_V5_TALK_STRING_Y(54), VAR_NOSUBTITLES(60) (ScummVM `vars.cpp:88-95`).
  Drafts storage base also moves (Var[50] in v3 vs Var[100] in v4,
  `gfx_gui.cpp:1893-1901`).
- **Music delta**: same `player_ad` family, but Loom shifts the AdLib event
  timer `>>= 2` instead of `>>= 1` (`player_ad.cpp:532`) and v3 Loom uses a
  different ticks→tempo formula (`sound.cpp:1704-1714`).

**Recommendation (superseded by the decision above):** target **Loom CD/VGA
(v4)** — same opcode table, same
container, VAR map is a strict superset of MI1's; the VM and extraction
pipeline need essentially zero new work, so effort concentrates on the genuine
new thing (the distaff UI). Loom EGA remains possible if the 16-color look is
the north star, at the price of a new extraction path + the v3 var/bit-var
remapping. **Either way, Phases 1–4 below are identical** — the roadmap is
variant-independent; only Phase 5's extraction/dialect line items change.

Note: Loom CD/VGA graphics are 256-color VGA — the art pipeline (retropixels
etc.) will face a harder quantization job than EGA→C64. That's conversion-time
tooling, not engine work, but it belongs in the Phase-0 decision alongside the
container question. (Loom EGA: easy art, hard container+dialect. Loom CD: easy
container+dialect, harder art.)

### Where the game knowledge lived (2026-07-17)

1. **`src/build_crt.py` `ROOM_DEFS` (~lines 230–323)** — the single largest
   hardcoded artifact: the entire cart layout manifest (44 rooms × scumm_id /
   bank / wide-vs-single / name / mask_bpr / flags) inline in Python. Plus
   `GSCRIPT_FIRST_BANK = 34` (defined twice), output name `scumm64game.crt`,
   cart header string, `dobj.xml` default path.
2. **`tools/build/regenerate_scripts.sh`** — 101 per-room recipe functions pinning
   `data/unpacked/DISKxx/LE/LF_NNN` paths, plus the per-room `PATCH_EOF`
   byte-patch blocks (sanctioned home for per-room MI1 hacks).
   `tools/build/regenerate_rooms.sh` similarly (incl. `MASKLESS_ROOMS`).
3. **`tools/mi1_patches.json`** — the already-working per-game config
   prototype (class pins, global-script replacement bodies, NOP patches, with
   a `"when": "skip_intro"` conditional). Lives in `tools/`, i.e. the wrong
   layer — it is game data.
4. **`tools/convert/scumm2mi64/*` converter tables** — ranked in the converter
   audit: pieces-of-eight inline synthesis
   (obj 497/verb 250, `oc.py:849`, `ls.py:~2219`), corroding-mug dynamic
   classes (`util.py:921-1019`), `_global_remap` / `_INDEXED_ARRAY_MAP`
   (`util.py`), `_GAME_MAX_BIT=562`/`_EXTRA_GAPS` (`class_alloc.py`),
   `DEDICATED` SC_002/SC_064 (`high_local_pool.py`),
   `SAFE_PUZZLE_SLOTS`/`BASELINE_REMAP_COLLISIONS` (`global_registry.py`),
   insult scroll verbs 109/110 (`ls.py`), dialogue bridge (`ls.py:~1484` —
   audit says "revisit only if a second game is ported": that trigger is now).
5. **`data/` is 100 % MI1** — nothing game-independent lives there (fonts and
   engine stubs are in `src/`). `data/unpacked/` (84 MB) is the committed
   source of truth; the original `.LEC`/`.LFL` → `unpacked/` ScummPacker step
   is an uncaptured manual bootstrap.
6. **Engine (`src/`)** — CONTRIBUTING.md's "no open coupling debt" holds for the
   narrow sense (no script-entry-PC/bytecode-offset hacks), but the audit
   found real items the rule would flag (see Phase 3) and the whole UI layer
   is one hardwired MI1 personality (see Phase 4).

## Phase 0 — Decisions & groundwork (small) — **DONE 2026-07-17**

1. ~~Pick the Loom variant~~ — **`loom-ega`** (see decision block above).
2. ~~Verify extraction tooling~~ — **scummrp verified** on a Loom EGA
   install (export + round-trip; details above and in
   `data/loom-ega/game.json`). No custom unpacker needed.
3. ~~Capture the extraction bootstrap~~ — MI1 invocation was already recorded
   by the reproducibility audit; the `tools/unpack/scummpacker` wrapper
   (documentation-only, never invoked by the build) now carries the full
   two-tier reproducibility status (see decision block above); Loom
   invocation recorded in `data/loom-ega/game.json` `extract`.
4. ~~Start from a quiet tree~~ — Phase 1 is a giant `git mv`, so pending
   working-tree changes had to land first (done before Phase 1).

## Phase 1 — Namespace data + parameterize the build (adopt existing plan)

Execute the Phase-1 plan (as amended 2026-07-17): flat
`data/<game-id>/` layout (`git mv`), `data/<game-id>/game.json` manifest,
`tools/lib/game_paths.py` resolver, `--game`/`SCUMM64_GAME` on every tool,
`make GAME=mi1-ega CART=cart1`, externalized `ROOM_DEFS` → `game.json`, output
`build/<game-id>/<cart>.crt`. Game ids are **variant-explicit** (decided
2026-07-17): `mi1-ega`, `loom-cd`, `loom-ega` — one id serves as directory
name, `make GAME=` value, and `game.json` id. No `data/games/` nesting level:
nothing non-game lives in `data/`, and `game_paths.py` makes a future relayout
cheap (reserve `data/_shared/` if shared data ever appears).
**Acceptance gate: byte-identical MI1 cart** (worktree byte-compare +
`verify_room_repro.py`).

Amendments (the world moved since 2026-06-08):

- **`tools/mi1_patches.json` → `data/mi1-ega/patches.json`.** It didn't
  exist when Phase 1 was written; it is game data and moves under the game
  namespace. `build_global_scripts.py --patches` and
  `scumm2mi64.class_alloc.load_pins()` resolve it via `GamePaths`.
- Additional per-game data files to migrate that Phase 1's inventory predates
  or omits: `data/sid/` incl. `tracks.json` (its comment already says "Sound
  ids are GAME data"), `data/actor_config.json` + `actor_overrides.json`,
  `data/animation_catalog.json` + `animation_overrides.json`,
  `data/pseudorooms.json`, `data/class_bit_map.json`.
- `game.json` gains fields Phase 1 didn't anticipate, all consumed later:
  `scumm_version`, `graphics`, `extract.profile`, `x_scale`, and (Phase 2+)
  a `patches` pointer and a `vars`/`limits` block.
- The generator tools (`gen_actor_config.py`, `gen_actor_patches.py`,
  `gen_object_patches.py`, `gen_animation_catalog.py`) and the analysis tools
  that default to `data/unpacked` get `GamePaths` treatment too — low priority,
  but grep-listed in the phase-1 residual-`data/`-literal sweep.

Effort: ~1 focused week including the byte-identical verification loop.
This is the low-hanging fruit, and it is genuinely low —
no engine changes, mechanical path surgery with a hard equality gate.

## Phase 2 — Converter: all game knowledge becomes per-game config

Goal: `tools/convert/scumm2mi64/` contains **dialect** knowledge only (v4/v5 semantics,
MI64 opcode numbering); every MI1 fact moves to `data/mi1-ega/patches.json`
(schema grows) or `game.json`. Follows the audit's ranking:

1. **Pieces-of-eight inline synthesis** (`oc.py:849`, `ls.py:~2219`) — the
   audit's "next-best cleanup". Needs a config-driven *template* mechanism
   (matcher: obj+verb → emitted bytecode template with var substitution),
   since it grows scripts and isn't NOP-patchable. This template mechanism is
   the general tool the remaining inlines then reuse.
2. **Corroding-mug dynamic classes** (`util.py:921-1019`) — mechanism stays,
   constants (objects 24–28, classes 12/18, RAM base) → config.
3. **Table exodus**: `_global_remap`, `_INDEXED_ARRAY_MAP` (base 309),
   `_GAME_MAX_BIT`/`_EXTRA_GAPS`, `DEDICATED` (SC_002/SC_064),
   `SAFE_PUZZLE_SLOTS`/`BASELINE_REMAP_COLLISIONS`, insult verbs 109/110 —
   each becomes a keyed section of the per-game config, converter hard-fails
   if a section is missing for the active game (same pattern `load_pins()`
   already established).
4. **`regenerate_scripts.sh` / `regenerate_rooms.sh` per game** — move under
   `data/mi1-ega/` (or `case $GAME` dispatch, per Phase 1 Step 5). The
   PATCH_EOF byte-patch blocks stay the sanctioned per-room hack mechanism,
   now namespaced.
5. **Dialect switch scaffolding**: converter reads `scumm_version` from
   `game.json`. For a second **v4** game this is a no-op; for v3 it selects
   the 3-opcode table delta and the v3 var/bit-var mapping. Structure the
   opcode table as "v5 base + v4 overrides (+ v3 overrides)" mirroring
   ScummVM, so the delta is declarative.
6. **VAR-map normalization (design decision to make here):** the engine
   should keep **one canonical var numbering** (the current v4 one). For a
   v3 game the *converter* remaps engine-known var ids into canonical slots
   (it already remaps globals wholesale via `_global_remap`, so the machinery
   exists). This keeps Phase 3's engine var table single-valued instead of
   per-game.
7. **Dialogue bridge** (`ls.py:~1484`) — do NOT move it (audit item 5), but
   parameterize its constants (dialogue script id 32, choice base 120,
   Var[193/228/100/229]) so Loom, which has no dialogue-choice UI of this
   shape, can disable it per game.

Acceptance gate: full MI1 regen + build in a worktree, byte-identical
`scripts.json` for all rooms and byte-identical cart (diff every room: a
regen sweep can change rooms nobody meant to touch).

Effort: ~1–2 weeks. Independent of Phase 1 in content but should land after
it so the config files are born in their namespaced home.

## Phase 3 — Engine: retire the remaining rule violations + per-game seed data

Items the audit found that contradict CONTRIBUTING.md's "no current open debt"
(each is small; together they restore the rule before Loom stresses it):

1. **`ROOM_MELEE = 85`** — ✅ DONE 2026-07-19. The whole spawn-fallback
   table (7 rooms incl. Melee overview) moved to `game.json`
   `"spawn_fallbacks"`, emitted as the `GAME_SPAWN_TABLE` ca65 macro in
   the generated `game_limits.inc`; `game_change_room.s` keeps only the
   (0,0)-fallback scan mechanism. Dead game-specific defines in `game.c`
   (ROOM_STANS/ALLEY/ARCHWAY/VILLAGE/KITCHEN/BAR/CU_BAR_1-3/VILLAGE_ST/
   FIRSTPART/MELEE, ACTOR_COOK) deleted. Gate: cart byte-identical.
   **NEW ITEM FOUND**: `ROOM_LOOKOUT = 38` is a *live* special case in
   TWO places — the UI draw/clear decision in `game_change_room.s`
   (`cmp #ROOM_LOOKOUT` → force `ui_clear_area`) and the first-room-init
   UI clear in `game.c` (`current_room == ROOM_LOOKOUT ||
   vm_cutscene_active`). Proper fix is SCUMM cursor/userput soft-state
   driving UI visibility instead of a room id — behavioral change, needs
   intro-timing verification in VICE; both sites carry debt markers.
2. **Melee-bridge special case** — ✅ STALE, verified 2026-07-19: no code
   hardcodes remain. An earlier change already replaced them
   with generic mechanisms (OP_WALKSPEED opcode, frontier-biased
   snap-to-reachable, locked-box adjacency "arrived" test). Every
   `869` / "box 33" occurrence in `game.c` and `gfx/walkbox_asm.s` is a
   comment citing the bridge as the motivating example of the generic
   mechanism — allowed under the rule. Nothing to do.
3. **"N pieces of eight" formatter reading Global[194]** — ✅ DONE
   2026-07-19. `format_pieces_name` (hardcoded suffix string + Global[194]
   + obj-id-31 short-circuit) replaced by generic
   `name_expand_escapes(src)` (verb_dispatch.s): the text pipeline's
   `0x01 <var_idx>` escape, already used in messages, now also works in
   object names — expanded to the var's decimal value at the
   `obj_get_name` choke point so sentence line / inventory / bmptext all
   see the final string. The game fact moved to patches.json
   `"name_var_escapes"` (SCUMM obj 497 → var 194): build_name_bank.py
   rewrites the original `'#####'` placeholder run in the name to the
   escape. Bonus fidelity: script `setObjectName` overrides on the money
   object are no longer ignored (old code short-circuited before the
   override check); the game's own "1 piece of eight" singular now wins
   when set. Behavior notes: money==0 now renders "0 pieces of eight"
   instead of a NULL name (old NULL-if-zero special case dropped; normal
   flows never show the name at 0). Gate: VICE — inventory renders
   "478 pieces of…" from the escaped name-bank string.
   **SEPARATE PRE-EXISTING DEFECT FOUND (not fixed)**: the look-at
   message "I have (FF04 Var194) pieces of eight." prints **0** — message
   var-substitution captures the shared `VM_GLOBAL_VAL` register at
   PRINT time (vm_rom.c PRINT/PRINTEGO) instead of reading the escape's
   var id; any push/compare between the LDG and the PRINT clobbers the
   captured value. Proper fix is substitution-time `Global[var_idx]`
   reads (as ScummVM does), but that changes every substituted message
   (insult-fight counters etc.) and needs its own verification pass.
4. **VM insult-fight assumptions** — ✅ DONE 2026-07-19 (turned out
   mostly stale + one real converter hardcode). The engine had NO
   slot-24 code left (OP_LOADSTR_LIT ignores the slot id — single
   shared STRING_LOAD_BUF, last-load-wins); the `vm_fetch.s` "slot 24"
   header comment was stale and is rewritten. `vm_tick_phase1.s:553` is
   a comment explaining a u16 push — no hardcode. The REAL game fact was
   in the converter: ls.py dropped set/getStringChar for any slot != 29
   (literal) — now reads patches.json `"string_slots".byte_array_slot`.
   Learned in the process (hard-fail experiment): MI1 loadStrings MANY
   slots (1-5, 28, 24…) through the shared buffer — safe because
   scripts consume immediately after load; ls.py now prints the
   distinct-slot set at conversion so a game that breaks the pattern is
   noticed. Gate: rebuilt global_scripts.bin byte-identical; engine
   binaries unchanged (comment-only edits).
5. **Boot-var seeding** — ✅ DONE 2026-07-18. The `main()` seed stores
   (VAR_EGO, machine speed, soundcard, cutscene hook scripts 18/19, key
   codes, cursor/userput 52/53, class-bit pin Global[176], starting money
   Global[194]=478) moved to `game.json` `"boot_vars"`;
   `tools/build/gen_game_limits.py` emits them as the `GAME_BOOT_VAR_SEED`
   statement macro in the generated `game_limits.h`. Emitted as direct
   stores, not a table+loop — cc65's loop codegen overflowed MAIN by 1
   byte; the statement form is a net ~5 B *smaller* than the old inline
   block (skips zero hi-byte stores, relying on the seed running right
   after `vm_init` clears the globals — documented in the macro and at the
   use site). Gate: VICE `-initbreak` at `_ui_init` (first call after the
   seed), all 12 vars dumped and verified, then full boot to the intro.
   Still open from this item: the scattered *live* var ids inventoried in
   the audit (Var[2,4,5,22,23,32,101,108-111,113,134-139,180,181,205]) —
   most stay canonical under the Phase-2 normalization decision, but they
   should be named equates from one generated table, not magic numbers at
   fifty sites.
6. **MI1-sized limits → generated per-game constants**: `MAX_OBJECTS=58` /
   `OBJ_STATE_CORE=40` / `OBJ_EXT_STATE_SLOTS=47` (sized to MI1's bar; the
   hand-synced equates across four asm files are already a landmine),
   `MAX_INVENTORY=20`, `PACKED_BIT_BASE` (Var[140] bit-pack window),
   `MAX_BMP_ACTORS=4`. One generated `game_limits.inc/.h` from `game.json`,
   consumed by C and asm, replaces the hand-sync. (RAM layout consequences —
   e.g. a game needing a bigger obj_state — are re-run through
   `check_mem_collisions.py` per the standing rule.)

Acceptance gate per item: byte-identical cart where the change is pure
plumbing; VICE boot + targeted scenario otherwise (bridge crossing, shop
purchase for Global[194], insult fight for slot 24).

Effort: ~1–2 weeks, parallelizable with Phase 2. MAIN RAM budget is the
constraint to watch (~173 B free): prefer build-time generation (zero runtime
cost) over any runtime indirection.

## Phase 4 — UI personality seam (the Loom-critical one)

> **Design (2026-07-19, implemented as `src/game/pers/<id>/`)** — link-time
> personality modules under `src/game/pers/<id>/`, symbol contract, selection
> via generated `game_limits.mk`, measured byte budget (≈+20 B worst case
> against 86 B free), migration steps with gates. Also folds in the proper
> fix for the ROOM_LOOKOUT UI-clear debt (cursor/userput visibility policy).

Loom has **no verbs, no sentence line, no inventory** — its interface is the
distaff (clickable note strip) + drafts. ScummVM confirms the verb subsystem
is simply unused for Loom (`input.cpp:446` excludes Loom from verb dispatch;
drafts live in plain SCUMM globals, `gfx_gui.cpp:1889-1932`). SCUMM64's entire
UI (`src/game/ui.c`, 747 lines + `ui_handle_click.s`) is one hardwired MI1
personality: hardcoded `verb_names[]` English labels, `verb_grid[12]` 4×3
layout, sentence-line connectives (" with"/" to" keyed on verb id), inventory
window mirrored into Var[134..139], click protocol codes 101–108, SC_022
char-col thresholds baked into asm.

Design principle: **selection at build time, not runtime.** Each cart is one
game, so the "vtable" is the Makefile — `GAME=` selects which UI module links
in. Zero RAM/dispatch cost, which matters at 173 B free.

1. **Define the UI module contract** — the functions `game.c` and the input
   path call: `ui_init / ui_draw / ui_handle_click / ui_update_sentence(→ or
   personality-specific per-tick hook) / ui_commit`. Document which SCUMM
   globals each side owns (the click→script protocol stays "engine stages
   Var[…] + runs VAR_VERB_SCRIPT", which is how real SCUMM works and is
   already game-parameterizable data).
2. **Split `ui.c` → `ui_common.c` + `ui_verbs.c`** (MI1 personality), with
   the dialogue-choice renderer staying common (it is already the most
   engine-agnostic subsystem — opcode-driven; just parameterize
   `MAX_DIALOGUE_CHOICES`/rows). Makefile picks
   `ui_$(UI_PERSONALITY).c` from `game.json`.
3. **Externalize MI1 verb data even within `ui_verbs.c`**: verb labels should
   come from game data (the `ui.c:256` comment already concedes they belong
   to SC_022's messages — either implement the message lookup or emit the
   label table from the converter into the name bank), grid geometry +
   click-code protocol from the generated per-game header.
4. **`ui_distaff.c` is Phase 5 work** — Phase 4 only proves the seam by
   rebuilding MI1 through it (byte-identical or behavior-identical gate) and
   compiling a stub second personality (empty panel) to demonstrate the
   link-time switch.

Additional personality knobs surfaced by the ScummVM survey, to be carried in
`game.json` for Phase 5: cursor built from charset glyphs (Loom-only,
`cursor.cpp:751-808`), keyboard note input (8 keys → notes), no right-click
verb shortcut, drafts stored at a per-variant var base, AdLib timer shift
(`>>2`), Loom-CD save-name string slot.

Effort: ~1–2 weeks for the seam + MI1 re-verification (not counting the
actual distaff implementation).

## Phase 5 — Loom conversion proper (out of scope; what it will consume)

For sizing only — each item lands on a seam built above:

- Extraction: `scummrp -g loom` (verified Phase 0) →
  `data/loom-ega/unpacked/` (Phase 1 layout; scummrp dump → per-layout
  reader in the converter).
- `data/loom-ega/game.json` + `patches.json` — cart layout, boot vars,
  limits, dialect (Phases 1–3 schemas).
- Converter dialect: zero new opcodes for CD; 3-opcode + var-map delta for
  EGA (Phase 2 scaffolding).
- `ui_distaff.c` — distaff strip, draft feedback, Ctrl-D drafts view
  (Phase 4 contract). Drafts state is plain SCUMM globals → save/load and
  persistence come for free.
- Art pipeline: VGA→C64 quantization (CD) or EGA path reuse (EGA).
- Audio: player timing quirks (`>>2`, v3 tempo formula), Overture handling.
- Per-room curation, walkboxes, masks, animation budget — the long tail that
  makes this "a couple of months".

## Sequencing & effort summary

| Phase | What | Est. | Gate |
|---|---|---|---|
| 0 | ~~Variant decision, extraction tooling check, capture bootstrap~~ **DONE 2026-07-17** (`loom-ega`) | days | ✅ `data/loom-ega/game.json` draft |
| 1 | ~~flat `data/<game-id>/` + `game.json` + `game_paths.py` + `make GAME=`~~ **DONE 2026-07-17** (gate passed modulo image-conversion nondeterminism in .view.zx2) | ~1 wk | ✅ A/B worktree cart compare |
| 2 | ~~Converter knowledge → per-game config; dialect scaffolding~~ **DONE 2026-07-18** (sweep byte-identical; dialect gate refuses v3 until Phase 5) | 1–2 wk | ✅ regen sweep md5 gate |
| 3 | ~~Engine rule violations + generated per-game seed/limits tables~~ **DONE** (generated `game_limits.*`) | 1–2 wk | ✅ byte-identical or scenario-verified |
| 4 | ~~UI personality seam (build-time selection), MI1 re-verified~~ **DONE** (link-time personalities in `src/game/pers/`) | 1–2 wk | ✅ MI1 behavior-identical + stub personality links |
| 5 | Loom conversion (separate effort) → became `docs/plans/plan_loom_ega_v3.md` | ~2 mo | — |

Phases 2 and 3 can interleave; 4 depends on 3's generated-header machinery.
Total infrastructure runway: ~4–6 focused weeks before Loom-proper starts.

## Risks

- **Byte drift during the mechanical phases** — every phase keeps the
  byte-identical MI1 gate; do migrations in a worktree; `git mv` on a quiet
  tree only.
- **Regen sweep collateral**: a regen sweep can change rooms nobody meant to
  touch, so Phase 2's regen gate must diff *every* room, not spot-check.
- **MAIN RAM budget**: all per-game variability resolves at build time
  (generated headers/equates, link-time module selection); any proposal that
  adds runtime dispatch needs a byte budget first.
- **Hand-synced asm equates** (obj-state sizes across four `.s` files) — the
  generated-header step in Phase 3 removes the landmine but the transition
  itself must be checked with `check_mem_collisions.py` + full build.
- ~~**Extraction-tool gap for Loom EGA**~~ — RESOLVED Phase 0: `scummrp -g
  loom` handles the OLD_BUNDLE container natively (verified on a Loom EGA
  install). Residual risk is only the converter-side reader for scummrp's dump
  layout (Phase 5).
- **High-globals overlap**: globals
  storage physically ends at Var[255] ($CC20+512); MI1's Var[256..337]
  handling overlaps MSG_BUFFER. Any second game's global-space audit must
  re-derive this window rather than inherit MI1's carve-outs.
