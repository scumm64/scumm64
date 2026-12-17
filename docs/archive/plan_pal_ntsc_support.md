# Plan — PAL/NTSC support (music delivery + tick length)

**Status**: **IMPLEMENTED** (raster lines < 256, PAL/NTSC tick latch, guard
assert; §8 has what landed and the VICE measurements). Music on real NTSC
hardware has since been listened to extensively, with no problems. Diagnosed
and reproduced 2026-10-05.

**Severity**: music audibly stalls-then-fast-forwards on real NTSC hardware
in script-heavy rooms (reported in the SCUMM bar).  Tempo elsewhere is
~4% fast, which is inaudible.  Nothing else NTSC-specific is known broken.

---

## 1. The bug

`src/snd/snd_irq.s`:

```
RASTER_LINE_A    = 120
RASTER_LINE_B    = 276          ; half a frame later ... needs $D011 compare bit 8
```

`snd_irq_body` alternates the raster compare between A and B on every fire,
giving two music delivery opportunities per frame.

PAL (6569) has 312 raster lines, 0..311 — line 276 exists.
**NTSC has 263 (6567R8, 0..262) or 262 (6567R56A, 0..261) — line 276 never
matches.**

So on NTSC: `snd_irq_install` arms line A, the handler fires once, arms line
B, and **the raster music IRQ never fires again**.  The only thing that
revives it is `src/game/obj_class.s:138` (`lda #$3B; sta $D011`), which
incidentally clears compare bit 8 — so you get roughly two raster IRQs per
screen-mode switch and then silence.

### Why that is audible as "stall, then sprint"

With the raster IRQ dead, music delivery falls entirely to
`_snd_main_pump`, which has exactly two callers:

- `src/game/game.c:3305` — once per main-loop pass;
- `src/vm/vm_fetch.s:172` — every `SND_PUMP_PERIOD` (8) VM opcodes.

The second is dense only *while the VM is fetching opcodes*.  The rest of a
pass — objimg redraw, actor blitting, bmptext, scroll — never pumps
(`grep PUMP` over `gfx/scroll_rom.s`, `gfx/objimg_draw.s`,
`gfx/bmpactor_rom.c`, `game/room_msg.s`: zero hits).

`snd_tick` (`src/snd/snd_rom.s:64-74`) advances by *elapsed* frames read
from CIA1 TB and skips `elapsed-1` records.  That catch-up is deliberate and
correct — but it means no delivery for 300 ms followed by one call that
replays ~15 frames of SID writes back to back.

Measured pass rates (2026-09-16): 11.5
passes/s idle in room 33, 3.1 scrolling, **1.1–4.5 in the SCUMM bar** =
220–900 ms between pumps.  The intro is a light, fast-passing loop, so the
once-per-pass pump alone keeps it smooth — which is exactly what is
heard on hardware (intro fine, bar stutters).

### Why VICE never showed it

VICE defaults to PAL.  Line 276 matches, the IRQ fires twice a frame
regardless of foreground load, and the VIC's 1-deep latch preserves one
pending IRQ across SEI stretches.  Catch-up never has more than a frame or
two to absorb.

**Reproduced** 2026-10-05 by running the unmodified cart as NTSC — stutter
present in the bar, absent with the default PAL model.  This is the positive
control; the diagnosis is closed.

```bash
$VICE -model ntsc \
    +easyflashcrtwrite -drive8type 0 +drive8truedrive build/mi1-ega/cart1.crt
```

---

## 2. Secondary issue: the tick length is a PAL frame

`snd_irq_install` sets the CIA1 Timer A latch to 19655 — one PAL frame
(312 x 63 = 19656 cycles).  TB counts TA underflows and is the engine's
frame clock, read by `snd_tick`, `src/game/frame_clock.s` and
`src/game/move_clamp_cursor.s`.

| | φ2 | 19656 cycles | tick rate |
|---|---|---|---|
| PAL | 985248 Hz | 19.950 ms | 50.125 Hz (= the real frame) |
| NTSC | 1022727 Hz | 19.218 ms | 52.03 Hz |

So on NTSC today the music runs **+3.8% fast** and the wall clock
(`_frame_elapsed`, text timers) is 3.8% short.  Both are inaudible/invisible
— this is why the intro sounds like the correct speed — but it is wrong
and trivially fixable alongside item 1.

**Do not** set the latch to the NTSC *frame* (17095).  One stream record per
NTSC video frame is 59.83 Hz = **+20% fast**.  The stream's tick is a time
unit, not a video frame.  The correct NTSC latch preserves the current PAL
tick *duration*:

