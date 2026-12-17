# Palette fades and tints (MI2) — parked feasibility note

Status: **parked** (2026-11-07). Feasible; nothing implemented. SetPalColor
flashes are tracked separately in `plan_shadow_palette.md`. Recorded so the
option isn't rediscovered from scratch.

## What the game asks for

MI2's scripts use four `roomOps` palette sub-ops, all currently dropped by
the converter (the credits swap their fades for black boxes,
`tools/convert/scumm2mi64/ls.py`, `draw_box_cells`):

| Sub-op | Uses | Purpose |
|---|---|---|
| 8 `roomIntensity` (darken a slot range) | 164 | fade to black, mood, lightning (graves, room 17) |
| 10 `screenEffect` | 37 | room-change fades |
| 11 `RGBRoomIntensity` | 31 | per-channel scale, e.g. the dream's fade to red |
| 4 / 15 `setPalColor` / `palTransform` | 17 / 3 | single colours, ramps |

The dream sequence (room 60, `LS_212`/`LS_213`): a ~64-frame loop ramps
slots 16..191 (background art) toward `r=255,g=0,b=0`, dimming 0..15 and
208..255; then the red is set **once** and the parents dance through the
song with no further palette calls.

## Why the C64 can do it

There is no palette, but a fade is a **16-entry colour → colour table**
applied to the multicolour bitmap's colour sources: screen RAM (two nibbles
per byte → 256-byte table), colour RAM and `$D021` (16-byte table). Each
colour remaps independently, so no new attribute clashes — at worst two
colours merge.

- Fade to black: walk the luminance ramp (~9 levels) → 4–5 steps.
- Fade to red: keep each colour's red channel, pick the nearest of
  black/brown/red/orange/light red/white → ~6 shades.
- Intermediate steps: built at conversion time by nearest-colour against a
  measured palette (Pepto/Colodore), 16 bytes per step; variable-argument
  loops quantised to a small table set (≲1 KB, ROM bank).

## Real-time cost

- **Held tint: ~free.** Actors are sprites over the bitmap, so moving them
  never touches background colour data. Sprite colours (~10 registers) go
  through their own table at write time. Bitmap-composited figures
  (planted chores, limb compositor) already write colour via the draw
  paths that would apply the table.
- **Fade transition: a few one-frame hitches.** The script's 64 shades
  collapse to ~5–6 distinct C64 tables, so only ~5 frames change anything.
  Each change recolours ~1.4–2 KB of colour data, about one frame of CPU.
  It can be spread over 2–3 frames as a top-to-bottom wipe.

## How it would be built

Recommended: put a "current colour table" (identity by default) into the
three room-colour writers — `src/gfx/scroll_rom.s`, `src/gfx/objimg_draw.s`,
`src/game/roomload_rom.c` — plus sprite colour writes. A fade step swaps the
table and redraws. The converter lowers the four `roomOps` palette ops into
a single colour-table opcode. Alternatives: a shadow copy of unfaded colours
(1.5–2 KB RAM we don't have), or cutscene-only fades with a room reload
(cheapest, least faithful).

## Open risks

- Per-byte table lookup in the scroll loop (tightest path) is unmeasured.
- Partial slot-range darkens are approximate: rooms are already reduced to
  16 colours, so a C64 colour serving slots inside and outside the range
  needs a converter decision.
- Per-frame palette cycling (water shimmer etc.) is a separate effect, not
  covered here.

## If it's ever picked up

Spike first: one room, a hand-made fade-to-red table stepped while an actor
walks, to see whether the steps hitch.
