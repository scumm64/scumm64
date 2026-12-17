# High-global overflow page (SCUMM `Var[> 255]`)

**Status**: SUPERSEDED for MI2, Zak and Indy4 by `tools/convert/gen_global_map.py`
(whole-game placement, with overflow to RAM arrays). MI1 still uses
`global_remap` + `global_constants` (274, 275, 357), and its other
`Var[>255]` reads/writes are still dropped. Open option: move MI1 to
`gen_global_map.py` (it renumbers globals: a save-format and replay
decision). Triggered 2026-09-13 by the navigator-head necklace loop (SC_137).

## The problem

SCUMM64's VM addresses `Var[0..255]` (512 bytes at `$CC20-$CE1F`, `LDG`/`STG`
carry a **1-byte** var index). MI1 uses SCUMM globals up to ~360. The
converter re-houses the ones it knows about via `patches.json`
`global_remap`; for any id > 255 **with no entry**, `_emit_var_load()`
returns False and the caller `continue`s — the guard is *silently dropped*
and the surrounding logic becomes straight-line code.

This is not a theoretical loss. Three shipped bugs so far:

* cooking pot — `Var[259]`, both refusal guards dropped (2026-09-02)
* navigator head — `Var[285]`/`Var[286]`, the beg/threat counters dropped, so
  `INCG` + the `< 4` test vanished and the necklace was unobtainable
  (2026-09-13)
* `warn_dropped()` was added after the pot and immediately found **62 more**
  dropped conditions in global scripts

## Current backlog: 26 unmapped globals in the real 256..360 range

```
257 260 266 274 275 277 279 283 291 292 295 296 297 298 299 300
308 320 326 344 352 353 355 356 357 358
```

Regenerate this list any time with:

```python
from scumm2mi64.script_scan import scan_global_usage
from scumm2mi64.util import _global_remap
u = scan_global_usage()
sorted(g for g in u['direct'] if 255 < g <= 360 and g not in _global_remap)
```

## Why we can't just allocate them all

The obvious fix — extend `global_remap` until the backlog is empty — does not
have the slots. A coarse filter (converter/engine claims + game direct refs +
`set_var_range` spans) reports 30 free low globals. Applying the filters that
actually matter leaves **one**:

| Count | Slots | Blocker |
|-------|-------|---------|
| 13 | 10, 13, 16, 17, 18, 31, 38, 40, 44, 46, 47, 52, 53 | SCUMM v4 engine vars |
| 16 | 73, 74, 106, 112, 134-139, 185-190 | inside a `Var[base + i]` indexed array |
| 1 | 207 | clean, but it is the hole between `Var[197+i]` and `Var[208+i]` |

Three separate reasons this stays blocked:

1. **Indexed-array shadows have no static extent.** `Var[base + i]` with a
   runtime `i` cannot be bounded by the scan, so every slot inside one is
   unusable. This is scar tissue, not caution: the room-30 safe combination
   was destroyed exactly this way (the audit grepped literal `Var[220]`, missed
   `Var[220 + i]`, and `Var[354]` — written on nearly every room exit —
   clobbered the combo permanently). See `check_remap_vs_game()`.

   The 13 engine vars are softer. Only **two** are provably live in SCUMM64 today
   (`game.c:1443` writes `Var[44]`, `game.c:1737` reads `Var[52]` as
   `VAR_CURSORSTATE`); the other 11 are ScummVM-reserved but unimplemented
   here. Using them is a bet that SCUMM64 never implements `VAR_WALKTO_OBJ`,
   `VAR_EXIT_SCRIPT2`, `VAR_TIMER`, `VAR_HEAPSPACE`. That is ~12 usable slots
   for 26 globals, and half of them are IOUs.

2. **The remap table is already over-subscribed.** `check_remap_vs_game()`
   reports **17 of the 31 current targets** as latent collisions with
   game-native state (119, 128-132, 230-232, 234, 236, 250-255), plus the
   recorded duplicate targets (270..273,276 -> 208..212 *and* 165..170 ->
   208..213). Pre-allocating into marginal slots would trade 26 silent,
   deterministic, reproducible dropped guards for 26 collisions that fire at
   unpredictable times in unrelated rooms — strictly harder to debug.

3. **Part of the backlog is phantom.** `Var[266]`'s entire usage is
   `get_verb_entrypoint(obj=4958, verb=65285)` and `cond_ne Var[266] !=
   Var[266]` — descumm desync noise, not real state. Five of the 26 have
   exactly one reference. Nobody has separated real globals from disassembler
   artifacts, so blind allocation burns scarce slots on variables that do not
   exist.

## Why "make the globals array bigger" is not the escape either

`LDG`/`STG` take a 1-byte index, so a second page needs new opcodes — that
part is cheap. The RAM is the blocker. Per
`tools/checks/check_mem_collisions.py`:

* `$CF00-$CFFF`: 8 bytes free, all singletons
* `$DF00-$DFFF` (EF cart RAM): FULL
* `$0200-$0400`: 41 bytes, fragmented; largest run 20 B at `$03AC-$03BF`
  (and `$0285-$028E` is NOT really free — runtime trampoline)
* `$CC20-$CE1F` is walled in: actor state below, `MSG_BUFFER` above

There is nowhere to put 512 bytes.

## The proposed fix: an 8-bit private overflow page

Value-range check over the 26 (assignments, comparisons, inc/dec):
**24 of 26 are 8-bit safe.** Only `Var[257]` is genuinely 16-bit (`SC_53`
compares it `>= 512`); `Var[266]`'s large literals are desync noise.

So the whole backlog is **~26 bytes, not 512**.

Sketch:

* a byte-wide array `HIGH_GLOBAL[N]`, allocation-ordered, converter-owned
* an `LDG8` / `STG8` opcode pair taking a 1-byte index into it
* `util.py` routes any `Var[> 255]` with no `global_remap` entry to a freshly
  allocated `HIGH_GLOBAL` index instead of dropping the guard
* `warn_dropped()` then only ever fires for the genuinely 16-bit cases

The decisive property: the storage is **private to the converter**, not stolen
from the game's own variable file, so blockers 1 and 2 disappear entirely —
no game-native slot is touched and no collision audit is needed.

Open questions for the implementation:

* where the ~26-32 bytes live (see the RAM survey above; a Bank-18 relocation
  of something cold is more promising than hunting low RAM)
* whether the page joins the save vector (it holds real progress state —
  the beg counter must survive a save mid-conversation, so: yes, and that
  means a `SAVE_MAP_HASH` / save-format decision)
* the handful of genuinely 16-bit globals (`Var[257]` at minimum) — keep
  those on the existing `global_remap` path
* separating real globals from descumm desync artifacts first, so the page is
  sized against reality

## Interim policy

Stay demand-driven. When a bug surfaces, remap that one global into a slot
vetted with `script_scan` (no direct ref, no `set_var_range` span, not an
indexed base, unassigned in ScummVM's v4 `VAR_` table, not read by `src/`),
and let all three build-time guards pass. A bug surfacing is also what proves
the global is real — which is precisely what blind pre-allocation cannot do.
