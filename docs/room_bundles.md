# Room Bundle Format (`.bundle`)

This document describes the current SCUMM64 room asset outputs and runtime bundle format.

## Overview

`tools/build/build_room.py` produces:

- `room_XXX_name.bundle` (SCUMM64 v6 runtime bundle)
- `room_XXX_name.wide` (wide/scrolling rooms only, uncompressed column-major view)
- `room_XXX_name.view.zx2` (single-screen rooms only, compressed view)
- `room_XXX_name.mask.bin` (mask data)

The `.bundle` contains logical room data used at runtime (objects, walkboxes,
script metadata/bytecode, name table, actor→object map, local-script index).
View and mask assets are stored separately and packed by `build_crt.py`.

The runtime accepts versions 1..`ROOM_BUNDLE_VERSION_MAX`. The MAX is defined
in `src/gfx/bmpactor_rom.c` and **must be bumped whenever the writer version
is bumped** — missing the cap silently rejects newer bundles
(`current_room_objects = 0`, no hotspots).

## SCUMM64 v8 Bundle Layout

All multi-byte values are little-endian.

### Header (45 bytes)

| Offset | Size | Field | Description |
|--------|------|-------|-------------|
| 0x00 | 4 | magic | `"MI64"` (ASCII `4D 49 36 34`) |
| 0x04 | 1 | version | `7`, or `8` when `scenery_count != 0` |
| 0x05 | 1 | room_id | Room ID |
| 0x06 | 2 | width | Room width (pixels) |
| 0x08 | 1 | height | Room height (clamped to 255) |
| 0x09 | 1 | num_views | `ceil(width / 160)` |
| 0x0A | 1 | num_objects | Object count (excludes terminator) |
| 0x0B | 1 | num_walkboxes | Walkbox count |
| 0x0C | 2 | flags | Room flags |
| 0x0E | 4 | scale_y[4] | Y thresholds |
| 0x12 | 4 | scale_val[4] | Scale values (255 = 100%) |
| 0x16 | 2 | entry_script | Offset in script bytecode (`0xFFFF` = none) |
| 0x18 | 2 | exit_script | Offset in script bytecode (`0xFFFF` = none) |
| 0x1A | 2 | scripts_offset | Offset from bundle start to script bytecode |
| 0x1C | 2 | scripts_size | Script bytecode length |
| 0x1E | 1 | obj_scripts_count | Object verb script entry count |
| 0x1F | 2 | obj_scripts_offset | Offset from bundle start to object script table |
| 0x21 | 2 | name_table_offset | Offset to object-name table (`0` = none) |
| 0x23 | 2 | verb_script | Offset of verb dispatcher in bytecode (`0xFFFF` = none) |
| 0x25 | 1 | actor_obj_count | Actor→object map entry count (`0` = none) |
| 0x26 | 2 | actor_obj_table_offset | Offset to actor→object map (`0` = none) |
| 0x28 | 1 | ls_count | Local-script count (`0` = no LS table) |
| 0x29 | 2 | ls_table_offset | Offset to LS table (`0` = none) |
| 0x2B | 1 | gate_count | Parent-gate entries; table ends at `obj_scripts_offset` |
| 0x2C | 1 | scenery_count | v8 short rows; table ends at `scripts_offset` |

### Payload Order

Immediately after the 45-byte header:

1. Object table (`11 * num_objects` bytes) + 11-byte zero terminator
2. Scenery table (`5 * scenery_count + 2` bytes; absent if count is 0)
3. Walkbox table (`17 * num_walkboxes` bytes)
4. Name table (variable length; absent if `name_table_offset == 0`)
5. Actor→object table (`6 * actor_obj_count` bytes; absent if count is 0)
6. LS table (`3 * ls_count` bytes; absent if count is 0)
7. Object script table (`5 * obj_scripts_count` bytes)
8. Script bytecode (`scripts_size` bytes)
9. Optional message section (rarely populated; messages live in the name bank,
   see "Runtime Loading Notes")

### Object table entry (11 bytes)

