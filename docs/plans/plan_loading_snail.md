# Plan: show the snail loading cursor during room loads

Status: planned, not started (2026-10-19); cosmetic. Note: the display-hold
release points described below now live in `game/main_loop.s`, not `game.c`.

## Background

The engine has a loading cursor: a snail. `set_loading_cursor()` in
`src/game/game.c` copies its bitmap into the cursor sprite, and
`set_normal_cursor()` puts the crosshair back. Both go through
`rom_scroll_copy_cursor()`, and the bitmaps live in Bank 8
(`src/gfx/scroll_cursor.s`). Only the two room-drawing functions use it:
`load_view` and `load_wide_view` each show the snail for exactly the length
of the draw.

A display hold exists for wide rooms. When a wide room loads with the ego
elsewhere, `game_change_room.s` SECTION C.6 sets `view_hold` and turns the
display off (DEN). `switch_to_bitmap` keeps it off while the flag is set.
`game.c` releases the hold after the next VM tick if no setCameraAt is
pending, or after the setCameraAt redraw. This stops the intro (SC_149:
`loadRoom(10); setCameraAt(480)`) from showing the island's left half before
the logo. The cost is about a second of black, during which the snail is
invisible too, because DEN off also hides sprites.

## What the player sees at boot (cart 1, with the display hold)

1. The crosshair appears: engine init enables the cursor sprite.
2. It disappears: SC_001's `loadRoom(0)` puts the main loop in its
   blank-screen branch, which turns all sprites off every frame.
3. It reappears and turns into the snail: the room change into room 10
   (SECTION A) enables the cursor sprite, still the crosshair, and then
   `load_wide_view` swaps in the snail.
4. It disappears at once: the C.6 hold turns the display off.
5. About a second of black: the held main-loop pass (~0.7 s), then the
   setCameraAt redraw at 480 (~0.85 s), both with the display off.
6. The Lucasfilm Games logo appears.

## Decision: engine, not the boot script

Original SCUMM has no such indicator, so nothing in SC_001 corresponds to it.
A script edit would be a game-specific patch on an engine concern, and a
script cannot tell when loading happens. The engine knows exactly.

## Step 1: the snail during the hold (estimate 25-35 B MAIN)

- **Black screen with sprites visible.** While held, `switch_to_bitmap`
  (`src/game/obj_class.s`) and the C.6 blank write `$7B` instead of `$2B` to
  `$D011`. ECM + bitmap (+ multicolour, already set in `$D016`) is the VIC's
  invalid mode: it shows black pixels but still draws sprites. Same byte cost.
- **Snail for the whole hold.** Call `set_loading_cursor()` when the hold
  starts. Skip the `set_normal_cursor()` at the end of `load_wide_view` while
  `view_hold` is set. Call `set_normal_cursor()` at both release points in
  `game.c`: after the VM tick, and in the setCameraAt handler.
- **Let it through the intro's cursor-off.** The intro runs as a cutscene with
  the cursor state hidden, and `handle_input`'s per-frame gate disables
  sprite 0 then. Add a "not while held" exception (`&& !view_hold`), so the
  cursor sprite stays enabled for the hold.
- **Optional.** Swap in the snail at the start of every room change (SECTION
  A, which already enables the cursor sprite), not just inside the view draw.
  That removes the crosshair flash in step 3 and gives one steady snail per
  room load, which is what the icon was meant for. Check that normal door
  transitions don't flicker between snail and crosshair.

Verify in VICE with boot screenshots: room 10 should
show the snail on black, then the logo at scroll 160, then the island at
about 11.4 s.

## Step 2 (optional): draw a held room once, not twice

While held, C.6 draws the view at scroll 0, unseen, and the setCameraAt
handler then redraws it at the script's camera. Deferring the C.6 draw while
held would save roughly the 0.85 s redraw. It needs care:

- C.6 also paints objects (`objimg_draw_room`, `objimg_draw_dirty`,
  `objimg_draw_revealed`) and seeds the planted-bitmap animations
  (`anim_tick`), not just the view.
- The setCameraAt handler repaints the view, `objimg_draw_room`,
  `objimg_redraw_live` and the mask. Check that this covers what the dirty
  and reveal passes and the animation seeding did.
- A room loaded with no camera call (the ending's vista, SC_134
  `loadRoom(10)`) still has to be drawn once, at release.
