# Follow camera: status and remaining work

Status: A (trigger strips + latch, `game/cam_gate.s`) done 2026-11-03; B
(Var[26] snap toggle) not started; C (original-speed glide) blocked: VSP was
closed 2026-11-09 and only the row-by-row scroll speedcode shipped.

The room-33 report: "SCUMM64's scrolling is slower than the original and doesn't
match ScummVM. ScummVM scrolls room 33 only when the ego crosses invisible
thresholds." The thresholds turned out to be engine behaviour, not game data:
ScummVM's `moveCamera()` uses `camera._leftTrigger = 10` and
`_rightTrigger = 30`, constants set in `resetScumm()`. There were three
options.

| Option | What | Status |
|---|---|---|
| A | Faithful trigger strips 10..30 + `_movingToActor` latch | **Done** (2026-11-03) |
| B | `VAR_CAMERA_FAST_X` (Var[26]) snap-scroll mode, Ctrl+R toggle | **Not started**, scoped below |
| C | Original-speed glide (10 columns/s vs SCUMM64's ~3) | **Blocked**: VSP closed 2026-11-09, only the row-by-row speedcode shipped |

## A: done

Design: `docs/architecture.md` § "Camera follow". Code: `cam_select_x` /
`cam_post` in `src/game/cam_gate.s`. State: `VM_CAMERA_MOVING/ENGAGE/BUSY` at
$416E-$4170. WAIT_CAMERA waits on BUSY, and OP_PANCAMERA (Bank 17) and
same-room OP_FOLLOWCAM (Bank 18) set BUSY.

Verified:
- Room 33 in VICE:
  - A short walk doesn't scroll.
  - On a long walk the ego is dragged at rel 113-125. The camera stops at the
    bound (scroll 344) with the latch held.
  - A left walk triggers at rel < 40 and centres the ego at rel 80 once he
    stops.
- The part-1 replay chain passes: 673 events, end state matches.
- The memory-collision checker passes. MAIN is 144 B smaller than before.

Not verified:
- Carts 2 and 3, Loom and MI2 have not been replayed with A.
- Scripts that wait on the camera mid-cutscene were exercised only by the
  part-1 chain.

## B: snap scroll (Var[26])

ScummVM's v4/v5 `moveCamera()`: when `VAR(VAR_CAMERA_FAST_X)` (or
`_snapScroll`) is set, the camera doesn't glide.
- If the actor is past strip 35 it jumps to `actorx + 80` SCUMM px; past strip
  5 on the left it jumps to `actorx - 80`.
- It also snaps to the min/max bounds.

In v4 the player toggles it with Ctrl+R, which shows a "Snap scroll on/off"
banner (`engines/scumm/input.cpp` ~1234-1256). MI1's scripts never set
Var[26]. It is not remapped, nothing remaps onto it, and it is not in
`global_space`.

Nothing blocks B. Before building it, know that:
- **The original defaults to glide.** The faithful version of B is a toggle
  that starts off. Turning it on by default is a pacing choice, to be made
  after seeing it run.
- **The repaint during a walk is untested.** Each jump would reuse the
  pending-setCameraAt repaint: `load_wide_view`, an object redraw and a mask
  reload, with no double buffer. In room 33 that is about one jump per
  100 game px walked, roughly 4 per crossing. Scripts use this path all the
  time, but never during free walking. If the redraw or the ego's hitch looks
  bad, B isn't worth shipping.

Work items:
1. Declare Var[26] as a game.json role (e.g. `camera_fast`) and generate
   `GS_*`. Check that Loom and Indy3 don't use the slot for something else.
2. Add the snap branch to `cam_select_x`. Thresholds: strip 35 is rel ≥ 140,
   strip 5 is rel < 20. Snap target is `actor_x ± 40` game px, clamped to the
   room and RoomScroll bounds. Route the jump through `VM_SETCAMERA_X` +
   `VM_PENDING_SETCAMERA`.
3. Ctrl+R input path plus the banner, through the existing message/banner
   machinery if one fits.
4. Replays: pin Var[26] = 0 in replay builds, or record fresh.
5. A jump must cancel bmptext, as any setCameraAt does. Var[2] watchers will
   see the jumps, which matches the original's fast mode.
6. Expected cost: about 60 B of MAIN, which has ~830 B free. The DEBUG_STEP
   build is tight, so write it in asm in `cam_gate.s`.

Measuring it:
- Time the room-33 122↔600 route with `tools/perf/perf_walk_time.py`.
  - Today it takes ~25 s; the original takes ~12 s.
  - The estimate for B is ~16-17 s. The block shift is ~34% of walking time,
    and the ego moves a fixed step per pass, so faster passes shorten the
    walk itself.
- Watch the jumps live before choosing the default.

## C: original-speed glide

The original glides at 10 columns/s; SCUMM64 manages about 3. Matching it needs
VSP-class scrolling (shift the screen by changing where the display starts
rather than moving memory). See `docs/plans/plan_reu_scroll_shift.md` and
`docs/archive/plan_vsp_scroll.md`. The coarse block shift already runs as
row-by-row speedcode (`src/gfx/scroll_speed.s`); what is left of it is bounded
by the 6502's 8 cycles/byte copy floor (~58k cycles for 7.2 KB). It is a
large, separate project and has not been started for this issue.