`obj_id (u16) | x (u16) | y (u8) | width (u16) | height (u8) | walk_x (u16) | walk_y (u8)`

A trailing all-zeros 11-byte terminator follows the table; readers stop on
`obj_id == 0`.

### Walkbox entry (17 bytes)

`ul.x, ul.y, ur.x, ur.y, lr.x, lr.y, ll.x, ll.y, flags, adj[0..7]`

All bytes; coordinates are half-scale (game-X). `flags` bit 7 = INVISIBLE
(locked). The engine defines `BOX_SIZE = 17`, `BOX_FLAGS_OFF = 8`,
`BOX_NUM_ADJ = 8`. Adjacency comes from the original SCUMM BOXM
connectivity matrix (`convert_room.py::parse_box_matrix`); 8 slots cover
the maximum matrix-truth degree game-wide (room 58 box 4).

### Scenery table (v8, 5 bytes per row)

`obj_id (u16) | x (u16) | y (u8)`, followed by a **2-byte zero terminator**.

Bytes 0..4 are byte-identical to the first five of an 11-byte object row, so the
engine's two scanners keep the same id compare (offsets 0/1) and x/y access
(offsets 2/3/4) — only the **stride changes from 11 to 5**. The terminator lets
them reuse the long table's loop verbatim (it stops on `obj_id == 0`, reading
only offsets 0/1).

There is no offset field. The table sits **immediately after the object table's
11-byte terminator**, so its base is `45 + (num_objects + 1) * 11`. That
placement is what makes the feature nearly free on the engine side: a scanner
walking the object table is, at the moment it reads the terminator, already
11 bytes short of the scenery base — so it steps over the terminator and
rescans at stride 5, with no pointer to load, no header field to read and no
arithmetic. `scenery_count` (header byte `0x2C`) only gates whether to bother.

Consequently the scenery table is the **only** thing that moves the walkbox
table, and the walkbox base is the one section base the engine computes rather
than reading from the header (`gfx/bmpactor_rom.c`); it simply gains
`5 * scenery_count + 2`. Every other section is addressed by an absolute header
offset, so nothing else changes.

**What goes here.** Metaroom scenery (the forest, the hell maze, the closeup
animation rooms) is in the object table for one reason: `drawObject(obj, x, y)`
repositions it and the positioned objimg blit reads the position back. Those two
consumers — `gfx/conv_drawobj.s` and `game/objimg_dirty.s::blit_positioned` —
touch only `obj_id/x/y`, so the other six bytes (`width`, `height`, `walk_x`,
`walk_y`) are dead weight in the 2048-byte RAM prefix.

**The rule for shortening a row — get this wrong and a puzzle dies silently.**
ScummVM's v4 `o5_drawObject` also shifts `walk_x`/`walk_y` **by the draw delta**,
and `getObjectXYPos()` returns that shifted point *unclamped*. MI1's forest
depends on it: obj 668's walk point ends up at (169,111), off the right edge of
the 160-wide room, and SC_002's `getDist(ego, 668) <= 16` gate is the only path
to the Sword Master. So an
object may be shortened only when **nothing can read the six dropped bytes**:

- no name (nothing to show on the sentence line or hover),
- no object verb script,
- no walk-to point in the room data,
- no `object_defs.json` flags (pickupable, person, …),
- **not in `data/<game>/position_targets.json`** — the whole-game scan produced by
  `tools/unpack/extract_position_targets.py` from the IR (see `regenerate_scripts.sh`).

`build_room.py::split_scenery_objects` applies exactly that test, and
`tools/unpack/extract_position_targets.py` regenerates the exclusion list.

Engine side: `gfx/conv_drawobj.s` falls through to `_conv_draw_scenery` (kept in
the Bank-18 **ROMH** `CONVDRAW` segment, which has ~400 B spare, because
Bank-18 ROML is byte-tight — the ROML side pays only a 3-byte `jmp`), and
`game/objimg_dirty.s::blit_positioned` switches `dd_stride` from 11 to 5 and
rescans. Both keep their existing id compare and x/y reads unchanged.
`ROOM_BUNDLE_VERSION_MAX` must be >= 8 or a v8 bundle is silently rejected. Because the
long list is what ships, the **parent-gate table's room-object indices** and the
runtime **untouchable mask** (`$CEC4`, also index-keyed) are computed over it and
stay consistent. Two things that look related but are not affected: the
`drawObject` same-bbox family clear uses a build-time baked table, not a runtime
rectangle scan (`gfx/conv_drawfamily.s`), and `putActorAtObject` is resolved at
build time from the static room data.

