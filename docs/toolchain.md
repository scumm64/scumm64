# SCUMM64 Toolchain

> **Multi-game layout:** each game's data lives flat
> under `data/<game-id>/` (`mi1-ega`, `mi2-dos`, `loom-ega`, ...) with a
> `game.json` manifest (cart/room layout, read by `build_crt.py`) and
> `patches.json` (per-game converter patch config). Game selection:
> `make GAME=<id>` in `src/` (default `mi1-ega`), which exports `SCUMM64_GAME`
> so every tool resolves paths via `tools/lib/game_paths.py`. Carts build to
> `build/<game-id>/<cart>.crt`; `src/scumm64game.crt` is a symlink alias.
> Per-game regen recipes live at `data/<game-id>/regenerate_{scripts,rooms}.sh`
> (`tools/build/regenerate_*.sh` are dispatchers). Paths below use `mi1-ega`.

## Build System

### cc65 Compiler Suite
The game is built with cc65. Key tools: **cl65** (combined compiler/linker), **ca65** (assembler), **ld65** (linker).

```bash
# Build EasyFlash CRT (from src/)
make GAME=mi1-ega    # GAME optional; defaults to mi1-ega

# Run in VICE
make run
```

### Testing with VICE
Canonical launch command (locally-built VICE 3.10):
```bash
$VICE \
    +easyflashcrtwrite \
    -drive8type 0 \
    +drive8truedrive \
    /path/to/cart.crt
```

- **Executable**: `$VICE` (locally-built 3.10)
- **ROMs location**: `/usr/local/share/vice/C64/` (system install)

**Testing notes**:
- VICE 3.3 has EasyFlash quirks; physical hardware (Ultimate II+) is more reliable
- Debug with border colors - each step sets different color to find crash point

## Compression

