# SCUMM64 Debugging Guide

How to debug a SCUMM64 cart in VICE: run it, inspect it through the remote
monitor, drive it from scripts, record and replay play sessions, and measure
where time and bytes go. Read the "Debugging philosophy" and "Regression
triage order" sections of [CONTRIBUTING.md](../CONTRIBUTING.md) first: they
say which of the techniques below to reach for, and in what order.

## Contents

1. [Running a cart in VICE](#running-a-cart-in-vice)
2. [The remote monitor and symbols](#the-remote-monitor-and-symbols)
3. [Driving the game from scripts (Agentic Debug Loop)](#driving-the-game-from-scripts-agentic-debug-loop)
4. [Debug builds](#debug-builds)
5. [Instrumenting the engine yourself](#instrumenting-the-engine-yourself)
6. [Common failure classes](#common-failure-classes)
7. [Replays: record once, replay on any build](#replays-record-once-replay-on-any-build)
8. [Profiling and cost measurement](#profiling-and-cost-measurement)
9. [Memory, collision and repro tools](#memory-collision-and-repro-tools)
10. [File locations](#file-locations)

---

## Running a cart in VICE

The tools find VICE through `$VICE` (else `x64sc` on `PATH`). VICE 3.10 is
the tested version. A launch with the remote monitor:

```bash
$VICE \
    +easyflashcrtwrite \
    -drive8type 0 +drive8truedrive \
    -remotemonitor -remotemonitoraddress ip4://127.0.0.1:6510 \
    build/mi1-ega/cart1.crt > /dev/null 2>&1 &
```

- **`+easyflashcrtwrite` is mandatory.** VICE's EasyFlash emulation writes
  the flash contents back into the `.crt` on exit: it strips all-`$FF` ROMH
  packets, rewrites bank 0's ROMH load address from `$E000` to `$A000`, and
  shrinks the file. `make` then sees a CRT newer than its sources and does
  not rebuild it. If you suspect a rewritten cart, see
  [Cart does not boot](#cart-does-not-boot-or-crashes-at-boot).
- **Send VICE's output to `/dev/null`.** With a remote monitor under
  automated connect/disconnect churn, and especially when a client
  disconnects mid-command, x64sc can log continuously and fill a disk. If you
  need the startup lines, capture them with `head` or `timeout`, never an
  unbounded redirect.
- **Save/load and cart-change tests** need a disk on drive 8 through VICE's
  KERNAL trap device (true-drive IEC emulation is not used):
  `-trapdevice8 -drive8type 1541 +drive8truedrive -8 saves.d64`.
- **A running VICE keeps the cart it was launched with.** After a rebuild,
  restart VICE. The replay tools compare the running MAIN image with
  `src/game_cc65.prg` and refuse a stale emulator.
- **Quit VICE through the monitor (`quit`) rather than killing it** if the
  session holds anything you want to keep (a disk image being written, for
  instance).
- **Kill by PID, not by pattern.** `pkill -f x64sc` also kills every other
  emulator on the machine, including someone's play session; `pgrep -f` with
  the launch arguments in the same shell command matches that shell itself.
- **Warp:** `warp on` over the monitor works (it is several times faster on
  the main-loop counter), so there is no need to pass `-warp` at launch.

### Screenshots

The VICE monitor can write one itself: `screenshot "shot.png" 2` (format 2 =
PNG). `tools/emulator/vice_drive.py screenshot FILE` captures the VICE window with
`xdotool` and ImageMagick's `import` instead (check which X display it uses
before relying on it). A screenshot is the highest-bandwidth signal for "did
the door open"; memory reads catch what never reaches the screen.

---

## The remote monitor and symbols

### Connecting

```bash
echo "r"            | nc -w 2 127.0.0.1 6510   # registers
echo "m 8000 8010"  | nc -w 2 127.0.0.1 6510   # memory
echo "d fc00 fc30"  | nc -w 2 127.0.0.1 6510   # disassembly
echo "reset 0"      | nc -w 2 127.0.0.1 6510
```

`nc -w N` exits with 124 against VICE's monitor because VICE never closes
the socket; the output is still complete. If commands sent in one quick
`printf` burst go missing, add 100-200 ms sleeps between them.

**An open monitor connection halts the CPU.** VICE enters the monitor as soon
as a client connects and resumes when it disconnects. Consequences:

- `r` twice in one connection shows the same PC and cycle count. To watch
  progress, close and reopen between samples (`vice_drive.py wait-ready` does
  this).
- "Watch it while I play" does not exist: anything you poll costs the game
  time, and a connection left open freezes it. For anything timing-related,
  use a [debug build's trace ring](#trace-rings-vmtrace-and-orphantrace) or a
  [probe](#probe-area-and-the-probe-pattern) and read it back once at the end.
- Every scripted write needs an explicit halt/resume pair. `>` enters the
  monitor implicitly, but nothing leaves it: a write without a closing `x`
  leaves the machine halted until some later command resumes it, and the game
  then only runs in the gaps between polls (warp appears to do nothing).
- **A checkpoint left armed halts the CPU, and a halted CPU answers "safe" to
  every question.** After any `watch`/`break` probe, `del` it before the next
  one, and confirm `_perf_loop_count` is advancing before believing a negative
  result ("all markers survived the room change" from a machine that never
  ran the room change).

### Memory banks: what the monitor is showing you

The monitor reads through a selectable bank, and on this cart the default
view is frequently not the memory the code uses:

| range | lives in | read with |
|---|---|---|
| `$4000-$BFFF` | MAIN (cc65 CODE/DATA) in RAM; at `$8000-$BFFF` cart ROM is mapped over it whenever the cart is on | `bank ram` |
| `$8000-$BFFF` | Bank 17 VM code and other cart banks (ROM) | `bank cart` |
| `$D000-$DFFF` | I/O; `$DFxx` is EasyFlash cart RAM (sound state, `$DFEF`) | `bank io` (with `bank ram` you get the RAM underneath, often a constant `$FF`) |
| `$E000-$FFFF` | HITAIL / HIRAM (RAM under the KERNAL) | `bank ram` |

The CPU is usually halted inside a ROM call (cart on) when you connect, so
`m`/`d` on `$8000-$BFFF` without `bank ram` shows cart bytes, not the game
code at that address. A misaligned disassembly of a MAIN function at `$80xx`
looks plausible and is wrong. Switch back to `bank cpu` (or `bank io`)
before reading I/O. `tools/emulator/vice_drive.py` selects the bank per address for
you; the perf tools leave the monitor on `bank ram`, and the replay tools
keep `bank ram` selected for the whole session, so anything reading cart RAM
has to switch and switch back.

### Symbols

- `src/game.lbl`: MAIN, HITAIL and HIRAM symbols (`al 00E1F4 ._perf_loop_count`).
- `src/vm_rom.lbl`: Bank 17 (the VM). Other ROM banks have their own `.lbl`.
- `src/game.map`: segment sizes and per-object placement.
- `src/rom/romcall.h`: the fixed-address engine variables (`VM_PENDING_ROOM`
  `$CF60`, `SCRIPT_ID_TABLE` `$1688`, ...), which do not move between builds.

```bash
ROOM=$(grep -E '\._current_room$' src/game.lbl | awk '{print $2}')
echo "m $ROOM $ROOM" | nc -w 2 127.0.0.1 6510
```

Rules:

- **The cart and `game.lbl` must come from the same `make`.** C globals move
  between builds. When symbol reads go nonsensical (e.g. `current_room`
  reading 186) while the screen shows a healthy game, suspect a cart/label
  mismatch before memory corruption: rebuild once and restart VICE.
- **`$8000-$BFFF` addresses are ambiguous**: MAIN code and Bank 17 share
  them, so a PC there has a candidate in both label files. Disambiguate by
  the caller (anything entered through the ROM-call trampoline at `$0200` is
  ROM-side) or by the bytes at the PC under each bank.
- **cc65 `.lbl` files contain linker constants** (`__STACKSIZE__`,
  `__BSS_SIZE__`, ...) whose values look like addresses. Ignore every
  `__*__` name when mapping an address to a symbol.
- SCUMM globals: `Var[n]` is the 16-bit pair at `$CC20 + 2n`. `Bit[N]` is
  bit `N & 7` of byte `$CC20 + 2*global_space.bit_vars.base + (N >> 3)`.
  Many SCUMM globals are renumbered by the converter (`patches.json`
  `global_remap`, or `global_map.json` for MI2); the replay tools'
  `replay_state.scumm_var()` does the translation.

### Interpreting `r`

```
  ADDR A  X  Y  SP 00 01 NV-BDIZC LIN CYC  STOPWATCH
.;ea0e 20 05 18 f0 2f 37 00111101 000 002   22054034
```

`00`/`01` are the CPU port DDR and memory configuration. `$37` = BASIC,
KERNAL and I/O visible; `$36` = BASIC out; `$17` in Ultimax (cart) mode. A
PC in `$E4xx` (BASIC) means the cart never started; a PC inside the bitmap
(`$2000-$3FFF`) means the game crashed (`vice_drive.py alive` checks this).
STOPWATCH counts emulated cycles and is frozen while a connection is open.

### "Who wrote this address?": watchpoints

Hold one connection open, arm, resume, and wait for the hit:

```bash
( printf 'watch store ccf6\nx\n'; sleep 5; printf 'r\nbk\n' ) \
    | timeout 8 nc 127.0.0.1 6510
```

The hit shows the writing instruction and the PC after it:

```
#1 (Stop on store ccf6)  100/$064,  46/$2e
.C:bd83  9D F6 CC    STA $CCF6,X   - A:09 X:00 Y:00 SP:eb ..-..I..  3308554
```

To reconstruct the call chain, dump the stack (`m 0100 01ff`) and walk up
from `$0100+SP+1` in 2-byte pairs; each return address is the call site + 2.
A PC in `$8000-$BFFF` needs the bank check above: the same addresses run
MAIN and Bank 17 code, so an exec breakpoint there also stops on the other
one (see how `tools/emulator/boot_warp.py` and `tools/perf/vice_slot_trace.py` work around
it).

Closing the connection resumes the CPU in stock VICE, even after a hit, so
inspect from the same connection (or through `vice_proxy.py`, below).

**Trace instead of halt.** A `trace` checkpoint prints on every hit without
stopping; attach commands to it:

```bash
( printf 'trace store a2\n'; sleep 0.2
  printf 'command 1 "r"\n';  sleep 0.2
  printf 'x\n';              sleep 1.5 ) | nc 127.0.0.1 6510
```

**Polling instead of halting.** For a value's evolution over time
(`0 -> 1 -> 0` toggles, per-frame history), `vice_drive.py wait-change ADDR
--timeout 30 --poll 0.001` alternates resume and read on one connection and
dumps state on the next change it samples. It detects changes, not writes,
so it can miss a write of the same value.

Watchpoints are step 6 of the triage order for good reasons: a `watch` that
fires constantly is noise, halting on every fire kills throughput, and the
cheaper tools below usually answer the question first.

### Multiplexing with `vice_proxy.py`

The text monitor serves one client at a time. `tools/emulator/vice_proxy.py` fans one
upstream connection out to many clients:

```bash
python3 tools/emulator/vice_proxy.py --listen 6511 --upstream 127.0.0.1:6510 &
python3 tools/emulator/vice_drive.py wait-change ccf6 --port 6511 &
python3 tools/emulator/vice_drive.py trigger-verb LOOKAT 332 --port 6511
nc 127.0.0.1 6511
```

Every byte VICE sends goes to every client, so parsers must tolerate other
clients' output. Client lines are forwarded one at a time; bracket a
multi-command transaction with `BEGIN_TX` / `END_TX` lines (not forwarded)
to hold an exclusive lock:

```
BEGIN_TX
> ccf6 01 00 44 01 00 00
> 0277 40
> c6 01
END_TX
```

If the upstream connection drops, the proxy exits: restart VICE, then the
proxy. Do not attach another client while a replay is running: one
interleaved prompt tears a read.

---

## Driving the game from scripts (Agentic Debug Loop)

The toolchain lets a script, or an agent, close the loop **change -> build ->
run -> drive the game -> probe state -> change** with nobody at the keyboard:

1. Build (`cd src && make GAME=<id> [CART=<id>]`; add
   `DEBUG_STEP=1 DEBUG_RNG=1` if you will replay).
2. Launch VICE with the remote monitor (above).
3. Get to the scene under test: replay a recording, restore a progress
   snapshot, or (MI1) use a boot warp. See
   [Getting to a scene](#getting-to-a-scene).
4. Drive the game through the debug keys (below), or with real clicks.
5. Observe: screenshot, `vice_drive.py dump`, probes, trace rings.
6. Edit, rebuild, restart VICE, repeat.

### Debug keys

`handle_input` checks the KERNAL keyboard buffer for agent keys every pass
(`game/dbg_keys.s`). Poke the key into `$0277`, its arguments into `$0278..`,
and the count `1` into `$C6`; the hook acts, drains the buffer and returns.
The keys work in any game state, before the cutscene/dialogue early returns.

| key | PETSCII | args | effect |
|---|---|---|---|
| `@` | `$40` | Var[] sentence vars pre-poked | `ui_debug_scene_commit()`: run the sentence the sentence vars hold |
| `#` | `$23` | `$0278` = inventory slot | `ui_debug_inv_click(slot)` (if slot < visible slots) |
| `$` | `$24` | `$0278` = verb 1..12 | `ui_debug_verb_click(verb)` |
| `%` | `$25` | `$0278` = option index | `ui_commit_dialogue_choice(idx)` (if idx < `dlg_count`; games with a dialogue menu) |
| `&` | `$26` | none | skip the cutscene (only while an override is armed, like SPACE) |
| `*` | `$2A` | `$0278/$0279` = x, `$027A` = y | walk the ego to (x, y) |
| `^` | `$5E` | `$0278` area, `$0279/$027A` code, `$027B` mode | `ui_send_scumm_input(area, code, mode)`: any input of any UI personality, unvalidated (the game's input script validates it). Loom: area 1 = distaff verb, 2 = scene click (SC_6 reads the cursor, so poke the cursor first), 4 = key (ScummVM key codes), 27 = ESC |

`@` was chosen because MI1's SC_004 reads `$0277` itself for its cheat keys
(`!` is one of them); the hook clears `$0277` for the same reason.

**Sentence variables are per game.** The globals a game keeps its sentence
in are declared in `game.json` `sentence_vars` (MI1: Var[107..109] = verb,
object 1, object 2, at `$CCF6`). Example for MI1, "Look at" (verb 9) object
324:

```bash
echo "> ccf6 09 00 44 01 00 00" | nc -w 2 127.0.0.1 6510   # Var[107..109]
echo "> 0277 40"                | nc -w 2 127.0.0.1 6510   # '@'
echo "> c6 01"                  | nc -w 2 127.0.0.1 6510
```

Verb ids are in `src/game/ui.h` (MI1: OPEN=1 ... LOOKAT=9, WALKTO=10,
PICKUP=11, TALKTO=12). Object ids are in the room's `objects.json` under
`data/<game>/rooms/`.

### `tools/emulator/vice_drive.py`

Packages the monitor handling above (reconnects, bank selection, prompt
parsing):

```bash
python3 tools/emulator/vice_drive.py wait-ready --room 28       # wait for the cart to reach a room
python3 tools/emulator/vice_drive.py dump                       # symbolic dispatch state
python3 tools/emulator/vice_drive.py alive                      # crash check
python3 tools/emulator/vice_drive.py trigger-verb LOOKAT 332    # poke sentence + '@'
python3 tools/emulator/vice_drive.py trigger-inv 0              # '#' + slot
python3 tools/emulator/vice_drive.py trigger-verb-click OPEN    # '$' + verb
python3 tools/emulator/vice_drive.py walk-to-obj 332
python3 tools/emulator/vice_drive.py wait-value ccf6 0144
python3 tools/emulator/vice_drive.py peek BD83 1
python3 tools/emulator/vice_drive.py poke CCF6 09 00
python3 tools/emulator/vice_drive.py probe                      # hex dump of $3F80-$3FFF
python3 tools/emulator/vice_drive.py screenshot shot.png
```

Every subcommand takes `--host`, `--port` and `--lbl`. The sentence-variable
commands (`trigger-verb`, `dump`) use MI1's Var[107..110]. As a library:

```python
from tools.vice_drive import ViceMonitor, GameDriver, Symbols
drv = GameDriver(ViceMonitor(), Symbols('src/game.lbl'))
drv.wait_ready(expected_room=28)
drv.trigger_verb('LOOKAT', obj1=332)
print(drv.dump_state())
```

The debug keys skip the cursor -> click -> input pipeline. To exercise that
too, send real mouse clicks to the VICE window (`xdotool mousemove --window
$WID X Y click 1`); coordinates depend on the window scaling, so calibrate
from a screenshot.

### Getting to a scene

The boot always runs the game's own boot script, so there is no "start in
room N" build switch. Instead:

- **Replay a recording** up to the scene (see [Replays](#replays-record-once-replay-on-any-build));
  `--keep` leaves VICE running at the end.
- **Progress snapshots**, `tools/emulator/progress_snapshot.py`: capture the story
  state of a running cart (Var[] at `$CC20`, the variable-indexed bit array
  at `$1D20`, `obj_state` at `$1DF4`) and poke it into any later build.

  ```bash
  python3 tools/emulator/progress_snapshot.py dump -o scenarios/post_trials.json --note "..."
  python3 tools/emulator/progress_snapshot.py show scenarios/post_trials.json
  python3 tools/emulator/progress_snapshot.py restore scenarios/post_trials.json [--room 35] [--x X --y Y]
  python3 tools/emulator/progress_snapshot.py export snap.json -o slot.sav [--d64 IMG --slot N]
  python3 tools/emulator/progress_snapshot.py import MI64.SAV0 -o snap.json
  ```

  Restore pokes the regions back, verifies them, and queues a room change
  through `VM_PENDING_ROOM` (`$CF60`) with spawn coordinates, so the scene
  and the room scripts are rebuilt. Restore only while the game is idle (no
  dialogue, `VM_CUTSCENE_ACTIVE` `$CFA5` = 0): running script slots,
  dialogue tables and verbs are not part of a snapshot. `export`/`import`
  convert to and from the on-cart savegame format. Snapshots are tied to the
  object id layout (`SAVE_MAP_HASH`): if a data change renumbers objects, they
  no longer apply.
- **The original developers' warps (MI1)**, `tools/emulator/boot_warp.py`. SCUMM
  boots global script 1 with a boot parameter, and MI1's SC_001 treats a
  non-zero value as a debug warp (it loads rooms, gives objects, sets flags),
  provided `VAR_DEBUGMODE` (v4 `Var[39]`) is set. SCUMM64 boots with 0; this
  tool reaches the warps with no engine code:

  ```bash
  python3 tools/emulator/boot_warp.py list --cart cart1 --runnable
  python3 tools/emulator/boot_warp.py run --code 113 --cart cart1 --port 6511
  python3 tools/emulator/boot_warp.py run --code 113 --launch build/mi1-ega/cart1.crt --warp
  ```

  `list` simulates SC_001's warp section per code and checks every room it
  loads against the cart's room list. `run` hard-resets (`reset 1`; a soft
  `reset 0` can jam the EasyFlash boot) and pokes `Var[20]` (the argument
  SC_001's prologue reads) and `Var[39]` from watchpoint commands on the
  script-id table at the instant script 1 is allocated. Useful MI1 cart-1
  codes: 113 = all insults learned, 10 fights won and the sword, next to
  Carla; 114/115 add the later fight flags; 666 = Scumm Bar; 777 = circus.
  Only cart 1 can run warps (every warp starts with `loadRoom(38)`). Side
  effect of debug mode: room 85's entry script sets the map-visit count, so
  roaming pirates appear at once.

---

## Debug builds

All of these are off by default and cost a release build nothing. Toggling
one rebuilds what it affects (the Makefile records the state in stamp files).

| flag | what it adds | read with | answers |
|---|---|---|---|
| `VMTRACE=1` | every opcode a filtered slot executes after a room change: opcode, PC after, slot, eval depth/top | `tools/emulator/dump_vm_trace.py` | "which branch did the script actually take?" |
| `ORPHANTRACE=1` | every VM slot allocation, stop and script-id loss; allocations carry the return address of `vm_find_and_init_slot`'s caller | `tools/emulator/dump_orphan_trace.py [--labels]` | "what started this script / who leaked this slot?" |
| `DEBUG_RNG=1` | a deterministic random-number generator | `$DFEF` (`bank io`) | needed for replays |
| `DEBUG_STEP=1` | the replay step gate, cursor-path ring, room-load counter | `replay_play.py --step-gate` | needed for replays |
| `OPTRACE=1` | per-opcode slot/script/opcode stores at `$3F83/$3F84/$3F87` | `tools/emulator/trace_opcodes.mon` | a monitor-script opcode trace |
| `SLOTPROF=1` | per-slot service counters at `$1FD0-$1FDF` | `tools/perf/perf_fps_sampler.py verify` | "is every running slot actually being serviced?" |

`VMTRACE`, `ORPHANTRACE` and `DEBUG_RNG` all claim the cart-RAM byte `$DFEF`,
so they are mutually exclusive; the Makefile rejects a combination.
`DEBUG_STEP` composes with `DEBUG_RNG` (a reproducible replay wants both).

### Trace rings (`VMTRACE` and `ORPHANTRACE`)

Both write a 64-record ring at `$F800-$F9FF` (RAM under the KERNAL) with its
pointer at `$DFEF`. Workflow: build, reproduce **with no monitor connected**,
then read the ring once at the end. The rings fill and stop (they do not
wrap) and re-arm at every room entry, so do not change rooms between the
repro and the dump. `--arm` re-arms from the dump tools; `--slot` filters.

`ORPHANTRACE`'s `ret=` field is what makes it effective: it turns "something
started a script" into "this call site started it", which watchpoint runs
rarely manage. Copy that idea into any instrumentation you add.

Implementation notes before extending them: `vm/vmtrace.inc` and
`vm/orphantrace.inc` explain why the rings are write-only from 6502 (reads
at `$E000+` return KERNAL ROM, and banking the KERNAL out to "fix" that
crashes the machine). `ORPHANTRACE`'s emitter lives in MAIN's LOWCODE and is
reached from Bank 17 through a vector, the pattern to copy when Bank 17 is
full. Its per-frame hook only observes, so there is no debug-only copy of the
cleanup logic to drift out of sync. With a trace ring on, HITAIL links
smaller (6 KB instead of 6.5 KB), which some games' `DEBUG_STEP` code does
not fit.

### Deterministic RNG (`DEBUG_RNG=1`)

Replaces `OP_RAND`/`OP_RAND_V`'s 16-bit LCG with a one-byte xorshift8 whose
state lives at `$DFEF` instead of the VM's shared scratch at `$CF56/$CF57`.

Why: `$CF56/$CF57` are also transient scratch for `OP_STA_INDEXED`, the
string loader, the variable-indexed bit ops and the putActor queue. Those
uses are safe against each other, but the release PRNG is really a hash of
whatever the engine last did, and re-seeds to `$A5C3` whenever both bytes
land on zero, so a one-frame timing difference changes which branch a script
takes. The xorshift triple (1,1,2) has full period (255) and never yields 0,
so the sequence is a pure function of the number of draws. Only the low byte
was ever consumed, so nothing is lost.

What it does not fix: the number of draws. Idle game time consumes draws
continuously (a parked ego's scripts are largely a `getRandomNr` poll loop),
so two runs that idle for different numbers of frames still diverge. That is
what `DEBUG_STEP` addresses.

Read the state with `bank io` (`m dfef dfef`): with `bank ram` you see the
RAM underneath, a constant `$FF` that looks exactly like "the RNG never
runs".

### Replay step-gate (`DEBUG_STEP=1`)

Lets `tools/emulator/replay_play.py --step-gate` freeze the game between events, so
the replayer's thinking time costs the game no frames. The engine parks
itself; the replayer never decides when. Three bytes drive it, resolved by
name from `game.lbl` and read with `bank ram`:

- `_dbg_step_gate`: 0 = free running, 1 = armed, 2 = parked (written by the
  engine), 3 = arm fresh.
- `_dbg_step_grace`: the debounce length, set by the replayer
  (`--step-grace`, default 8 frames; 30 suits scenes that chain speech and
  animation).
- `_dbg_step_count`: the engine's countdown.

Per event, the replayer arms the gate; the engine runs until the previous
event has settled for `grace` consecutive frames, then stops its clock dead
(no VM tick, no animation, no music); the replayer checks the recorded
precondition against state that cannot move, injects the next input, and
re-arms in one poke. The grace is a debounce, not a delay: any sign of
pending work reloads the counter. Arming has to be an explicit edge (3)
because `handle_input` runs after the VM tick, so the frame an injected
event is consumed on can itself read as settled.

"Settled" means: the ego is not walking (`walking | vm_pending_walk`; not
`walk_active`, which also reflects an NPC's walk); no actor speech on screen
(`Var[3]` while the message type is speech); no queued work
(`vm_pending_sentence`, `vm_pending_room`, the pending sentence start); and
either no cutscene/override, or a dialogue menu is up (a menu is itself an
awaiting-input state, and can open inside a cutscene). Without the
queued-work test, a door script that walks the ego and waits before
`loadRoom` reads as settled, the gate parks mid-script, and every scripted
transition appears to diverge.

The park is invisible to the game's pacing clock (`frame_clock.s` is
re-seeded on release), and the engine latches the CIA frame counter into
`_dbg_step_park_tb` when it parks, so frame budgets exclude park time. The
same code logs the cursor whenever it moves (`_dbg_cpath` ring), which the
recorder turns into each input event's `path`, and counts room loads
(`_dbg_room_loads`), so a same-room `loadRoom` is visible.

Frame-indexed pacing: with `_dbg_step_target`/`_dbg_step_mode` the gate
parks on an absolute `perf_loop_count` instead of on "settled" (a signed
16-bit compare, so the counter's wrap does not matter). That is how
`--frame-indexed` reproduces a recording's timing on the same build, for
interactions that only work inside a busy, timed window.

Code and placement: `game/dbg_step.s`, linked only with `DEBUG_STEP=1`.
Per-game knobs in `game.json` `limits` (none affect a release build):
`debug_bss_in_hiram` (gate state and cursor ring in HIRAM instead of MAIN),
`debug_cpath_n` (cursor-ring entries, a power of two, default 64; the tools
read the size from `game.lbl`) and `debug_gate_in_main` (park/settle code in
CODE instead of HICODE, when HITAIL is the tighter region).

---

## Instrumenting the engine yourself

Step 5 of the triage order: add one well-placed hook that records state into
a fixed RAM area, build once, run once, read it back. This is more reliable
than watchpoints (which fire constantly or halt too often) and than
screenshots (which miss state that never renders).

### Probe area and the probe pattern

The bitmap's off-screen tail `$3F40-$3FFF` is not displayed. The engine
already uses `$3F80-$3F9F` as scratch (room-info results, OPTRACE stores), so
put ad-hoc probes at `$3FA0-$3FFF`, and grep `src/` for the address before
trusting that it is free. `vice_drive.py probe` dumps `$3F80-$3FFF`.

```c
// PROBE: remove before committing
volatile u8 *probe = (volatile u8 *)0x3FB0;
probe[0] = 0;                              // iteration counter
for (i = 0; i < dlg_count; i++) {
    probe[0]++;
    probe[1 + i] = options[i].text[0];     // first char of each option
    /* ... existing loop body ... */
}
```

Rules: mark every probe write `// PROBE:` (or `; PROBE:`), never commit
probes (they cost bytes in full regions), and document any address outside
the probe area in the same patch.

**Per-frame ring probe.** `vice_drive.py ring-setup SRC --stride N --count
M` and `ring-read` drive a ring at `$3FE0-$3FFF` that snapshots `stride`
bytes from `SRC` every frame:

```
$3FE0-$3FE1  source address      $3FE4  next slot
$3FE2        stride (1..16)      $3FE5  enabled
$3FE3        slot count          $3FE6-$3FE7  frame counter
$3FE8-$3FFF  data (count * stride <= 24 bytes)
```

The cart side is not built in (it costs bytes). Patch it into the main loop
for the session, e.g. just before `handle_input()`:

```c
static void probe_ring_tick(void) {            // PROBE
    volatile u8 *cfg = (volatile u8 *)0x3FE0;
    u8 stride, count, idx, i;
    volatile u8 *dst, *src;
    if (!cfg[5]) return;
    stride = cfg[2]; count = cfg[3];
    if (!stride || !count) return;
    idx = cfg[4];
    src = (volatile u8 *)(cfg[0] | ((u16)cfg[1] << 8));
    dst = (volatile u8 *)(0x3FE8 + idx * stride);
    for (i = 0; i < stride; i++) dst[i] = src[i];
    cfg[4] = (u8)(idx + 1 == count ? 0 : idx + 1);
    if (++cfg[6] == 0) ++cfg[7];
}
```

```bash
python3 tools/emulator/vice_drive.py ring-setup CCF6 --stride 4 --count 6   # MI1 Var[107..108]
python3 tools/emulator/vice_drive.py trigger-verb LOOKAT 332
python3 tools/emulator/vice_drive.py ring-read
```

`main_loop` is assembly (`game/main_loop.s`), so call the hook from there or
from a C function the loop calls.

### Unit-testing a ROM or LOWCODE routine (CPU hijack)

For a self-contained routine with a parameter area (`eval_classofis`, the
name helpers, `lookup_room_bank`), call it directly instead of driving the
game into the state that calls it:

1. `break exec <SCRATCH>` on an address you never execute.
2. Write `<SCRATCH>-1` into `$01FE/$01FF` and `r sp=fd`: the routine's final
   `RTS` lands on the breakpoint.
3. Poke the parameter area, `r pc=<routine>`, `g`.
4. When the break fires, read the result.

Repeat per case; the breakpoint stays armed. This gives a truth table over
the real binary in minutes. It trashes SP and PC, so use a throwaway VICE of
your own on a spare port, launched with the cart you just built. Interrupts
still fire; a routine that expects a particular `$01` or bank state needs
that set up too.

---

## Common failure classes

### Cart does not boot or crashes at boot

A light-blue border and the BASIC screen mean the cart never started.

```bash
cartconv -f build/mi1-ega/cart1.crt          # VICE's cart tool: hardware type 32 (EasyFlash)
xxd -l 64 build/mi1-ega/cart1.crt            # 64-byte CRT header
xxd -s 0x50 -l 10 build/mi1-ega/cart1.crt    # bank 0 ROML: 00fc 00fc c3c2 cd38 30 (vectors + "CBM80")
xxd -s 0x3C60 -l 8 build/mi1-ega/cart1.crt   # startup at $FC00: 78 a2 ff 9a d8 (SEI, LDX #$FF, TXS, CLD)
xxd -s 0x405A -l 6 build/mi1-ega/cart1.crt   # $FFFA vectors: 00fc 00fc 00fc
```

The offsets assume bank 0's ROML and ROMH are the first two CHIP packets,
which is how `tools/build/build_crt.py` writes them. It writes two packets per bank
(ROML at `$8000`, ROMH at `$A000`, bank 0's ROMH at `$E000`). A file with
fewer packets, or bank 0's ROMH at `$A000`, has been rewritten by VICE:
rebuild it (`touch` a source or delete the `.crt`, then `make`), and launch
with `+easyflashcrtwrite`.

If it boots and then crashes: check `$01` and the DDR at `$00` (`m 0000
0001`). In Ultimax mode the DDR can read `$00`, and writes to `$01` then have
no effect; set `$00` to `$2F` before writing `$01`. Check that code copied to
RAM does not jump to absolute addresses in the ROM it was copied from.

To isolate a boot problem, the startup is small: `util/ef_startup_cc65.s`
(ROML vectors and "CBM80" header, ROMH startup at `$FC00`, ROMH vectors)
linked with `util/ef_startup.cfg` into `ef_roml.bin` / `ef_romh.bin`. A
minimal variant that only sets the border colour and loops is a quick way to
tell a packaging problem from a startup-code problem.

See [docs/easyflash.md](easyflash.md) for the startup sequence and the
EasyFlash pitfalls.

### Monitor not responding

```bash
ps aux | grep x64sc               # is VICE running?
ss -tlnp | grep 6510              # is the port listening?
for i in 1 2 3; do echo r | nc -w 2 127.0.0.1 6510 && break; sleep 1; done
```

A relaunch on a port that is still held by an old VICE silently leaves you
talking to the old one: check the port is free first.

### Reads look like garbage, but the game plays fine

Almost always a cart/`game.lbl` mismatch or the wrong monitor bank. See
[Symbols](#symbols) and [Memory banks](#memory-banks-what-the-monitor-is-showing-you).

### A script takes a different branch than in ScummVM

1. Build with `VMTRACE=1`, reproduce, dump: the trace names every opcode the
   slot executed.
2. Compare with ScummVM's implementation of the opcodes involved
   (`engines/scumm/script_v5.cpp` and friends), and with the game running in
   ScummVM (debug console: `var N` shows a global).
3. Suspect **ordering**. A recurring class of SCUMM64 bug is the engine
   running later what SCUMM runs at once: a script reads a global one tick
   after a writer that SCUMM would have run first (a chained script queued for
   the next tick, a query that yields, a nest stack that is too shallow). When
   a converted script misbehaves on a global another script also touches, ask
   whether the original ever let a frame pass between the two statements. A
   pass-by-pass trace with slot PCs (`replay_play.py --trace-event`, below)
   shows the order.
4. A click that commits but builds no sentence (the sentence vars still hold
   the poked values, the doSentence mailbox still holds the previous sentence,
   the sentence script never appears in the slot table) is an engine bug, not
   a replayer or input bug.

### A script started that should not have, or a slot leaked

Build with `ORPHANTRACE=1`. Each allocation record carries the caller's
return address; resolve it with `--labels`.

### Wrong dialogue text, missing messages

Check `OPCODE_SIZES` in `tools/convert/scumm2mi64/util.py` against the emitted byte
count of every opcode (the "Critical converter invariant" in CONTRIBUTING.md).
A wrong size desyncs `adjust_message_ids()` and corrupts every message index
after it.

### Converted bytecode is wrong

- **Converted (MI64) bytecode**: `tools/convert/disasm_mi64.py <scripts.json>
  [--script LS_XXX] [--gaps] [--messages]`. To map a running global script's
  PCs, feed its slice of the global-script blob to the disassembler the way
  `tools/checks/scan_sync_query_loops.py` does.
- **Source (SCUMM) bytecode**: the converter reads binary scripts with its
  own reader (`tools/convert/re/scumm_disasm.py`), falling back to `descumm` text
  only if that fails. To inspect one:

  ```bash
  python3 tools/convert/re/scumm_disasm.py LS_220.dmp 7 --structured [--version=3|4|5]
  ```

  (offset 7 skips the 4-byte size, `LS` and the script number). Every
  instruction prints its offset and length. A jump target that does not land
  on an instruction boundary means an opcode decoder has the wrong length:
  build the set of offsets from `disasm_all()` and check every `target` /
  `jump_target` against it.
- Raw bytes: `xxd -s OFFSET -l 64 data/<game>/unpacked/.../scripts/LS_NNN.dmp`.
  Useful v5 opcodes to recognise: `0x14/0x94` print (sub-ops, `0xFF`
  terminated), `0x18` goto (2-byte relative offset), `0x28/0xA8` isZero,
  `0x48/0xC8` isEqual, `0x7A/0xFA` verbOps (sub-ops, `0xFF` terminated),
  `0xAC` expression (RPN, `0xFF` terminated), `0xAE` wait.

Places where `descumm` output and the binary disagree, which have caused
real conversion bugs:

1. **Expression (`0xAC`) is RPN.** Sub-ops `0x02-0x05` (add/sub/mul/div) are
   pure stack operations with no operand byte; only sub-op `0x01` reads a value.
2. **actorOps sub-op `0x07` takes two parameters in MI1** (talk start/stop
   frames), not the three of `SO_ANIMATION`. Reading a third consumes the
   `0xFF` terminator.
3. **Comparison opcodes read the variable as a raw word first**, then the
   value with `getVarOrDirectWord`; the opcode's high bit selects the value
   encoding, not the variable's.
4. **Variable ids with bit 13 (`0x2000`) set** fetch an extra index word.
   `descumm` shows `Var[197 + 2]`; the binary has the pre-computed index.
5. **`beginOverride` (`0x58`)**: sub 0 (endOverride) is 2 bytes; otherwise 4
   (with a 2-byte jump offset).

After a converter change, regenerate with `make derived` (or the game's
`data/<game>/regenerate_scripts.sh`) and rebuild; never hand-edit a derived
file.

### Music tempo jitter

Watch the sound driver, not the PC. All of these are cheap enough to leave
running for minutes:

- `watch store $DF66` (`SND_SKIP_COUNT`) fires once per dropped music frame;
  `chis 200` at the stop shows the code that had interrupts off. Walk back to
  the IRQ entry; the instruction before it is the culprit. A `CLI; RTS` in
  `ef_romcall_exit` means a ROM call ran longer than a frame.
- `watch store $DF13` (`snd_timer_acc`) fires once per music frame; the
  STOPWATCH difference minus 19656 cycles per interval (PAL) is the delivery
  lateness.
- `break $0200` (ROM-call trampoline entry) plus a breakpoint on
  `ef_romcall_exit` (`rom/romcall_asm.s`) bracket every ROM call; `m cf07`
  is the function id and `m 00fb` the bank, giving per-call durations.

### Reading the z-mask buffer

The `$C000` mask buffer is a ring in wide rooms: mask column `c` sits at
buffer column `c mod 20`, so a dump of a scrolled wide room shows rotated
columns. Un-rotate by `scroll_x >> 3` (`$CFEA/$CFEB`) before reading it as a
picture; `ring_image()` in `tools/tests/test_mask_ring.py` has the
arithmetic.

---

## Replays: record once, replay on any build

`tools/emulator/replay_record.py` records a play session; `tools/emulator/replay_play.py`
replays it on any later build and reports whether the game still reaches the
same state. It is the regression test for "does this engine change alter a
recorded play?". Recordings are local test data (`scenarios/` is not part of
the repository): make your own from your own copy of a game.

### Builds and setup

Record and replay on a debug cart:

```bash
cd src && make GAME=mi1-ega DEBUG_RNG=1 DEBUG_STEP=1
```

All replay tools take the game from `$SCUMM64_GAME` (the Makefile exports
it; set it yourself when running a tool directly). `--launch [CRT]` makes a
tool self-contained: it starts its own VICE and `vice_proxy.py` on private
ports (monitor 7111 / proxy 7112, stepping by 10 past pairs in use, up to 8
pairs) and kills them at exit; `--keep` leaves them running with the gate
released, so you can play on or record the next chunk with
`replay_record.py --port <proxy port>`. Without `--launch`, run VICE and
`vice_proxy.py` yourself (default proxy port 6511). Stagger parallel
`--launch` runs by a few seconds.

### Event models

`data/<game>/replay.json` `event_model` selects how input is recorded:

- **`ui`** (MI1, the default): the recorder sets breakpoints on the UI commit
  points (`_ui_commit_scene_click`, `_ui_set_verb`,
  `_ui_commit_dialogue_choice`, plus `_ui_scene_click` for walk clicks) and
  writes `scene`, `verb`, `inv`, `dialogue`, `click` and `room` events. The
  replayer re-fires them through the debug keys (`@`, `$`, `#`, `%`, `*`).
- **`input`** (Loom, MI2): every input goes through the `^` key's
  `ui_send_scumm_input` funnel, plus dialogue choices (`%`). Each event
  carries the cursor path the player took. Replay with
  `--warp --step-gate --frame-indexed`. Without `--warp` the game runs in
  real time and a chain takes longer than it took to play (Loom
  pre-flight-2: 58 min at 1x, 8 min under warp). Mouse-path parks are
  announced by a VICE checkpoint on the engine's park instead of polled
  (`REPLAY_NO_PARK_BREAK=1` turns that off).

Each event also records the state it happened in: room, inventory, ego
position, cursor/userput state, the verb script (`Var[32]`), the objects the
event changed, cutscene flags, the pass counter (`loop`) and the RNG byte.

### Recording

```bash
# VICE + proxy already running:
python3 tools/emulator/replay_record.py scenarios/foo.jsonl      # play, Ctrl-C at the end
```

This writes `foo.jsonl` and the **state anchor** `foo.state.json` (Var[],
bit vars, object states and owners, actor rooms, room and ego, and the ids of
running scripts: a savegame vector taken when recording starts). The recorder
waits for the ego to stop walking before taking the anchor, and up to 10 s for
quiescence (warns if it cannot get it). Ctrl-C writes an `end` event; the
final verdict compares against it. A held button re-registers every frame:
the recorder drops identical repeats within `--coalesce-ms` (default 400),
using the registers already in the checkpoint-hit message, without extra
monitor commands.

**Record with `--gated-boot`** for a recording that survives engine
changes. Launch VICE with `-initbreak reset` (it starts halted), run
`replay_record.py --gated-boot`, and play once it prints "recording to".
The recorder runs a deterministic boot (`tools/emulator/replay_boot.py`) under a full
machine stop, so recorder and replayer take the same path from reset to
gameplay. `--launch CRT` starts that VICE for you. A plain recording cannot
capture the phase of scripts already running when the recorder attaches
(their timers and random draws are in no anchor), so timer and random puzzles
can land in another phase on replay.

`--snapshot` additionally writes a VICE snapshot (`.vsf`) at the first event;
`replay_play.py foo.jsonl --from-snapshot` (the `.jsonl` first, since the
flag's value is optional) resumes that exact machine. A snapshot contains
MAIN, so it is **build-locked**: it reproduces a bug on one build, it does
not test later ones.

### Replaying a scenario

```bash
# ui model (MI1):
python3 tools/emulator/replay_play.py scenarios/foo.jsonl --launch --warp --step-gate --step-grace 30
# input model (Loom, MI2):
python3 tools/emulator/replay_play.py scenarios/foo.jsonl --launch build/mi2-dos/part1.crt --warp --step-gate --frame-indexed
# a gated recording (detected from its .state.json):
python3 tools/emulator/replay_play.py scenarios/foo.jsonl --launch build/mi2-dos/part1.crt
```

The replay restores the anchor (poked through the monitor, then a room change
through `$CF60`, as a savegame load does), fires each event from an engine
park, waits for its effect, and scores the live state against the recording
at every event: room and inventory are hard; the state of every object the
player has clicked is hard; other objects are warnings; ego position and the
RNG byte are information only.

A gated recording is handed to `tools/emulator/replay_transcribe.py`, which boots
deterministically under a full machine stop and fires each input once the
objects the next event changes are in their recorded state, checking room
and inventory before every input. That survives engine changes, timer
puzzles included. `--exact` replays such a recording pass-exact instead,
which only holds on the cart it was made on (timers count IRQ ticks, not
passes). A recording made after a free-running boot can take the same path
with `--gated-boot`, plus `--prefix "input:...;dialogue:N"` for inputs made
before the recorder attached and `--no-boot-skip` if the player watched the
intro; `--transcribe-out NEW.jsonl` writes the run as a gated recording.

**The anchor is not a whole savegame**: it holds no script slots and no
verbs. Before restoring it the replayer skips the boot to interactive
gameplay, and it must really get there:

- `replay.json` `boot_ready`: conditions the boot must meet before it counts
  as interactive (`{"bit": n, "value": 0|1}` or `{"var": n, "value": v}`,
  SCUMM numbering).
- The restore stops scripts that were not running at anchor time, as a load
  would. A script that was running then but is missing now prints
  `WARNING: script(s) [...]`: the restore cannot restart it. Either the boot
  stopped short, or the recording began while a self-clearing trigger script
  was mid-flight; replay such a recording with `--no-state` (the boot itself
  is then the start state).
- A data change that renumbers objects invalidates every anchor
  (`SAVE_MAP_HASH`). If the id space only grew, `--force-state` (or restamp
  the anchor's `map_hash`); if ids moved, re-record from that point.

### Chains and chunks

Several recordings on one command line replay as a **chain**: one anchor
(the first's); each earlier recording's `end` is a checkpoint (state
compared), and the next continues from the live state, which also tests that
one chunk really ends where the next begins. At each hand-over the strict
object set starts over, insult/retort-style progress counts are rebased, and
objects whose state the next recording starts with differently are patched
to the recorded state (one log line each; inventory is never patched).
Globals are reconciled only where `replay.json` `handover_vars` says so:
values the game draws at random that the player then acts on (MI1's safe
combination; Loom's draft table). `--drop-events FILE:A-B` counts in that
recording's own numbering.

Organise recordings as **many medium chunks, each with its own anchor**. The
replayer stops at the first divergence, so everything after it in one long
recording is untested until that bug is fixed; independent chunks keep
testing.

- About 3-8 minutes of play, 30-60 events per chunk.
- Cut at quiet points: idle in a room, no dialogue, no cutscene, ideally just
  after a room entry. Start the next chunk where the previous one ended.
- Give puzzles that depend on a random NPC or a timer their own chunk.
- `--split-at N --split-out FILE` cuts a chunk with its own anchor at event N
  during a replay; `--save-as FILE` writes the events as fired, with live
  state, as a new recording (upgrading an old schema).

`tools/emulator/replay_part1.sh` is an example of a chain script with the standard
flags (it expects MI1 part-one recordings in `scenarios/`).

### Hub carts and seam saves (fragmented sessions)

A game split over several carts (MI2's hub carts, Loom's two carts) changes
carts through a save, a cart swap and a power cycle. Nothing is recorded or
replayed across a seam. One **segment** is one cart session: boot a cart
from a disk holding a travel save, play that visit, stop at the "insert
cart" screen.

```bash
python3 tools/emulator/replay_record.py scenarios/mi2/seg_phatt_1.jsonl --gated-boot \
    --launch build/mi2-dos/phatt.crt --disk start.d64
python3 tools/emulator/replay_play.py scenarios/mi2/seg_phatt_1.jsonl --launch build/mi2-dos/phatt.crt
```

The recorder writes the recording, a frozen copy of the input disk
(`seg_phatt_1.d64`, the original is never written) and the disk as the game
left it (`seg_phatt_1.end.d64`, holding the next travel save: the next
segment's `--disk`). The replayer attaches a per-run copy of the input disk
(the cart deletes the save it boots from), so segments replay in parallel.
It does not check that one segment's end disk matches the next one's input;
a bad save makes the next segment diverge, which its replay catches.

A cart that boots from a seam save (Loom cart 2) needs that save on drive 8:
make it by replaying the previous cart's chain to the seam with a formatted
d64 attached (`--launch-args "-trapdevice8 -drive8type 1541 +drive8truedrive
-8 seam.d64"`), then replay the next cart's chain with `--no-state` and a
per-run copy of that disk. The save's map hash must match the cart, so
rebuild the disk whenever the game's object ids move.

#### Loom chains

`tools/emulator/replay_loom.sh cart1` replays cart 1 to the seam and writes
the save to a new d64; `tools/emulator/replay_loom.sh cart2 SEAM.d64` replays
cart 2 from it (or from the kept `scenarios/loom/cart2-seam-sc72.d64`). The
details below are what the script runs.

The recordings live in `scenarios/loom/` (untracked, like all scenarios).
Both carts replay under `--warp --step-gate --frame-indexed
--event-timeout 900` from a `DEBUG_STEP=1 DEBUG_RNG=1` cart:

- **Cart 1**, to the seam (the hole in the lair, SC_72), with a blank d64
  on drive 8 that receives the seam save: `pre-flight-dock.jsonl
  pre-flight-2.jsonl cart1-flight.jsonl` with `--drop-events
  pre-flight-dock.jsonl:4-5,pre-flight-2.jsonl:148-157` (the intro's old
  room 2/1 bounce; the clicks that fought the room 24 fence before
  ac2da4d3). `cart2-seam-sc72.d64` holds a save made this way.
- **Cart 2**, to the credits, with `--no-state` and a per-run copy of the
  seam d64: `cart2-2_to35.jsonl cart2-r36.jsonl cart2-r36b_r43.jsonl
  cart2-r44.jsonl cart2-r44b.jsonl cart2-r45.jsonl` with `--drop-events
  cart2-2_to35.jsonl:8-11` (the trip back to room 28, cut since the seam
  move). About 9 minutes; 615 events.

Two traps found while re-cutting them (2026-12-17):

- **A chained recording starts its own clock at its first input**, so the
  pause the player took before it is lost: the first click fires as soon
  as the previous recording ends. A short re-recording that continues a
  cut one belongs in the same file, its `loop`, `frames` and `path` passes
  shifted by the real gap (`cart2-r36b_r43.jsonl` = `cart2-r36b.jsonl`
  events 0-67 + `cart2-r41.jsonl` + `cart2-r43cage.jsonl`; without that
  the room 41 draft landed before Bobbin reached the sword).
- **The hand-over takes the next recording's draft table from its
  anchor.** An anchor taken while cart 2 still boots (room 1, before the
  seam save loads) holds a fresh roll with nothing learned, and the
  hand-over un-learns the player's drafts (the dragon never came). Such an
  anchor needs Var[50..81] set to the table the chain really has.

### Reading a result

Exit code **0 = PASS, 1 = divergence, 2 = setup problem** (no anchor, hash
mismatch, no boot, no `DEBUG_STEP` symbols). The output ends with
`[replay] RESULT: PASS|FAIL`; before a FAIL there is one `[replay] DIVERGED`
line naming the event index, kind, room and last good event, then `DIFF`
lines: objects by id and name (`obj 114 (door): live state=0, recorded
state=1`), missing or unexpected inventory items, or the expected and live
dialogue options. Event lines carry the game-frame clock (`f=`), the pass
counter at the park (`p=`) and the retry count; `objects changed:` lines
show what the game did between tries.

With `--launch`, VICE is killed at exit unless you pass `--keep`.

### What the replayer does on its own

Replay is outcome-driven, not a fixed input stream. These behaviours explain
most log lines; each has an opt-out where noted.

- **Retry groups.** Consecutive identical clicks (the player clicking a door
  until a wandering NPC is out of the way) form one group: it succeeds when
  the state after any attempt matches the recording's after its last, within
  a game-frame budget (`--retry-factor` x the recorded span +
  `--retry-margin`). Precondition waits use the same frame budget;
  `--event-timeout` (default 30 s) is only a wall-clock cap, and waits for a
  random trigger use `--trigger-timeout` (default 300 s).
- **Wider retry units.** A timed puzzle ("step on the plank, grab the fish
  before the seagull lands") is retried from the nearest preceding walk click
  (`retry unit = events 34-36`); a two-object sentence ("Use X with Y") from
  its verb click. Members of a unit fire fast, as real clicks.
- **Skip-ahead.** If the live state already matches what a later event
  expects, the events in between were failed attempts and are skipped
  (`AHEAD of the recording`). Only hard-scored state counts.
- **Cutscenes.** SPACE is not recorded. A skippable cutscene that runs well
  past the recorded span is skipped (`pressing skip`); a played-out cutscene
  cannot be shorter than it was for the player. An input recorded outside a
  cutscene waits for a live one to end (`waited N pass(es) for a cutscene to
  end`).
- **Conversations.** A conversation installs its own verb script, and cursor
  visibility cannot tell "still talking" from "idle", so the recorded verb
  script must match before an event fires. If the next recorded event is a
  dialogue choice in this room, the replayer waits for that menu (menus are
  built over several passes, so a half-built menu is not a divergence).
  Choices are matched by message id, not position (`dialogue: msg N is option
  K here`), except for dynamic text (ids 254/255).
- **State-built menus are played, not replayed.** When a menu is built from
  game state (MI1's insult sword fights), `replay.json` `dynamic_menu`
  declares the globals that hold the turn, the options and the answer table,
  and the replayer plays each encounter by policy (`fight: answer insult 8
  with retort 8 -> option 1`), taking up to `--fight-extra` extra encounters
  until the recording's progress (`progress_bits`) is reached. `--no-policy`
  replays by index.
- **Random mazes are played** (`replay.json` `maze`): the replayer uses the
  navigator, reads the target from the global it is stored in, and clicks the
  target's live hotspot. If no click moves the ego, the run fails as
  `WEDGED`, which is a game bug, not bad luck.
- **Random room branches** (`reroll_rooms`): if a room's entry rolled a
  different branch than recorded (the storekeeper is out), walk out and back
  in. **Commits an NPC can refuse** (`commit_waits`): wait until the NPC is
  out of the way. **Unrecorded detours** (a roaming pirate stops the ego on
  the map) are declined with the menu's last option and the walk re-fired;
  **recorded detours** the live game does not take are skipped.
- **Clicks.** Scene clicks are world positions: the cursor is derived from
  the recorded world position (`vmx`/`vmy`) and the live camera, because the
  same spot has a different screen x at every scroll position. A click
  aimed off screen is walked to, then clicked once the camera has followed. A
  click that hit an actor is re-aimed at that actor's live position. The
  first try of a scene commit is the player's real click at the recorded spot
  (`--no-click-first` commits by object id instead); a lost click on an
  object the directory does not list is retried by object id. Exits that
  load slowly get a bounded wait before a re-click (`click 1 landed late`).
- **Objects a room animates by itself** (a door a script keeps toggling) are
  detected from the recording and scored soft (`ambient objects ...`);
  `--strict-objs` scores everything.
- **Frame-indexed runs** walk the ego early to the next click's spot
  (`--no-early-walk` turns this off) and commit one pass after a pre-walk ends
  (`--settle-commit` keeps the 30-pass debounce).
- **Parallel load**: every poll halts the emulator, so the park wait backs off
  when a park is overdue. A run that fails with "engine never parked" while
  several emulators are busy is a host-load symptom first.

Per-game facts live in `data/<game>/replay.json` (read only by the replay
tools): `event_model`, `boot_ready`, `boot_wait_rooms`/`boot_inputs`,
`world_click_areas`, `progress_bits`/`progress_words`, `dynamic_menu`,
`maze`, `reroll_rooms`, `commit_waits`, `handover_vars`, `snapshot_vars`.
Globals there are in the game's SCUMM numbering. Each file's `_note` fields
explain its entries.

### Diagnosing with a replay

- `--watch 'Var[232],Bit[76],Byte[$1DFB]'` prints globals, bits or raw bytes
  whenever they change at a park: engine state no SCUMM variable mirrors, or
  progress the yardstick cannot see.
- `--trace-event N` parks every pass for 24 passes after event N, then every
  8, printing the ego, the cutscene flag, the sentence variables and the
  running scripts with slot state, wait type and PC (`2:s1w1@028d`). A hit
  and a miss side by side locate a dropped effect to the pass and the opcode
  without a watchpoint.
- **Reproduce a rare failure with a chunk, not the full run.** An anchor at
  the event before the flaky one plus a few events around it replays in a
  minute or two; a loop that keeps the emulator only on a miss turns a 1-in-7
  flake into a kept machine. Make the chunk take the same path as the run
  (e.g. the ego walking in from the room entry, not placed at the click
  spot).
- **Count passes, not frames, when a script counts passes.** If a run and the
  recording agree in passes (`p=`) and still differ in outcome, stop tuning
  the pacing and look for an engine cause.
- `--drop-events A-B` replays without a recorded attempt whose failure was
  luck (the replay may succeed where the player failed, and the recorded
  recovery then no longer fits). Do not let the yardstick chase
  timing-dependent failures.
- A `room` event that is a transient close-up may never be observable at a
  park; such misses are warnings, and a real divergence is still caught by
  the next event's room precondition.

---

## Profiling and cost measurement

### VICE's built-in profiler

x64sc's monitor has a cycle-exact CPU profiler:

```
prof on            # start (flushes old data)
prof flat 25       # top 25 by self time
prof graph 3       # call graph, 3 levels
prof func <addr>   # one function: callers, callees
prof disass <addr> # per instruction
prof off
```

`tools/perf/vice_profile.py --seconds 15 [--graph] [--top N] [--depth N]` drives it
and annotates addresses from `src/game.lbl` and `src/vm_rom.lbl`. Read the
call graph, not only the flat view: `$8000-$BFFF` is ambiguous between MAIN
and Bank 17, and the caller disambiguates (anything under `$0218 -> $8000` is
Bank 17, entered through the ROM-call trampoline). In a raw `prof graph`
dump, VICE right-aligns the `[id]` column, so a context's depth is the column
of its `]`; and a callee reached through a bank's `$8000` jump dispatcher is
charged to the dispatcher.

**Do not write a sampling profiler that reads the PC with `r` in a loop.**
VICE services the monitor socket only at the top of a frame (every sample
lands on raster line 0), and the SCUMM64 main loop is raster-gated, so the
sampler is phase-locked to what it measures and produces confident nonsense.
Gating a subsystem off and comparing frame rates is similarly unreliable: the
gate often changes something other than what it claims to (which scripts
run, how long the loop waits). Prefer the profiler.

### Per-script cost: `tools/perf/vice_slot_trace.py`

The profiler folds every script into one `_vm_run_one_slot` row.
`vice_slot_trace.py --seconds 15` breaks VM time down by script: exec
breakpoints on both `jsr _vm_run_one_slot` sites in Bank 17 and their return
addresses, with the stopwatch at each, charged to `SCRIPT_ID_TABLE[slot]`.
Exact cycles, no engine code.

- `--walk X Y` starts an ego walk first (perf work should target the moving
  case: walking and scrolling; idle-pass gains are imperceptible).
- `--prof FILE` runs `prof` over the same window.
- `--count opcode --count refill` adds opcodes and global-script window
  reloads per script run.

It handles two traps: MAIN code at the same addresses also stops the CPU (a
hit only counts if the bytes at the PC are the Bank 17 `jsr`), and the perf
tools leave the monitor on `bank ram` (it forces `bank cpu` first). Open
performance work and current numbers are in
[docs/plans/plan_perf_backlog.md](plans/plan_perf_backlog.md).

### Frame rate and slot service: `tools/perf/perf_fps_sampler.py`

`idle`, `watch`, `state` and `bench` measure main-loop passes per second
from `_perf_loop_count` (a `u16` that wraps quickly under warp; read both
bytes) against emulated cycles. Note the set of running scripts next to any
figure: one script more or less moves the rate noticeably, so only compare
matching populations (`bench` groups by script set). `verify` needs a
`SLOTPROF=1` build and checks that every running slot is actually being
serviced; run it before and after any scheduler change, because a starved
slot looks like a speed-up. `Var[14]` is music-driven and stops with the
music: never use it as a clock.

### Bytes: `tools/perf/code_cost.py`

Bytes per C **function**, from `cc65 -g` + `ca65 -l`, per segment (CODE,
HICODE/RODATA/DATA, BSS are separate budgets). Nothing else reports cost
below file granularity. Treat the figures as a ranking and cross-check with
`src/game.map` before acting.

```bash
python3 tools/perf/code_cost.py src/game/game.c
python3 tools/perf/code_cost.py src/vm/vm_rom.c --flags=-Oi     # Bank 17; note the '='
python3 tools/perf/code_cost.py src/game/game.c --lines
```

---

## Memory, collision and repro tools

- **`tools/checks/check_mem_collisions.py [--verbose]`**: fixed-address allocation
  table with overlap and alias detection, a scan of `#define`/`=` addresses
  and inline `volatile` pointers, the linker map's BSS boundaries, and the
  per-region budget report (MAIN, HITAIL, every ROM bank). Run it after any
  fixed-address change. Page `$CF` is full; a "FREE" verdict there is not
  reliable, so grep `src/` before using any byte it reports free.
- **`tools/checks/check_global_space.py`**: verifies that the engine-owned globals
  declared in `game.json` `global_space` are out of reach of the game's
  scripts.
- **`tools/checks/audit_eval_depth.py`**: eval-stack depth at the arithmetic and
  logic opcodes across the converted corpus.
- **`tools/checks/verify_repro.py`**: rebuilds every derived file and cart of a game
  in a scratch worktree and reports what does not come back identical. Builds
  are deterministic, so a cart byte difference with unchanged inputs is a
  real finding.

When a memory bug smells like a regression, follow CONTRIBUTING.md's triage
order: `git log -p` on the area first (address relocations and C-to-asm
rewrites above all), then the stated invariants (`Safe because...`, `free
low RAM...`), then this checker, then grep every reader and writer of the
address. Comments claiming a region is free are prime suspects.

---

## File locations

| file | purpose |
|---|---|
| `src/game.lbl`, `src/vm_rom.lbl`, `src/game.map` | symbols and link map of the last build |
| `src/rom/romcall.h` | fixed engine addresses |
| `src/game/dbg_keys.s` | debug-key hooks |
| `src/game/dbg_step.s` | replay step gate (`DEBUG_STEP=1`) |
| `src/vm/vmtrace.inc`, `src/vm/orphantrace.inc` | trace ring layouts |
| `src/util/ef_startup_cc65.s`, `src/util/ef_startup.cfg` | EasyFlash startup and its link config |
| `tools/build/build_crt.py` | assembles the cartridge |
| `data/<game>/replay.json` | per-game replay facts |
| `tools/emulator/vice_drive.py`, `tools/emulator/vice_proxy.py` | monitor driver and multiplexer |
| `tools/emulator/replay_record.py`, `replay_play.py`, `replay_transcribe.py`, `replay_boot.py`, `replay_state.py` | replay tooling |
| `tools/emulator/dump_vm_trace.py`, `tools/emulator/dump_orphan_trace.py` | trace ring readers |
| `tools/emulator/progress_snapshot.py`, `tools/emulator/boot_warp.py` | getting to a scene |
| `tools/perf/vice_profile.py`, `tools/perf/vice_slot_trace.py`, `tools/perf/perf_fps_sampler.py`, `tools/perf/code_cost.py` | profiling and cost |
| `tools/convert/re/scumm_disasm.py`, `tools/convert/disasm_mi64.py` | source and converted bytecode disassemblers |
