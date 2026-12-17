# Plan stub: a dynamic sprite budget + the fourth actor colour

**Status:** §1 the fourth colour (`sprite_ink_pairs`) and §2b shared inks
(`sprite_shared_inks`; MI1 now uses black + light red, `[0,10]`) are DONE.
§2, the unified sprite allocator, is not started (Loom's
`extra_npc_sprites` is a partial precursor).

## 1. The fourth colour we are not using

Every actor sprite is multicolour.  Bit-pairs 01 and 11 come from the two
shared registers `$D025`/`$D026` (global black/white, `game.c`), bit-pair 10
from the per-sprite register `$D027+n`.  A 42-row figure is two stacked 21-row
hardware sprites, each with its own `$D027+n`, so a figure already has FOUR
inks available: black, white, one for the upper sprite, one for the lower.

Today the engine writes the same value to both halves everywhere:

- `game.c` boots ego/NPC upper and lower colours to the same value.
- `game/npc_masks.s` takes one colour byte from `load_npc_costume_frame` and
  stores it to both `$D02A/$D02B` (slot 0) and `$D02C/$D02D` (slot 1).
- `game/sprite_rom.s` treats "the ego colour" as the single byte at `$D028`.
- The bake matches: `render_costume.pick_actor_sprite_color` picks ONE colour
  per costume, `quantize_codes` maps the whole 12x42 cell to
  nearest-of {mc0, mc1, spr}, the CP index stores one `spr` byte per costume,
  and the per-actor Palette override `ACTOR_SPRCOL` (`$FFD3`) is one byte.

The three-colour rule is a convention, not a hardware limit.  `pack_two_cells`
splits at row 21, roughly the waist of a full-height figure, so the natural
win is skin/hat above and trousers/coat below.  Low-sitting figures (small
scale tiers) live mostly in the lower sprite and gain little.

**Goal: enable the fourth colour at some point.**

Cost sketch when we do:
- Bake: per-half `spr` in `quantize_codes`, per-half tally in
  `pick_actor_sprite_color`, CP entry grows by one byte, curation GUI `spr`
  override becomes a pair.
- Engine: NPC loader returns two bytes and stores them separately; same for
  the ego path, `ACTOR_SPRCOL`, and the compositor (`game/lc_draw.s` inks
  sprites 1/2 itself).  Save format grows only if the second override byte is
  persisted.
- Curation wrinkle: any chore/talk/delta frame that moves content across the
  row-21 line shows a colour seam.  Walk cycles barely move the waist.

### Status (2026-11-14): curator, bake and engine done

Order of business: curator first, then bake + engine, then a VICE pass.

- `render_costume`: `spr` may be one ink or an (upper, lower) pair
  (`spr_halves`, `norm_spr`); `quantize_codes` and `codes_preview` ink rows
  0-20 and 21-41 separately.  Single-ink output is byte-identical (2,604
  shipped cells compared).  `pick_actor_sprite_pair` picks each half's
  error-minimising ink, but stays on one ink unless the pair saves at least
  `PAIR_MIN_GAIN` (0.5 dE/px); `sprite_ink_error` scores a choice;
  `seam_pixels` counts the row-21 pixels where one EGA colour is cut into two
  C64 colours.
- `anim_frames.enumerate_costume` takes the pair and records `spr_hi`, `spr_lo`
  and a per-frame `seam`.  ENUM_VERSION 3 (it also refreshes caches that were
  stale since the Lab matcher).
- Curator: a lower-sprite swatch row, "same as upper" and "auto pair" buttons,
  the colour error of the current, auto-single and auto-pair choices, and a
  `seam N` tag on every frame with a cut.  Saved as the catalog field
  `spr_lo` (absent = one ink).
