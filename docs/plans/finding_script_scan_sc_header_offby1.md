# `script_scan.py` reads global scripts one byte late — and that hides a real
# `global_remap` collision

Status: **scan offset FIXED; one latent overlap open.** `script_scan.py` now
reads SC blocks from byte 6, and `class_alloc` was re-run. The live
collisions were re-homed (sources 278 -> 69, 284 -> 106, 261/262/280-282 ->
185..189). Still open: remap targets 209-218 (sources 166-170, 271-273, 276,
287-290) overlap SC_056's native `Var[209..218]` and are baselined as latent
in `baseline_remap_collisions` without a liveness analysis; and 270..273/276
and 165..170 both map onto 208..213. Found 2026-09-12 while tracing the
room-021 give-the-banana blocker.

## The defect

`tools/convert/scumm2mi64/script_scan.py:99` disassembles every global script from
`data[7:]`:

```python
for sc in sorted(root.glob('DISK*/LE/LF_*/SC_*.dmp')):
    ...
    yield ('SC', (num,), _disasm(data[7:]))
```

An `SC` chunk's header is **six** bytes — a 4-byte length plus the `'SC'` magic.
Only `LS` carries the extra script-number byte that makes seven. The converter
itself has always used six (`ls.py:279`, `ls.py:915`); the two disagree.

Reading from 7 starts the disassembler one byte inside the first opcode's
operands, so the whole instruction stream is decoded from a shifted origin.

## Evidence

Over the 164 shipped global scripts, decoding each and checking whether the
stream terminates on a `stop`:

| header offset | scripts ending in a terminal stop |
|---|---|
| 6 (correct)   | 164 / 164 |
| 7 (current)   | 141 / 164 |

## Who consumes it

`iter_all_scripts` is the corpus walker behind:

- `scan_class_usage()` → `scumm2mi64.class_alloc`, the pre-pass that allocates
  every runtime class bit. `regenerate_scripts.sh` runs it before converting
  anything, and the Makefile lists `class_bit_map.json` as a real dependency.
- `scan_global_usage()` / `game_effective_globals()` → the three
  `global_registry` gates `build_global_scripts.main()` runs on every build:
  `check_disjoint()`, `check_game_usage()`, `check_remap_vs_game()`.

So a build gate whose whole job is "prove the converter's global claims do not
collide with the game's own" has been reading a corrupted view of the game's
own usage.

## Why it is not fixed here

Applying the one-character fix makes the build **fail**, correctly:

```
RuntimeError: global_registry: NEW _global_remap-vs-game collision(s) at SCUMM64
Var[209, 210, 211, 212, 213, 214, 215, 216, 217, 218] — these slots are used
natively by the game's own scripts (direct or set_var_range).
```

Re-scanned with the correct offset, the native users of those slots are all in
one script:

```
  Var[209..218]  <-  SC_056
```

`patches.json`'s `global_remap` sends SCUMM `Var[165..170]` and a run of
`Var[270..290]` onto SCUMM64 `Var[208..218]`, i.e. straight onto slots SC_056
uses. That is the exact failure class the gate was added for (the June 2026
`Var[196]` visit-counter / dialogue-mailbox collision, which shipped because
the check was only ever done by hand).

Whether it bites at runtime depends on whether SC_056's uses and the remapped
globals are ever live together — SC_056 is the insult-fight / dialogue script,
and the remapped SCUMM globals are part-3 state, so they plausibly are.

Clearing it means re-homing up to 17 remap targets, which changes the global
map and therefore every converted script. That is its own piece of work with
its own verification, so it should not ride along on an unrelated fix.

## How to pick it up

1. Apply the fix: `data[7:]` → `data[6:]` at `script_scan.py:99` (the comment
   block explaining why belongs there too).
2. Run `cd tools/convert && python3 -m scumm2mi64.class_alloc`. Measured 2026-09-12:
   `class_bit_map.json` comes out **byte-identical**, so class-bit allocation
   is not affected and no save is at risk from that side.
3. `make GAME=mi1-ega` will now fail in `check_remap_vs_game`. Re-home the
   colliding `global_remap` targets in `data/mi1-ega/patches.json` to slots the
   corrected scan reports as free, then rebuild.
4. Re-verify anything that leans on the remapped globals — the insult fight
   (SC_056) first, since it is the script on the other side of the collision.
