# SCUMM64 tools

Everything that turns a SCUMM game into cartridges, plus the curation GUIs
and the test, debugging and measuring instruments. `docs/toolchain.md`
describes the build pipeline, `docs/debugging.md` the emulator, replay and
profiling tools. Every tool takes the active game from `$SCUMM64_GAME` (the
Makefile exports it from `GAME=`).

Tools import each other by module name from any folder: each starts by
loading `toolpath.py`, which puts every folder below on `sys.path` and names
`TOOLS` (this directory) and `ROOT` (the repository).

| Folder | What is in it |
|---|---|
| `lib/` | Shared modules: `game_paths` (per-game paths, the recipe stack), `scumm_reader`, `source_patches`, `recipe`, `vice_env`. |
| `unpack/` | Reading the original game files: `unpack_v3`, `unpack_v3towns`, `unpack_v4`, `unpack_v5` (`make unpack` picks one), and the `extract_*` scans of the original scripts. |
| `convert/` | SCUMM to SCUMM64: `convert_room`, `convert_scripts` and the `scumm2mi64/` package (the bytecode converter), `re/` (decoders for SCUMM's formats), `disasm_mi64` (disassembles SCUMM64 bytecode), `room_graph` (cart seams). |
| `build/` | Building the carts and the derived data: the `build_*` steps the Makefile runs, `gen_game_limits`, `rebuild_derived` (`make derived`), `regenerate_rooms.sh` / `regenerate_scripts.sh`, `check_prereqs`, `release_export.sh`. |
| `graphics/` | Images on the C64: `render_costume`, the object and actor bakes (`gen_object_patches`, `gen_actor_patches`, `rebake_room_images`), `bg_curation`, `limb_compositor`, `c64_palette.png`. |
| `audio/` | Music and sound: AdLib parsing, the AdLib-to-SID conversion (`downmix_to_sid_voices`, `formatb`, `formatc`), `gen_snd_tracks`, `render_sfx_stream`, `music_curation`, `sid/` (the 6502 players), `imuse_player/` (an iMUSE model). |
| `curation/` | The curation GUIs: `curate.py` (animations, backgrounds, retouching; its HTML and JS sit next to it), `music_curate.py`, `switch_lab.py`, and the catalog and budget tools they use. |
| `checks/` | Gates and audits: `check_*` (memory collisions, opcode map, warning census, ...), `audit_*`, `verify_repro` (rebuild from an empty tree and compare). |
| `emulator/` | Driving VICE: `vice_monitor` / `vice_proxy` / `vice_drive`, the replay recorder and player (`replay_*`), `boot_warp`, savegame tools, trace dumps. |
| `perf/` | Measuring: the `perf_*` samplers and profilers, VM dispatch and opcode censuses, `code_cost` (bytes per C function), `memmap`. |
| `games/` | Helpers for one game: `mi2_handshakes`, `mi2_save_tool`, `zak_seams`. |
| `third_party/` | External programs: the vendored ZX02 source (`make` builds `zx02` / `dzx02` from it) and png2prg's build script (and its binary once built). |
| `tests/` | The test suite: `cd tools && python3 -m pytest tests`. |

`package.json` holds the Node.js dependency (retropixels): `cd tools && npm install`.

## Examples

```bash
# Disassemble a room's converted bytecode
python3 tools/convert/disasm_mi64.py data/mi1-ega/rooms/room_028_bar/scripts.json --gaps
# Extract a room's z-planes from its unpacked BM.dmp (writes zplane.png next to it)
python3 tools/graphics/decode_zplane.py data/mi1-ega/unpacked/DISK02/LE/LF_059/RO/BM.dmp
# The curation GUI
python3 tools/curation/curate.py
```

## Tools you will reach for

- `convert/disasm_mi64.py`: disassembles SCUMM64 bytecode from a
  `scripts.json` (`--gaps` for a full dump, `--script LS_XXX` to filter).
- `lib/game_paths.py`: the per-game path resolver every tool uses (the
  game from `$SCUMM64_GAME`, the recipe stack).
- `checks/check_mem_collisions.py`: the fixed-address collision and alias
  gate, and the per-region code/data budget (MAIN, HITAIL, every ROM bank;
  bounds read from the ld65 configs). Run it after ANY address change; a
  stale map or an over-budget region fails it, mere tightness does not.
- `checks/check_opcode_map.py`: converter and VM agree on every opcode
  value; no duplicates; var-form reachability.
- `checks/audit_eval_depth.py`: eval-stack depth at the arithmetic and logic
  opcodes across the converted corpus; guards the `OP_LE`/`OP_GE` fallback
  invariant.
- `checks/verify_repro.py`: rebuilds every derived file and cart of a game
  from inputs and decisions in a scratch worktree (classes in
  `data/<game>/provenance.json`) and reports what does not come back
  identical. NEW residuals are a regression; known ones carry their plan
  milestone. Builds are deterministic (png2prg is patched), so a cart byte
  diff with unchanged inputs is a real finding.
- `perf/code_cost.py`: bytes per C **function** (`cc65 -g` + `ca65 -l`
  attribution); nothing else reports cost below file granularity. Validates
  itself against `game.map`. `--flags=-Oi` for Bank 17 (note the `=`).
- `perf/vice_slot_trace.py`: VM time per script, cycle-exact, from a running
  VICE (breakpoints on Bank 17's `jsr _vm_run_one_slot`; no engine code).
  `--walk X Y` measures a walking pass. Pair it with `perf/vice_profile.py`
  (per call site); see `docs/debugging.md`, "Per-script cost".
- `convert/gen_global_map.py`: whole-game placement of a game's globals and
  bits (`data/<game>/global_map.json`, committed; overrides `global_remap`,
  `indexed_array_map` and the bit window). Input: `patches.json`
  `global_map`. `--check` runs in the MI2 recipe.
- `unpack/extract_fl_objects.py`: SCUMM v5 FL objects (`loadFlObject`):
  which library-room image each room borrows and where its scripts draw it,
  to `data/<game>/fl_objects.json` (run by MI2's and Indy 4's regen
  scripts).
- `graphics/gen_room_color_variants.py`: bakes a pseudo-room's constant
  `RoomColor` remaps into recoloured object images
  (`rooms/<host>/<host>.objimg.alias<N>`; MI1's forest 215 plants).

## External programs

What to install, and how, is in `docs/getting_started.md` section 1 (and
`make check-prereqs`). The binaries the tools look for sit in
`third_party/` (`png2prg`, `zx02`, `dzx02`, with their build scripts) and
`node_modules/.bin/retropixels`. `unpack/scummpacker` is a wrapper for
ScummPacker, kept as a record of how MI1's files were first unpacked;
nothing in the build runs it.

Third-party licences: `THIRD_PARTY.md` at the repository root.
