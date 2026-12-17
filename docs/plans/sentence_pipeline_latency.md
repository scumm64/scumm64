# Sentence pipeline latency — where a click's passes go

Status: **partly fixed.** `getObjectOwner` is now synchronous and
`startObject` runs nested, which removed about 10 of the 16 passes measured
below. Open: the 2-pass sentence handoff and the `GETDIST` /
`GET_VERB_ENTRY` waits; then remeasure and retire the room 19 cannon-fuse
band-aid (now `data/mi1-ega/post_patches/room_019.py`, not
`regenerate_scripts.sh`). The summary table and the ledger below were
measured before these fixes (2026-10-04).

## Summary

A script-issued sentence (`doSentence`) takes **7–9 main-loop passes** before
it does anything visible. The original engine takes **0–1 ticks**. A two-sentence
chain, such as "use pot" → pot handler → "use nozzle", costs **16 passes before
the ego starts walking**.

| | SCUMM64 | ScummVM (v4/v5) |
|---|---|---|
| sentence queued → SC_002 running | 2 passes (two main-loop handoffs) | same tick (`checkAndRunSentenceScript` at the top of the next tick) |
| each `getObjectOwner` / `getVerbEntrypoint` / `getDist` in SC_002 | **1 pass each** (wait-for-result) | synchronous, 0 |
| `startObject` → handler runs | 1 pass (main-loop deferral) | nested, same tick (`runObjectScript`) |
| pot click → ego walking (2 sentences) | **16 passes** | ~1–2 ticks |

Script `delay`s are faithful (they advance by the nominal
tick, `VAR_TIMER_NEXT`). Any timer the original sized with its fast pipeline
in mind therefore loses ~15 passes of headroom in SCUMM64.

## How it was measured

On cart 2, with your room-19 deck state restored into a private VICE
(`progress_snapshot.py restore`, sentences injected through the `$19C3` mailbox
+ `$CFE7`):

- **One stop per pass:** `watch store e24a` (the low byte of `_perf_loop_count`,
  incremented once per main-loop pass). At each stop the script dumped every
  VM slot record (PC, state, wait type), `SCRIPT_ID_TABLE` (`$1688`), the
  sentence mailboxes (`$CFE7`, `$19C1`, `$19C3–7`), `$CFAA` (pending
  startObject) and the walker flag (`$E231`), then resumed with `x`.
- **Emulated time:** VICE's `r` stopwatch (cycles ÷ 985 248). Wall time is
  meaningless because the monitor halts the machine while connected.
- **Ego walk speed forced to the normal (8,2)** (`$CFC8`, `$CB9A`). See
  "Side findings": the hand-off save booted the ego at (1,1), which inflates
  the walk 4–8×.
- **Fuse lit first** (LS_251 running), so the pot handler takes its
  single-sentence branch (`isScriptRunning(251)` → `doSentence(use, nozzle)`).

Polling the monitor more often than about once a second is **not** a substitute
for the per-pass watch: each connection halts the CPU, and an earlier attempt
at 0.3 s polling froze the main loop for whole seconds and produced garbage.

## The ledger

*Measured before `getObjectOwner` became synchronous and `startObject`
nested; kept as the baseline.*

Pass 0 is the pass in which "use pot" was queued. PCs are offsets into
converted SC_002 (global script 2), and every stall PC is the byte **after** the
opcode that parked.

| pass | slot state | stage | cost |
|---|---|---|---|
| p0 | `$CFE7`=1 | sentence pending; waits for `check_pending_sentence` (game loop) | 1 |
| p1 | `$19C1`=02 | `check_pending_sentence` only *schedules* SC_002 (`SENTENCE_START_CMD`); started by the next `vm_tick_phase1` | 1 |
| p2 | SC_002 WAIT(15) @`$018C` | `GET_VERB_ENTRY` at `$018B`: wait-for-result | 1 |
| p3 | SC_002 RUN @`$028D` | `GETOWN_VAR` at `$028C` (owner of Local[1]): resolves, then yields **on purpose** | 1 |
| p4 | SC_002 RUN @`$02AA` | `GETOWN_VAR` at `$02A9` (owner of Local[2]) | 1 |
| p5 | SC_002 RUN @`$02DE` | `GETOWN_VAR` at `$02DD` | 1 |
| p6 | SC_002 RUN @`$0303` | `GETOWN_VAR` at `$0302` | 1 |
| p7 | SC_002 WAIT(14) @`$0381` | `GETDIST` at `$0380`: wait-for-result | 1 |
| p8 | SC_002 RUN @`$0409` | `GETOWN_VAR` at `$0408`, then `startObject(pot)` staged in `$CFAA` | 1 |
| p9 | pot handler (`$FF`) | the game loop dispatched the deferred startObject; the handler runs `isScriptRunning(251)` and `doSentence(use, nozzle)` | 1 |
| p10 | `$19C1`=02 | second sentence: same handoff as p1 | 1 |
| p11 | SC_002 WAIT(15) @`$018C` | `GET_VERB_ENTRY` | 1 |
| p12–p15 | SC_002 RUN @`$028D/$02AA/$02DE/$0303` | four `GETOWN_VAR`s | 4 |
| p16 | SC_002 WAIT(3) @`$037C` | `WALKOBJ` issued: **ego walking** | — |