```
19656 / 985248 Hz          = 19.9503 ms
19.9503 ms x 1022727 Hz    = 20403.6 cycles  ->  latch 20403 (period 20404)
```

That makes NTSC tempo bit-for-bit identical to PAL's current behaviour.

---

## 3. Decision: ONE build, not separate PAL and NTSC carts

Audit of every raster/timing constant in the engine:

| Thing | PAL | NTSC | Build-time? |
|---|---|---|---|
| `RASTER_LINE_B` = 276 | ok | **broken** | No — pick both lines < 256 |
| CIA1 TA latch 19655 | ok | 3.8% fast | No — one byte pair, set at boot |
| `RASTER_BITMAP_START` = 50 (`gfx/coord_xform.s:24`, main-loop `wait_raster`) | ok | ok | No |
| `wait_raster_250` ($D012 == $FA, `game/roomload_rom.c:118`) | ok | ok (line 250 exists) | No |
| Frame length / CPU per frame | 19656 cyc | 17095 cyc | No — the engine is pass-paced, not frame-locked, so NTSC just runs marginally fewer cycles per second of video |
| Visible picture | 200 rows | 200 rows | No |

Exactly one constant is out of range.  Nothing needs two artifacts, and a
split would double the cart, test and save-compat matrix for ~30 bytes of
boot code.

**When a split *would* become warranted**: anything cycle-counted against
the raster.  The scroll speedcode
(`src/gfx/scroll_speed.s`) is the one to watch — if a block shift ends up timed to fit inside a specific raster
window, PAL's 19656 vs NTSC's 17095 cycles per frame stops being a rounding
difference.  Re-read this section before shipping raster-timed speedcode.

---

## 4. The fix

### Step 1 — make the raster compares standard-agnostic (this is the bug fix)

In `src/snd/snd_irq.s`, move both compare lines below 256 and delete the
`$D011` bit-8 manipulation from `snd_irq_body` entirely:

```
RASTER_LINE_A    = 120
RASTER_LINE_B    = 240          ; both < 256: no compare bit 8, no PAL/NTSC
```

Separation is 120/143 lines on NTSC and 120/192 on PAL — still roughly half
a frame, which is all the alternation needs.  Avoid lines near 50 and 250
(the two `wait_raster` polls above).  The exact pair is a tuning detail.

Dropping the read-modify-write on `$D011` is a bonus: it removes the
documented race with `switch_to_bitmap`'s `sta $D011`, so the "harmless, it
self-heals" caveat in the handler comment goes away.

This alone fixes the audible defect on NTSC and is a no-op on PAL.

### Step 2 — detect the standard at boot and set the tick length

Classic `$D012`-max discriminator, ~20 bytes, runs once:

- spin watching `$D011` bit 7; when raster bit 8 is set, PAL reaches
  `$D012` values up to 55, NTSC never exceeds 6;
- threshold at 16;
- PAL -> TA latch 19655 (unchanged), NTSC -> 20403.

Sample across at least one full frame so the spin cannot miss the window.

**Budget**: MAIN has effectively zero slack.  `snd_irq_install` runs once
from `main()` at boot with KERNAL out, so the detector is HICODE-eligible
(`src/c64_4000.cfg` HITAIL rules: never entered from ROM-side code or an IRQ
handler) — or it can live in the bank-3 sound driver ROM, which had 541 B
free under $87FF as of 2026-09-28.  Either way MAIN pays ~nothing.  Do not
spend MAIN bytes on this.

### Step 3 — fix the comments that assert PAL as fact

- `src/snd/snd_irq.s` header + the `RASTER_LINE_B` comment (the alternation
  note currently states PAL line counts as given).
- `src/game/frame_clock.s` header — the unit becomes "PAL-frame-equivalent
  wall-clock tick", not "measured PAL frame".
- `src/game/move_clamp_cursor.s:51` — "free-running PAL frame clock".
- `docs/architecture.md` if it repeats the PAL frame figure.

### Step 4 — guard the invariant