A room with no qualifying objects emits no table and stays version 7, byte-for-byte.

### Name table

`[count: u8]` followed by `count` entries of
`obj_id (u16) | PETSCII name | 0x00`.

**Object ids in `[compact_id_base, max_objects)` (20..235 for MI1 EGA) are
deliberately NOT emitted here.** `obj_get_name()` (`src/game/objects.c`) routes
that window to the **ROM name bank** instead, because only that copy carries the
`\x01 <var>` count/name escapes that `name_expand_escapes()` resolves ("### pieces
of eight"). `bundle_get_name()` (`src/game/verb_dispatch.s`) has exactly one
caller and it is the *else*-branch of that test, so entries in the window can
never be read. This table lives in the bundle's RAM-resident prefix, which the
ROMH copier caps at **8 pages ($0C20-$141F, 2048 B)**, so those entries were pure
dead weight — a third of all name-table bytes game-wide (1746 of 5252) before
`build_room.py::serialize_name_table` started filtering them.

What the table still carries: **actor** names (ids `< compact_id_base`, from
`actor_obj_map.json` — SCUMM shares one id space with objects and SCUMM64's VM
discards `actorOps Name`), and **room-only** object names (ids `>= max_objects`,
including the pool-remapped `>= 40000` ids), which have no ROM name-bank entry.

### Actor→object table entry (6 bytes)

`actor_id (u8) | obj_id (u16) | walk_x (u16) | walk_y (u8)`

### LS table entry (3 bytes)

`script_num (u8) | offset (u16)`

`offset` is into the bundle's bytecode region. Used by `OP_START_SCRIPT_V`
to dispatch `startScript(varN, [args])` where the variable resolves to a
SCUMM-room-local script ID (≥ 200).

### Object script table entry (5 bytes)

`obj_id (u16) | verb_id (u8) | offset (u16)`

`offset` is into the bundle's bytecode region.

## Sidecar Asset Formats

### `.view.zx2` (single-screen rooms)

ZX0-compressed 7201-byte view payload:

- Bitmap: 5760 bytes
- Screen RAM: 720 bytes
- Color RAM: 720 bytes
- Background color: 1 byte

### `.wide` (wide rooms)

Uncompressed column-major format:

- Byte 0: background color
- Bytes 1+: `N * 180` bytes, where `N = ceil(room_width / 8)`

Each column is 180 bytes:

- 144 bitmap bytes (18 rows × 8)
- 18 screen bytes
- 18 color bytes

### `.mask.bin`

Mask binary format (what the converter writes):

- Byte 0: `y_start`
- Byte 1: `y_end`
- Bytes 2+: bitpacked row data

For single-screen masks, row width is 20 bytes (160 pixels).
For wide masks, row width is `ceil(room_width / 8)` bytes.

The cart does not ship a wide mask in this form.  `build_crt.py` re-encodes
it per byte-column (`tools/build/mask_columns.py`): `y_start, y_end` (clamped to 144 rows), `fill`, a `u16` offset per
column, then per column `top_len, top_val, mid_len, bot_val, mid[]` — a
solid run, a raw middle, a solid run.  The runtime (`gfx/mask_wide_rom.s`)
decodes one column per 8-px scroll step into a rolling 20-column window.
The build decodes every placed mask back and compares it with this file.
Single-screen masks ship as they are (ZX0-packed where flagged).

### `.objimg` (object-image patches)

Per-room object graphics for `drawObject` visual state, produced by
`tools/graphics/gen_object_patches.py`. Stored as a **sidecar** (NOT in the `.bundle`,
which is RAM-loaded with a ~5 KB cap; a room's patches can be ~10 KB), packed
into ROM by `build_crt.py`. The sidecar is stored **UNCOMPRESSED** (Option A):
the C64 runtime reads a single object's cells **directly from ROM** via one
EasyFlash bank-switch — no decompression (there is no spare ~26 KB RAM buffer
to inflate the forest's per-room stream). `build_crt.py` splits the sidecar
into its per-object blobs and packs **each object whole** into one bank's
reclaimable free space (a single object is ≤ ~3.2 KB, so it always fits one
gap; no cross-bank object). The old `.objimg.zx2` per-room zx0 stream is
retired.

A patch is the set of C64 cells that change when an object is drawn over the
empty room view (generated by composite-then-diff against the bare `BM`). All multi-byte values little-endian.

**Two sidecar-wide gotchas, both found packing room 39 (the hell maze, 52
objects / ~70 KB — the largest in the game):**

- The index's `blob_offset` was a `u16`, which room 39 overflowed. `"OL"` is
  the same file with a `u32` offset; the BLOBS are byte-identical and the
  runtime never reads this index (`build_crt.py` re-packs the blobs into the
  on-cart `OG` index), so the long form costs no engine change. Emitted
  automatically, only when needed — every other sidecar stays `"OB"` and is
  not rewritten.
- `$D021` is a single register the ENGINE owns, so these cells must be encoded
  against the background the room view already fixed. A WIDE room's loader pins
  `$D021` to `WIDE_ROOM_C64_BG` (0) and `build_crt.py` strips the view's own
  background byte, so `gen_object_patches.py` now pins bitpair 00 for wide
  rooms (`--bg` overrides) and repairs infeasible cells with the same
  `repair_global_background()` pass `build_room.py` runs on the view. Without
  it, room 39's composites quantized to background 8 and every bitpair-00
  pixel silently changed meaning at runtime. The **colour space must match the
  view's too** (`--colorspace`, `COLORSPACE_YUV_ROOMS` in
  `regenerate_rooms.sh`) — objects and background are otherwise matched
  against different palettes.

```
Header:
  2  magic       "OB", or "OL" when the blob area exceeds 64 KB (see below)
  1  room        room id (low byte)
  1  count       number of objects with an image
Index (count entries, 4 bytes each — 6 under "OL"):
  2  obj_id
  2  blob_offset  offset from the blobs base (just past the index) to this
                  object's blob.  u32 under the "OL" magic.
Blobs (count entries):
  1  col0         bbox origin, global cell column (0..ceil(W/8)-1)
  1  row0         bbox origin, cell row (0..24)
  1  cols         bbox width in cells
  1  rows         bbox height in cells
  2  changed_cnt  number of changed cells (u16: large objects exceed 255)
  changed_cnt x (22 bytes each):
    1  col        absolute global cell column
    1  row        absolute cell row
    8  bitmap     8 C64 bitmap bytes for the cell  (OBJECT — drawn on show)
    1  screen     screen-RAM nibble pair           (object)
    1  color      color-RAM nibble                 (object)
    8  bg_bitmap  8 C64 bitmap bytes               (BACKGROUND — blitted on hide)
    1  bg_screen  screen-RAM nibble pair           (background)
    1  bg_color   color-RAM nibble                 (background)
```

**On the cart the blobs are re-packed** (`build_crt.py`; sidecars on disk keep
the 22-byte cells above).  The cell count is the low 12 bits of `changed_cnt`;
the top four bits are format flags (`gfx/objimg_draw.s` is the only decoder,
`build_crt.objimg_unpack` its build-side mirror, and a gate decodes every blob
back out of the assembled cart):

| Bit | Name | Meaning |
|---|---|---|
| 15 | v2 | no background half: 12-byte cells (never-hidden objects, `strip_objimg_bg`) |
| 14 | v3 | background half replaced by an index into a per-room table; 3 more header bytes `table_bank u8, table_off u16` (`dedup_objimg_bg`) |
| 13 | v3 idx2 | the v3 index is 2 bytes, not 1 |
| 12 | solid | a solid-cell section follows: `solid_off u16, solid_cnt u8` after the header (offset counted from that extension), then the normal cells, then `solid_cnt` cells whose 8 bitmap bytes were equal, stored as one fill byte (`col,row, fill, screen, colour` + the format's background half or index; 7 bytes shorter).  Both runs are (col,row)-sorted.  Lossless |

Notes:
- Each cell stores BOTH the object pixels and the bare-background pixels. Showing
  an object blits the object half; hiding it (setState `state & 0x0F == 0`) blits
  the background half to restore the room view — no view reload, works for both
  single-screen (zx0 view) and wide (`.wide`) rooms. The generator gets the
  background for free from composite-then-diff (it decoded the bare `BM`).
- Cells carry **absolute** `(col, row)` (not a bbox-relative index) so they are
  overflow-safe for the largest objects (e.g. 27×15 = 405 cells) and for wide
  rooms whose global columns run to ~80.
- Objects whose image equals the background diff to **`changed_cnt == 0`** and
  are still listed (the v4 two-state "empty" twin) so the runtime knows the
  bbox to restore when erasing.
- `col` is a room-space global column; for wide/scrolling rooms the runtime
  translates it to a screen position using the current scroll.
- The whole sidecar round-trips byte-exactly (the generator self-checks via
  `verify_sidecar`).

#### On-cart layout (per-object index)

`build_crt.py` does **not** store the sidecar as a unit. It parses the per-object
sub-index, packs each object's self-contained blob (`col0,row0,cols,rows |
changed_cnt | cells`) into reclaimable ROM, and writes a per-object lookup so the
runtime can map a single object with zero indirection. The lookup ("OG" index)
lives at **bank 8 ROMH offset `$1000`** (CPU `$B000` in 16K mode):

```
magic  "OG"
per room:
  scumm_id  u8
  num_objs  u8
  num_objs x { obj_id u16 | bank u8 | offset u16 }
terminator: scumm_id = 0
```

- `offset` is the **combined 16K-window offset**: `0..8191` → `$8000+offset`
  (ROML), `8192..16383` → `$A000+(offset-8192)` (ROMH). The runtime maps `bank`
  in 16K mode (`$DE00=bank`, `$DE02=$07`) and reads the blob at `$8000+offset`.
- **No size** is stored — each blob is self-describing via its `changed_cnt`.
- Objects are listed in the room's original object-table order (preserved for
  future draw/z-ordering).
- `build_crt.py` keeps two build-time guards: a `$FF` safety net (every byte the
  packer claims is free must actually be `$FF` before any write) and a
  read-back self-check (every indexed object must equal its source blob).

## Input Directory Structure

```
room_XXX_name/
├── room.json        # Required
├── scripts.json     # Optional (placeholder script block used if missing)
├── objects.json     # Optional (empty table if missing)
├── walkboxes.json   # Optional (empty table if missing)
├── scale.json       # Optional (falls back to SA.dmp/defaults)
├── view.png or view_*.png
└── mask.png / mask_*.png / zplane.png (optional)
```

## Build Commands

```bash
# Build room assets (bundle + sidecars). Default output path is
# <room_dir>/<room_dir_name>.bundle — exactly where build_crt.py reads,
# so -o is rarely needed.
python3 tools/build/build_room.py data/rooms/room_033_archway/

# Build to a specific bundle path (rarely needed)
python3 tools/build/build_room.py data/rooms/room_033_archway/ -o /tmp/room_033.bundle

# Validate only
python3 tools/build/build_room.py data/rooms/room_033_archway/ --validate-only

# Verbose + bundle dump
python3 tools/build/build_room.py data/rooms/room_033_archway/ -v --dump-bundle
```

## Runtime Loading Notes

- Bundle is copied into RAM buffer at `0x0C20` during room change.
- Runtime validates magic (`MI64`) and rejects `version > ROOM_BUNDLE_VERSION_MAX`.
- Script/message text is sourced from the name/message bank
  (`data/name_bank.bin`, Bank 25); the optional message section in the
  bundle is rarely used.
