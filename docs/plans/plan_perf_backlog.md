# Perf backlog — what is left, measured, ranked

**Status:** backlog. §2.1 done (dispatch chain reordered; the jump table was
deliberately not taken; the walking A/B was never recorded); §2.3
`OP_ANIM_STEP` was built and reverted. Open: §2.2 the fetch ZP pointer, §2.4
the chunked script window, §2.5 animated-cell delta masks. §5's
`BMPTEXT_STR_BUF` defect is fixed.

**Written 2026-09-21**, from a cycle-exact profile of the SCUMM bar taken the
same day. This is the forward-looking list of what is left; when you finish
an item here, record the result and update this table.

**Everything below is measured, not estimated.** Where a number is modelled
rather than observed it says so. Re-measure before acting on any of it: the
ranking changed twice in 2026-09 because the underlying costs moved.

## 0. Status 2026-11-11 — walking pass, room 33 (read this first)

Measured with `tools/perf/vice_slot_trace.py --walk 600 131 --prof` over one walk
across room 33.  Walk time 4.29 -> 3.61 s/100 px over
2026-11-10/11: ego box stamp (plus the walker clamp, -10%) and the frame gate
(-6.5%); docs/architecture.md has both.

| share of a walking pass (before the two fixes) | % |
|---|---|
| column shift (row speedcode, near its copy floor) | 37.6 |
| rest of scrolling: new column, object redraw, mask | ~9 |
| walkbox scans (fixed: stamp) | ~15 |
| SC_023 hover script | ~11 |
| ego sprite mask + frame | ~4 |
| raster waits (fixed: gate) | ~8.5 |
| interpreter, script window, input, music, rest | ~15 |

**Sprite z-mask row loop (2026-12-04, `gfx/mask_sprite.s`):** the ego's
redraw (every 3rd pass) was 5.3% of a room-33 walking pass, 82% of it the
mask at ~420 cyc a sprite row with no shortcut for empty mask rows.  The row
loop now steps the row pointer instead of multiplying, reads 2-3 mask bytes
(not 4), skips rows whose mask bytes are all 0, and aligns with at most 4
left or 3 right shifts.  Byte-identical to the old routine on 6000 random
cases (py65, normal + tall builds).  Per call 9.2k -> 5.4k cyc on a fully
masked area, 2.5k on an empty one; in room 33 the mask per redraw went
17.7k -> 8.3k and the walking pass 134.1k -> 128.4k cyc (-4.3%).  Bank 4
+39 B (MI1/MI2 84 B free).  Re-masking on every pass (not only every 3rd)
would now cost ~+6% of a walking pass, down from ~+11%.  **Same day, by
choice: the ego and NPC redraw gate went from every 3rd pass to every 2nd**
(`MASK_PHASE` / `npc_phase`), so the mask lags a moving sprite less; the walk
cycle shares the gate and plays 1.5x faster.  Room 33 walking pass with both
changes: 131.2k cyc (-2.2% vs the 134.1k before either); redraw 11.1k each.

**Scrolling passes run one script (2026-11-11):** on a pass where the screen
scrolled, the VM services one running script, round-robin
(docs/architecture.md "Timing").  Bar pan 3.96 -> 4.81 col/s (+21%), room 33
walk 3.84 -> 3.41 s/100 px (-11%), and it is felt in play.  This is the cheap way at the
F5 gap; SC_023's own cost (below) now only matters on non-scrolling passes.

**SC_023 (every room, every pass) is not one cost.**  20.3k cycles a run:
~30% the 32-byte global-script window (7 reloads: it resumes at its yield
point, jumps to the top, skips the hover-change block, so it touches three
stretches of a 457-byte script), ~25% dispatch + C handlers, ~15% byte
fetch, ~15% eval stack / compares / globals, `findObject` itself ~4%.  The
dispatch chain is not it (its opcodes sit at positions 1-8; ~1.8k cycles a
run).  The window redesign (§2.4) is worth ~3% of
a walking pass; work stopped here for now.