Add a note next to the raster constants (and ideally a check in
`tools/checks/check_mem_collisions.py`'s sibling checkers, or a `ca65` `.assert`)
that **any VIC raster compare constant must be < 256** unless the code
detects the video standard first.  This bug cost a hardware-only session;
the assert is two lines.

---

## 5. Alternative considered: drive music from a CIA timer IRQ

Arming CIA1 TA as a real IRQ source at the tick rate would make delivery
completely standard-independent and free `$D011`/`$D012` of music duty.
Rejected for now: it needs CIA1 ICR enabling (deliberately masked today —
`cia_init`'s `$7F`), source discrimination in the handler, and an audit of
the KERNAL paths that could reinitialise CIA1 TA.  That is a much larger
change than two constants for the same audible outcome.  Revisit only if
raster-timed speedcode (§3) forces the raster compares to move anyway.

---

## 6. Acceptance criteria

1. `x64sc -model ntsc`: walk into the SCUMM bar, music is as smooth as it is
   under PAL — no stall-then-sprint.
2. `x64sc` (PAL, default): A/B against the pre-change binary — no audible
   change, and `SND_SKIP_COUNT` growth over a fixed scene is unchanged.
3. Same tune, same tempo on both models (time a long track; they should
   agree within ~0.1%).
4. Real NTSC hardware: checked by ear in the bar.
5. `python3 tools/checks/check_mem_collisions.py` clean (step 2 may place the
   detector; it adds no fixed addresses if it lives in HICODE/driver ROM).

## 7. Out of scope

- **PAL-N / Drean** (312 lines, φ2 = 1023440 Hz) detects as PAL by the
  $D012-max test and would keep the PAL latch — 3.9% fast, same order as
  today's NTSC error.  Acceptable; note it, do not chase it.
- Everything in §3's "no" column.  Do not go looking for more PAL/NTSC
  divergence until a symptom points at one.

---

## 8. What shipped (2026-10-16)

All in `src/snd/snd_irq.s` plus comment fixes; one build serves both
standards.

- **Step 1** — `RASTER_LINE_B` 276 → **252** (not the 240 suggested in §4:
  240 + handler time can run past the exact-compare `wait_raster_250`, while
  252 fires after both bottom polls — `wait_raster_250` and game.c's `< 251`
  loop).  Separation 132/131 lines on NTSC, 132/180 on PAL.  `snd_irq_body`
  no longer touches `$D011`; the re-arm is a 2-entry table lookup
  (`snd_raster_lines`, LOWCODE).
- **Step 2** — `snd_set_tick_latch` (HICODE, 34 B): waits for raster bit 8,
  then watches that stretch end to end; any `$D012` >= 16 there = PAL.  Loads
  `TICK_LATCH_PAL` 19655 / `TICK_LATCH_NTSC` 20403.  Called from
  `snd_irq_install` in place of the old inline latch stores.
  Budget: MAIN **+30 B free** (376 → 406), HITAIL −34 B (149 → 115).
- **Step 3** — comments in `snd_irq.s`, `snd_rom.s`, `frame_clock.s`,
  `move_clamp_cursor.s`, `docs/architecture.md` now say "50 Hz tick (a PAL
  frame's duration)" instead of "PAL frame".  (The `bmptext.c`/`ui_core.c`
  "N s in PAL frames" comments are still true as durations; left alone.)
- **Step 4** — a ca65 `.assert` next to the constants fails the build if
  either raster line is >= 256.

Note on §1's description: `snd_tick` now **discards** `elapsed-1` frames
(resync, counted in `SND_SKIP_COUNT`) rather than replaying them back to back,
so the old NTSC symptom in the current tree is "stall, then jump ahead", not
"sprint".  Same root cause, same fix.

### Measurements (VICE 3.10, warp code 666 → room 28, SO_101 started via the mailbox)

~52 s of emulated bar time per run, all four in parallel:

| run | TB ticks | cycles/tick | `SND_SKIP_COUNT` growth |
|---|---|---|---|
| NTSC, pre-change | 2720 | 19653 | **365 (13.4% of ticks)** |
| NTSC, this change | 2620 | 20410 (expect 20404, ±1-tick sampling) | **0** |
| PAL, pre-change | 2620 | 19656 | 0 |
| PAL, this change | 2620 | 19656 | 0 |

- Acceptance 1 (NTSC bar smooth): met by measurement — 0 skipped frames, same
  as PAL.  Not listened to.
- Acceptance 2 (PAL unchanged): skip growth unchanged (0 → 0).  Not A/B'd by ear.
- Acceptance 3 (same tempo): identical tick counts over the same wall time on
  both models; 20404 / 1022727 Hz vs 19656 / 985248 Hz = 19.9506 vs 19.9504 ms.
- Raster IRQ alive on NTSC: a `watch store d012` trap shows the handler
  alternating A/B arms indefinitely (pre-change it stops after the first
  B arm, revived only by `obj_class.s`'s `$D011` store).
- Acceptance 5: `check_mem_collisions.py` adds no new finding (its
  `$03B0-$03B3` UNCOVERED report in `vm/conv_vmops.c` predates this change).
