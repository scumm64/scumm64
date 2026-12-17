# Sprite pixel retouch

Hand edits to individual converted sprite frames, made in the curation GUI
(`tools/curation/curate.py`, Animations tab) and baked into the cart.

## Using it

In a costume's frame grid, hover a frame and click **✎**. The editor shows the
frame's 12x42 cell, the cell the cart actually stores, at 2:1 pixel aspect:

- **Palette**: the four 2-bit codes: transparent, mc0, the sprite's own ink,
  and mc1. The two shared inks (mc0/mc1) are the same on every sprite. The
  sprite ink can differ between the upper (rows 0-20) and lower (21-41)
  hardware sprite; the orange line marks that split.
  Left click paints the primary code and right click the secondary. Keys
  `1`-`4` pick the primary (`shift` = the secondary).
- **Tools**: pen `B`, flood fill `F` (4-connected), picker `I`, restore `R`
  (paints the converted pixel back; `alt`+click does the same with any tool).
- **Undo / redo**: `Ctrl+Z` / `Ctrl+Shift+Z`. **Hold Space** (or the button)
  to see the conversion without your edits. The *onion* toggle shows the
  previous step faintly under the cell.
- `[` / `]` step through the anim, `Ctrl+S` saves, `Esc` closes.

**Mirroring W <-> E.** SCUMM draws a west anim as the east cels flipped about
the costume origin. The cell pins the origin on column 6, so the opposite
facing is x -> 12 - x, not 11 - x. On CO_001 the converted E stand and walk
cells match the flipped W ones to within one pixel. Two ways to copy edits
across:

- **⇋ edits from W/E** on an anim header (W/E anims only: anim ^ 1 is the
  partner) copies every step's edits, mirrored, laid over this anim's own
  conversion. It is a copy, not a link: it replaces this anim's edits, and a
  source step without edits clears the destination step. The report gives the
  pixels written, any dropped (the leftmost column has no mirror), and where
  the two conversions themselves are not mirror images.
- **⇋ from W/E** in the editor does the same for one frame, as an undoable,
  unsaved change.

**The player character's talk frames.** The ego's frame set (stand, walk and
2 talk frames per facing) is baked by `build_crt.py`, and its talk frames are
not grid frames: `render_costume.emit_actor_talk_pair` draws the stand body
with only the talk anim's *head*, at the two steps whose cells differ most, in
the ego's ink (`game.json` `ego.spr`). The grid's talk anims (16-19) lay the
whole talk anim over the stand pose instead, which is what other wearers of the
costume get from the NPC pool, a few pixels off. So the ego costume's grid has
an extra **ego talk** row with exactly those 8 frames (fid
`ego-talk:<anim>:<step>`); edit them there. ⇋ from W/E works in the editor as
for any W/E frame.

A frame with an edit is tagged `px` in the grid. Dashed green frames are the
base set that ships whatever is picked (stand + walk, the ego's frame set). The thumbnails, the anim
player and the next cart build all use the edited pixels.

## How it is stored

`data/<game>/recipes/<top recipe>/sprite_retouch.json`. It is curation, so it
lives in the recipe and the GUI writes to the top of the stack:

```json
{"costumes": {"14": {"ff9f5bbcb520": {
   "fids": ["5:0"], "inks": [0, 1, 11],
   "rows": ["............", "............", ".33333333...", ...]}}}}
```

- The key (`ff9f5bbcb520`) is the frame's hash **as converted**:
  `render_costume.frame_hash` of the packed 128 B before any edit. This is the
  same id the frame grid uses, and the stand-completed composite for anims the
  bake draws over their stand. Because the edit is keyed by content, it
  applies wherever that exact cell ships: pool stand/walk rows, curated chores,
  the ego's frame set. Facings that convert to the identical cell share one
  edit, and the editor says so.
- `rows`: one character per cell pixel. `.` keeps the converted pixel and
  `0`-`3` sets the code. Codes are colour *roles*, so the file is readable and
  diffable.

The build applies edits in `render_costume._figure_to_frame`, the one place
every render_costume frame is packed. Identity hashing (`anim_frames.fid_hash`,
the enumeration) runs with `retouch=False`, so cost and frame ids stay those of
the conversion. The cart target depends on the file (`src/Makefile`,
`OPT_RECIPE_INPUTS`), so saving, or deleting the file, rebuilds the cart.

## Detached edits

Anything upstream of the codes can change a frame's hash: the sprite ink,
`cell_shrink`, `cell_anchor_drop`, the facing flip, or a converter change. The
edit then no longer matches any frame and **ships nothing**. The frames card
lists such edits as *detached*. **re-attach** moves one onto what its frame
(`fids[0]`) converts to now, laying the same pixels over the new conversion.
Check the result: the edit was drawn against the old conversion.

## Not covered (yet)

- Tall sprites (Zak's `tall_sprites.py` packs its own 63-row cells).
- Limb-compositor costumes (drawn from limbs at run time, not frames).
- Planted figures (baked as object images, not sprite frames).
- Frames baked with a `frame_shift` (CO_079's climb): the shift moves the cell,
  so their hash is not the grid's.

The editor refuses the first three with the reason.
