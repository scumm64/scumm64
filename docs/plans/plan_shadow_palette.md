# Shadow palette: faithful `roomOps` SetPalColor flashes on the C64

**Status**: M0 prototype only (`tools/graphics/shadow_pal_tags.py`;
measured on MI1 room 89, works close-up). M1-M6 not started. Static
alias-branch RoomColor remaps are handled separately, by
`gen_room_color_variants.py`.
**Scope**: converter (tag extraction + one new opcode), cart packer (one ROM
blob per remapping room), engine (a tag walk in a cold bank).  No RAM
snapshot of screen/colour RAM, no extra view copies.

---

## 1. What SCUMM does

`roomOps` sub-op 4 on small-header games (MI1 EGA, Indy3, Loom EGA) is
`_shadowPalette[b] = a` (`engines/scumm/script_v5.cpp:2399-2415`).  On EGA
that table is a **hardware palette remap**: `updatePalette` shows colour `i`
as `_currentPalette[_shadowPalette[i]]` (`palette.cpp:1698`), so the whole
screen recolours at once — background, objects, actors, verbs and text.  It
is reset to identity by `startScene` (`room.cpp:124`), and scripts restore it
in their EX script anyway.

Only the last write before a `breakHere` is ever seen; scripts set several
slots in a row and yield.

MI2 (VGA, big header) gets the same looks through other sub-ops: 4 =
setPalColor RGB, 8 = darken a slot range, 11 = RGB intensity, 12 = shadow,
16 = cycle speed.  Same visual class, different data; phase M6.

SCUMM64 drops every one of these today (`tools/convert/scumm2mi64/ls.py`, `room_ops`
branch handles only sub-ops 1 and 3).

## 2. Where it is used (original scripts, 2026-11-15 scan)

| Effect | MI1 | Indy3 | Loom | MI2 |
|---|---|---|---|---|
| short flash / pulse of 1-5 slots | room 89 LS_200/201 (firework light on the faces) | room 77 LS_202, 13 LS_203, 12 LS_201 | room 2 LS_203/204 (sky pulse), SC_44 intro (slot 15 ramp) | room 17 graves lightning LS_203-205 (sub-op 8), room 79 |
| every slot to one colour and back | SC_147 (fade/flash ramp, 9 calls from SC_105), room 29 LS_209 | — | — | — |
| fades | SC_147 | SC_90/110 | — | SC_165, room 103 credits, rooms 4/5 |
| looping colour cycles | SC_169/170 (rooms 39/65), room 48 LS_200 | rooms 79/80 | — | room 60, 36 |
| static on room entry (bakeable) | rooms 63/84 | rooms 69/75/90 | room 68 | many EN/EX |

Re-run the scan with the snippet in §8.

## 3. Why a runtime "C64 colour A -> B" table is not faithful

SCUMM64 quantises EGA -> C64 at build time (retropixels, then png2prg into
multicolour cells), so at runtime the EGA slot behind a nibble is gone, and
the mapping is neither one-to-one nor per-colour:

- room 89: EGA 3 (cyan) and EGA 11 (light cyan) both became C64 cyan, but
  LS_201 sends them to different colours (light red and light grey);
- EGA 8 (dark grey, 1610 px) shares C64 colour 11 with part of the light;
  a table on 11 would flash the clothes;
- EGA 1:1 dithers (light cyan on dark grey) are half the C64's horizontal
  resolution — the conversion collapses each pair to one colour.

`docs/archive/plan_sky_and_palette_fixes.md` §5 reached the same conclusion for
`RoomColor`.  The fix is to keep the provenance from the build.

## 4. Design

### 4.1 Build time: provenance tags

For every room whose scripts (or the globals they start) remap literal slots,
`shadow_pal_tags.py`:

1. decodes the **shipped** view (`.view.zx2`) and checks it reproduces
   `view.png` pixel for pixel;
2. lays it over the conversion's own EGA source
   (`bg_curation.source_indices`, RoomColor bake included);