- **Bake + engine** (game.json `sprite_ink_pairs`, generated `GAME_SPR_PAIRS`;
  off = one ink per actor and the engine code compiles out):
  - The pool index keeps its 5-byte rows: the ink byte is
    `upper | lower << 4`, lower 0 = same as upper (black is a shared ink, so
    never a per-sprite one).  A cart with no pairs is byte-identical.
    `build_crt.sprite_ink_byte`; the catalog's `spr_lo` reaches the pool via
    `_load_sprite_colors` (and `render_costume.resolve_spr` for an auto
    upper).
  - Engine: `game/sprite_rom.s` `ink_lower` (high nibble, or the byte itself)
    feeds the LOWER register at all three store sites (NPC slots 0/1 in
    `npc_masks.s`, the ego's pooled costumes); the upper register takes the
    raw byte because the VIC ignores bits 4-7.  The actorOps Palette path
    masks its `$80 | colour` to one ink.  MAIN +21 B (MI1: 450 -> 429 free).
  - The ego's inks are game.json `ego.spr` (one colour or `[upper, lower]`):
    `game.c` sets `$D028/$D029` from `GAME_EGO_SPR/_LO`, the Bank-3 frames and
    every pool frame of the ego's costume (chores, scale tiers) bake against
    them, and the restore after a pooled costume writes the pair as
    constants (the `ego_spr_def` latch holds one byte).  The curator reads
    and writes `ego.spr` for the ego's costume and clears that row's
    catalog ink; the build warns if they ever disagree.
  - Limb-compositor costumes keep one ink.
- Verified: demo cart (Guybrush 10/11, citizen CO_014 10/11, Smirk CO_022
  8/5, CO_054 6/11, Elaine CO_077 4/11) shows the lower ink in VICE;
  pool ink bytes checked in the cart image.

Examples (stand poses, error per pixel): CO_077 Elaine 18.8 -> 15.2 with
purple/dark grey (seams in 36 of 104 frames); Guybrush 10.8 -> 10.1 with
orange/dark grey.  Stan, Carla and the storekeeper gain < 0.5 and stay on one
ink.

## 2. Unify the swordfight compositor and NPC paths into one sprite budget

Two actor renderers exist today with hard-wired sprite ownership: the pooled
NPC slots (sprites 3-4 and 5-6, `npc_masks.s`) and the swordfight limb
compositor (`lc/lc_bank.s` `spr_set`, `LC_OWNED` at `$0BC1` claiming bits).
Where neither fits, an actor is planted into the bitmap at bake time.

**Goal: unify these into something that dynamically accounts for how many
hardware sprites are in use and how many can be "sacrificed".**  Examples: one screen gives an NPC three sprites (two
stacked halves plus an overlay for a third ink or a prop), another gives it
two, and another falls back to the planted bitmap figure as we do now.

Sketch of what "unified" would mean:
- One allocator owning sprites 1-6 (sprite 0 stays the cursor): every actor
  renderer (ego, pooled NPC, compositor, future overlay) asks for N sprites and
  gets a set or a refusal, instead of baking the set into its code.
- Per-room (or per-costume) policy data in the bake saying how many sprites an
  actor WANTS and what it degrades to: 3 → 2 → planted/hidden.  The planted
  fallback already exists; the allocator would only decide when it applies.
- The fourth colour from §1 is then just "the 2-sprite tier has two inks";
  a 3-sprite tier could add a third per-sprite ink or a hi-res detail layer.
- Open questions: IRQ-side sprite multiplexing (the half-sprite multiplexer idea)
  interacts with any allocator; the compositor's `LC_OWNED` bits are the
  closest thing we have to an allocation record and are the natural seed.

## 2b. Colour audit of the shipped sprites (2026-11-14) — matcher fixed

Scope: only costumes the carts ship in the sprite pool (build_crt
`render_npc_costume_pool`: actor_config role=sprite + chore_only + the ego's
pool costumes, minus each cart's `pool_exclude`); planted figures are bitmap
and were left out.  55 costumes, ~1,100 distinct baked frames.  Error is
CIELAB distance per pixel, each costume weighted equally, measured as the
excess over the unavoidable EGA->C64 loss.

**Shipped (fixed in this change):**

- `render_costume._nearest_c64` matched EGA to the three inks by plain RGB
  distance.  That put 26% of all shipped sprite pixels on a different ink than
  the eye picks: EGA green -> black, light grey -> dark grey or light red,
  cyan/yellow -> light red (Guybrush's white shirt baked as pink stripes).  It
  now matches perceptually (CIELAB).  Excess error 16.4 -> 12.7, same inks.
- `pick_actor_sprite_color` took the colour most pixels were nearest to over
  the whole palette.  It now picks the ink that minimises the figure's total
  error given the two shared inks; that lands mostly on orange (skin tones are
  ~22% of shipped sprite pixels).  A curated `spr` in the animation catalog still
  wins (CO_001, CO_016, CO_035 keep theirs).  Both variants were compared in
  VICE on cart 1: both better than before; kept the re-pick.

**Decided 2026-11-16: black + orange, everywhere** (see the table below for
the measurement that led there).

- game.json `sprite_shared_inks` [mc0, mc1] (default [0, 1]); MI1 [0, 8].
  `render_costume.SHARED_MC0/MC1` read it for every bake default (pool,
  anim_frames, layer_suggest, limb_compositor, build_crt's ego and
  costume_sprsrc); gen_game_limits emits `GAME_SPR_MC0/MC1` for game.c.
- Guybrush: game.json `ego.spr` 1 (white), and CO_035 / CO_079 spr 1: with
  orange shared his three colours stay black, white, orange.  The old light
  red pick scored 20.4 under orange (11.5 under white).
- Limb compositor: its banks now re-emit when game.json changes (Makefile);
  CO_044 / CO_092 ink 1.  `ega_map` pins may name a ROLE ('mc0', 'mc1',
  'ink'), so they survive a change of the shared pair (the numeric pin to
  white is what broke).  The curator edits ink and pins
  (`/api/compositor_pin`, the colour section of a compositor costume).
- Per room / per scene was measured and not built: over the 54 rooms with a
  sprite NPC (average excess dE, ego included) black + white 10.86, black +
  orange everywhere 8.21, per room white-or-orange 8.01 (4 costumes baked
  twice, ~5.5 KB), per room any black + X 7.35 (12 costumes, ~25 KB); per
  cart = orange on all three.  If it is ever wanted: 18 costumes use exactly
  {black, white, orange}, so one bake serves both pairs by swapping codes
  10 <-> 11 while copying a frame (`b ^ ((b & $AA) >> 1)`) with the ink set
  to the other colour.
- Losers to curate by hand (per-half ink or pick): the ghosts (Bob CO_054,
  LeChuck CO_032, the dock ghost CO_105).

**Measured 2026-11-14 (the decision above):** the shared pair.

| EGA colour share in shipped sprites | |
|---|---|
| black 20%, dark grey 15%, light grey 10%, brown 10% | light blue 8%, light red 7%, **white 6%**, red 6% |

Black+white ranks 21st of the 120 possible shared pairs.  The pure-error
winner (orange + dark grey) has no black and the figures lose their outline,
so black stays.  The best pair that keeps black is **black + orange**
(3 inks 9.1, 4 inks with the per-half ink of §1 8.6, vs black+white 10.6 /
10.2 with error-picked inks).  The rationale: shared inks should hold what
every figure has (outline, skin); the per-sprite inks what tells them apart
(clothes).  Changing it means a game.json field read by game.c and the bake,
and a full pool rebake.

## 3. Not in scope yet

No milestones, no budget numbers, no VICE test.  Revisit after the current
planted-figure and object-image work settles.