**Not worth doing, measured:** memoising the ego box for a STANDING ego only
(+34% idle passes, imperceptible -- ~80 -> 60 ms click latency); per-pass
walk-frame updates (sliding feet: every pass costs 7% pass rate, every 2nd
2.5%; game.c `MASK_PHASE`).  **A larger ego step per pass** (time-based, up
to 2x) was analysed 2026-11-10 and dropped before code: the camera moves at
most one column (4 game px) per pass, so the ego outruns it, scripted
followCamera then snaps (room 34 already does this at its walkSpeed(16,8)),
and room 85's Melee-bridge intercept (`getDist <= 2`, sampled every other
pass) would be stepped over about half the time.  **Giving on-edge walk
targets a box** (so they path instead of taking the `@bfs_failed`
direct-walk rule) was built and reverted 2026-11-11: room 33's benchmark
target (600,131) turned out to be ~90 px past the last box, not on an edge,
and an in-floor walk showed the same ~10% stamp gain, so the case was never
shown to occur.

---

## 1. Where a pass actually goes

SCUMM bar, settled, ego x=30, camera 0 — the crowded end of the room.
~200k cycles per pass at ~5 fps, ~140 opcodes per pass.

| | per opcode | % of a pass |
|---|---|---|
| VM dispatch overhead (13 instrs on every opcode + 34 on most) | 134 cyc | ~9% |
| `_vm_fetch_byte` (2 calls x 54 cyc) | 108 cyc | ~7.5% |
| script-window refill check + copy stub | 136 cyc | ~9.5% |
| the opcode handlers themselves | 156 cyc | ~11% |
| `blit_object` | — | ~10% |
| dirty scan (`drain_once`) | — | ~7.5% |

**~26% of every pass is VM overhead that does no work** — larger than the
blitter, and more than twice what the handlers cost. `_vm_step_impl`'s self
time is 290 cyc/opcode; the split above comes from `prof disass $80fb`
bucketed by execution count (instructions that run on ~100% of opcodes are
fixed overhead; the long tail is handlers).

---

## 2. The backlog, ranked by measured size

### 2.1 VM dispatch overhead — chain REORDERED 2026-09-21; wins while MOVING, flat while idle

The free experiment is done. **Reported "a lot faster" in play in the archway
and village views and snappier in single-view rooms** — and the A/B below,
which said "no change", was taken in a workload that by construction could
not contain the win. Read both halves before quoting either.

What is solid, because it comes from instruction EXECUTION COUNTS
(`tools/perf/vm_opcode_prof.py`) rather than from any self/total attribution:

| failed-compare cycles per opcode | before | after |
|---|---|---|
| room 10 / room 33 pooled | **160** | **55** |

The top of the chain had been the authoring order, not the hot order: the
stack/arith/branch core (LDI/STG/YIELD/LDL/LDG/JZ/STL/JMP/JNZ = 84% of all
execution) sat at positions 10-24, while the actor-ops arm
`(op & 0x1F) == OP_PUTACT_BASE` was at position 90. That much was worth
fixing on its own terms and the chain should stay in frequency order.

**Do NOT quote the "% of vm_step_impl self / % of VM total" figures this
section used to carry** (63%→37%, 28%→11%, 251→174 cyc). They came from
`prof`'s self/total split, which is not stable across a code move — see the
first trap below — and they were wrong.

**The jump table is worth even less than the reorder was.** Re-profiling the
reordered build says a further reorder wins only ~2% more of the dispatch
cycles, and the dispatch cycles themselves did not convert into frame time.
Against 512 B in a bank with **42 bytes free** (the reorder cost 5, to longer
branch bridges) that is not a trade worth hunting for.

Two tools carry this, and both are gates worth running again:

* `tools/perf/vm_opcode_prof.py` — exact opcode frequency with no instrumentation
  in the build. VICE counts every instruction, so the count at arm N's `cmp`
  is the number of opcodes that got that far, and consecutive differences are
  the hit counts. `--audit` shows the sieve's work.
* `tools/perf/vm_dispatch_overlap.py` — **run this after adding any arm**,
  especially a masked set-test one. Two arms that can match the same opcode
  value are order dependent, and swapping them runs the wrong handler with no
  build error. Exactly two such pairs exist: `$69` before the
  `OP_FACEACTOR_BASE` set, and `OP_WALKSPEED` (`$71`) before
  `OP_ANIMCOSTUME_BASE`.