3. for each colour nibble (screen hi = bitpair 01, screen lo = 10, colour RAM
   = 11) counts the EGA slots its pixels came from, and tags the nibble with a
   remapped slot when that slot **dominates** it, or when the nibble **wears
   the slot's C64 colour** and the slot supplies ≥ 25 % of its pixels (the
   dither rule; without it room 89's clothing stayed cyan with the light
   off);
4. builds the room's 16-entry EGA -> C64 table `c64_of`: the colour the
   conversion gave the slot's *whole* pixels (both EGA px of the pair are
   that slot) when it has ≥ 32 of them, else the nearest colour in the room's
   curated C64 palette.  Counting straddling pairs let dithers vote and made
   EGA 2 -> black in room 89, which LS_200 uses for its green bursts.

The slots are literal even when the colours are not (room 89 LS_200 picks
2/3 then 10/11 at random), so the tag set is static; the target colour is
looked up at runtime in `c64_of`.

### 4.2 Runtime: the walk

State: `shadow[16]` (SCUMM's own table; identity on room change) and
`last[16]` (the C64 colour last written per slot) — 32 B.

New opcode `OP_SHADOWPAL slot, colour` (colour literal or var): updates
`shadow[slot]`, sets a dirty flag.  Once per pass, when dirty (this coalesces
the several writes before a `breakHere`, which is all SCUMM ever shows), walk
the room's tag list from ROM:

```
for each tagged nibble (cell, position, slot, original):
    want = shadow[slot] == slot ? original : c64_of[shadow[slot]]
    live = current nibble
    if live == original or live == c64_of-of last[slot]:   # overlay guard
        write want
last[*] = shadow[*]
```

Restoring is the same walk with the identity table.  **No snapshot**: the
originals come from the cart, either inside the tag list (single-screen and
fullscreen views, whose data is compressed and not random-access) or from the
room's raw ROM columns (wide rooms, §4.4).

The guard leaves anything drawn over the view alone (object images, planted
frames, text): their nibbles match neither the original nor the last flash
colour.  An overlay whose own colour equals one of them is the only false
match.

### 4.3 Things that write originals behind the walk's back

While `shadow` is not identity, these restore un-flashed nibbles:

- `objimg_erase_object*` (an object image's background half);
- `bmptext` restore of a text rectangle;
- the wide-room column loader (`scroll_rom.s`) on every coarse step.

Each needs one test: "shadow not identity -> set dirty" (or, for the column
loader, apply the column's tags directly).  Outside a flash the cost is one
`lda/beq`.  Self-healing within a pass is acceptable for erase and text; the
column path should apply in place to avoid a one-frame unflashed strip.

### 4.4 Wide rooms

Columns are raw in ROM (144 bitmap + 18 screen + 18 colour B, `docs/
architecture.md` "Column-Level Packing"), so a wide room's tags need no
originals: the walk reads them from the column slot.  Rooms where most of the
view is remapped (Loom room 2: slots 0/1/9/11/15, ~92 % of a 960 px room)
want an inverted encoding ("all nibbles except") and black on bitpair 00 is a
`$D021` write.

### 4.5 Every slot at once (SC_147, room 29 LS_209)

A variable slot (`_shadowPalette[Local0] = …` over all 16) needs no tags:
fill screen/colour RAM (and `$D021`) with `c64_of[c]`; restore by reloading
from the cart — fullscreen rooms re-run the stream-2 decode (screen+colour is
already its own zx0 stream, `roomload_rom.c` fullscreen path, staged through
`$C000`), 18-row rooms need screen+colour split into their own stream the
same way, wide rooms re-read 40 columns x 36 B.  Unlike the tag walk this
clobbers overlays, so it needs an object redraw afterwards.  Separate
milestone (M5).

### 4.6 Deliberate gaps

- **Actors.** SCUMM's remap recolours hardware-sprite actors too.  A 16-entry
  table on the sprite colour registers could follow later; not in scope.
- **Verb panel / text.** Not remapped.  Room 89 is fullscreen, no panel.
- **Bitpair 00.** Room 89 has 86 remapped EGA half-pixels on bitpair 00
  (fullscreen background is forced black); they stay black.  When a remapped
  slot *is* a room's background colour the walk writes `$D021`, and the
  extractor must check no unremapped slot shares bitpair 00.
- **Looping cycles** (Indy3 79/80, MI1 SC_169/170) would work but rewrite
  every pass; decide per room on cost.

## 5. Prototype results: MI1 room 89

```
SCUMM64_GAME=mi1-ega python3 tools/graphics/shadow_pal_tags.py --room 89 \
    --preview /tmp/p89 --state 3=2,10=2,11=2 --state 3=11,10=11,11=11
```

| | |
|---|---|
| view | fullscreen (25 rows), decode == `view.png`, 0 px off |
| slots (from LS_200/201) | 3, 10, 11 — the firework light on Guybrush's and Elaine's faces and clothes, **not the sky** |
| tagged | 190 / 1000 cells; 157 screen-hi, 46 screen-lo, 4 colour-RAM nibbles |
| C64 px wholly from a remapped slot that follow the remap | 526 / 541 (97.2 %) |
| other-slot px dragged along | 45 (8.3 % of the remapped area; 2.2 % before the dither rule) |
| blob v0 | 597 B raw, 278 B zx02 |
| estimated walk | ~190 cells x ~50 cycles ≈ 10k cycles, under a frame |

The `--preview` PNGs put the EGA ground truth (`*_ega.png`, the source with
the same shadow state) next to the C64 view rendered from the tags alone; for
the LS_201 "light off" state, the LS_200 white flash and the green/cyan bursts
they match by eye.  The blob round-trips (decoder in the tool) to the same
tags and originals.

Blob v0 (prototype only; engine format is M1's decision): `'SP' 0 nslots
slot[] c64_of[16] count16`, then per tagged cell `delta u8 (255 = skip)`,
`classes u8` (2 bits per position: 0 untouched, n = slot[n-1]), `orig screen
u8` if a screen nibble is tagged, `orig colour u8` if colour RAM is.

## 6. Cost

- ROM: ~300 B compressed per room like 89 (wide rooms less per cell, no
  originals).
- RAM: 32 B state + a dirty bit.  Tags are read from ROM in place.
- Code: the walk + opcode in Bank 18 (cold); the three dirty hooks in §4.3
  are a few bytes each in their current homes.  `OPCODE_SIZES` must get the
  new opcode (critical converter invariant).

## 7. Milestones

- **M0 DONE** — extractor, metrics, previews (room 89).
- **M1** — converter: `room_ops` sub 4 with literal slot -> `OP_SHADOWPAL`;
  tag blob per room emitted by the room build; cart packer places it and the
  room info points at it.  Stub out the bare `YIELD` loops SC_169/170 become
  without it until M5/M6 cover them.
- **M2** — engine walk + opcode; VICE-verify room 89 against ScummVM.
- **M3** — §4.3 hooks (erase, text, column loader).
- **M4** — wide rooms (Loom room 2), inverted encoding, `$D021` slot.
- **M5** — every-slot path (SC_147 / LS_209) with reload-from-cart.
- **M6** — MI2: sub-ops 8/11/4 as per-slot-group C64 brightness ramps over
  the same walk (graves lightning, credits, fortress).

Open: blob home (bank-8 table vs next to the view), tuning of `PURE_MIN` /
`WEAR_MIN` per room (the extractor reports the trade), Indy3 rooms 12/13/77
once converted.

## 8. Corpus scan snippet

```python
import sys, collections; sys.path.insert(0, 'tools'); import toolpath
import scumm_reader as sr          # run with SCUMM64_GAME=<game>
c = collections.Counter()
for kind, key, insts in sr.iter_all_scripts():
    for i in insts:
        if i.get('type') == 'room_ops':
            c[(i['sub'] & 0x1F, kind, key)] += 1
```