After that come the walk (17 passes, fuse to nozzle), the nozzle handler's
own queries and one more startObject deferral: SC_104 starts at about p37.

Per cause, for the two-sentence chain:

| cause | passes | where it lives |
|---|---|---|
| `GETOWN_VAR` (getObjectOwner, variable obj) | 9 | `vm_rom.c` OP_GETOWN_VAR: resolves per slot, then `YIELD` |
| sentence handoff (`$CFE7` → `$19C1` → slot) | 4 | `check_pending_sentence` (game.c) + `vm_tick_phase1` |
| `GET_VERB_ENTRY` | 2 | `vm_handle_getverbentry`, WAIT_GETVERBENTRY |
| `GETDIST` | 1 | `vm_handle_getdist`, WAIT_GETDIST |
| startObject deferral (`$CFAA`) | 1 | game.c drains `vm_pending_startobj` after the tick |

## Why each stall exists (read before "fixing" one)

None of these are accidents. The work that made the other query opcodes
synchronous **kept these three waiting on purpose**:

- **getObjectOwner yields after resolving because room 35's load sequence
  busy-waits on it**. Another script changes
  the ownership, which cannot happen within one tick. Resolve-and-continue
  spun forever there.
- **getDist is unsafe synchronous because of room 85's LS_202**
  (`PUTACTOR` random spot; `getDist`; loop until > 20). PUTACTOR is queued
  and drained by the game loop, so without the yield the distance never
  changes.
- **getVerbEntrypoint was declined as having "zero call sites"**. That is wrong
  today: converted SC_002 calls it at `$018B` in **every** sentence. It may have
  had no sites when the scan ran; either way, it is a per-sentence cost now.

A future fix therefore cannot just make the opcodes synchronous. The
direction consistent with those findings is the one ScummVM gets for free: a
query yields only when it is **polled in a loop**
(`tools/checks/scan_sync_query_loops.py` finds those sites) and answers in-pass
everywhere else. Run `startObject` nested, as `runObjectScript` does, and start
SC_002 in the same pass `check_pending_sentence` consumes the sentence. The
`didexec` flag already makes a nested start safe against a
second quantum in the same frame.

## The cannon fuse (the band-aid)

Room 19's LS_251 is the lit fuse: 24 breakHeres, then `delay(120)`, then the
cannon fires. The player has to get the ego into the nozzle before then.

- Original: ~44 ticks (4.4 s) in total, of which the pipeline needs ~10, so the
  player has **~3.4 s** to click "Use" + "pot".
- SCUMM64 at the faithful delay: ~54 passes in total, of which the pipeline needs
  ~37 (16 + walk 17 + tail), leaving **~17 passes (≈1.5 s)**. In practice
  that was unwinnable. It used to work only because, before script delays
  became faithful, `delay(120)` counted 120 passes rather than 20.
- Band-aid: `data/mi1-ega/post_patches/room_019.py` rewrites
  LS_251's delay operand 120 → **360**. It is checked against the old value
  and walked with `util.instruction_size`. Measured on cart 2: the fuse lives
  ~106 passes (~9 s here). The race is won with the pot clicked 3.9 s after
  the fuse catches and lost at 5.9 s, so the player has **~5 s**.
- Remove it when the pipeline answers in-pass.

The **"use pot" with the fuse unlit** path (the pot lights it, then climbs in)
does not need the band-aid. No player click falls inside that window. It
was broken until back-to-back `doSentence`s ran in SCUMM's LIFO
order.

## Side findings (not fixed)

- **SC_002 converts its two var-operand doSentence pairs to bare
  `DO_SENTENCE; DO_SENTENCE`** (`$0089`, `$02A0`, `$02BD`). Bare
  DO_SENTENCE re-dispatches the *current* Var[107..109] and stops the
  caller, so `doSentence(verb, a, b); doSentence(pickup, a)` ("pick it up
  first, then use it") runs neither as written. This is the same LIFO pattern
  already fixed for object scripts, but here in `ls.py`/global scripts
  with variable operands, which `OP_DO_SENTENCE_ARGS` cannot encode.
- **The ego's walk speed lives per walker SLOT, not per actor.** Booting cart 2
  from a local cart-handoff save left slot 0 at (1,1), the Mêlée-map
  pirates' `WalkSpeed(1,1)` (room 85 LS_202), and the ego walked at that
  speed. `apply_actor_speed_to_slot` runs for NPC walk starts only. Another play
  session read (8,2), so the source of the (1,1) is unconfirmed.
- **`make ORPHANTRACE=1` no longer links**: MAIN overflows by 219 B.