* `tools/perf/vm_reorder_dispatch.py` — re-derives the order from fresh profiles
  and rewrites the chain. It refuses to emit an order that breaks a pin, and
  it checks that the identity permutation reproduces the file byte for byte
  before it writes anything.

`check_opcode_map.py` still gates the opcode map against `vm_rom.c` and
passes (134 exact ops, 7 var-bases).

**A/B RESULT (2026-09-21): no change WHILE STANDING STILL — and that is a
statement about the sample, not about the change.** See "why this A/B was
blind" below; it measured an idle scene.

Carts built from clean HEAD, then the old bank-17 ROML+ROMH CHIP packets
patched into the new `.crt` so the pair differs in **0 bytes outside bank
17**. Both machines poked to room 33, same running scripts:

| room 33, `[23, 156, 202]` | baseline | reordered |
|---|---|---|
| passes in the window | 463 | 463 |
| VM opcodes | 18,987 | 18,983 |
| idle cycles at the frame boundary | 1,389,204 | 1,388,924 |
| **fps** | **11.56** | **11.56** |

Byte-identical pass counts, idle time and frame rate, reproduced across
repeats. The chain really does execute ~105 fewer failed-compare cycles per
opcode — that number comes from instruction EXECUTION COUNTS and is not in
doubt — but at ~41 opcodes per pass that is ~4.3k cycles out of an ~85k
cycle pass, and none of it showed up end to end.

**Two measurement traps this exposed, both of which produced a confident
wrong answer first:**

* **`prof`'s self/total split is not stable across a code move.** VICE keys
  profiling contexts on JSR targets, and the reordered build grew a NEW
  context at `$88fd` — an address *inside* `_vm_step_impl` — carrying 13.8%
  total. That alone made self look 32% better and total 6.5% worse. Neither
  figure was real. `vice_profile.py`'s docstring already warns that
  `$8000-$BFFF` attribution is ambiguous; believe it, and cross-check any
  self/total claim against a whole-machine figure (passes, fps, idle) that
  cannot be reattributed.
* **The ROOM is part of the workload and `bench` used not to record it.** An
  earlier run compared room 38 against room 33 at the same script population
  and read 14.48 vs 15.03 fps as a regression. `perf_fps_sampler.py` now
  groups by `(room, population)` and prints both; a bare population is no
  longer quotable.

**Also worth knowing before re-attacking this**: a faster VM changes script
scheduling, so the two builds drift into different populations on their own
(202 vs 203 in room 10). Both builds do run both scripts — it is phase, not
behaviour — but it means a free-running A/B cannot be trusted to stay
matched. Poke both to the same room and verify the grouping key.

**WALK-CROSSING TIME IS A BLUNT BENCHMARK — wall-clock pacing absorbs a
small throughput win, but not a large one.** Measured
2026-09-22, room 33, route-pinned `122<->600` on the walk line y=131, four
crossings each, carts differing in 0 bytes outside bank 17:

| | baseline | reordered |
|---|---|---|
| seconds per 100 px | **5.408** | **5.406** |
| per-crossing time | 25.14 s x4 | 25.14 s x4 |
| passes per 100 px | 25.9 | **26.5** |
| fps while walking | 4.78 | **4.89** |

Identical duration to 0.04%, with the faster build running **2.3% more
passes** and advancing the ego correspondingly less per pass. The mechanism is
`src/game/frame_clock.s` (added 2026-09-17): the VM's `delay`
countdown is decremented by MEASURED ELAPSED FRAMES
(`vm_tick_phase1.s:394 sbc SCRIPT_DELAY_STEP`), not once per pass, and
`FRAME_ELAPSED_CAP = 50` only bites at 1 s per pass. MI1's walk is
script-driven, so a faster engine burns the same wall-clock delay and arrives
at the same moment — it just draws more, smaller steps on the way.

**But duration is not fully locked** — a third cart settles it. Same room,
same population, same route and walk line, four crossings, a build from
before the scroll fix and before the reorder:

