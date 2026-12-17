# Plan — deterministic boot for recordings and replays

Status: shipped (D1-D4, `tools/emulator/replay_boot.py`).  Pass-exact replay holds
on one cart only; the build-robust replay is the state-waiting one
(section 5), which replay_play uses for every gated recording.  Still open:
Loom and MI1 gated boots are untried (end of section 5).

## 1. Why

A recording that starts after a free-running boot cannot be reproduced: the
scripts already running when the recorder attaches -- their timers, their
random draws -- are in no state anchor, and timer/random puzzles land in
another phase on replay (MI2: the cartographer's monocle, room 8 LS_203; the
laundry rat, room 14).  `--wait-state`, `--rng-sync`, frame pacing and room
retries all failed to make MI2 take 2 replay end to end.  A VICE snapshot
(`--snapshot` / `--from-snapshot`) replays exactly (take 3: 255/255) but is
build-locked: MAIN's code comes out of the .vsf, so every engine change needs
a new recording.

## 2. Idea

The emulation is deterministic; between power-on and the player's first
input the only inputs are the intro skips.  Make both tools take the SAME
path from reset to gameplay, deciding everything from game state at
game-chosen passes, and the start state is identical on every run of one
cart -- and close enough across builds that a pass offset absorbs the rest.

## 3. Design (tools/emulator/replay_boot.py)

* **D1 — start halted.**  VICE is launched with `-initbreak reset`: the
  monitor stops at the reset vector before any code runs.
* **D2 — gated boot.**  `HardPark` stops the WHOLE machine at the top of a
  given pass with a VICE breakpoint on `_dbg_step_frame` conditioned on
  `perf_loop_count == N` (plus `main_bank_cond`'s MAIN-bytes test against
  cart-shadow hits).  `gated_boot` steps chunks of 8 passes from pass 1; at
  each stop a running cutscene/override gets the skip key ('&'); it returns
  stopped at the first pass where replay.json `boot_ready` holds, no
  cutscene/override, room settled for 3 chunks (and replay.json `boot_room`
  if declared).  The engine's step-gate park (a spin) was NOT good enough
  for this: raster and music IRQs run on during a spin for as long as the
  tool takes, and MI2's intro waits on the music (SC_52's soundKludge
  loops) -- two spin-gated boots made the same 7 skips and still ended 8
  passes apart.  A monitor stop freezes CPU, VIC, CIAs and SID together.
* **D3 — recorder `--gated-boot`.**  Boot first (the build check needs MAIN,
  which the boot copies in), then do the whole recorder setup with the
  machine held stopped (`replay_record.HOLD`: `resume()` is a no-op and
  `install_breakpoint` resumes through it), then let go.  No input can slip
  in unrecorded.  The breakpoint-condition self-test needs a running
  machine and is skipped (the conditions are the ones every recording
  uses).  The anchor gets `"boot": {"gated": true, "loop": P, ...}`.
* **D4 — replayer.**  A recording whose anchor says `boot.gated` replays
  with `--launch` only: VICE starts halted, the same gated boot runs, the
  stopped gameplay pass is handed to the engine's step-gate (armed for that
  pass, it parks as the machine runs: spin parks are fine in gameplay, as
  take 3 showed), the anchor is NOT restored, and the inputs fire at their
  recorded pass + (live P - recorded P).

## 4. Verified (MI2 part 1 debug cart)

* Two gated boots: pass 577, room 7, 7 skips, identical fingerprints
  (globals, save-vector regions, VM slot table, DEBUG_RNG state).
* Scripted recording (Largo's ambush, a dialogue choice, walks), replayed
  twice: PASS, no RNG or ego mismatch reported at any event.
* The same recording on a build with three NOPs added to MAIN: the boot
  reached gameplay at pass 585 (+8, one chunk), the inputs shifted with it,
  PASS.

## 5. Limits and next

* A change that alters what the game DOES (not just how long a pass takes)
  can still diverge a recording -- that is then a real finding.
* The uniform offset assumes the extra time accrued during the boot; a
  change that slows gameplay passes shifts timers vs. inputs later on, as
  any pass-indexed replay always has.
* **Measured on MI2 part 1 take 3 (255 events):** the limit
  above is real and bites at once.  Exact pass-indexed replay of a gated
  recording PASSES on the cart it was made on (all 258 events: room,
  inventory, ego, every object), but on the same cart with three NOPs in
  MAIN the boot lands 16 passes later and the cartographer's monocle
  (event 10) is already in another phase: MI2's timers count interrupt
  ticks, not passes, so a pass offset cannot absorb a code change.  What
  DOES survive the shift is a state-waiting replay on the gated boot:
  `tools/emulator/replay_transcribe.py` fires each input once the objects the next
  event changes are in their recorded state, and checks room + inventory
  before every input -- take 3 completes 255/255 on both builds.  Also:
  replay_play's gated path hands over to the spin step-gate after the
  boot, and a spin park lets the IRQs run on, so even on the SAME cart it
  diverged at event 152 (the laundry rat); `--verify` (HardPark for the
  whole run) is the exact replay.
* Take 3 needed a prefix: the recorder attached after Largo's toll scene,
  so its first inputs are missing; with the intro unskipped
  (`--no-boot-skip`), `--prefix "input:2,0,0,174,120;dialogue:2;dialogue:0"`
  reproduces take 3's start state exactly (vars, bits, objects; only
  clocks, mouse and the last walk target differ).
* **Folded in:** `replay_play.py` hands every gated recording
  (and `--gated-boot`) to replay_transcribe's state-waiting replay; the old
  spin-park gated path is gone.  `--exact` keeps the pass-exact check.
* New recordings: `replay_record --gated-boot` still (no prefix needed).
* Loom / MI1: untried (Loom's boot waits for a click in room 69, MI1's
  intro is long; `boot_ready` / `boot_room` facts may be needed).
