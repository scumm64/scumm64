# Plan: VSP (DMA-delay) scrolling — drop the 7 KB coarse block shift

Status: **CLOSED experiment (2026-11-09)** (§0): the re-base tear cannot be
hidden on a stock C64. The code stays as the opt-in `make VSP=1`, off by
default (`game/vsp_nmi.s`; the stand-alone M0 demo of §5, `tools/vsp_demo/`, has since been removed; §5e).

Companion docs: `src/gfx/scroll_speed.s` (the row-by-row speedcode copy
kernel that becomes this plan's re-base mover), `plan_reu_scroll_shift.md`
(why REU is not the primary path), `plan_camera_snap_scroll.md` option C (the
pacing target). Repaint-based scrolling (rebuild the view every frame) was
measured and lost: an ordinary walk needs only ~0.4 columns per pass, so its
bigger step is never used and each repainted column costs 2x.

---

## 0. Status: CLOSED 2026-11-09

The experiment is closed.  The project targets a stock C64, and VSP there
cannot scroll without a visible artefact: every 7 columns (or 15 with a
wider window) the view must be re-based in memory, and a coherent re-base
needs ~57,600 cycles of copying (7,200 B at the 6502's 8 cycles/byte floor)
inside a ~28,000-cycle beam window.  The only stock-machine tear-free route
found, a third trigger moving with the copy frontier, shows a 1 px line
sweeping down the view during each re-base, which was rejected.  An
REU would make the re-base tear-free, but it is not the target.  The
classic VSP-game answer (a 1K ring plus line crunch, no re-base) does not
fit because the verb panel shares screen and colour RAM with the view.

What stays: the code as an optional build, `make VSP=1`, default off (§5e),
with its fixes (bottom trigger at 44 + S, write-free sync chain
after the fine read, 18-line inline gate, fullscreen row shift bounded).
Measured gain while it ran: room 33 walk -25%, bar pan 3.0 -> 4.4 col/s.
Lessons worth keeping for any future cycle-exact code here: a 6510 is not
halted by BA during write cycles, so self-modifying stores inside a
sprite-DMA window make stalls 1-3 cycles short; and VICE needed both
trigger cycles one earlier than the demo's X = 53 - k model.

## 1. The prize

Every wide room pays 205–276 ms per scrolled column; the coarse block shift
(5,752 B bitmap + 2×719 B screen/colour, RAM→RAM, bank 8) is **~98 ms of it
(48%)** and **34% of walking time** (room 33, stubbed-shift measurement:
25.1 s → 16.4 s per crossing; the original game: ~12 s). The parked speedcode
patch buys −14% of crossing time; VSP removes the shift entirely except for a
rare "re-base" copy, and makes extra columns per lap nearly free, which is
what the original-speed glide (10 col/s vs our ~3) needs.

REU was priced and rejected as the primary path: the REU mirrors its 11
registers every 32 B across the whole `$DFxx` page (VICE `reu.c`: "regs
$df00-$df1f, mirrors $df20-$dfff"), the EasyFlash RAM page is 100% occupied by
the SID driver + EF shadows, and a real EF and a real REU both drive the bus on
I/O2 reads. It stays an optional accelerator for the re-base copy (§5).

## 2. The mechanism (verified against VICE `viciisc/vicii-cycle.c:544-562`)

- Cycle 14 of every line: `VC = VCBASE`; `RC = 0` **only if the line is a
  badline at that moment**.
- Cycle 58: **if `RC == 7`: `VCBASE = VC`** and go idle; then if display state
  (or badline) `RC++`.
- `VC` increments once per g-fetch (cycles 16–55) in display state only.
  Display state is entered the moment `(line & 7) == YSCROLL`.

So on a line that is idle at cycle 14 with `RC == 7`, writing `$D011` with
`YSCROLL = line & 7` at cycle X makes the VIC fetch only k cells and `VCBASE`
advances by k instead of 40: every row below starts `40 − k` cells earlier in
memory, no bytes moved. **Measured in VICE 3.10: k = 53 − X** where X is the
cycle of the `sta`'s write (the VIC sees the write one cycle later and counts
fetches from X+2). Real hardware may differ by a cycle; the trigger cycles
are runtime constants (§4.2) so a boot-time calibration can absorb it.

VICE models this exactly and also emulates the real-hardware "VSP bug"
(`x64sc -VICIIvspbug`), see §5 and §7.

## 3. Memory model: a linear VC ring, one offset per frame

Cell `v` (0..1023) ↔ bitmap `$2000 + 8v`, screen `$0400 + v`, colour
`$D800 + v`. The VIC shows 18 view rows as cells `[S, S+720)` and the UI as
cells `[U, U+280)`. **Room column `j` of row `r` always lives at cell
`40r + j − base`** (`base` = room column at cell 0 of the window, changed only
by a re-base) — so every existing "row base + col·8" site keeps working with
one added offset: `+8·S` (bitmap) / `+S` (screen, colour). Rows stay
contiguous; nothing that assumes a 40-cell run breaks.

### 3.1 The ring bound — why the window is small

1024 cells − 720 (view) − 280 (UI) − 8 (sprite pointers at `$07F8`, cells
1016–1023, which must never be displayed) = **16 cells of play**. 24 would be
possible only with an 8-cell permanently-black patch in UI row 24, and the
dialogue menu uses row 24, so no. A second screen/bitmap is impossible: VIC
bank 0 has no free 1 K ($0000 zp/stack, $0800 sprites, $0C00–$1FFF bundle
buffer + char-ROM shadow), bank 3 collides with the mask buffer/HITAIL.

Also, **`$3F40–$3FFF` is live RAM today** (cells 1000–1023: fullscreen
uniform values, VM locals high half 48 B at `$3F43`, classOfIs comm 10 B at
`$3F73`, room-change indicators, bundle scratch, a 96 B room-load staging
buffer at `$3FA0`). Each column of window costs 8 B of it:

| window | S range | UI base U | UI bitmap end | RAM to relocate | re-base every |
|---|---|---|---|---|---|
| **8 cols (M1 default)** | 0..7 | 728 | `$3F80` | 61 B (`$3F40–$3F7C`) → `$3FC0–$3FFF` (free: cells 1016–1023 are never displayed) | 8 columns |
| 16 cols (stretch) | 0..15 | 736 | `$3FC0` | + room-change 5 B, scratch 24 B, staging 96 B | 16 columns |

### 3.2 Re-base

When the camera would push S outside the window, copy the whole view by 8 (or
16) cells: 7,190 B, the same bytes as one of today's shifts — but once per 8
columns instead of every column, and with the displacement-unrolled kernel
from the block-shift speedcode experiment (9.9 cyc/B, ~71k cycles ≈ 3.6 frames).
During those frames the copied/uncopied rows are inconsistent on screen: a
~4-frame hitch per re-base. Accepted for M1 (it is strictly less than today's
per-column tear); §5 lists ways to shrink it.

The UI never moves: it sits at a fixed `U` thanks to the second trigger
(§4.2), so UI code only changes a constant (`UI_BITMAP_OFFSET`/`UI_SCREEN_OFFSET`
in game.c, `$3680/$06D0/$DAD0` literals in roomload_rom.c, dlg_bg's row 18 span).

## 4. The raster side — as built in the M0 demo

Layout (YS = the view's YSCROLL, 3 today; `make YS_VIEW=2` for the variant):

| line | role |
|---|---|
| **`$30`** | **VSP1**: trigger `$D011 = $38` (YSCROLL 0) at X1 = 53 − S → `VCBASE = S`. Lines `$30-$32` are in the top border and never badlines under YSCROLL 0 or 3, so the restore to `$3B` can land anywhere before `$33` c.14 — immune to sprite stalls. |
| `$33`–`$C2` | rows 0–17 (badlines `$33 + 8r`) |
| `$C2` c.11–54 | sync window for VSP2; the UI YSCROLL (+1) is written here, after row 17's badline at `$BB` and before `$C3` c.14 |
| **`$C3`** | **VSP2**: trigger `$3B` at X2 = 45 + S → `VCBASE = S + 720 + (8 − S) = 728`. The line is black by construction: its idle part fetches `$3FFF` (must be 0), its fetched cells 720+S..727 are shown at RC = 7, whose bytes the engine keeps at 0 (the slack cells left of the UI base; a cell that leaves the view when S shrinks gets its byte 7 cleared). No ECM/invalid-mode trick is needed. |
| `$C4`–`$FB` | UI rows 18–24 with YSCROLL 4; `$FB` is border, so UI row 24 loses its bottom pixel line. The restore `$3C` must land by ~`$C4` c.11 (the first two matrix fetches need BA 3 cycles early): with **8** sprites stalling the boundary line the CPU only resumes at c.11 and UI row 18's first 1–2 cells draw with stale attributes for that frame; with ≤ 7 sprites it is clean. |

Variant β (not built): UI YSCROLL +2 gives the restore a whole extra line
(8 sprites fine) but line `$C4` then draws UI row 18's pixel line 0 with
stale attributes, so that line must stay blank: 2 UI lines lost instead of 1.
Variant YS = 2 moves everything up one line (room pixel line 0 under the
border, UI keeps its bottom line); measured with the M0 demo's `analyze.py --ys 2`.

### 4.1 The NMI handler (both triggers, one macro `VSP_SYNC`)

CIA2 Timer A/B run continuously with period = frame (PAL 19,656), NMI on
underflow, phase-locked once at boot by a double-IRQ stabilizer. Each fires
**18 lines before its trigger line** (the lo byte wraps, so the sync gates on
the hi byte first). Per frame, per trigger:

1. **Prelude** (non-critical, ~150–600 cycles depending on enabled sprites):
   mask of sprites whose DMA group straddles the trigger line = enabled and
   `Y ≤ L−1 ≤ Y+20` (`+41` if Y-expanded); `T = stall_tab[mask]` (BA-low
   union: 3 lead-in + 2 per sprite, merged when consecutive; `T(ff) = 19`);
   `total = X + 5 − extra − 9 − T`, `adj = total & 1`, `n = total >> 1`;
   fine target `tgt = M(L−1) − 30 − extra − adj`, coarse threshold `tgt + 20 +
   extra`, slide entry `slide_end + 1 − n`. `M(L−1)` = timer lo at cycle 0 of
   line L−1, **calibrated by breakpoint** (`m0_tests.sh` does it: break at the
   fine read, `M = timer + CYC − 63·(L−1 − LIN)`; TB's value is TA's + 4
   because the stabilizer starts TB four cycles later).
2. **Sync** inside the stall-free window of L−1 (cycles 11–54: no badline,
   no sprite DMA): gate `hi ≤ hvar`; coarse poll `lo < threshold` (exit at
   c.11–19); fine read R; `D = lo − tgt − 1` (2..10); `lsr / bcc / nop nop /
   eor #$FF / adc #entry / sta jmpi+1 / jmp slide` — a page-aligned slide
   of 41 NOPs, 1-cycle resolution.
3. **Delay through the DMA zone**: the slide runs across the sprite group
   (end of L−1, start of L); the stall was subtracted as T.
4. **Residual correction**: the CPU halt is 1 cycle longer for some masks
   depending on instruction phase (measured: the +1 set changes with the
   NOP phase, so no table can fix it). After the zone: `lda timer / cmp #V /
   beq` with `V = M(L) − X + 11` absorbs it (9 cycles, on-time path 3).
5. **Trigger** `lda #TRIG / sta $D011` at X; the CPU is then stalled by the
   delayed badline (and any sprite group); **restore** `stx $D011` (X
   preloaded) afterwards.

Engine obligations found in M0:
- The handler must not run during a badline: timers fire ≥ 18 lines early
  and the prelude ends before the window even when 8 enabled sprites stall
  every line (~600 cycles worst case). **In the engine the masks should be
  precomputed** when sprite registers are written (a sprite-shadow commit
  in the main loop, or in the NMI itself), which also closes the race of a
  sprite moved into the band between prelude and trigger. Then the NMI cost
  is ~2 × 150 cycles/frame plus the two stalls.
- `$3FFF` must stay 0 (idle fetch); today it is room-load staging RAM.
- Boot: KERNAL out (`$01 = $35`), RAM vectors `$FFFA`; the demo keeps
  `$0318` untouched. The handler needs I/O mapped (force `$01 |= 4`).
- `wait_raster(50)`'s exact compare now sits on the VSP1 line; move it.
- PAL only so far: NTSC needs its own FRAME, cycle table and M constants.

### 4.2 Calibration constants (runtime bytes)

`hA/mA`, `hB/mB` (timer hi/lo at cycle 0 of L−1), and the k = 53 − X
offset are the only numbers that tie the code to a VIC/CPU revision. The
demo stores them in zero page so they can be poked live; the engine should
keep them as data and (later) calibrate on real hardware.

## 5. M0 results (2026-11-08, VICE 3.10 x64sc, PAL)

The M0 demo (`tools/vsp_demo/`, since removed): `vsp_demo.s` (+ `vsp.cfg`, `stall_table.inc`),
`run_variant.sh` (build + launch on monitor port 6555), `m0_tests.sh`
(calibrate by breakpoint, then the matrix), `shot.sh` + `analyze.py`
(screenshot through the VICE monitor; every bitmap cell encodes its own cell
index, so the analyser verifies where all 1000 cells landed, that the VSP2
line is black and that the line-7 "VSP-bug canary" is untouched).

Matrix, YS = 3, S ∈ {0, 3, 7} (window starts), all 1000 cells checked:

| sprites (solid, parked in the left border) | result |
|---|---|
| none | exact |
| 4 on the VSP2 line / 4 on the VSP1 line / both | exact |
| all 8 on the VSP1 line (T = 19) | exact |
| all 8 on the VSP2 line (T = 19) | view exact, UI row 18 cells 0–1 damaged (restore deadline, §4) |
| 4 Y-expanded at Y=$18 reaching the VSP1 line | exact (expansion rule verified) |
| same, not expanded (inactive) | exact |
| 20 s auto-sweep of S with 8 sprites | `err` = 0 (fine delay never out of range) |

Stall table vs measurement (test instance, one mask per frame): the union
model is exact for 231 masks and 1 cycle short for 25 — a different 25–31 at
another NOP phase — hence the runtime residual correction instead of a table
fix. Stabilizer, timer phases and `k = 53 − X` were all confirmed by
breakpoint (`LIN`/`CYC` readouts).

YS = 2 variant and `-VICIIvspbug`: see the addendum at the end of this doc.

## 5c. M1.a — VSP layout live in the engine (2026-11-08)

The game now runs with both triggers every frame (PAL), the UI panel at VIC
cell 728 and the view window at S = 0.  **The scroller does not move S yet**,
so the coarse block shift still does all the work and the pan rate is the
old one (bar: 2.995 / 3.015 col/s right / left — the 2026-09 baseline).
Verified in VICE: intro to room 38, SCUMM Bar (boot_warp 666) renders and
pans both ways cleanly, `vsp_err` = 0, local-variable tests pass.

What changed:
- `src/game/vsp_nmi.s` (LOWCODE handler, HICODE installer), `vsp_gate.inc`
  (inline gate for ROM banks).  `vsp_install()` runs after
  `snd_irq_install()`; NTSC leaves the triggers off.
- UI base 720 → 728 at every UI site: `game.c` UI_* offsets,
  `roomload_rom.c` clears / strip save / fullscreen row shift,
  `objimg_draw.s` row table, `bmptext_compute_offsets`, `bmpc_core`,
  `ui_pad_line`, `conv_rom.c`, `ui_verbimg.s`, the boot seed.
- `$3F40-$3F7C` tenants moved to `$182E-$186A` (VM locals high half,
  classOfIs comm, getVerb scan flag, NMI vector holder); the hole came from
  shrinking COL_BANK/SLOT_TABLE to 128 columns (`build_crt.py` asserts it).
- Sprite writes go through `vsp_sprite_gate` (spins while the raster is in
  a trigger's lead window); `switch_to_bitmap` no longer writes `$D011`
  while VSP is on; the NMI skips while `_view_hold` blanks the display.

Gotchas found on the way (all fixed; keep them in mind for M1.b):
1. `bmptext_save_region` runs with `$01 = $34`: bit 2 is set but LORAM/HIRAM
   = 0 maps RAM over `$D000` anyway, so the NMI must force `$01 = $35`, not
   `ora #4` — otherwise it reads `$DD0D` from RAM and never acks CIA2.
2. Every loader blob (`$0300-$03F8`) overwrites `$0318`: an NMI during a
   room load jumps into blob bytes and CIA2's NMI line stays low forever.
   `install_*_loader/mover` mask CIA2 NMIs; `call_blob_and_restore_vectors`
   re-applies `$0318` from VSP_NMI_VEC (`$1869`) and re-arms them.
3. The `$0B40-$1C3F` "view sweep" quoted in romcall.h is pre-streaming;
   `$0100-$013F` is NOT safe (the limb compositor stages there), `$182E+` is.
4. The NMI lead must be 18 lines: with 7 enabled sprites the prelude takes
   ~600 cycles and a 12-line lead missed the sync window (`vsp_err` > 0).
5. Keep `wait_raster(50)`: 51 is the first badline and the exact compare
   can miss it every frame (game hang).  50 is free since VSP1's NMI ends on
   line 48.

Calibration (in the source): TA `$48E4`, TB `$48E8` at cycle 0 of L−1, fine
reads land on line 48 c.39 / 195 c.31.  MAIN has 23 B free, HITAIL 118 B.

M1.b: the camera drives (base, S); +8·S at the view sites listed in §3
(column helper, objimg blit2, bmptext, bmpc_core, view loader); the shift is
replaced by the re-base mover every 8 columns; byte 7 of the slack cells
720..727 cleared on S changes.

## 5d. M1.b — the scroller drives S (2026-11-08)

A one-column camera step is now S +- 1 (`vsp_cam_right/left`, bank 8
`gfx/scroll_rom.s`); every 7th step re-bases with one linear move by 7
cells (`move_left/right`, 4x-unrolled `(zp),y` copies) and S jumps 7 -> 1 /
0 -> 6.  The column loader writes at screen col + S; objects
(`objimg_draw.s` blit2), text (`bmptext_compute_offsets`) and the
save-under (`bmpc_core`) add S on view rows.  S lives at `$186B` (fixed:
bank 8 writes it), `$186C` = enable, `$186D` = the per-frame latch the TA
trigger takes so both triggers agree.  S resets to 0 in
`_scroll_install_helper` (full repaint) and at room change
(`game_change_room.s`).  The RAM column helper walks cells (and now puts a
25-row room's rows 18-24 at the UI base, which M1.a had missed).

Pinned to the old 1-cell move: VSP off (NTSC, or `$186C` = 0) and 25-row
wide+fullscreen rooms (their rows 18-24 are room art at the fixed UI base).

Measured (VICE, same session):

| | result |
|---|---|
| room 33 walk, `perf_walk_time.py --y 131`, same cart with `$186C`=0 | 4.855 s / 100 px, 5.35 fps |
| room 33 walk, VSP on | **3.627 s / 100 px, 7.18 fps (-25%)**; passes/100 px 26.0 both |
| bar forced pan (`perf_scroll_pan.py`) | 3.0 -> **4.43 / 4.46 col/s** |
| S = 0..7 poked with the camera still | view moves exactly 8 px per S, UI never moves |
| bar pans vs M1.a screenshots at the same scroll_x | pixel-identical except animation and cursor |
| room change with S = 5 -> room 38 | S reset to 0, room correct |
| message at S = 5 | drawn in place; background restored exactly |

Calibration note: the top trigger needed X1 = 52 - S in the engine (53 - S
showed S - 1 for every S >= 1; S = 0 hides it because a write at or after
cycle 52 fetches no cells either way).  TB stayed at 45 + S.

**Late / nested NMI fix (2026-11-08).**  The first part-1 replay on a VSP
build jammed on the room 34 -> 36 load.  `call_blob_and_restore_vectors`
(roomload_rom.c) re-arms CIA2 after every loader blob; a timer flag latched
while masked fires the NMI at once, anywhere in the frame (`vsp_err` counts
these).  That late handler's prelude could overlap the other timer's
underflow, the NMI nested, and the nested entry overwrote the saved `$01`
(then a static byte): the outer RTI resumed Bank-18 code with `$01=$35`, ran
MAIN RAM at `$8B08`, skipped the bundle-copier restore, and
`game_change_room`'s `jsr $0340` slid into the view loader's NOPs.  Fix in
`game/vsp_nmi.s`: `$01` is saved on the stack, and an NMI whose timer hi
byte is below `LATE_HI` (> ~455 cycles after the reload) exits at once.

Open items: the re-base is still a ~4-frame copy (visible tear once per 7
columns; the speedcode kernel or an REU would shrink it); MAIN has 7 B
free; replay chains, carts 2/3, Loom and MI2 not yet run; the intro's
25-row wide pan uses the new 4x-unrolled mover (old was 8x) — speed not
re-measured; Loom/MI2 image verbs drawn in view rows would need + S.

## 5e. Build flag (2026-11-09)

VSP is now an optional build, `make VSP=1`, **default off** (decided
after reviewing the VSP RAM-bug risk on real hardware).  `GAME_VSP` /
`GAME_UI_GAP` come from `gen_game_limits.py --vsp`; every VSP site is behind
`#if GAME_VSP` / `.if GAME_VSP` (`.if ::GAME_VSP` inside a `.proc`), and with
the flag off the code is the pre-VSP code: UI base 720, the original 8x
per-row shifts in bank 8, no NMI handler / installer / CIA2 timers, no NMI
masking around loader blobs, no sprite gates, `switch_to_bitmap` owns `$D011`.
Kept in both builds (plain memory moves, no timing): the `$3F40` tenants at
`$182E-$186D`, the 128-column table limit, and the cell-walking column helper
(identical output at S = 0 and gap 0).

Budgets (MI1 cart 1): release VSP=0 MAIN 1616 B / HITAIL 414 B free, VSP=1
865 / 117; debug (DEBUG_RNG + DEBUG_STEP) VSP=0 789 / 308.

## 5b. Milestones

- **M0 — standalone demo**: DONE (§5). Kill criterion cleared.
- **M1 — engine integration**: NMI handler + boot phase lock (LOWCODE,
  `$4000-$7FFF`); precomputed trigger-line masks from the sprite writes; UI
  base constants 720 → 728; `+8·S` at the 7 view choke points (coarse shift
  L/R → replaced by the re-base mover, `$0A00` column helper,
  `objimg_draw.s` blit2, `bmptext_compute_offsets`/`seg_place`, `bmpc_core`,
  view-loader blobs); relocate 61 B from `$3F40` and keep `$3FFF = 0`;
  `wait_raster` → 51; scroll_x ↔ (base, S) mapping incl. save/load; the
  re-base mover from the block-shift speedcode; PAL/NTSC table; boot-time
  toggle falling back to the shift path. Gates: part-1 replay chain, Loom +
  MI2 carts, `check_mem_collisions.py`.
- **M2 — pacing**: multiple columns per lap during a glide; measure with
  `tools/perf/perf_walk_time.py` (room 33 route 122↔600, y = 131): target ≤ 16 s
  per crossing from VSP alone, then approach 12 s with the glide rate.
- Later: REU-accelerated re-base, 16-column window, variant β, real-hardware
  calibration mode.

## 6. Verification protocol

Same-session A/B only, with a positive control (`plan_perf_backlog.md` §2.1):
`perf_walk_time.py` crossings with `passes/100px` flat; column rate from
`perf_loop_count`; bitmap/screen byte-compare after paired pans vs a stock
build; screenshot diffs at matched `scroll_x`. Full smoke: boot, bar entry,
both pan directions, dialogue menu (rows 19–24), fullscreen room, save/load,
music alive, NTSC build in VICE (`-ntsc`).

## 7. Risks

- **VSP bug on real hardware** (Åkesson, "Safe VSP"): on some C64s a
  mid-line badline during idle corrupts bytes whose address ends in 7/f
  (bit-swaps among fragile cells of one page; page not controllable). Emulators,
  FPGA machines (Ultimate 64 etc.) and VSPfix boards are immune; "on many
  machines the critical situation simply doesn't occur"; some crash. Mitigation:
  a boot-time toggle (fallback = today's shift path), documented in
  `known_limitations.md`; VICE's `-VICIIvspbug` for stress tests.
- **8 sprites on the UI boundary line**: 1–2 damaged cells in UI row 18 for
  that frame (§4). Enforce ≤ 7 in the sprite multiplexer, or build variant β.
- **Timing constants**: `k = 53 − X`, M(L−1), the stall table and the +1
  residual are VICE-measured; real hardware must be re-verified (keep the
  constants as data, add a calibration mode).
- **MAIN space** for the handler (~450 B incl. two 41-byte slides and the
  256-byte stall table; 259 B free today → relocate cold code to HICODE or
  shrink the table to the 32 masks of sprites 3–7 plus a formula).
- **Replay determinism** (frame-flip), see §4.1 of the old plan: +~600
  cycles/frame can flip a lap across a frame boundary.

Sources: https://www.linusakesson.net/scene/safevsp/index.php ,
VICE 3.10 `src/viciisc/vicii-cycle.c`, `src/c64/cart/reu.c`.

## Addendum — variant and VSP-bug runs (2026-11-08)

- **YS = 2 variant** (`make YS_VIEW=2`: view YSCROLL 2, VSP2 on `$C2`, UI
  YSCROLL 3): identical matrix result — every case exact except "all 8
  sprites on the VSP2 line" (UI row 18 cells 0–1). Calibration constants are
  the same as YS = 3 (`$48DB`/`$48DF`), as expected since VSP1 is on `$30`
  either way and TB's trigger moved with its timer.
- **`x64sc -VICIIvspbug`**, YS = 3, 30 s auto-sweep with 8 sprites then
  S = 1 and 6 checked: all cells exact, canary clean, `err` = 0. Read with
  care: VICE's model (`vicii_handle_vsp_bug`) fires with a probability keyed
  on `(line & 7)` and a "channel" = old XOR new YSCROLL, and picks random
  "safe" channels per run (the log said 0137 and 0127). Our two events use
  channels 3 (`$30`: 3→0) and 7 (`$C3`: 4→3) — both safe in those runs, so
  this is not evidence of immunity. The model's corruption rule is the Safe
  VSP one: in a hit page every byte at `xx7`/`xxF` gets the bits that differ
  among them randomised; the demo's bitmap pages have all those bytes = 0
  (the canary), so they can never corrupt — the engine's view cells will not
  have that property (byte 7 is room graphics). Real-hardware verification
  and the fallback toggle (§7) stand.
