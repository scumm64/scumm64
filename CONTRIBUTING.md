# Contributing to SCUMM64

This is the project's working guide: how the code is laid out, how to build
and test it, and the rules that keep the engine general. Read
[Engine vs game separation](#engine-vs-game-separation) before changing
anything under `src/`.

## Project overview

SCUMM64 is **a custom C64 VM whose semantic model tracks the v3–v5 SCUMM
script dialects** (ScummVM's `script_v5.cpp` family: v4 inherits v5's opcode
table and overrides ~10 opcodes; v3 adds its own container format and
quirks). Per-game differences are data — `dialect.*` / `limits.*` in each
`data/<game>/game.json` — not engine branches. Anything game-specific
belongs in data, not in the engine.

The project began as "MI1 on a C64" under the name MI64, which survives in
internal names: the `scumm2mi64` converter, `mi64_*` identifiers, the
"MI64 bytecode" format, the `MI64` room-bundle and save magic and the
`MI64.SAV<n>` save files.

SCUMM64's VM is not a literal v5 interpreter: it renumbers several opcodes
(e.g. `OP_CLASSOFIS=0x70`, where real v5 uses `0x1D` for `ifClassOfIs` and
`0x70` for `lights`) and uses wider operand widths in places (e.g. a 2-byte
object id for SETSTATE). The converter translates source bytecode into MI64
bytecode.

The supported games and how far each one plays are in the
[README](README.md#status) Status table. Core systems
(display, scrolling, room loader, VM, scheduler, walkbox/pathfinding,
costumes and planted animations, dialogue UI, verb/icon inventory, SID
music, multi-cart seams with auto-save, save/load) are shared across the
games. The limits now are mostly MAIN/Bank 17 space and per-pass VM cost;
accepted divergences are in [docs/known_limitations.md](docs/known_limitations.md).

**Platform**: Commodore 64 (PAL or NTSC) with an EasyFlash cartridge.

## Documentation

[docs/README.md](docs/README.md) indexes every document, including the open
plans in `docs/plans/`. Check [docs/known_limitations.md](docs/known_limitations.md)
before chasing a "bug": it lists the divergences from SCUMM that are
understood and deliberately not fixed yet.

## Building and testing

```bash
# From src/; GAME defaults to mi1-ega
make GAME=mi1-ega
# -> build/mi1-ega/cart1.crt  (+ src/scumm64game.crt, a link to the last cart built)
# Multi-cart games: pick the cart with CART=<id> (ids in game.json "carts");
# without CART=, make builds the game's default cart (game.json "default_cart",
# else the first cart) and names the file after it.
```

The tools find VICE through `$VICE` (else `x64sc` on `PATH`) and `c1541`
through `$C1541`, and open it on `$DISPLAY` (else `$SCUMM64_DISPLAY`, for a
session without a display of its own such as an Xvfb). VICE 3.10 is the tested version; 3.3 boots carts into the
pause menu. A typical launch:

```bash
$VICE +easyflashcrtwrite -drive8type 0 +drive8truedrive /path/to/cart.crt
```

For save/load and cart-change testing, attach a disk through VICE's KERNAL
trap device (see `docs/archive/plan_save_load_and_cart_handoff.md`, "Test
harness"):

```bash
    -trapdevice8 -drive8type 1541 +drive8truedrive -8 saves.d64
```

The unit tests run with `cd tools && python3 -m pytest tests`; some of them
read the last built cart. Whole-game replays are described in
[docs/debugging.md](docs/debugging.md).

## Key locations

- **Source**: `src/`
  - `game/` - game logic (game.c, objects, dialogue, ui); `game/pers/<personality>/` holds each UI personality (`mi1`, `mi2`, `loom`, `indy3`, `indy4`)
  - `gfx/` - graphics (actors, text, scroll, masks, walkbox)
  - `vm/` - SCUMM VM interpreter
  - `rom/` - ROM call infrastructure
  - `util/` - utilities (decompression, startup, types)
- **Tools**: `tools/`, one folder per job; [tools/README.md](tools/README.md)
  maps the folders and notes the tools you will reach for most. Every tool
  takes the active game from `$SCUMM64_GAME` (the Makefile exports it from
  `GAME=`).
- **Data**: `data/<game-id>/` — one directory per game (`mi1-ega`, `mi2-dos`,
  `loom-ega`, `zak-towns`, `indy3-ega`, `indy4-dos`). Nothing game-specific
  lives at the `data/` root. The layout ([docs/recipes.md](docs/recipes.md),
  [docs/getting_started.md](docs/getting_started.md)):
  - **input**: `unpacked/` (`make unpack` from the user's original files;
    `unpack_report.json` names the release). Never committed.
  - **port profile** (every build): `game.json` (cart layout, dialect facts,
    `extract.inputs` fingerprints), `patches.json` (port source patches,
    tagged `port` with `retire_when`, optional `applies_to` input ids),
    `actor_obj_map.json`, `actor_pins.json`, `synthetic_ids.json`,
    `object_overrides.json`, `convert.json` + `post_patches/`,
    `regenerate_scripts.sh` / `regenerate_rooms.sh` (thin; per-game regen).
  - **recipes** (curation, the active stack only): `recipes/<name>/`;
    `reference` is the default; a language recipe such as Loom's `de`
    adds the font glyphs and wording on top of it. Read through `GamePaths` (`recipe_file`, `manifest()`,
    `ui_font_path()`, `actor_obj_map()`); GUIs write to the top recipe.
  - **derived** (`make derived`, untracked): `rooms/`, `global_scripts/`,
    `orphan/`, `object_defs.json`, `actor_config.json`,
    `animation_catalog.json`, ... — the classes are in `provenance.json`.
    Never hand-edit a derived file: the decision belongs in the port
    profile or a recipe.
  - `make RECIPES=… VANILLA=1 WITHOUT=…` selects the stack;
    `.derived_stack` records what `make derived` built, and `make` refuses
    another.
  - `local.json` (git-ignored): `{"source_local": "~/path/to/your/files"}`,
    the unpack tools' default `--src`.
  - `replay.json` (MI1, MI2, Loom): the replay tools' per-game facts (boot
    conditions, input model, mazes); see [docs/debugging.md](docs/debugging.md).

### Coordinates, memory map, EasyFlash registers

The coordinate systems and the memory map are in
[docs/architecture.md](docs/architecture.md); `src/rom/romcall.h` and
`python3 tools/checks/check_mem_collisions.py` are the source of truth for
addresses. The EasyFlash registers are in [docs/easyflash.md](docs/easyflash.md).

Run the collision checker after ANY fixed-address change. Its "unclaimed"
bytes are ones no table row and no symbol (#define, .s/.inc equate, inline C
address) names; the interior of a multi-byte buffer the table does not list
can still show up, so grep before taking one. Never write free-byte claims
into comments. Prefer relocating cold code to Bank 18 over hunting for
low-RAM bytes.

When **MAIN** ($4000-$BFFF) is the thing that's full, the cheap knob is
the `HICODE` segment: cold MAIN code relocated into the `$E000` high-RAM
image (`c64_4000.cfg` HITAIL, copied from cart by `util/boot0.s`). Read
the eligibility rules in the cfg first — a routine qualifies only if it
is never entered from ROM-side code or an IRQ handler, since those can
run with the KERNAL mapped over `$E000`. See
`docs/archive/plan_highram_reclaim.md` step 4.

## Critical converter invariant

**`OPCODE_SIZES` in `tools/convert/scumm2mi64/util.py` must match the actual emitted byte count for every opcode.** `adjust_message_ids()` uses this table to scan bytecodes and adjust message indices. If an opcode's size is wrong, the scanner desyncs — it reads data bytes as opcodes, silently corrupting PRINT/DLG_ADD message indices in every script that follows the mismatch. This corruption is invisible at build time and manifests as wrong dialogue text, missing messages, or (if corrupted bytes happen to match walkbox/actor opcodes) broken game mechanics. When adding or changing an opcode's byte format, update BOTH the VM handler AND the OPCODE_SIZES table.

## Critical cart-packer invariant

**The bank count `build_all_room_chips()` reserves for global scripts must equal the number of banks the gscript emit loop actually writes.** Global scripts occupy EasyFlash banks `34 .. 34+ceil(images/2)-1`. The reservation is computed by `compute_gscript_ef_banks()` and passed in; do NOT hardcode it (it was once `range(7)` and silently broke when the scripts grew to 8 banks). If the reservation is short, the wide-column packer treats a gscript bank as free and packs room columns into it, then the gscript emit overwrites those columns during the `all_banks` merge — **silent corruption with no build error** (the build-time self-check only validates single-room ROMH, not wide-column ROML). It manifests as a scrambled region in one room's view. When the image count is odd, the tail bank's ROMH is free and reclaimable via `gscript_romh_scavenge_bank()`; the gscript ROMH write MERGES (never overwrites) so a scavenged room there survives. Whenever the global-script size changes banks, no code change is needed — but never reintroduce a hardcoded gscript bank count.

## Engine vs game separation

**The single most important architectural rule for this project: the engine must not name specific scripts, rooms, objects, verbs, or globals from any game it runs.** Game-specific knowledge belongs in the converted bytecode and the SCUMM script logic — not in C, not in 6502 assembly, not in the VM dispatcher.

ScummVM enforces this naturally because it has to run dozens of v4/v5 titles through a shared interpreter. SCUMM64 does too, and several of its past oddities existed because earlier versions of the codebase reached for "small surgical engine patches" instead of routing fixes through the data layer. Those patches are debt and they accumulate into things like the SC_028 ghost-slot bug — a memory alias that only mattered because the engine had a hardcoded "I know how to start the dialogue handler" path.

### What this means in practice

- **No engine constant should equal a script number, room id, object id, verb id, or global index from any specific game.** If you find yourself writing `cmp #14`, `lda #SC_xxx`, `if (room_id == 28)`, or `POKE(VM_GLOBAL_xxx, ...)` where the constant is meaningful to MI1 (or any other game), stop. The right place for that knowledge is the converted scripts.
- **No engine code should index into a script's bytecode at a specific offset.** If you ever need to write `lda #$30; sta PC_LO` to "skip the prologue", that's the wrong layer. Either the script should be allowed to run from the start, or the converter should rewrite it at build time, or the value should be derived from a build-time-computed constant — never hardcoded in the engine.
- **No engine function should be reachable only from one specific game's scripts or one specific UI flow.** If a path in the VM only exists to support how MI1 happens to do dialogue or inventory, and a different v4/v5 game would never trigger it, that path is a layering violation.
- **Click-to-script communication goes through SCUMM globals, not through hand-poked locals or engine-side mailboxes.** This is how the original SCUMM engine works, and the only way it scales across games.

### Small concessions are allowed, but they are debt

Pragmatism wins where it has to. Some game-specific shortcuts will exist temporarily because the proper fix is large or depends on other refactors that haven't happened yet. When that's the case:

- Mark the code clearly as a band-aid: a comment block that says BAND-AID, what game knowledge it encodes, and which `docs/plans/plan_*.md` removes it.
- Write a design doc in `docs/plans/` for the proper fix and reference it from the band-aid comment.
- Make sure the band-aid is visible to anyone touching the area, so it can't accidentally become "the way it works".

There is no open debt of this kind at the moment.

### Game-owned globals

**Game-owned globals the engine touches are declared in `game.json`, never
hardcoded.** Two sections carry them (both generated into
`game_limits.{h,inc}` by `tools/build/gen_game_limits.py`, and read by the
converter through `scumm2mi64/global_space.py` / `game_config.py`):

- `global_space`: slots the *engine* owns (bit window, class bits, arg
  staging, mailboxes, cursor/userput refcounts, `print_capture`) — placed
  where the game's scripts never reach; `tools/checks/check_global_space.py`
  verifies that.
- `sentence_vars`: globals the *game's own scripts* keep live sentence
  state in (verb/obj1/obj2, awaiting, default verb, hover object,
  remembered verb). SCUMM v3–v5 has no engine vars for these, so SCUMM64's
  doSentence mirror, post-dispatch reset (what MI1's SC_011 does on the
  paths SCUMM64's dispatch short-circuits) and room-change hover clear are
  all `#if`/`.if`-guarded on the declared slot; `null` compiles the write
  out. MI1 declares 107–111/180/181; MI2 108–112/155/154; Zak 116–120;
  Indy3 59–61 (it uses 107–111/180/181 as ordinary variables); Loom none.

If you need the engine to read or write a global, add a role to one of
those sections and use the generated `GS_*` constant — a literal `$CCxx`
in `src/` outside `src/game/pers/<personality>/` is a regression.

## Debugging philosophy

When behavior diverges from the original game, **consult the ScummVM source** early. SCUMM64 re-implements the SCUMM engine, so behavioral bugs almost always trace back to a missing or misunderstood engine feature. Reading ScummVM's implementation of the relevant subsystem disambiguates mysteries faster than guessing or patching symptoms. For example, the cook cutscene bug was caused by SCUMM64 not freezing scripts during CUTSCENE/ENDCUTSCENE — something immediately obvious from reading ScummVM's `beginCutscene()` → `freezeScripts()` flow in `engines/scumm/script.cpp`.

### Regression triage order

For any bug that smells like a regression ("used to work", intermittent after a refactor, broken since a recent change), follow this order — *do not* skip to the bottom:

1. **What changed?** `git log -p --since="N days" -- <area>` and read the diffs. Look hardest at C→asm rewrites, address relocations, and anything that touches shared low-RAM regions or "freed" memory claims.
2. **Invariant audit.** Comments that state safety invariants (`Safe because…`, `free low RAM…`, `nothing writes to these…`) are prime suspects when the surrounding code disagrees with them. If reality contradicts a stated invariant, you've found the bug.
3. **Memory-collision check.** Re-run `python3 tools/checks/check_mem_collisions.py` after any address-touching change — don't trust that it was already run.
4. **Static analysis.** Grep for the relevant addresses, opcodes, function names. Cross-reference all writers and readers of any shared memory location.
5. **Targeted instrumentation.** Add **one** well-placed hook that snapshots caller PC + relevant state into a fixed RAM area, build once, run once, dump the snapshot. This is dramatically faster than fighting flaky watchpoints.
6. **Interactive debugger.** Last resort. VICE remote-monitor watchpoints have real friction (auto-resume on connection close, conditional matches firing on adjacent instructions) — only worth it after the cheaper steps above are exhausted.

The SC_028 ghost-slot bug consumed hours at step 6 before being trivially solved at step 1: a day-old C→asm rewrite of `game_change_room.s` aliased `PARAM_ROOM` onto `VM_START_GSCRIPT_CMD` at `$0304`. A single `git log -p` on that file would have surfaced the collision in seconds.

## Documentation maintenance

After major code changes, update the relevant docs to keep them accurate. Key files to check:
- `docs/architecture.md` - memory map, data formats, system design
- `docs/toolchain.md` - build process, tool usage, bank layout
- `docs/cc65-gotchas.md` - compiler quirks and workarounds

A new feature of any size gets a design note in `docs/plans/`.

**One home per fact.** A table, map or list lives in one file; every other
file links to it instead of copying it. Copies drift: one gets updated and
the others go stale. The homes:

| What | Where |
|---|---|
| How far each game is (vanilla, recipe, carts, notes) | [README.md](README.md#status) Status table |
| Each game's files, releases, cart ids, build steps | [docs/getting_started.md](docs/getting_started.md) section 6 |
| External programs to install | [docs/getting_started.md](docs/getting_started.md) section 1 |
| The tools and their folders | [tools/README.md](tools/README.md) |
| Memory map, coordinates, data formats | [docs/architecture.md](docs/architecture.md) |
| EasyFlash registers | [docs/easyflash.md](docs/easyflash.md) |
| Recipe format and the data layers | [docs/recipes.md](docs/recipes.md) |
| The documents themselves | [docs/README.md](docs/README.md) |

## Game data and licensing

Following ScummVM's approach, this repository ships only the engine,
converters and toolchain — never game data. Do not commit anything extracted
or converted from a game (files under `unpacked/` or derived directories,
built carts, saves, VICE snapshots, screenshots of game content in tests).
Contributions are accepted under the project's license,
[GPL-3.0-or-later](LICENSE).
