# Sky colours: black skies and the missing `RoomColor` remap

**Status**: IMPLEMENTED in another form. Room 33's night palette comes from
`room_color_bake` (`game.json`, `tools/graphics/room_color_bake.py`); the rooms 17/87
sky from `bg_curation.json` (yuv, bgcolor 0); per-room bgcolor is in
`build_room.py` (forced or `"auto"`); forest 215's RoomColor from
`gen_room_color_variants.py`; SetPalColor moved to
`docs/plans/plan_shadow_palette.md`. Not done, and not needed while curated
rooms use black: the engine's per-room `$D021` poke. Runtime `_roomPalette`
switching is out of scope.
**Scope** (as planned): three data/converter patches. No VM opcode, no bundle
format change, no ROM cost.

Reported symptoms:

- Room 33 (archway/dock) shows an unnatural bright-green band at the sea horizon.
- Room 87 (`seamonkey`, the ship after the "Part Two" title card) and room 17
  (`sh_crows`, the crow's nest with the Jolly Roger) show a **black** sky where
  the original has a blue one.

These are **two unrelated defects**. Room 33 is a missing SCUMM feature; the two
ship rooms are a build-pipeline bug. They are documented together because both
fixes land in the same place (`regenerate_rooms.sh` + `build_room.py`).

---

## 1. Root causes

### 1.1 Room 33 — dropped `roomOps` sub-op 2 (`RoomColor`)

SCUMM v4 recolours rooms with `roomOps` sub-op 2. In ScummVM
(`engines/scumm/script_v5.cpp:2384`) it is:

```cpp
	case 2:		// SO_ROOM_COLOR
		if (_game.features & GF_SMALL_HEADER) {
			...
			_roomPalette[b] = a;
			_fullRedraw = true;
```

`_roomPalette` is a 16-entry **EGA-index → EGA-index** remap consumed at draw
time inside `Gdi::drawStripEGA` (`engines/scumm/gfx.cpp:3950-4007`). It is reset
to identity on every `startScene()` (`engines/scumm/room.cpp:121-125`), so the
room's ENTER script re-applies it on each entry. It affects the room background
and object images only — never actors, verbs or text.

SCUMM64's converter implements only sub-ops 1 (`roomScroll`) and 3 (`setScreen`);
everything else falls off the end of the `if/elif` chain in
`tools/convert/scumm2mi64/ls.py:2814` and `tools/convert/scumm2mi64/oc.py:1281` **with no `else`
branch and no warning**. There is no `OP_ROOMOPS` in the VM at all. So SCUMM64
renders room 33's raw, never-remapped EGA art.

Room 33's ENTER script (`src/deprecated/decompiled/LF_033/EN.txt`) is the
heaviest user in the game, and it is a two-state remap keyed on `Bit[123]`:

| art index | EGA colour | `Bit[123]` clear (sunset) | `Bit[123]` set (night) |
|---|---|---|---|
| 10 | light green | → 3 cyan | → 9 light blue |
| 2 | green | → 6 brown | → 9 light blue |
| 13 | light magenta | → 6 brown | → 3 cyan |
| 5 | magenta | → 12 light red | → 3 cyan |
| 15 | white | → 7 light grey | → 11 light cyan |

`Bit[123]` is latched to 1 at the end of the Village ENTER script
(`LF_034/EN.txt`, offset `[00D4]`) and by `SC_001` when it fast-forwards to
Part III. It is tested **only** by room 33.

The horizon band is EGA index 10 (`85,255,85`) dithering into index 2
(`0,170,0`) — verified directly in
`data/mi1-ega/unpacked/DISK01/LE/LF_033/RO/BM.ppm`, 7282 px and 2085 px
respectively. **Index 10 is remapped in both branches**, so there is no game
state in which that band is supposed to be green.

Strictly this is not colour cycling: nothing animates. It is a one-shot remap
applied on room entry.

#### Scope check — this is essentially one room

All 210 `RoomColor` sites in MI1 EGA, classified by whether they sit inside a
`if (VAR_VIDEOMODE == 4)` (CGA) guard:

```
total RoomColor sites: 210   CGA-guarded: 195   runs-on-EGA: 15
    LF_033/EN            10   <- the archway/dock, two-state sunset/night
    LF_058/EN             2   <- forest metaroom variant VAR_ROOM == 215
    global/SC_152         3   <- part-title screen (loadRoom 90)
```

195 of 210 are CGA-only fixups that SCUMM64 is right to ignore. Room 38 (the
lookout) has exactly one `RoomColor` and it is CGA-only, so nothing is missing
there. **A general runtime `_roomPalette` facility would buy one room and is not
worth building** — see §5.

### 1.2 Rooms 17 / 87 — the per-room `$D021` is thrown away

Nothing is missing at the script layer here. Both rooms' `RoomColor` calls are
CGA-guarded, and their source sky is a perfectly ordinary EGA index 11
(light cyan, `85,255,255`).

They are black because of two stacked build-pipeline facts:

1. `png2prg` chooses the shared `$D021` background slot per image. For these two
   it chooses **white** (`$1`) — the sky is 85% / 70% of the picture.
2. `tools/build/build_room.py:932` then discards that choice:

```python
        # Force bgcolor=0: png2prg picks the bg slot heuristically and can
        # land on a non-black color for sparse views (e.g. room 58 forest's
        # 10 green pixels in the upper-right made it pick color 5, which
        # then bleeds across the whole screen because SCUMM64 doesn't render
        # object bitmaps on top). Mirrors the fullscreen-path workaround
        # at line ~695. If a future room legitimately wants $D021 != 0,
        # revisit per-room.
        view_data.append(0)                  # 1 byte (was parsed['bgcolor'])
```

Same at `tools/build/build_room.py:879-880` for the fullscreen path. (The **wide**
path at `tools/build/build_room.py:1099` already stores the real bgcolor; it is
`src/game/game.c:961` that zeroes it at runtime instead.)

Proof, straight out of the shipped data — decompress
`room_017_sh_crows.view.zx2` (7201-byte single-screen format: 5760 bitmap +
720 screen + 720 colour + 1 bgcolor):

```
bgcolor byte = 0
cells that are 100% bit-pattern %00 (= $D021): 509 of 720   (70.7%)
```

The whole sky is pointed at a register nailed to black.

#### How much art this costs across the game

Percentage of pixels whose bit-pair is `%00` (i.e. rendered as `$D021`) in the
currently-shipped view, versus the colour `png2prg` actually wanted:

| room | format | `%00` pixels | wanted | forced |
|---|---|---:|---|---|
| `017_sh_crows` | single | 85.9% | white | black |
| `087_seamonkey` | single | 70.2% | white | black |
| `083_cu_dock` | single | 52.9% | light blue | black |
| `084_recipe` | fullscreen | 50.5% | cyan | black |
| `063_map` | fullscreen | 48.4% | cyan | black |
| `004_monkey_3` | fullscreen | 28.7% | green | black |
| `005_monkey_4` | fullscreen | 28.7% | light blue | black |
| `006_monkey_5` | fullscreen | 27.1% | green | black |
| `002_monkey_1` | fullscreen | 24.3% | light blue | black |
| `003_monkey_2` | fullscreen | 17.0% | cyan | black |
| `088_fighting` | single | 0.0% | dark grey | black (harmless) |

Everything except rooms 17/87/83 is a Part-2/3 room, so most of this is only
observable once those carts are playable.

---

## 2. Patch 1 — honour the per-room `$D021`

### 2.1 Converter

- `tools/build/build_room.py:932` — `view_data.append(0)` → `view_data.append(parsed['bgcolor'])`
- `tools/build/build_room.py:880` — `scrcolor_data.append(0)` → `scrcolor_data.append(parsed['bgcolor'])`

Keep an explicit opt-out list. The regression the existing comment describes is
real: room 58 (forest) has ten stray green pixels in a mostly-black view, and
letting `png2prg` pick green for `$D021` bleeds green across the screen because
SCUMM64 does not paint object bitmaps over the whole background. Prefer a
per-room allow-list (or a `force_bgcolor` override keyed by room id) over a
blanket flip.

### 2.2 Engine

`$D021` currently has exactly three writers (`grep -rn "D021" src/ | grep -v deprecated`):

| site | value |
|---|---|
| `src/vm/conv_vmops.c:144` | `0` — screen blank on room change |
| `src/game/obj_class.s:139-140` | `_view_bgcolor` — inside `switch_to_bitmap()` |
| `src/game/game.c:962` | `0` — the wide-room path |

**`switch_to_bitmap()` is not called per room change** — only from
`src/game/game.c:2428` (init) and `:2952`. So today `$D021` is left at the `0`
written by `conv_vmops.c:144`, and the single-screen path never restores it.
That is invisible only because `_view_bgcolor` is always 0 in the data.

Required changes:

1. `src/game/game.c:882-885` — after `view_bgcolor = rom_load_view(...)`, add an
   explicit `POKE(VIC_BGCOLOR, view_bgcolor);`. Without this, patch 1 is a no-op
   for single-screen and fullscreen rooms.
2. `src/game/game.c:885` — **decouple the border**. It currently does
   `POKE(VIC_BORDER, view_bgcolor)`; with a non-zero bgcolor that paints a white
   or cyan border. It should stay `0`.
3. `src/game/game.c:961-963` — the wide path forces `view_bgcolor = 0`. The
   `.wide` blob's byte 0 already carries the real value
   (`tools/build/build_room.py:1099`), and `rom_load_view` returns it. Either honour
   it or leave this path alone; **room 33 does not need it** (`png2prg` picks
   black there anyway), and leaving wide rooms forced to 0 side-steps the
   room-58 hazard entirely. Recommended: leave wide alone in this patch.

`src/game/game_change_room.s:33` imports `_view_bgcolor` but never uses it —
dead import, safe to drop while you are here.

---

## 3. Patches 2 and 3 — one mechanism, two data entries

Patches 2 and 3 are the same operation: **apply a 16-entry EGA palette remap to
the room's source bitmap before quantization**, driven by per-room data.

- **Patch 2** — rooms 17 and 87: `{11: 3}`. Retropixels maps EGA 11 (light cyan)
  to C64 *white*, while the engine's own EGA→C64 LUT
  (`src/vm/vm_rom.c:1508`, `ega_to_c64[11] = 3`) says *cyan*. Forcing the source
  index to EGA 3 makes the quantizer agree with the engine and yields a blue sky.
- **Patch 3** — room 33: `{10: 9, 2: 9, 13: 3, 5: 3, 15: 11}`, i.e. the
  `Bit[123]`-set (night) column of the table in §1.1, baked in permanently.

### 3.1 Why it must happen *before* quantization

This was tested the other way round first and it does not work. Editing
`view.png` (already quantized) breaks the multicolor cell budget:

- A multicolor cell may hold at most **3 free colours plus the global
  background**. `view.png` is legal only with respect to the background
  `png2prg` will pick.
- A per-pixel, EGA-index-gated substitution *splits* a colour: cells where
  EGA 11 and EGA 15 had both quantized to white end up with two different
  colours. Measured on room 17: cell histogram goes from
  `{1:509, 2:19, 3:38, 4:154}` to `{1:511, 2:19, 3:85, 4:98, 5:7}` — seven
  illegal cells, and `png2prg` aborts with
  `img.makeCharColors failed`.
- A whole-colour substitution (white → cyan everywhere) is safe but recolours
  the genuine EGA-15 highlights too, and for room 33 it leaves ~1,068 px of
  EGA-10 pixels that had quantized to *yellow* stranded as a bright yellow band
  along the horizon. (Yellow cannot be substituted wholesale — it also carries
  the lit windows.)
- A per-cell "fall back to original if illegal" repair still failed, because
  `view.png` pixel pairs must stay identical and `BM.ppm` at 320 px does not
  respect that pairing.

Remapping in the EGA domain and letting retropixels re-quantize sidesteps all of
this — it is the same one-line substitution, applied to a different file.
Verified clean:

```
033_night  (1008x144)  png2prg-failed chunks []  chosen bg = black
017_sky    ( 320x144)  png2prg-failed chunks []  chosen bg = cyan
087_sky    ( 320x144)  png2prg-failed chunks []  chosen bg = cyan
```

Note the coupling: after patch 2, `png2prg` picks **cyan** as `$D021` for rooms
17/87 — so **patch 2 only works if patch 1 lands too**, otherwise the sky is
forced straight back to black.

### 3.2 Where the code goes

`data/mi1-ega/regenerate_rooms.sh:128` already has the sanctioned home for
game knowledge in room assets ("room data stays the sanctioned home for game
knowledge — `convert_room.py` itself must stay game-agnostic"). But that section
runs **after** conversion, and this remap must run **before** it.

Suggested shape, which keeps `convert_room.py` game-agnostic:

1. Add a generic `--view-palette JSON` option to `tools/convert/convert_room.py`, applied
   inside `convert_view_image()` (`tools/convert/convert_room.py:286`, called at `:590`)
   immediately after the `.ppm` is loaded and before the retropixels call at
   `:359-367`. Semantics: a `{ega_src: ega_dst}` map, exactly ScummVM's
   `_roomPalette[b] = a` with the operands read as `{b: a}`.
2. Put the per-room values in a table near the top of
   `data/mi1-ega/regenerate_rooms.sh`, with a comment block citing
   `LF_033/EN.txt` and this document, and pass them through the existing
   `ROOM_ID`/`ROOM_NAME` env-var dispatch.

```
VIEW_PALETTE_017='{"11": 3}'
VIEW_PALETTE_087='{"11": 3}'
VIEW_PALETTE_033='{"10": 9, "2": 9, "13": 3, "5": 3, "15": 11}'
```

### 3.3 Consequences of baking the night variant for room 33

The game's *default* state (before `Bit[123]` is latched in the Village) is the
warm/sunset column. Baking night means the first visit to the archway shows the
night palette rather than sunset. That is the accepted trade — see §5 for what
restoring the transition would cost.

---

## 4. Verification

No emulator needed for the image work:

```bash
# 1. what background does png2prg actually want for a room?
python3 - <<'PY'
from PIL import Image; import subprocess
im = Image.open('data/mi1-ega/rooms/room_017_sh_crows/view.png').convert('RGB')
c = Image.new('RGB',(320,200),(0,0,0)); c.paste(im.crop((0,0,320,144)),(0,0)); c.save('/tmp/p.png')
subprocess.run(['tools/third_party/png2prg','-m','koala','-o','/tmp/o.prg','/tmp/p.png'])
print('bgcolor =', open('/tmp/o.prg','rb').read()[-1])
PY

# 2. how much of the shipped view renders as $D021?
tools/third_party/dzx02 data/mi1-ega/rooms/room_017_sh_crows/room_017_sh_crows.view.zx2 /tmp/v.bin
python3 -c "
d=open('/tmp/v.bin','rb').read(); bm=d[:5760]
n=sum(1 for b in bm for s in (6,4,2,0) if ((b>>s)&3)==0)
print('bgcolor byte',d[-1],' %00 pixels', round(n*100/(len(bm)*4),1),'%')"
```

After the patches: re-run `data/mi1-ega/regenerate_rooms.sh --room 33` (and 17,
87), diff `view.png`, rebuild with `make GAME=mi1-ega` from `src/`, and confirm
in VICE. Remember `.view.zx2` is nondeterministic — diff the PNGs, not the
compressed blobs.

Regenerating rooms sweeps in **all** unbaked converter changes; diff every room
directory afterwards, not just the three you meant to touch.

---

## 5. Deliberately out of scope

**Runtime `_roomPalette` support.** Would buy room 33's sunset→night transition,
2 calls in one forest metaroom variant, and 3 on the title screen. Cost: SCUMM64
quantizes EGA→C64 at build time, so the EGA index identity is gone at runtime
and the mapping is not injective — a runtime remap would have to work on C64
nibbles and would bleed colours that were distinct in EGA. Worse, wide rooms
re-stream columns from ROM on every coarse-scroll step
(`src/gfx/scroll_rom.s:358-410`), so the remap would land in the scroll hot path,
already the project's perf wall. Every `.objimg` and bmpactor cell carries baked
screen/colour nibbles that would need remapping too.

**A per-room two-variant view** (sunset + night, selected at load). Cheaper than
the above but still needs a new opcode, a bundle version bump, cart-packer
changes, and +4.5 KB (colour planes only) to +22.7 KB (full second wide view) of
ROM for room 33 alone. Defer.

**`roomOps` sub-op 4 (`SetPalColor`).** 120 sites, and unlike `RoomColor`
**all 120 run on EGA** — on v4 this writes `_shadowPalette`, a real hardware
palette-register remap (`ScummEngine_v4::_shadowPalRemap`,
`engines/scumm/scumm.cpp:567-575`). These are the game's fades and flickers:
`SC_147` is the fade-to-black/restore ramp, `SC_169`/`SC_170` and
`LF_029/LS_209` are flicker loops. Genuinely runtime, not bakeable, and not
what this document is about.  Now planned in `docs/plans/plan_shadow_palette.md`
(build-time provenance tags + a runtime walk; prototype measured on room 89).

**Bonus, unrelated to any sky.** Because their `SetPalColor`s are stripped,
`SC_147`, `SC_169` and `SC_170` currently convert down to bare infinite-`YIELD`
loops (16, 13 and ~13 bytes) that occupy a VM slot forever and produce nothing.
Worth stubbing out at converter level regardless — and it is adjacent to the
phantom-slot hazard noted at `src/rom/romcall.h:982`.