| | C (pre-scroll-fix) | A (no reorder) | B (with reorder) |
|---|---|---|---|
| seconds per 100 px | **5.825** | **5.408** | **5.406** |
| total, 4 crossings | 108.11 s | 100.37 s | 100.55 s |
| fps while walking | 4.52 | 4.78 | 4.89 |

C is **7.7% slower** than A while A and B differ by **0.04%**. So the harness
does resolve a real difference, and "A equals B" is a finding, not blindness —
**that is the positive control, and no null result here should be believed
without one.** The rule of thumb: a ~2% throughput change is absorbed by the
pacing and shows up only as smoothness; a ~8% one shows up in the clock too.

**ATTRIBUTION VERIFIED BY HAND (2026-09-22).** In play the game
"feels A LOT faster" and, timing a pan, "35 seconds with one version and 40
with another". Retested by hand against these three carts: **A and B are
practically identical; C is 4-5 s slower.** So the subjective jump was
the scroll fix, one engine file (`src/game/objimg_dirty.s`),
which stopped room 33 paying 43 ms per scrolled column to scan for positioned
objects it does not have — **not** the dispatch reorder. The reorder's
contribution is the ~2.3% pass-rate/smoothness difference.

Keep the three carts' recipe in mind for the next such question: build the
suspect commit and its parent, patch only the differing bank into one image
where possible, and have a tester drive them blind.

**WHY THAT A/B WAS BLIND — the trap that matters most here.** The sample was
taken with the ego standing still. An idle scene's VM is a `getRandomNr` poll
loop: the opcode profile was `LDI, YIELD, JMP, STG, LDG, JZ, RAND, MOD, GT`
and **not one actor, walk or animation opcode**. Those are exactly the arms
the reorder moved furthest, measured from the two shipped bank-17 images:

| arm | old pos | new pos | cycles saved per execution |
|---|---|---|---|
| `(op & 0x1F) == OP_PUTACT_BASE` (putActor/walkActor) | 96 | 16 | **720** |
| `(op & 0x1F) == OP_ANIMCOSTUME_BASE` (animateCostume) | 118 | 48 | **630** |
| `OP_GETACTX/GETACTY/…` (polled every walk step) | 73 | 15 | **522** |
| `OP_WALKSPEED` | 103 | 47 | 504 |
| `OP_RAND` / `OP_MOD` | 56 / 58 | 10 / 11 | 414 / 423 |

So the idle A/B sampled the one regime where the reorder is worth nothing,
and reported it as the verdict. **A VM perf figure taken with the ego parked
is not a figure** — walk the ego and scroll the camera, or the workload
excludes movement entirely. `tools/perf/perf_scroll_pan.py` drives a camera pan;
use it (or a scripted walk) for anything that touches actor or animation
opcodes.

Arms that got WORSE and are worth watching: `OP_MUL` (17→61, −396),
`OP_LT` (20→62, −378), `OP_NE` (19→51, −288), the PRINT family (29-30→65-66,
−324) and `OP_DELAY` (3→35, −288). Comparisons are not rare, so if a future
profile shows `OP_LT`/`OP_NE` hot, re-run `vm_reorder_dispatch.py` with a
sample that includes movement rather than hand-moving them.

**So what is §2.1 worth?** Not yet quantified in the regime where it pays.
Play shows a large subjective gain while moving; the per-arm deltas
above say why that is plausible. Somebody should measure a walking/scrolling
A/B and put the number here. The jump table remains a poor trade (512 B
against 42 free) but its ceiling is no longer established either.

### 2.2 `_vm_fetch_byte` — ~7.5% of a pass

24,073 calls x 54 cycles in an 18 s window. Most of it is re-adding
`SCRIPT_BASE + VM_PC` from scratch for every byte. A ZP pointer maintained at
PC-change time makes the call ~22 cycles, so ~5% of a pass.

**Gate: audit every writer of `VM_PC`** — asm and the C side's raw `$CF4E`
pokes — before a line is written. A missed writer executes the wrong bytes,
which is the same failure class as the boot break when the script window
moved to `$1C00` (one of four places naming its address was missed) and just
as silent.