### ZX02
For bitmaps and large data: `tools/third_party/zx02` ([dmsc/zx02](https://github.com/dmsc/zx02)).

Invoked by `build_room.py` (views, masks) and `build_crt.py` — there is no
separate compression step to run by hand.

**Decompressor**: `src/util/dzx0.s` (assembly, called from C)

**Performance**: 35-50% size reduction on bitmap data

**Important**: Decompress to $A000 buffer requires 8K cart mode (see [easyflash.md](easyflash.md))

### RLE
For hotspot/walk maps - fast decompression, excellent ratio for grid data.

## Z-Plane Sprite Masking

Sprites can walk behind foreground elements using per-pixel masking (Prince of Persia C64 technique).

### Adding Z-Mask to New Room

1. Make sure the room's intermediate dir has a `mask.png` (or `zplane.png` —
   `convert_room.py` extracts one from `BM.dmp` automatically; red/foreground
   pixels = occluding). `--no-zplane` marks a room as intentionally maskless.
2. Re-run the room through the pipeline (`data/<game>/regenerate_rooms.sh`, or
   `convert_room.py` → `build_room.py` directly). `build_room.py` emits
   `<room>.mask.bin` next to the view; the room manifest in
   `data/<game-id>/game.json` picks it up — there is no hand-maintained
   `ROOM_DEFS` table any more.
3. The bin packer places the mask automatically (single rooms: at `view_offset + $1400` in shared ROML; wide rooms: re-encoded per column by `tools/build/mask_columns.py` — 50.7 KB -> 12.2 KB on MI1 cart 1 — and bin-packed into column-bank ROMH, page-aligned). `mask_load_view()` and `load_wide_mask()` handle loading via the `mask_offset_hi` field in `RoomInfo`. A gate before the `.crt` is written decodes every wide mask back from the assembled banks and compares every window offset with the `.mask.bin`; `tools/tests/test_mask_columns.py` does the same over the data, `tools/tests/test_mask_ring.py` runs the real loader and reader on py65.

#### Loading a masked single room from ROMH (`romh_masked`)

ROML is the binding side of the cart; masked single rooms normally burn a whole ROML bank (the view is welded to `$8000` with the mask at `$9400`, so two can't share a bank). Adding `'romh_masked': True` to a masked single room's `ROOM_DEFS` entry instead packs its view+mask into a free ROMH half (view at `$A000`, mask welded at `$A000+$1400`), freeing its ROML bank — use this to reclaim a bank when ROML is full but ROMH has slack.

- `mask_load_view()` runs the `$0180` loader stub in **16K cart mode** (maps both ROML and ROMH) and patches the copy-loop source page-hi from `$CFE9`: `$94` for ROML masks, `$B4` (= `$A000+$1400`) for ROMH. The stub's 2560-byte (10-page) copy and the fixed `$1400` weld require the room at ROMH offset 0 with a compressed view `< $1400`.
- Verified end-to-end by flagging the Lookout (room 38) and confirming its z-mask still occludes correctly. Constraint check is enforced at build time.

### Mask Data Format (`<room>.mask.bin`)
- Byte 0: `y_start` (first scanline with mask)
- Byte 1: `y_end` (last scanline with mask)
- Bytes 2+: `bpr` bytes per row (20 for a single room = 160 pixels, `ceil(width/8)` for a wide room; 1 bit per game pixel, MSB first)

Wide rooms ship in the column format instead (docs/room_bundles.md `.mask.bin`); the `.mask.bin` on disk stays row-major.

### Z-Plane Extraction from SCUMM

```bash
# Extract z-plane from SCUMM BM.dmp (convert_room.py does this for you)
python3 tools/graphics/decode_zplane.py data/mi1-ega/unpacked/DISK02/LE/LF_059/RO/BM.dmp
```

`build_room.py` turns the resulting `zplane.png` / `mask.png` into the room's
`.mask.bin`.

## Script Conversion Pipeline

Converts original SCUMM v5 scripts to MI64 bytecode for the VM.

### Source Data

Scripts live in `data/mi1-ega/unpacked/DISKXX/LE/LF_XXX/RO/`:
```
LF_028/RO/
├── scripts/
│   ├── EN.dmp          # Entry script (binary)
│   ├── EX.dmp          # Exit script (binary)
│   ├── LS_220.dmp      # Local script 220 (binary)
│   └── LS_222.dmp      # Local script 222 (binary)
└── objects/
    ├── 0332_important-looking pirates/
    │   └── OC.dmp      # Object verb handler (binary)
    ├── 0350_dog/
    │   └── OC.dmp      # Object verb handler (binary)
    └── ...
```

### Conversion Pathways

**1. Binary reader for EN/EX/LS scripts** (automatic): For all script types.
Reads .dmp bytecode directly via `tools/convert/re/scumm_disasm.py` and converts to SCUMM64
bytecode. Handles dialogue (VerbOps → DLG_ADD, poll loops → DLG_WAIT, dispatch
chains), cutscenes, conditionals, actor ops, room transitions, and all standard
instruction types. Tried automatically before descumm fallback.

**2. Binary reader for OC scripts** (`--auto-objects`): For object verb handlers.
Parses the OC.dmp header and verb event table from binary, disassembles each
handler's bytecode via ScummV5Reader, and converts directly to MI64 bytecode.
Falls back to descumm text parsing only on failure.

**3. Descumm text parsing** (fallback): Only used when binary readers fail
(e.g., no .dmp file available). Shells out to the external `descumm` binary,
regex-parses the text output, and converts to MI64 bytecode.

### Pipeline

```
data/mi1-ega/unpacked/DISKXX/LE/LF_XXX/RO/*.dmp   SCUMM v5 binary scripts
        │
        │  ┌─ EN/EX/LS scripts ──→ convert_script_binary() ──→ MI64 bytecode
        │  │  (automatic)            reads binary via ScummV5Reader
        ▼  │
 convert_scripts.py ─ OC.dmp objects ──→ convert_oc_binary() ──→ MI64 bytecode
        │  │  (--auto-objects)           reads binary directly
        │  │
        │  └─ Fallback ──────────→ descumm ──→ regex parse ──→ MI64 bytecode
        │     (when binary fails)     text       pattern match
        ▼
data/mi1-ega/rooms/room_XXX/scripts.json           bytecode + messages + object_scripts
        │
        ▼  build_room.py
room_XXX.bundle  (SCUMM64 runtime bundle)     45-byte v6 header + tables + bytecode (see room_bundles.md)
room_XXX.wide    (wide rooms only)         uncompressed column-major view data
room_XXX.view.zx2 (single-screen only)    ZX0-compressed C64 bitmap
room_XXX.mask.bin                          z-plane mask data
        │
        ▼  build_crt.py (simple file reads)
src/scumm64game.crt                           EasyFlash cartridge
```

### convert_scripts.py

```bash
# Room 28 (all local scripts + object verb handlers):
python3 tools/convert/convert_scripts.py data/mi1-ega/unpacked/DISK01/LE/LF_028 \
    --entry EN --x-scale 0.5 \
    --auto-objects --obj-defs data/mi1-ega/object_defs.json \
    --output data/mi1-ega/rooms/room_028_bar/scripts.json

# Simple room:
python3 tools/convert/convert_scripts.py data/mi1-ega/unpacked/DISK01/LE/LF_038 \
    --entry LS_203 --x-scale 0.5 \
    --output data/mi1-ega/rooms/room_038_lookout/scripts.json
```

**Key flags:**
- `--x-scale 0.5` - Halve X coordinates (SCUMM 320px → C64 160px)
- `--entry LS_203` - Use a specific local script as entry instead of EN
- `--exclude-script N` - Exclude LS_N from output (all included by default)
- `--auto-objects` - Auto-discover and convert all OC.dmp verb handlers
- `--obj-defs FILE` - Object definition file for ID mapping (SCUMM → SCUMM64)

**Output (`scripts.json`):**
- `bytecode` - MI64 opcode bytes for the VM
- `messages` - Dialogue strings with `\u00ff` (wait) and `\u00fe` (pause) markers
- `object_scripts` - Per-object verb handler offset table
- `entry_script`, `exit_script` - Script offset indices
- `_disasm` - Human-readable annotation per instruction
- `_collision_sizes` - Opcode byte collision metadata (positions where ambiguous bytes appear, with resolved sizes). Currently empty on main since OP_SUB (0x2C) and OP_DIV (0x1A) were renumbered to avoid collisions.

### Testing convert_scripts.py

pytest suite in `tools/tests/` covers the script converter's critical paths:

```bash
# Run unit tests only
make -C src test

# Run bytecode validator (static analysis, no VICE needed)
make -C src test-bytecode

# Run all tests
make -C src test-all
```

**Unit tests** (`test_convert_scripts.py`, ~132 tests):
- `TestAdjustMessageIds` — regressions: OP_CUTSCENE 1-byte size, data-byte-as-opcode desync, msg_base=0 no-op, OP_WAIT variable sizing
- `TestObjectIdByteWidths` — SETOWN/GETOWN/PICKUP = 1-byte obj_id vs SETSTATE/GETSTATE/SETOBJNAME = 2-byte obj_id
- `TestOpcodeSizesCompleteness` — parametrized: every multi-byte opcode probed for correct size
- `TestEmit`, `TestCoordinateScaling`, `TestMessageTable`, `TestVarHelpers`, `TestLabelsAndFixups`, `TestParseCondition`, `TestParseActor`

**Bytecode validator** (`test_bytecode_validator.py`, ~590 tests):
- `TestWalkIntegrity` — opcode walk reaches script end cleanly
- `TestJumpTargets` — JMP/JZ/JNZ/CALL targets within bounds and on opcode boundaries
- `TestMessageIndices` — PRINT/PRINTEGO/DLG_ADD/SETOBJNAME indices within message table
- `TestVariableBounds` — global indices < 256, local indices < 4

### disasm_mi64.py

Disassembles compiled SCUMM64 bytecodes from a `scripts.json` file, producing human-readable output with script boundaries, labels, jump targets, and message text.

```bash
# Full disassembly with gap discovery (shows all scripts):
python3 tools/convert/disasm_mi64.py data/mi1-ega/rooms/room_028_bar/scripts.json --gaps

# Filter by script name:
python3 tools/convert/disasm_mi64.py data/mi1-ega/rooms/room_028_bar/scripts.json --script LS_216

# Disassemble at specific bytecode offset:
python3 tools/convert/disasm_mi64.py data/mi1-ega/rooms/room_028_bar/scripts.json --offset 1122

# Show only messages:
python3 tools/convert/disasm_mi64.py data/mi1-ega/rooms/room_028_bar/scripts.json --messages
```

**Features:**
- Resolves jump targets and CALL destinations as labels (e.g., `-> L_049E`, `CALL LS_211`)
- Decodes all MI64 opcodes including masked/variable-length ones (WALKTO, PUTACTOR, etc.)
- Names global variables (G0_temp, G20_script_arg, G195, etc.)
- Shows inline message text for PRINT/DLG_ADD opcodes
- `--gaps` mode discovers scripts in unlabeled bytecode regions between known sections

### build_room.py

Builds SCUMM64 runtime bundle (.bundle) and separate graphics/mask files from source assets.

```bash
python3 tools/build/build_room.py data/mi1-ega/rooms/room_038_lookout/
```

### Coordinate Systems

| Stage | X range | Notes |
|-------|---------|-------|
| SCUMM (descumm output) | 0-319 | Original game coordinates |
| scripts.json bytecode | 0-159 | `--x-scale 0.5` applied by convert_scripts.py |
| objects.json | 0-319 | SCUMM scale; build_room.py does `//2` |
| walkboxes.json | 0-159 | C64 game scale; build_room.py does `//2` to half-scale |

### Regenerating a room's scripts

Full example for room 028 (Bar):
```bash
# 1. Convert all local scripts (binary reader auto-detects .dmp files)
python3 tools/convert/convert_scripts.py data/mi1-ega/unpacked/DISK01/LE/LF_028 \
    --entry EN --x-scale 0.5 \
    --auto-objects --obj-defs data/mi1-ega/object_defs.json \
    --output data/mi1-ega/rooms/room_028_bar/scripts.json

# 2. Build room assets (.bundle + .wide + .mask.bin)
python3 tools/build/build_room.py data/mi1-ega/rooms/room_028_bar/

# 3. Build cartridge
cd src && make
```

## Orphan Object Scripts (split-cart inventory)

MI1's sentence dispatcher (`SC_002`) runs **objA's** verb script and nobody
else's:

```
[016C]  Global[0] = getVerbEntrypoint(objA, verb)
[0173]  cond_zero Global[0] -> 515      ; miss -> walk, then chainScript(3)
[039D]  startObject(objA, verb, [objB, verb])
```

"Use `<inventory item>` with `<scene object>`" therefore reaches the scene
object only because the **item's own OC** re-issues the sentence swapped —
`if (Local[0]) doSentence(verb, Local[0], Var[7] /* VAR_ME */)`. Every MI1
inventory item carries that idiom.

The engine resolves an out-of-room object script through
`obj_get_initial_room(obj)` → `lookup_room_bank(room)`
(`vm_queries.s svc_getverb` for the probe, `obj_class.s try_cross_room_verb`
for the dispatch). On a **split cart** an item carried over from the other
cart has no home-room bundle here, `lookup_room_bank` answers 0, and the
player gets `SC_003`'s *"That doesn't seem to work."* for every foreign item —
which on cart 2 included two of the eight voodoo-recipe ingredients.

`tools/build/build_orphan_scripts.py` fixes that in the data layer:

```bash
python3 tools/build/build_orphan_scripts.py --cart cart2
# -> data/<game>/orphan/<cart>/{scripts.json, orphan.bundle, orphan.json}
```

* **Which objects.** Every object whose *ownership* any script changes
  (`pickupObject` / `setOwnerOf` with a literal target — the engine-agnostic
  definition of "can be in the inventory"), that has verb handlers, has a
  compact id below `MAX_OBJECTS`, and whose home room is **not** packed on this
  cart. Do NOT filter on `scumm_scan.json`'s `pickupable`: that list is keyed
  on a PickUp (`0x0B`) verb and misses every item you are *given* — the breath
  mints among them.
* **One bundle for all donor rooms.** Handlers are re-converted from `OC.dmp`
  here, so `adjust_jump_offsets` / `adjust_message_ids` renumber everything
  into a single coherent message table. It is a **scripts-only** bundle — no
  view, mask, objects or walkboxes — which is safe because
  `vm_rom.c vm_cross_room_verb_impl` reads the bundle straight from ROM and
  never loads it into the RAM bundle buffer.
* **Placement.** `build_crt.py place_orphan_bundle()` puts it at offset 0 of a
  wholly-free bank's ROMH (`ROOM_FLAG_ROMH_BUNDLE` → base `$A000`), claims only
  the bytes it uses out of the gap pool, and appends **one `room_table` row per
  donor room** — all pointing at that bank. That makes `lookup_room_bank(30)`
  resolve *and* the `XROOM_SRC` message-source latch (which is set to the
  object's real home room) find the strings. No engine change at all.
* **Opt-in per cart** via `game.json` `carts[].orphan_scripts: true`. Only a
  cart the player can enter *carrying* someone else's objects needs it — in
  practice a cart continued from a save handoff. The first cart starts with an
  empty inventory, so its orphan set is dead weight; on mi1-ega it cost cart 1
  its last wholly-free bank.

Caveat: the donor rows make those room ids resolvable in the room table, so a
`loadRoom(<donor>)` on this cart would now find a scripts-only bundle instead
of failing. No parts-2/3 script loads a part-1 room, but keep it in mind if a
future cart split puts a reachable room in the donor set.

## Room Conversion Pipeline

Converts a SCUMM room from ScummPacker output to MI64 format.

> Reproducibility: `tools/build/regenerate_rooms.sh` regenerates every room's source
> assets in one sweep (the room analog of `regenerate_scripts.sh`), and
> `tools/checks/verify_room_repro.py` checks them against the committed tree.
> `tools/checks/verify_repro.py` reports what does not round-trip from
> `data/<game>/unpacked/` (see "Build Determinism" below).

```bash
# Convert room 33 (creates objects.json, walkboxes.json, view.png, etc.)
python3 tools/convert/convert_room.py 33 --name "Archway" --x-scale 0.5

# Build the room bundle
python3 tools/build/build_room.py data/mi1-ega/rooms/room_033_archway/

# Build cartridge
cd src && make
```

### End-to-End Recipe for a Brand-New Room

```bash
# 1. Bootstrap from SCUMM data (artwork, walkboxes, objects, z-plane)
python3 tools/convert/convert_room.py <room_id> --obj-defs data/mi1-ega/object_defs.json --skip-build --force -v

# 2. Convert scripts (SCUMM bytecode → SCUMM64 VM bytecode + messages)
python3 tools/convert/convert_scripts.py data/mi1-ega/unpacked/DISK0X/LE/LF_<NNN> \
    --entry EN --x-scale 0.5 --auto-objects --obj-defs data/mi1-ega/object_defs.json \
    --output data/mi1-ega/rooms/room_<NNN>_<name>/scripts.json

# 3. Build room assets (bundle + view + mask)
python3 tools/build/build_room.py data/mi1-ega/rooms/room_<NNN>_<name>/

# 4. Register in build_crt.py ROOM_DEFS + regenerate_scripts.sh, then:
cd src && make
```

### Room Backdrop Colours (sky problems)

Two independent defects turn a room's backdrop the wrong colour. They look
alike on screen and need different fixes, so diagnose before reaching for
either.

**Always judge from the PACKED data, never from `view.png`.** `view.png` is the
quantizer's output, not what the VIC draws — the two disagree precisely when
something is wrong. Decompress and rasterise instead:

```bash
tools/third_party/dzx02 <room>.view.zx2 /tmp/v.bin     # single-screen: bitmap 5760 +
                                           # screen 720 + colour 720 + bgcolor 1
python3 tools/graphics/survey_room_backgrounds.py            # every room at once
```

`survey_room_backgrounds.py` compares each room's ORIGINAL EGA art
(`unpacked/**/LF_NNN/RO/BM.ppm`) against what the cart actually renders and
prints which of the two knobs each mismatch needs. It samples a fixed top strip,
so check the room's real backdrop region before acting — room 019's top-left is
rigging, not sky, and it reports a false positive.

**1. Collapsed colour** — original cyan renders WHITE.

retropixels defaults to the perceptual `xyz` space, and EGA light cyan
(85,255,255) is so much brighter than the C64's cyan that xyz matches it to
white. Fix with `-c yuv`: the room's `"colorspace": "yuv"` in
`data/<game>/bg_curation.json` (see "Background curation" below).

**2. Backdrop IS `$D021`** — original blue/cyan renders BLACK.

png2prg put the backdrop in bitpair 00, which is the background register, and
the build stores 0 there. Fix by encoding the art AGAINST black so the backdrop
moves into the per-cell attributes: `"bgcolor": 0` in the room's
`bg_curation.json` entry (copied into `room.json`, which build_room reads). Cells that cannot take the background get
repaired (least-used colour dropped, remapped to the nearest survivor) — 5-6% of
cells and under 1% of game-area pixels in practice.

> **Never fix this by storing the backdrop colour in the background byte.**
> `$D021` is ONE register for the whole screen: it repaints the verb UI rows and
> the border too. Rooms 017/087 were tried that way and the entire display went
> cyan. `room.json "bgcolor": "auto"` is exactly that behaviour and exists only
> as an escape hatch.

**3. Washed-out blues** — original saturated blue renders as a pastel
light-blue / cyan / purple dither.

retropixels matches each EGA colour against the C64 palette passed with `-p`,
and every room uses `pepto`, whose blue (`#352879`) and light blue (`#6c5eb5`)
are dull grey-violets.  EGA's `#0000aa` / `#5555ff` are far from both, so a night
sky or sea dithers into light blue + cyan + purple (room 083, the dock close-up).  The palette only decides WHICH C64 colour a pixel gets — png2prg
reads any retropixels palette back to colour numbers, and the machine shows its
own colours — so judge a change by rendering both results in one display palette.
Fix with the room's `"palette"` in `bg_curation.json` (e.g. `"PALette"`,
retropixels' own default).
A bluer palette tends to put a flat sky in bitpair 00, so check for problem 2
as well: room 083 needed `"bgcolor": 0` too, or its sky rendered black.

`room.json` `"bgcolor"` therefore means:

| value | behaviour |
|---|---|
| absent | legacy — encode unforced, store 0 regardless |
| `int N` | encode AGAINST N and store N, repairing cells that cannot take it |
| `"auto"` | store png2prg's own pick — floods the whole screen; escape hatch only |

Wide rooms get the forced-black encode automatically, but ONLY when their
320px chunks disagree on a background (`repair_global_background`). A wide room
whose chunks agree on black can still put its sky in bitpair 00 — fixing that
needs `process_wide_view` taught to honour `room.json`'s `bgcolor` as well.

### Background curation (`bg_curation.json`, the GUI's Backgrounds tab)

Every knob of the EGA -> C64 conversion of a room view lives in ONE file per
game, `data/<game>/bg_curation.json` (format and semantics:
`tools/graphics/bg_curation.py`):

| knob | what it does |
|---|---|
| `palette` | retropixels `-p` match palette (pepto / PALette / colodore / deekay) |
| `colorspace` | retropixels `-c` (xyz / yuv / rgb / rainbow / ycbcr / lab / oklab) |
| `dither_mode`, `dither_radius` | retropixels `-d` / `-r` (bayer4x4, 32 by default) |
| `brightness`, `contrast`, `saturation` | adjust the source art before matching (1.0 = untouched) |
| `pins` | `{EGA index: C64 colour}`: swap an EGA colour for the exact C64 colour before matching |
| `bgcolor` | the `$D021` policy (table above); single-screen rooms only |
| `_why` | a note; any `_`-prefixed key is ignored by the pipeline |

`convert_room.py` and every image baker read it (a JSON knob beats a CLI flag),
so the view and the cells baked onto it always agree. The neutral values add no
argument to the retropixels command line: an uncurated room converts
byte-for-byte as it did before the file existed. The RoomColor bake
(`game.json` `room_color_bake`) is applied before all of it. Recipes that still
carry the old `COLORSPACE_YUV_ROOMS` / `PALETTE_ROOMS` / `BGCOLOR_FORCED_ROOMS`
shell lists (Loom) are honoured underneath the JSON; MI1's moved into the file.

The curation GUI (`python3 tools/curation/curate.py`, **Backgrounds** tab, `#bg`)
previews any combination through the real pipeline: EGA source, the
committed view as built, the proposal, and the raw retropixels output, all
decoded from png2prg's encode with build_room's background rules. It marks
changed cells and shows a per-EGA-colour table of where its pixels land on the
C64, with the pins. **Save + regenerate** writes `bg_curation.json`, the room's
`view.png` (left alone when the pixels match) and `room.json` `bgcolor`, then
runs `rebake_room_images.py --room N --apply`. After that, `make` is all that
is left. The server side is `tools/curation/curate_bg.py`; the page is `tools/curation/curate_bg.js`.

### Images baked onto a room (`.objimg`) — re-bake after a background change

A room's `.objimg` sidecar holds whole C64 cells (the image plus the
background around it, and the background that erases it) quantized from
`BM.ppm`. `make` never regenerates it, so after changing a room's background
art or conversion settings run:

```bash
python3 tools/graphics/rebake_room_images.py --room N            # the plan
python3 tools/graphics/rebake_room_images.py --room N --apply    # run it
```

(no `--room`: every room). It runs the five bakers in the only order that
keeps them all: room objects (`gen_object_patches.py`, a fresh sidecar; the
script keeps its synthetic records), ambient loops (`rebake_anim_frames.py`),
static bitmap poses (`gen_actor_patches.py --from-config --room N`), planted
figures (`gen_actor_patches.py --animations --only N:A`), colour variants
(`gen_room_color_variants.py`). It backs the sidecars up to
`build/<game>/rebake_backup_<time>/` and refuses a room whose sidecar has
uncommitted changes unless `--force`.

On the cart, an object image whose final blob is byte-identical to one already
placed is stored once: `build_crt.pack_objimg` points both OG index entries at
the same bank/offset (the runtime keys on the object id, never on the blob
address; the assembled-cart gate decodes every entry). The build prints
`objimg blob dedup: N object(s) ...` per room. Planted runs repeat frames
(cycles that come back to a frame, a delta key equal to the rest pose), so
this is worth 3.6 KB on Loom cart 2 and 43 KB on Loom cart 1.

All five quantize with the room view's own settings,
`gen_object_patches.room_quant_settings` / `room_quant()`: the room's
`bg_curation.json` colour space, palette, dither and pins; the background pinned to
`room.json`'s integer `bgcolor`, else to black (`WIDE_ROOM_C64_BG`) in a wide
room. The actor bakers used to use neither (wide-room planted
figures were encoded unpinned) and the object tool only the wide-room rule.
Re-baked sidecars differ in bytes (png2prg assigns the colour slots
differently) but room 28 came out pixel-identical, draws and erases.

### Intermediate Room Directory

`data/mi1-ega/rooms/room_<NNN>_<name>/` contains:

| File | Created by | Purpose |
|------|-----------|---------|
| `room.json` | convert_room.py | Room ID, name, scaled dimensions |
| `view.png` | convert_room.py | C64-palette artwork via retropixels |
| `zplane.png` | convert_room.py | Z-plane mask (extracted from BM.dmp) |
| `walkboxes.json` | convert_room.py | Walk areas (game-scale X, adjacency) |
| `objects.json` | convert_room.py | Object hotspots (SCUMM-scale X) |
| `scripts.json` | convert_scripts.py | VM bytecode, messages, object script table |
| `*.bundle` | build_room.py | SCUMM64 v6 runtime bundle (see `room_bundles.md`) |
| `*.wide` | build_room.py | Column-major wide view data |
| `*.view.zx2` | build_room.py | ZX0-compressed single-screen view |
| `*.mask.bin` | build_room.py | Bitpacked z-plane mask rows |

### regenerate_scripts.sh — Batch Script Regeneration

Dispatcher for the game's own recipe, `data/<game>/regenerate_scripts.sh`
(per-room `regenerate_NNN()` functions). Some rooms run post-conversion byte
patches (`data/<game>/post_patches/`) that match exact bytes of converter
output. Most check the bytes they replace and fail loudly, but not all, so a
converter change that moves those bytes can leave a patch unapplied.

```bash
bash tools/build/regenerate_scripts.sh          # All rooms
bash tools/build/regenerate_scripts.sh 28 38    # Specific rooms
```

When renaming/moving VM opcodes, regenerate ALL rooms and rebuild bundles.

**Whole-game pre-passes run first, and every room conversion depends on them.**
Both scan the original `.dmp` corpus (`script_scan.iter_all_scripts`), so they
must complete before the first `convert_scripts.py` call:

| Pre-pass | Output | Feeds |
|----------|--------|-------|
| `python3 -m scumm2mi64.class_alloc` | `data/<game>/class_bit_map.json` | runtime class BITS for mutable+tested classes; `ACTOR_IGNBOX_*` in `game_limits.inc` |
| `python3 -m scumm2mi64.prep_overlay` | `data/<game>/prep_overlay.json` | the sentence-preposition tier (SCUMM classes 1..4): slot per object + static bits; `PREP_OVERLAY_*` + `GAME_PREP_OVERLAY_IDS` in `game_limits.inc` |

`prep_overlay` is loaded by `ls.py`/`oc.py` at first use and by
`gen_game_limits.py`, so a stale file desynchronises the converter's write bits
from the engine's slot table. It fails loudly if the game needs more slots than
the claimed globals hold — claim another in `patches.json
"preposition_overlay"` **and** in `global_registry.PREP_OVERLAY`, never drop a
slot.

### Adding a New Room

1. Run `convert_room.py` + `convert_scripts.py` + `build_room.py`
2. Add entry to `ROOM_DEFS[]` in `build_crt.py`
3. Add `regenerate_NNN()` to `regenerate_scripts.sh` + the "all" list
4. Add to `cart_split.json` if not already there
5. `cd src && make`

### Room Verification Checklist

To verify a newly converted room:

1. Does `convert_room.py` produce `view.png` without errors?
2. Does `convert_scripts.py` complete without unresolved jumps?
3. Does `build_room.py` produce a bundle whose **non-script prefix** ≤ 2 048 bytes (or trigger streaming)?  The old cap was 4 352 B; reduced when the stack relocation reclaimed the upper bundle range.
4. Is the room registered in `ROOM_DEFS` and `regenerate_scripts.sh`?
5. Does `make` succeed with no overflow errors?
6. Does the room load in VICE without crashing?
7. Can ego walk around (walkboxes correct)?
8. Do object hotspots respond to verbs?
9. Does dialogue display correctly (messages in name bank)?

## Runtime Room Loading

On `game_change_room(room_id, spawn_x, spawn_y)`:

1. Look up room in `room_table[]` → bank, flags, mask info
2. Install bundle copier stub at $0340
3. **Phase 1**: Copy 1 page from ROMH to read bundle header at $0C20
4. **Phase 2**: Check bundle version and scripts:
   - If scripts present → **streaming mode**: set `ROOM_SCRIPT_BANK`, copy only non-script portion (reduced page count)
   - If no scripts → full copy (8 pages max = $0C20-$141F; cap used to be 17 before the upper range was reclaimed for the cc65 stack)
5. Parse header: geometry, entry/exit scripts, object/walkbox pointers
6. Load view (decompress ZX0 from ROM → bitmap at $2000)
7. Load mask (single room: copy/ZX0-decode from ROM → `$C000`; wide room: `load_wide_mask()` rebuilds the rolling 20-column window from the column-format mask)
8. Start entry script via VM

### Streaming Scripts

When the bundle exceeds RAM capacity, scripts stay in ROMH and are fetched on-demand:

- `ROOM_SCRIPT_BANK` ($CFE3) = EasyFlash bank
- `ROOM_SCRIPT_ROM_OFF_LO/HI` ($CFE4/$CFE5) = ROM address of scripts
- VM `FETCH_BYTE()` bank-switches per bytecode read
- Messages currently fetched from name bank

## PC-side tools

The tools, folder by folder, with notes on the ones you will reach for most:
[tools/README.md](../tools/README.md). The external programs to install:
[getting_started.md](getting_started.md) section 1.

## Build Determinism: png2prg is patched

`tools/third_party/png2prg` is png2prg 1.12 **plus a determinism patch**
(`tools/third_party/png2prg_build/`: patch, reproducible docker build, README).

Stock png2prg ranged over Go maps. On an image with no 4-colour cell it
picked the background (bitpair 00) from a randomly ordered list. Rooms 096
(the Part One card) and 088 got a different background from run to run.

On a legacy room (`build_room.py` stores black as $D021), a non-black pick
draws those pixels black. So the noise was a real, random art bug as well as
a source of byte diffs and shifting bank packing. Every other MI1 view was
already stable, and the patched binary produces exactly the same bytes for
those.

Consequences:

1. **A byte diff in `.view.zx2` / `.bundle` / the cart is now meaningful.**
   If the inputs did not change, investigate: some other step is
   nondeterministic (M0 of `docs/archive/plan_vanilla_and_recipes.md` sweeps for
   these).
2. **`game.lbl` and the `.crt` are still only valid as a matched pair from
   the same `make` run.** Any code change moves C globals. When staging a cart
   into `.claude/test/`, copy the `.lbl` next to it.
3. **Never replace `tools/third_party/png2prg` with a stock download.** Rebuild it with
   `bash tools/third_party/png2prg_build/build.sh`, and check it with
   `bash tools/third_party/png2prg_build/build.sh --check`.
4. **Checking reproducibility:** `python3 tools/checks/verify_repro.py --game
   mi1-ega` deletes every derived file in a scratch worktree, rebuilds it
   and the carts from the input and the decisions, and compares them with
   the current tree (about 45 minutes for MI1's three carts; `--vanilla`
   for the build without recipes).
   - `--carts cart1` is faster.
   - `--keep` followed by `--compare-only` recomputes the report without
     rebuilding.
   - `--overlay PATH` tests an uncommitted file.

   File classes and the known residuals live in
   `data/<game>/provenance.json`.
5. **Pinning only bitpair 00** (`-bitpair-colors N,-1,-1,-1`) is not a
   substitute for the patch. png2prg's free mode also guesses the order of the
   other three slots, and those choices compress better: over all MI1 views,
   pinning only the background costs +2,734 B after zx0.

## Source Assets: extracting the original game (`make unpack`)

SCUMM64 ships no game data. `make GAME=<game> unpack UNPACK_ARGS="--src DIR"`
extracts the user's original files into `data/<game>/unpacked/`, with the
game's own unpacker (`tools/unpack/unpack_v<scumm_version>.py`; MI1 is v4):

- **Input:** for MI1 EGA, `000.LFL`, `901-904.LFL` and `DISK01-04.LEC`, any
  letter case, in one directory.
- **Fingerprint:** the release is matched against `game.json`
  `extract.inputs` (file md5s) and recorded as `input_id` in
  `unpacked/unpack_report.json`; an unknown release is refused unless
  `--input-id NAME` names it (`docs/recipes.md` §5).
- **Output:** deterministic, and byte-identical to ScummPacker's for every
  `.dmp`/`.xml` it wrote (EN and IT, 4,464 files each). It also writes the
  images ScummPacker never produced (`BM.ppm`, `OI.ppm`, `zplane.pbm/.png`,
  decoded as ScummVM draws them) and copies the charsets to
  `unpacked/charsets/`.
- `unpacked/` is derived: it is not committed, and `make derived` rebuilds
  everything from it (`docs/getting_started.md`).

## Extracted Data Structure

Unpacked to `data/mi1-ega/unpacked/` by `tools/unpack/unpack_v4.py`. Per-room structure:
```
LF_XXX/
├── RO/                    # Room data
│   ├── HD.xml             # Room header (width, height, num_objects)
│   ├── BM.dmp             # Background bitmap (EGA compressed)
│   ├── BM.ppm             # ... decoded
│   ├── zplane.pbm/.png    # Z-plane mask, decoded (zplane2.* for a second plane)
│   ├── BX.dmp             # Walkbox polygons (binary)
│   ├── SA.dmp             # Scale data
│   ├── scripts/
│   │   ├── EN.dmp         # Enter script
│   │   ├── EX.dmp         # Exit script
│   │   └── LS_XXX.dmp     # Local scripts
│   └── objects/
│       └── XXXX_name/
│           ├── OBHD.xml   # Object header (position, walk-to, direction)
│           ├── OC.dmp     # Object script (verb handlers)
│           ├── OI.dmp     # Object image
│           └── OI.ppm     # ... decoded (state 1)
├── CO_XXX.dmp             # Costume data (actor animations)
├── SC_XXX.dmp             # Scripts
└── SO_XXX/                # Sound data
```

Global files in `data/mi1-ega/unpacked/`:
- `roomnames.xml` - Room ID to name mapping
- `dobj.xml` - Global object definitions
- `charsets/9NN.LFL` - the game's character sets (the vanilla panel font is drafted from one)
- `unpack_report.json` - counts, the input files' md5s and the matched `input_id`

## Intermediate Representation (IR)

JSON-based intermediate format used internally by the binary reader (`dmp_to_ir`).
The binary reader generates IR from .dmp files, then `parse_ir_file()` converts
it to MI64 bytecode. Pre-generated IR files exist in `data/ir/` for reference
but are not used by the current build pipeline.

## Build Process

### The three stages, and what each reads

1. `make unpack`: original files → `data/<game>/unpacked/` (the input).
2. `make derived` (`tools/build/rebuild_derived.py`, steps in
   `data/<game>/provenance.json` `rebuild`): input + port profile + the
   active recipe stack → every derived file under `data/<game>/` (rooms,
   scripts, object images, global scripts, catalogs). Records the stack in
   `data/<game>/.derived_stack`.
3. `make`: derived files → the cart. Refuses a stack other than the one
   recorded in step 2.

`provenance.json` classifies every file under `data/<game>/` (input,
derived, decision, ...), and `.gitignore` keeps the derived ones out of git.
Decisions live in the port profile (`game.json`, `patches.json`, ...) or in
a recipe (`data/<game>/recipes/<name>/`). The format, the layering rules and
`VANILLA=1` / `RECIPES=` / `WITHOUT=` are in `docs/recipes.md`, and the
newcomer walk-through is `docs/getting_started.md`.

### EasyFlash CRT Build

The build is handled by the Makefile which:

1. `build_obj_table.py` → `obj_table_gen.c`
2. `build_crt.py --gen-room-table` → `room_table_gen.inc`
3. Compiles C sources with cl65 using custom config (`c64_4000.cfg`) → `game_cc65.prg`
4. Builds ROM modules (actor, scroll, VM, bmptext)
5. Assembles startup code (`ef_startup_cc65.s`) → ROM bank files
6. Builds room bundles via `build_room.py`
7. Builds name bank via `build_name_bank.py`
   (a cart with `gscript_prune` also runs `tools/build/prune_gscripts.py`: the
   cart's reachable global scripts, repacked from the canonical blob into
   `build/<game>/<cart>.gscripts.bin`; `--report` lists kept/dropped)
8. Runs `build_crt.py` to pack everything into final `scumm64game.crt`

### build_crt.py Packer Phases

`ROOM_DEFS[]` in `build_crt.py` is the single source of truth for all
rooms in the cart. Each entry:

```python
{'scumm_id': 38, 'bank': 0, 'type': 'single', 'name': 'Lookout',
 'base': '../data/mi1-ega/rooms/room_038_lookout/room_038_lookout'}
```

Room `type` values: `'wide'` (scrolling, requires `mask_bpr`),
`'single'` (320x144), `'single' + 'fullscreen_layout': True` (320x200,
view uses full ROML).

Per-cart trims in `game.json` `carts[]`. MI1 cart 1 uses all four: cameo + pool_exclude +14.8 KB, drop_mask +7.4 KB,
gscript_cut +7.2 KB.

- **`cameo`** on a room entry: the room is on this cart only as the stage of
  a cutscene. `{"keep_local": [...], "objimg_drop": [...]}`. The kept
  scripts (entry, exit, the listed locals) must form a bytecode prefix.
  `cameo_trim_bundle()` cuts the bytecode at the first dropped script and
  appends one STOP. It repoints every dropped LS / object-script entry at that
  STOP, and blanks the messages the prefix never prints. A branch out of the
  prefix fails the build. `objimg_drop` removes those objects' images from
  this cart. The gscript prune still roots the whole room, so it stays
  conservative.
- **`drop_mask`** on a room entry: this cart ships the room without its
  z-mask. The room table loses `ROOM_FLAG_HAS_MASK`, so `load_wide_mask`
  turns masking off there and actors draw unmasked. MI1 cart 1 drops room
  10's mask (7.2 KB); cart 3 keeps it for the part-4 ending.
- **`view_only`** on a room entry: the room is only ever shown
  on this cart (a cutscene `loadRoom`, `tools/convert/room_graph.py`'s view-only
  rooms). The ego is never in it, so nobody can click its objects, and
  `build_crt` leaves the room's verb images (the icons its OC handlers bind)
  out of the catalog. Everything else about the room ships as usual. Loom
  cart 2: rooms 2, 20, 23 (1,800 B).
- **`verb_image_drop`** on a room entry: verb-image object ids
  this cart leaves out, for icons whose objects this cart's scripts keep
  untouchable whenever the ego is there. Loom cart 2: room 9 [276, 278], the
  egg and the distaff, which the endgame entry sets untouchable (600 B).
- **`gscript_cut`** on the cart: global scripts this cart never runs in play
  even though the reachability graph reaches them, such as another part's
  content hosted in the same rooms. `prune_gscripts.py` removes them from the
  roots, the graph and the bytecode closure, so scripts only they lead to go
  too. A start of a cut script is a no-op (index bank 0). MI1 cart 1 cuts the
  part-4 fight and ending.
- **`pool_exclude`** on the cart: costume ids that `actor_config.json` pools
  but that no script on this cart dresses an actor in during play.
  `render_npc_costume_pool()` drops them, and the AC table follows. A script
  that sets an excluded costume anyway draws the placeholder.
- **`carts`** on a planted row (`actor_animations.json`, not `game.json`):
  the carts the row ships on. Without it, a row ships on every
  cart that holds its room. So planting a room that two carts share filled
  both, and Loom cart 2 carried ~117 KB of cart-1 scenes. With it, every
  other cart leaves out the row's frames (`build_crt.planted_foreign_ids`,
  merged into `objimg_drop_ids`) and its RA row. An id that a shipping row of
  the same room also owns stays. A cart id that is not in `game.json` fails
  the build. The curation GUI stamps the cart being curated (`--cart`, else
  the cart whose freemap the meter reads) on a NEW row in a room that several
  carts hold. A re-bake keeps the row's `carts`. A row that a script on
  another cart can still play must list that cart too, or the actor shows as
  its sprite (or nothing) there.

**Sprite facing and flip.** Every stand/walk/talk row of a pooled costume
and of the ego's own bake is rendered as ScummVM draws that facing
(`render_costume.scumm_facing_render`, from `ClassicCostumeRenderer::setFacing`
+ `drawLimb`): row d = SCUMM64 facing d (0 E, 1 W, 2 S, 3 N) is SCUMM anim
`frame*4 + oldDir` (oldDir 1/0/2/3) drawn from the stored cels, flipped only
for West on a costume without the header mirror flag (which marks a costume
carrying its own West cels).  Curated chore frames use the same rule
(`anim_frames.sprite_mirror`).  The rows used to use
`render_anim`'s legacy default, which flips every facing but West: the E/W
rows cancelled it by reading the other facing's anim, but every S/N row was
mirrored (room 18's top-down CO_079 climbed north-west; most figures only
swapped hands).  The legacy default stays for planted figures and
`resolve_mirror`, which were curated against it.

**Unnamed room objects.** `build_room.py` drops an unnamed object with no
script, draw or `getDist` use, unless `position_targets.json` lists it (a
script walks to it or puts an actor at it).  A kept one keeps its walk point
and gets a 1 px hit-box at the origin, so it cannot steal a click.  Such
objects used to be dropped, or kept and then had their walk point
zeroed by the overlay-trigger filter (no handlers passed its stub test): room
18's climb anchors, the Scumm Bar cook's waypoints.

The packer runs five phases:

1. **Column packing** — wide-room columns into shared ROML banks (45 cols/bank)
2. **Bundle placement** — wide-room bundles in ROML tail or ROMH
3. **Mask packing** — wide masks into column-bank ROMH (`ROOM_FLAG_MASK_IN_ROMH`)
4. **Single-room packing** — ROML is the scarce side (~85% full vs ~43% for ROMH), so MASKLESS rooms drain into existing ROMH holes FIRST (`ROOM_FLAG_VIEW_IN_ROMH`, packed at each bank's ROMH high-water mark — incl. maskless *fullscreen* rooms, which the loader reads from `$A0+voh`). Only MASKED rooms stay in ROML (mask is welded to the view at `+$1400` by `mask_load_view`). Bundles go in ROMH; >8 KB bundles take a dedicated 16 KB bank, which is also the hard cap — the VM addresses a script's bytecode and messages as `(bank, 16-bit offset)`, so a bundle over 16,384 B fails the build. A room that busts it can hoist one of its local scripts into the global-script blob (which has no such cap) via the `global_script_adopt` section of `data/<game>/patches.json` (the script is renumbered into the global range; dispatch routes on the number and slot reaping on the bank, so no engine change is needed, but it is no longer killed when its room is left); room 25 went 16,940 B -> 11,326 B that way. A build-time read-back self-check re-reads every ROMH view/bundle and raises `PACKER OVERLAP` on any clobber.
5. **Column index** — per-room column→bank mapping in Bank 8 ROMH

`build_crt.py` hard-fails if any bundle is older than its source JSONs, so a bundle
regen always picks up changes.

### Cart Split

`data/cart_split.json` partitions rooms across multiple cartridges.
Cart 1 currently holds the Melee Island rooms; Cart 2 covers the rest
of the game.

### Bank Layout

Banks are **auto-assigned** by `build_crt.py`'s bin packer. Fixed system banks:

```
Bank  0:     Cart header + game code (ROML) / startup at $FC00 (ROMH)
Bank  2-3:   Game code overflow (ONCE segment, $BF00)
Bank  4:     Mask + room-bundle ROM module + coarse-shift speedcode (ROML; tail above it = pool gap)
Bank  5-7:   Game code overflow (copied to RAM at startup)
Bank  8:     Scroll ROM (ROML) + column index (ROMH)
Bank 17:     VM ROM module (16KB: ROML + ROMH)
Bank 18:     Bmptext ROM module (ROML) + data page (ROMH $A000-$ABFF:
             persist allowlist, conv_drawfamily code, OP_LDL/STL_INDEXED
             body at $A2BB (vm/conv_local_indexed.s), family table at $A400)
Bank 25:     Object name bank (ROML+ROMH; $FF tail = pool gap, end at $BFFA)
Bank 34-N:   Global scripts (ceil(images/2) banks; MI1 cart 1 = 7, pruned)
```

Room banks are dynamically packed:
- **Wide columns**: cross-room packed, 45 cols per ROML bank (shared across all wide rooms)
- **Wide masks**: bin-packed into shared banks with 256-byte-aligned offsets
- **Single rooms**: bin-packed by view+mask size, bundles in ROMH (same or orphaned bank)
- **Bundles**: placed in ROMH of view bank, or orphaned to an empty ROMH of another bank

Adding a new room: add an entry to `ROOM_DEFS` in `build_crt.py` and rebuild. The packer auto-assigns banks and prints the `room_table[]` for `game.c`.

Game code is copied from ROM banks to RAM at $0801 during startup.

## Limb Compositor Banks (multi-cell sprite actors)

Costumes listed in `data/<game>/limb_compositor.json` (MI1: the swordfighters
CO_044/045/087) are drawn at runtime from their own limb cels into up to three
hardware sprites (`docs/archive/design_runtime_limb_compositor.md`).  Their data lives
in whole EasyFlash banks:

```bash
python3 tools/graphics/limb_compositor.py emit      # make runs this when an input changes
# -> data/<game>/limb_compositor/{bank0.bin, bank1.bin, manifest.json}
python3 tools/graphics/limb_compositor.py measure   # sizes, layout keys, clip losses
python3 tools/graphics/limb_compositor.py cycles    # tools/graphics/limbcomp/compose.s on py65, every pose
```

* **What a bank holds.** The compositor code at `$8000-$8DFF`
  (`src/lc/lc_bank.s` → `src/lc_bank.bin`, copied in by `build_crt.py`; the
  `$0200` trampoline JSRs `$8000`), 16 page tables at `$8E00`, a header at
  `$9E00`, then one block per costume (pre-chewed anims, compact command
  bytes, cels, perfect hash, cell layouts; format in the "Bank emitter"
  comment of `tools/graphics/limb_compositor.py`).  All pointers are absolute CPU
  addresses, so an image works in any bank.
* **The code check.** `python3 tools/graphics/limb_compositor.py bankcheck` runs
  `src/lc_bank.bin` on py65 inside every emitted bank and compares each
  composed sprite block with the Python model (run it after touching
  `lc_bank.s`).
* **The gate.** `emit` reads each image back the way the runtime will
  (`BankReader`): its own limb engine must reach exactly the model's poses,
  every pose's hash lookup must return the model's layout, every cel must read
  back, and no 4-cell pose may lose more than the costume's `clip_px`.
* **Placement.** `build_crt.py limb_compositor_banks()` ships a bank when one
  of its costumes is put in a room the cart has (rooms derived from the
  scripts; MI1: 44/49/60, cart 1 only), numbering banks from the top of the
  cart down (cart 1: 63, 62).  Both `build_all_room_chips` callers reserve
  them, and write the `LC` directory (costume → bank) to bank 8 ROMH `$AF80`
  for the engine (`game/lc_draw.s`).  A manifest whose input signature is
  stale stops the build.
* **Free space** between the data and the code window is held back from the
  gap packers for now (offering it reshuffles object images).
