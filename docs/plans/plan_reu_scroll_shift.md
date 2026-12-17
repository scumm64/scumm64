# Plan: REU raster-raced repaint for wide-room scrolling (NOT STARTED)

Status: not started; parked until the real-hardware I/O2 gate test (§4)
passes. Rescoped 2026-11-09, replacing the 2026-07-12 "DMA stash + shifted
fetch" plan.

Related: `plan_vsp_scroll.md` (closed 2026-11-09; the re-base tear an REU
would have fixed), `src/gfx/scroll_speed.s` (the row-by-row speedcode shift
this would replace).

## 1. What an REU can and cannot buy here

An REU does not make RAM faster. It offers:

- **Extra memory** — worth ~nothing to this engine. EasyFlash ROM is already
  zero-wait, mapped, random-access storage, and cold code already pages
  through ROM banks. RAM pressure (MAIN, page `$CF`) is about *visible*
  addresses, which an REU does not add.
- **DMA at ~1 cycle/byte** vs ~8 cyc/B for the best CPU copy. This is the
  only real speed lever, so the question is where the engine moves bulk
  memory.

The one place that matters is scrolling. Measured 2026-11-09 (room 33,
`tools/perf/perf_walk_time.py --y 131`): walking **4.081 s/100px** with the
row-by-row speedcode shift, **2.784 s/100px** with the shift stubbed — the
shift is still **~32 % of walking time**, and the copy is near its CPU floor.

Secondary uses (decompressed-room cache for faster room entry, `$C000`
bmptext save/restore) are small and do not justify the work on their own.

## 2. The idea: no shift — fetch the window, ahead of the beam

Instead of shifting the visible planes and drawing one new column:

1. **At room load**, stash the whole wide-room view to the REU in **row-major**
   layout per plane (bitmap rows of `width*8` bytes, screen and colour rows of
   `width` bytes). The column-major ROM view is the source; the stash is a
   one-time cost per room entry.
2. **Per column step**, for each of the 18 view rows, DMA-fetch the 40-column
   window from REU into bitmap / screen / colour RAM: bitmap 320 B, screen
   40 B, colour 40 B — three transfers per row, row by row (keeps the
   speedcode's rule: never let one plane run ahead of the others across rows;
   whole-plane runs showed each cell's neighbour's pixels in its old colours).
   Totals: ~7.2 KB + 54 register setups ≈ **9k cycles**, vs ~81k cycles for
   today's shift + column draw.
3. **Timing**: start the fetch once the raster leaves the bottom of the view.
   DMA writes a 320-B bitmap row in ~330 cycles; the beam needs 8 lines
   (~504 cycles) to display one. Once row 0 is done before the beam returns to
   the top of the view, every later row stays ahead of the beam → **no tear,
   no double buffer**, on PAL and NTSC alike. (PAL has ~168 off-view lines ≈
   10.5k cycles, so the whole fetch even fits off-screen there; NTSC relies on
   the beam race.)

Payoff: shift and column draw both disappear from the scroll path. A
column-per-frame pan becomes affordable, i.e. the original's ~10 col/s glide
against today's ~3–4. This is the largest perf lever left, and it delivers the
tear-free re-base VSP could not.

## 3. Why it is gated: the I/O2 conflict (verified)

- VICE `c64/cart/reu.c`: the REU's io2 device covers **`$DF00-$DFFF`**,
  "regs `$df00-$df1f`, mirrors `$df20-$dfff`". `c64/cart/easyflash.c` claims
  the same page for its 256 B RAM. VICE's default `IOCollisionHandling`
  (`c64io.c`, `-iocollision`) is *detach all* on a read collision.
- The engine uses that page throughout: ~40 distinct `$DFxx` addresses in 32
  source files (SID driver state `snd_state.inc`, the `$DFF0-$DFFC` SND command
  ring, scattered state up to `$DFFF`) and 53 references to
  `EF_BANK_SHADOW`/`EF_MODE_SHADOW` (`$DF00`/`$DF01`).