### 2.3 Compile endless draw-loops into an engine animation descriptor — ~6%, and it only reaches 12 ROOMS

**ATTEMPTED AND REVERTED 2026-09-22**. The engine
half worked and both opcode gates passed; what killed it is its REACH, which
should have been measured first.

`anim_throttle.find_animation_yields` over every local script in the game
finds **16 scripts in 12 rooms** with an endless draw-only loop:

    014 015 028 040 041 042 070 071 074 075 077 082

**Rooms 33 (archway) and 34 (village view) are not among them** — the
heavy-scrolling rooms that matter most in play have no qualifying animation
at all. Room 33's hot loop profiles as `LDI/YIELD/JMP/STG/LDG/JZ/RAND/MOD/GT`,
a `getRandomNr` poll with not one `drawObject` in it. Room 28 (the bar) is the
real target; room 77 is second, with four scripts and 31 `breakHere`.

**Design that was built, for whoever picks this up.** Not the descriptor table
below — that needs ~48 B of resident RAM against a 41 B largest free run, and
rules for `stopScript`, room change, cutscene freeze and save/load. Instead a
fused step opcode, `OP_ANIM_STEP base_lo base_hi packed` where
`packed = (local_idx << 4) | frame_count`, doing
`phase = Local[idx]; drawObject(base + phase); Local[idx] = (phase+1) % count`.
The phase stays in the script's own local, so save/load, `stopScript` and room
change all keep working with no new engine state. ~20 opcodes/pass become 3.

**Byte budget, already established — both VM banks are full.** Bank 17 had 42
bytes free and the arm is 34; the arithmetic does not fit beside it, and the
slot→locals base table lives in Bank-17 ROM where Bank 18 cannot read it, so
the local access must stay in 17 and only the maths crosses. Written as C the
body **overflowed Bank 18 ROML by 31 bytes** (cc65 turns volatile 16-bit
arithmetic into runtime calls); in asm it is 52 and fits in a new segment in
Bank-18 ROMH beside `CONVDRAW`, which is safe for `build_crt.py`'s
content-scanning allocator because `PERSISTX` already pins that region's
non-`$FF` footprint. No new RAM is needed at all: the operands travel in
`$02F1-$02F3`, the bytes the draw is about to consume. `0x47` is reclaimable
(it was `OP_STBITVAR`, dead since 2026-05-17, and also 4 bytes so
`OPCODE_SIZES` is numerically unchanged). **Update 2026-10-05: `0x47` is now taken by
`OP_WALKDIST` (walkActorToActor's dist prefix) — pick another free exact
value (`0x52`, the dead legacy `OP_PRINTEGO`, was the other candidate; re-run
`check_opcode_map.py` and grep `vm_fetch.s`'s asm fast paths first).**

**The converter half was never written**, and is where the risk is: deriving
`count` from the IR means reading `cond_lt var=L0 value=2 target=<head>`,
whose target is the SKIP path, as "loop while L0 <= 2" — three frames, not
two. An off-by-one there draws the wrong animation frames with no build
error. Gate it by simulating the original loop and the rewrite and requiring
identical ordered draw sequences.

**A second reason the opcode may still be worth it later**: it is the only
way the engine can tell a background-animation frame from a gameplay reveal,
which is what a policy like "skip animation blits while the camera is
panning" would need. Today both are the same `drawObject`.

Original sketch follows.

### 2.3a Original descriptor-table sketch — ~8%

Room 28's LS_206 (the lamp pirate) burns ~20 opcodes **every pass** to do what
a four-field descriptor could do with no VM involvement at all: base object
id, frame count, stride, rate. The engine ticks descriptors; the VM never
runs the loop.

This is **the only throughput item that takes a big bite without the player
losing anything** — the constraint is that the lamp pirate keeps
firing at full rate, and a descriptor keeps it at full rate. The converter
already recognises exactly these loops: `find_animation_yields` in
`tools/convert/scumm2mi64/anim_throttle.py` is the qualifier the breakHere throttle
uses (draw-only + endless, deny-by-default).

Risks to design for: scripts that `stopScript` the loop, interaction with
`obj_state`, and save/load. A descriptor table is data, so this does not
violate the engine/game separation rule in CONTRIBUTING.md.

### 2.4 Chunked script window (B1) — ~3%

Make the global-script window a page with per-32-byte-chunk validity, so a
resumed script reloads one chunk (44-byte copy: chunk + 12-byte operand guard)
instead of the window. Modelled at 10.0% -> 6.9% of a pass; 22% of refills are
slot switches, which a single shared window can never avoid. An opcode whose
operands straddle a chunk or the page end must never read stale or foreign
bytes (past `$1CFF` lie the Bank 17->18 trampoline and the PUTACT queue). The
256 B page at `$1C00` is already
reserved and 18 B of state space sits below it at `$1BEE`. Two things must be
settled first, both in §4.5: the operand-straddle guard (a 32-byte underflow
region, because `$1D00-$1D1F` is tenanted) and pair-refilling so
`valid(c) => valid(c+1)`.

Priced honestly at ~3% because slot switches are ~24% of copies and a single
shared window cannot avoid them. Forward travel plus switches are now 78% of
all copies — that is what this attacks.

### 2.5 Animated-cell delta masks — ~3-4%

**45% of every animated cell write in the SCUMM bar redraws byte-identical
content.** Measured from the room's `.objimg` by comparing consecutive frames
of each animation group:

| group | frames | cells | identical frame-to-frame |
|---|---|---|---|
| 341-343 (pirate 40x48) | 3 | 28 | 69% |
| 344-346 | 3 | 24 | 60% |
| 353-355 | 3 | 15 | 67% |
| 356-358 | 3 | 31 | 54% |
| 368-369 | 2 | 14 | 79% |
| 335-340 (lamp pirate 64x48) | 6 | 47 | 22% |

**A runtime compare does not pay** — priced against the blit loop, comparing
a cell's 10 bytes costs about what writing them costs (8 unrolled
`LDA (SRC),y / STA (DST),y` plus screen and colour bytes). It needs
**build-time per-frame delta masks** feeding the existing dirty system: mark
only the cells that differ between the old and new frame instead of the
object's whole rect. Skipping a cell costs ~45 cyc against ~200 to draw it.

---

## 3. Measured and deliberately NOT taken

- **Spawn scale beyond x4** (`028/LS_210`). x4 is shipped at +26%; x16
  measured 5.47 against x4's ~5.1 at camera 0, i.e. ~0.3 fps — inside the
  ±9% run-to-run variance — and at x16 a given pirate animates once every
  13-22 s. The dial's ceiling (spawner killed) is 5.74. See
  `data/mi1-ega/patches.json` `_spawn_delay_measured`.
- **Runtime cell comparison** — see §2.5; priced and rejected.
- **Raising the loop rate to fix input** — it cannot. Sampling rate was the
  loop rate by construction; IRQ-latched input (the cursor stepped from the
  raster IRQ and from the VM's music pump, since the VM tick holds SEI for
  longer than a frame) fixed it instead, and that is shipped and verified in
  play.

---

## 4. How to measure — and five traps that have each produced a wrong answer

Tools: `tools/perf/vice_profile.py` (flat/graph), `tools/perf/gsw_refill_prof.py`
(refill census), `tools/perf/perf_fps_sampler.py` (`idle`, `bench`, `verify`,
`--port`), `tools/checks/check_mem_collisions.py`.

1. **Camera position changes the frame rate in wide rooms.** Room 28's blit
   skips off-screen cells by column, so the same build reads **6.3-7.3 fps at
   camera 160 against 5.47 at camera 0**. A room-28 fps figure without ego x
   and `scx` beside it is not a figure.
2. **Match the running-script population.** ±1 running script is ±1-1.5 fps.
   `idle` prints the slot table; `bench` groups by population; `--require`
   pins it across builds.
3. **Run-to-run variance is ±9%** on identical builds over 70 s windows. A
   difference smaller than that is not a result. Pool over 60 s+ of *emulated*
   time and say so.
3b. **fps is QUANTIZED to 50/N — it cannot resolve a win smaller than a
   quantum.** The main loop calls `wait_raster(RASTER_BITMAP_START)` once per
   pass (`game.c`, just above `++perf_loop_count`), so a pass cannot finish
   faster than a whole PAL frame and any overrun rounds *up* to the next one:

   | frames/pass | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
   |---|---|---|---|---|---|---|---|---|
   | fps | 16.67 | 12.50 | 10.00 | 8.33 | 7.14 | 6.25 | 5.56 | 5.00 |

   A change that removes 10% of a pass's work reads as **0% or as a whole
   quantum** depending only on where the pass happened to sit — at N=9 the
   next step up is +12.5%. So two builds reading the same fps do **not**
   necessarily do the same work, and a one-quantum gap is not a measurement
   of the size of the win. This bit the dispatch reorder: an early spot check
   read 11.75 against 11.98 fps and looked like no change at all, while the
   machine was provably doing 33% less work per opcode.

   Use `tools/perf/vm_work_per_pass.py` for anything sub-quantum. `_wait_raster` is
   entered exactly once per pass, so the profiler's "Entered" count for it is
   the pass count, and it reports VM cycles per pass (needs a pinned
   population) and **per opcode** (robust to a population mismatch, because it
   divides by the work done). A *larger* idle wait per pass at equal work is
   the signature of a real saving that has not yet crossed a frame boundary.
4. **You cannot sample finely through the monitor.** Every connection halts
   the CPU, so closely spaced samples return zero completed passes — an
   attempt to catch a periodic stall this way produced 26 samples of "0.00
   fps". Use in-guest instrumentation or the profiler.
5. **VICE's profiler decodes the disassembly from memory as currently
   banked.** For Bank-17 addresses the mnemonics are garbage and the
   `Branch%` column is sometimes absent entirely — while the cycle and
   execution counts are exact. Take opcodes from `src/vm_rom.bin` and derive
   branch-taken from the exact cycle total (a 6502 branch is 2 cycles not
   taken, 3 taken, 4 across a page). `gsw_refill_prof.py` does this.

And the standing one from CONTRIBUTING.md, re-confirmed three times on 2026-09-21:
**the collision checker's FREE verdicts are not evidence.** Every byte it
reported free in pages `$02`/`$03`/`$CF` was occupied — `$0304`/`$0305` are
`dlg_page_up/down_verb`, `$0285` is `VM_SETTLED_CAM_VAR2`, `$CFDD`/`$CFDE`
are `ROOM_MSG_TBL_LO/HI`, `$CFF0` is `VM_SELF_RESTART`, `$CFFC` is
`FIRST_ROOM_INIT_DONE`, `$CFDA` is the scroll's `PREV_COARSE`. Grep the
consumer's equate.

---

## 5. Defect found while profiling — FIXED

**FIXED:** both equates are `$037C` now (`rom/romcall_asm.s`,
`gfx/bmptext_font.s`). The original finding, for the record:

**`BMPTEXT_STR_BUF` had two conflicting equates**: `$037C` in
`rom/romcall_asm.s`, which fills the buffer, and `$0334` in
`gfx/bmptext_font.s`, whose `_bmptext_subst_impl` scans it for `0x01` var
escapes and patches it in place — 5 `LDA $0334,X` + 1 `STA $0334,X` in the
built `bmptext_rom.bin`. So variable substitution has been operating on the
wrong buffer, and until `GSCRIPT_BUF` moved to `$1C00` it was writing into the
VM's live script bytes. `check_mem_collisions.py` reports the three resulting
overlaps rather than exempting them. Fixing the equate is one line but turns
substitution on for real, which changes rendered text — it wants a
before/after on actual messages.

---

## 6. Where the bar stands

| | fps |
|---|---|
| 2026-09-18 baseline | 3.68 |
| after the objimg dirty-scan fix + animation throttle | ~4.05 |
| **shipped today, spawn scale x4** | **~5.1** |
| ceiling of the spawn dial (spawner killed) | 5.74 |
| every background animation frozen | 11.12 |

The gap between 5.1 and 11.12 is what §2 is for, and §2.3 is the piece of it
the player would not notice losing.