- Because of the mirror, **every `$DFx1` write (`$DF01`, `$DF21`, …) is also a
  write to the REU COMMAND register** — bit 7 executes a transfer. The engine
  writes `$DF01` on every ROM-call exit.
- On a real 17xx + EasyFlash via a port expander, both cards drive the bus on
  `$DFxx` reads.

Consequences:

1. An REU build must stop using the EasyFlash RAM page **entirely** — not just
   `$DF00-$DF0A`. Its contents need a new home visible under every memory
   configuration, from the SND IRQ and from ROM-side code. Page `$CF` is full;
   this RAM hunt is the main engineering cost before any DMA code.
2. Hence a **build-time flag** (`make REU=1`, like `VSP=1`), not runtime
   detection: a runtime probe cannot be safe when an REU may or may not mirror
   over state the engine is using.
3. **Write-only REU protocol** (hypothesis): DMA halts the CPU, so the engine
   never has to *read* an REU register — no status polling. Detection can be
   done through RAM: stash a signature to REU, overwrite it in C64 RAM, fetch
   back, compare in C64 RAM. If the EasyFlash RAM still answers `$DFxx` reads
   on real hardware, a write-only engine never triggers the bus fight. Unproven.

## 4. GATE — one session, decisive (do this first)

Standalone test cart in the style of the VSP M0 demo (docs/archive/plan_vsp_scroll.md §5): EasyFlash cart with
**nothing** stored in `$DFxx`, then:

- write-only REU setup; RAM-side detection (§3.3), reporting present/absent;
- stash a test bitmap row-major, raster-raced fetch of a 40-column window
  (§2.3), stepped one column per frame across a 2× wide image;
- music-style raster IRQ running, to see DMA slip.

Run it:

- VICE with `-reu` and default collision handling, and with `-iocollision 2`
  (AND wires); also without `-reu` (detection must say absent, nothing breaks);
- **real hardware**: Ultimate 64 / 1541 Ultimate II+ (EF emulation + REU
  together — I/O2 arbitration there is UNKNOWN, check it, don't assume), and a
  17xx/clone REU + EasyFlash on an expander if available.

Pass = correct detection both ways, no tear, no crash, on at least one real
hardware combination players actually own. **If it passes only in VICE, close
the plan** — a VICE-only accelerator is not worth an alternate build.

## 5. After the gate (outline, not designed yet)

1. **`make REU=1` relocation**: move all EF-RAM state out of `$DFxx`
   (shadows, SND state, SND ring), gated by `check_mem_collisions.py` and
   `check_bank_shadow.py`; non-REU build unchanged. Replays must pass in both.
2. **Room-load stash** of the view into REU (row-major), with REU addresses per
   room; repeat-entry caching optional.
3. **Raster-raced fetch** replacing `_scroll_coarse_left/right_impl` + the
   column draw under `REU=1`.
4. **Keep the REU copy authoritative**: everything drawn into the visible view
   must also reach the REU image, or be redrawn after each fetch — drawObject
   object images (`objimg_dirty.s`), bmptext over the view, and the column
   mask ring (masks are not visible; they can keep their current path, or
   fetch from a REU-side mask image).
5. **NMI interaction** if the half-sprite multiplexer lands: a ~330-cycle row
   transfer that overlaps a waist delays the swap; split or schedule.
6. **Pacing**: once a column costs ~0.5 frame, revisit the pan rate
   (`plan_camera_snap_scroll.md` option C) — that is where the 10 col/s target
   is won.

## 6. Verification protocol

Same-session A/B only: `perf_walk_time.py` crossings (room 33, `--y 131`),
`passes/100px` flat; bar pan via `perf_scroll_pan.py`. Visual: no tear, no
plane flashing, checked by eye in every scrolling room including the intro's
25-row fullscreen pan. Music cadence unchanged (DMA halts the CPU; the CIA
elapsed-frames clock should absorb it, verify anyway). Part-1 replay chain
PASS on both builds. Real-hardware run before calling it shipped.
