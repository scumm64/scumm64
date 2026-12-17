# SID music + sound-FX player — the definitive plan

Status: **shipped.** M0-M3 are built (§14): the IRQ + pump driver, the
bytecode sound opcodes, SFX mini-streams with voice steal/handback, and
per-cart track lists. Music has since moved to Format B
(`plan_format_b.md`); Format A (§5.1) remains for SFX only, and
hand-authored music PSIDs no longer ship. §15-16 are later tempo fixes.
Sections 1-13 are kept as the design record; where they differ from §14,
§14 and `plan_format_b.md` describe what shipped.

Prior art this plan absorbs (and where it deviates, this doc wins):

- `docs/music.md` — the AdLib→SID data pipeline (still the reference for
  the *source format* and the downmix toolkit).
- An earlier space budget for audio and save/load, whose architecture
  sketch (IRQ-driven, ROM-resident player, 0.5 KB MAIN) is confirmed and
  elaborated here.
- `tools/audio/sid/player.s` — the first prototype 3-voice PSID player
  (structurally sound, never debugged; reused as the host-side test
  harness shape, not integrated as-is).

## 1. Goal and requirements

Ship music and sound effects for MI1 EGA on the C64, engine-general per
the project's engine/game separation rule.

Hard requirements:

1. **Player written directly in 6502 assembly**, self-contained (no cc65
   C in the driver; keeps it compact and bank-relocatable).
2. **Hand-authored `.sid` files may be supplied during development** for at least
   the intro (SO_110) and the Scumm Bar (SO_101). The ingestion path
   must accept a PSID file as input — the on-cart format cannot assume
   our own generator produced the tune.
3. **Pause / resume** of music (pause menu, and anywhere the engine
   needs silence) with correct state restoration.
4. **Temporary drop of one music voice to play a sound effect over
   music** (rare but must work), with the voice handed back and its
   state restored when the SFX ends.
5. Bytecode integration: the SCUMM sound opcodes (`startSound`,
   `stopSound`, `isSoundRunning`, `stopAllSounds`) must flow from the
   converted scripts through the VM to the driver — no engine-side
   hardcoded sound IDs, ever.

Non-goals (explicitly out of scope for this plan):

- `WA.dmp` digitized samples (speech/SFX digis) — no sample playback.
- `soundKludge` (0x4C) — iMuse marshaling, v5-only; MI1 EGA's corpus
  never uses it. Converter keeps dropping it.
- Multi-speed SID tunes (2×/4× play calls per frame). Hand-authored
  `.sid` files must be single-speed, PAL, vsync-driven.
- NTSC. Everything here assumes 50 Hz PAL (matches the rest of SCUMM64).

## 2. What existed before this plan

### Host side — mature analysis, broken final step

The full AdLib→SID pipeline from earlier work exists under
`tools/` and is documented in `docs/music.md`:

- `parse_adlib_sound.py` → `adlib_sound` IR (music payload only; the
  SFX payload format, discriminator byte `$01`, is **unparsed**).
- Analysis suite: `decode_adlib_patches.py`, `analyze_adlib_polyphony.py`,
  `map_adlib_to_sid.py` (archetype classifier), `survey_adlib_corpus.py`,
  `cluster_sid_patches.py` (result: **~10 hand-tuned SID patches cover
  the entire MI1 score** — 9 loose clusters).
- `downmix_to_sid_voices.py` — 8-channel AdLib → 3-voice SID timeline,
  7 contention policies. SO_110's `pinned-dedicated__swap-ch0-ch1`
  variant judged "perfect" by ear via MIDI preview; SO_101 `priority`
  reads cleanly.
- `generate_sid_tune.py` + `tools/audio/sid/player.s` — builds a structurally
  valid PSID v2 that sounded "unusable" in vsid and was **never
  debugged**. Prime suspect per `docs/music.md`: the note→frequency
  mapping ignores AdLib's `note − 31` bias and F-num table.
  `sidplayfp` is the tool to debug it with.

Corpus: 90 sound resources; **17 unique music
tracks = 84,360 B** raw AdLib (largest: SO_110 intro, 21.5 KB);
**33 unique SFX = 1,810 B**. Only 4 tracks parsed to IR so far; only
SO_110 and SO_101 downmixed.

### Engine side — nothing but stubs and anticipation

- No SID writes, no IRQ, no driver anywhere in `src/`.
- `music_timer_tick()` (`game.c:1097`, called `game.c:2426` at the top
  of every frame incl. blank-screen and pause-menu frames) **fakes**
  `VAR_MUSIC_TIMER` (Var[14]) at 5 ticks/sec so SC_149's 51 timer polls
  advance. Its comment block is the designated integration point:
  *"replace the body with a read of the SID driver's song-position
  counter; keep the call site identical."*
- `startSound` (base `$1C`) has a param-skipping stub in the VM
  dispatcher (`src/vm/vm_rom.c:3470-3484`) with careful `$7C/$7D`
  (LDBITVAR_V/STBITVAR_V) exclusions. It is defensively dead — the
  converter never emits it.
- Recent code is annotated "safe vs music IRQ"
  (`sprite_rom.s:469`, `game.c:266` — the anim_tick ROMH-shadow note).
  The codebase has been shaped for an IRQ player before one exists.

### Space (measured when this plan was written)

| Resource | Free then | Notes |
|---|---|---|
| MAIN RAM $4000–$BFFF | **950 B** ($BC4A–$BFFF) | ALL of it inside the cart-ROMH shadow $A000–$BFFF — unusable by code/state that must be visible while the cart is mapped |
| Always-visible MAIN $4000–$9FFF | 0 B contiguous | wall-to-wall LOWCODE+CODE; new always-visible bytes come from *growing LOWCODE*, which pushes CODE up into the 950 B slack |
| Low RAM $0200–$0400 | 46 B, fragmented (10+5+11+20) | mailbox-sized pieces only |
| Page $CF | 8 B, singles/pairs | effectively full |
| Cart pool (freemap sidecar) | **79,470 B (77.6 KB)** | incl. two wholly-free 8 KB halves: **bank 3 ROML, bank 43 ROMH**; 8 near-whole ROMH tails (5/6/7/30/31/42/60/62) |

The RAM ask (~0.5 KB MAIN) is funded by a dead-code sweep.
The cart ask (~80 KB budgeted) **collides with the animation-catalog
pool** — see §9.

## 3. Ground truth — how MI1's bytecode uses sound

Corpus-wide (raw v4 disasm of `data/unpacked`): **134 `startSound`,
67 `stopSound`, 24 `isSoundRunning`** sites. Sound IDs are both
immediates (SO_002..SO_071 range) and globals (var-form).

**Converter behavior before this plan** (the thing it changes):

- `start_sound`, `stop_sound`, `start_music`, `stop_music`
  (=stopAllSounds), `sound_kludge` are **dropped** — skip lists at
  `tools/convert/scumm2mi64/ls.py:3702-3715` and `oc.py:1509-1521`.
- `is_sound_running` is **stubbed to constant 0** — `ls.py:3525-3538`,
  `oc.py:1482-1487`.
- `OPCODE_SIZES` already reserves `$1C: 2` and `$9C: 3` for startSound
  (`util.py:367-368`); `OP_SUB` was moved `$1C→$2C` specifically to
  keep `$1C` for sound.

**The intro (SC_149, room LF_010)**: `Resource.loadSound(Var[87]);
startSound(Var[87])` — **Var[87] holds the intro music id → SO_110**.
Pacing is 51 poll sites of the pattern
`breakHere(); unless (VAR_MUSIC_TIMER >= N) goto back`. The end waits
on the sound itself:
`breakHere(); VAR_RESULT = isSoundRunning(Var[87]); unless (!VAR_RESULT)
goto back; ... stopSound(Var[87])`.

**The Scumm Bar (room 28 EN script)**: the idempotent room-music guard
`Var[0] = isSoundRunning(Var[75]); if (!running) startSound(Var[75])` —
**Var[75] holds the bar music id → SO_101**. This guard is the standard
v4 idiom in every music room.

**Busy-wait loops** `while (isSoundRunning(X)) breakHere` exist in
SC_057, SC_104, SC_105, SC_128, SC_149 (all shipped). Before this plan they fell
through instantly (stub returned 0). **The moment `isSoundRunning`
becomes truthful, these loops gate on real sound duration** — see the
risk register (§11) for the consequences.

**`VAR_MUSIC_TIMER` semantics** (ScummVM): Var[14] on both MI1 EGA and
VGA (`vars.cpp:50`). `o5_startSound` **resets Var[14] to 0** before
starting the sound (`script_v5.cpp:2828-2829`); the music engine then
drives it from song position. Our VM handler must replicate the reset,
and the driver must expose a compatible counter (§6.6).

**ScummVM's music/SFX split**: there is no resource typing — all are
`rtSound`. Byte 2 of the payload discriminates `$80` music / `$01` SFX;
priority is byte 0. In `Player_AD`, music notes allocate hardware
channels at priority 256 so **music always wins over SFX** on real
AdLib; SFX steal only from lower-priority SFX. On a 3-voice SID we
*invert* this deliberately per requirement 4: an SFX may steal one
designated music voice (§7.3).

**SFX source format** (from `Player_AD::startSfx/parseSlot/updateSlot`):
a multi-channel token stream — `$01`=instrument def (15 B), `$02`=note
def (11 B, two 5-byte note specs with software envelope params),
`$80`=loop, other=start-of-next-channel; up to 3 channels per effect;
envelopes stepped at ¼ the music callback rate with random bias/adjust
tables. This is a procedural mini-language — we will **not** interpret
it at runtime on the C64 (§7.1).

## 4. Architecture overview

Three layers, all game-agnostic in the engine:

```
HOST (build time)
  hand-authored .sid (PSID v2, PAL, 1× vsync)  ──┐
  sid_voice_timeline IR (our downmix)    ──┤
                                           ▼
  tools/audio/sid2stream.py  — 6502-emulate init/play @50 Hz, capture
                         $D400-$D418 writes per frame
                                           ▼
  SCUMM64 SID stream (§5) + track sidecar (loop frame, timer rate,
                         steal order)  → packed into cart banks
  tools/audio/parse_adlib_sfx.py + render_sfx_stream.py — pre-render the 33
                         SCUMM SFX into voice-relative mini-streams

CART (data)
  sound table: sound_id → {bank, addr, type, flags}   (converter output)
  music streams (bank-crossing, streamed in place per the
                 uncompressed-direct-ROM preference)
  SFX mini-streams
  driver code: one ROM module (bank 3 ROML), pure asm

C64 (runtime)
  raster IRQ (50 Hz) → RAM stub (LOWCODE, always-visible)
      saves soft bank shadows → maps driver bank → JSR driver tick
      → restores shadows → chains to KERNAL
  driver tick: advance music stream, advance SFX stream, arbitrate
      voices, write SID through a 25-byte register shadow
  VM opcode handlers → mailbox ring (start/stop) + direct state reads
      (isSoundRunning) — no engine knowledge of any specific sound id
  music_timer_tick() body → copy driver song-position to Var[14]
```

Why IRQ-driven and not main-loop-driven (settled): room loads and
save/load disk I/O block the main loop for multi-frame stretches while
IRQs are mostly enabled (the `rom_copier` blob re-enables IRQs for the
long decompression); a main-loop player would audibly stall exactly
there. The budget doc chose IRQ; the timing survey confirms feasibility
(KERNAL resident at `$01=$36`, `$0314` stock, no IRQ source armed, SEI
windows only *defer* a tick).

## 5. On-cart data formats

### 5.1 Music: the SCUMM64 SID stream (Format A — register-delta stream)

The canonical on-cart music format is a **frame-indexed SID
register-write stream**. Chosen because it is *player-agnostic*: it can
be produced from any PSID supplied (tracker-authored or
pipeline-generated) by host-side emulation, and it makes per-voice
separation trivial (every write names its register, and registers
$00–$14 partition cleanly into voices).

Track header (8 bytes):

| Off | Field |
|---|---|
| 0 | flags: bit0 = loop, bit1 = format B (reserved), bits 4-5 = preferred SFX-steal voice (0-2), bit7 = reserved |
| 1-2 | `timer_rate` — 8.8 fixed-point VAR_MUSIC_TIMER increments per frame (§6.6) |
| 3-5 | loop point: bank, addr-lo, addr-hi (absolute cart pointer; $0000 = loop to stream start) |
| 6-7 | reserved (0) |

Stream body — one leading byte decides the record type:

```
$00-$18   n = register-write count for THIS frame; followed by n × 2
          bytes of (reg_index 0-24, value). reg_index maps to
          $D400+idx. End of record = end of this frame's writes.
$80|k     k idle frames (k = 1..126): no writes for k frames.
$FF       end of track. Looping tracks jump to the loop pointer;
          one-shot tracks stop and mark the sound not-running.
```

Voice ownership is implicit: `reg_index / 7` → voice 0/1/2 for
idx 0-20; idx 21-24 are global (filter $D415-$D417, volume $D418).

Bank crossing: streams are packed as contiguous runs in the cart pool;
when the read pointer passes $BFFF the driver increments the bank and
resets to $8000 (gscript streaming precedent). No record may be split
mid-frame across a bank edge — the packer pads with an idle record
instead (keeps the inner loop branch-free).

Size expectations (to be **measured at M1 exit**, not assumed):
pipeline-generated tunes are event-sparse (a note-on ≈ 7 writes =
15 B; a note-off ≈ 3 B; idle RLE between) — SO_110's 93.5 s ≈ 4,675
frames should land in the 8–20 KB range. Tracker-authored tunes with
per-frame vibrato/PWM writes run denser; if hand-authored `.sid`s blow
the budget, the levers are in §9.

### 5.2 Format B (reserved fallback — note/patch events)

The first player's 5-byte event format (`tools/audio/sid/player.s`) is ~3-5×
denser than Format A for pipeline tunes because patches live in a
shared table. It is *reserved* (header flag bit1) as the density
fallback if the full 17-track soundtrack outgrows the cart budget. Not
built until needed; do not implement speculatively.

**Later needed and built — see `docs/archive/plan_format_b.md`.** The
format there is a new per-voice grammar (not the 5-byte records above);
measured 3.0-3.2× denser than Format A on both shipped tunes.

### 5.3 SFX mini-streams

Same record grammar as Format A, but **voice-relative**: reg_index is
0-6 only and the driver adds the stolen voice's register base at play
time. Global registers (filter/volume) are **forbidden** in SFX streams
— music owns them (§7.4). SFX header (4 bytes): flags (bit0 loop —
normally 0), priority (the SCUMM resource's byte 0), reserved ×2.

### 5.4 The sound table (converter output, data not code)

`sound_id → {bank, addr_lo, addr_hi, flags}` for every id the scripts
reference (ids observed up to 118; 90 resources exist). Flags: music vs
SFX. One 4-byte row per id, indexed directly; ~360 B in the driver's
bank. Generated by the converter/packer from game data — **the engine
never contains a game sound id** (engine/game separation).

## 6. The C64 driver

### 6.1 Placement

- **Driver code**: a new self-contained asm ROM module in **bank 3
  ROML** (wholly free, 8 KB), `romcode.cfg`-style layout, JUMPTAB at
  $8000: `SND_TICK`, `SND_CMD_PUMP` (both IRQ-called), plus init.
  Estimated 1.5–2.5 KB code incl. the sound table; the rest of the
  half-bank holds SFX streams and the first music tracks.
- **Music/SFX stream data**: rest of bank 3 ROML, then the packer pool
  (near-whole ROMH tails first).
- **IRQ stub + always-visible state**: LOWCODE segment (RAM,
  $4000-$7FFF — grows into the 950 B MAIN slack). Stub ~60-100 B,
  state block ~50-70 B:
  - 25-byte **SID register shadow** (last value written per register —
    the linchpin for pause/resume and voice handback)
  - music: stream ptr (bank+16-bit addr), idle counter, cur_music_id
    (16-bit), running flag, timer accumulator (16.8 = 3 B), timer rate
    copy (2 B)
  - sfx: stream ptr, stolen-voice index, cur_sfx_id, priority
  - soft bank shadows `DE00_SHADOW`/`DE02_SHADOW` (§6.3)
- **Command mailbox**: a 4-entry ring of (cmd, id_lo, id_hi) + head/tail
  = 14 B. Lives in LOWCODE state too (low-RAM free gaps are reserved
  for things that *must* be in page $02/$03; this doesn't).
- **ZP**: the driver gets 4 bytes at **$1C-$1F** (just above cc65's
  $02-$1B block, verified untouched by any config) for the stream-read
  pointer and one temp. IRQ code must save/restore them if the
  interrupted foreground also gains a claim later — cheaper: the IRQ
  stub copies state ptrs in, uses them, and they are *owned by the
  driver exclusively* (documented in romcall.h's ZP census).

Nothing of the driver lives in $A000-$BFFF RAM, page $CF, or the
transient buffers ($0C20 bundle RAM, $C000 mask buffer). Run
`check_mem_collisions.py` after every placement, as always.

### 6.2 IRQ scheme

- Source: **VIC raster** IRQ, line chosen away from the two main-loop
  raster poll points (line 50 and line 251) — e.g. line 120; exact line
  is a free parameter (the main-loop spins tolerate interruption).
  Arm: `$D01A=1`, `$D012=line`, ack via `$D019`.
- Vector: dual-path for `$01` safety:
  - `$0314/$0315` → thin entry (KERNAL already saved A/X/Y) → common
    body → exit `JMP $EA31`? No — **exit `JMP $EA81`** (pull regs +
    RTI) to skip the KERNAL jiffy/keyboard work we don't use.
  - **RAM vector at $FFFE/$FFFF** (RAM under KERNAL ROM, currently
    unused) → full entry that saves A/X/Y itself → same common body →
    RTI. This makes the IRQ survive any code window where KERNAL is
    banked out (`$01=$35` installer paths) *if* one is ever entered
    with IRQs enabled. Also park $FFFA (NMI, RAM copy) on an RTI stub
    for the same reason. Cheap insurance, ~12 B.
- Handler body (the LOWCODE stub):
  1. ack `$D019`; verify raster source (it's the only armed source, so
     a single bit test).
  2. push `DE00_SHADOW`/`DE02_SHADOW`; write driver bank to `$DE00`,
     `#$07` to `$DE02` (16K mode so the tick can stream data from ROMH
     halves), updating the shadows.
  3. `JSR $8000` (driver: pump mailbox, tick music, tick SFX).
  4. pop and restore `$DE02`/`$DE00` **and their shadows**.
  5. exit via the entry-appropriate path.
- The tick runs with I flag set (no nesting). Worst-case tick cost
  (music frame with many writes + SFX + bank restore) is a few hundred
  cycles — irrelevant next to a frame.

### 6.3 Bank-shadow discipline (the one invasive engine change)

`$DE00`/`$DE02` are write-only. The IRQ can fire in windows where the
cart is mapped with IRQs enabled (the `rom_blob_call_restore` path at
$02AB whose `CLI` lives at $02BD; `rom_copier`'s decompression). The
stub must restore the *interrupted* banking state, so the engine gains
two soft shadow bytes that every `$DE00`/`$DE02` writer must update.

Work item: enumerate all writers (grep `$DE00|\$DE02` over `src/` —
finite: the $0200 trampoline template, blob-keep-cart/restore stubs,
refill stubs $031C/$0380, the $1A00 bank-17↔18 stub, game.c init pokes)
and add the shadow store adjacent to each hardware store. Order rule:
**write the shadow BEFORE the hardware register** so the IRQ, firing
between the two, restores the *new* value (re-asserting what the
foreground was about to set is harmless; restoring a stale value is
not). Sites running under SEI don't strictly need it but get it anyway
— uniformity is what keeps this auditable. Estimated cost: ~10-20 sites
× 3-6 B, mostly in LOWCODE templates. This item lands FIRST and alone
(committed separately, so a risky integration can be reverted without
it), verified by a
soak test with a dummy IRQ that only checks shadow-vs-reality.

### 6.4 Driver API (all game-agnostic)

VM/engine-facing, via mailbox ring + direct state reads:

| Command | Path | Semantics |
|---|---|---|
| `SND_START id` | mailbox | look up sound table; music → stop current music, load header, reset stream ptr + timer accumulator, mark running; SFX → §7.3 arbitration |
| `SND_STOP id` | mailbox | if id == cur_music: silence voices (gate off via shadow), clear running; if id == cur_sfx: release stolen voice (§7.3) |
| `SND_STOPALL` | mailbox | both of the above unconditionally |
| `SND_PAUSE` / `SND_RESUME` | mailbox (engine-internal, e.g. pause menu policy) | §6.5 |
| `isSoundRunning(id)` | **direct read**, no bank switch: compare id against cur_music_id/cur_sfx_id + running flags in the always-visible state block | returns SCUMM semantics: nonzero iff that sound is playing (looping music: running until stopped) |
| song position | direct read of the timer accumulator by `music_timer_tick()`'s replacement | §6.6 |

The mailbox is pumped at the top of every IRQ tick, so a command's
latency is ≤ 1 frame — indistinguishable from the original engine's
behavior. A 4-deep ring absorbs bursts like SC_057's three
`startSound`s in one VM tick.

### 6.5 Pause / resume

Because **every SID write goes through the 25-byte register shadow**
(store to shadow, then to chip), pause/resume is nearly free:

- **Pause**: stop advancing the music stream (a flag the tick checks);
  write gate-off (`shadow_ctrl & ~$01`) to the three voice control
  registers; leave everything else untouched. SFX in flight: let it
  finish or kill it (policy: kill — pause means silence).
- **Resume**: replay the full 25-byte shadow to the chip (restores
  freq/PW/ADSR/wave/filter/volume exactly), then resume stream
  advancement. Envelopes re-attack rather than resume mid-decay —
  acceptable and standard for SID players.

Pause-menu policy is decided at M4: keep music playing (the
IRQ runs through the menu — zero work) or pause on entry/resume on
exit (two mailbox commands in `pause_menu_frame`). Default: keep
playing; wire the commands anyway since save/load disk I/O inside the
menu is precisely when IRQ playback shows off.

### 6.6 VAR_MUSIC_TIMER

- The VM `startSound` handler resets Var[14] = 0 when starting a music
  resource (mirrors `o5_startSound`).
- The driver accumulates `timer_rate` (8.8) into a 16.8 accumulator
  every ticked frame; `music_timer_tick()`'s body becomes: copy the
  accumulator's integer 16 bits into Var[14]. Call site unchanged, fake
  body (~50 B) deleted.
- `timer_rate` is computed **per track at conversion time** from the
  AdLib header: ScummVM's `getMusicTimer()` advances once per 121
  internal ticks at `music_tick_hz = 472 × ticks / 128`, scaled by
  `timerFreq / 240` (the formula already quoted at `game.c:1094`). For
  hand-authored `.sid`s the sidecar supplies the rate; **M2 includes
  calibrating SO_110's rate against SC_149's 51 poll thresholds** so
  title cards pace with the music (the thresholds encode absolute
  timer values — the intro is the acceptance test).

## 7. Sound effects

### 7.1 Host-side pre-rendering (no runtime interpreter)

The SCUMM SFX format is a procedural mini-language with software
envelopes and RNG (§3). Reimplementing it in 6502 would be a second
player. Instead:

- `tools/audio/parse_adlib_sfx.py` (new): parse the `$01`-type payloads into
  an `adlib_sfx` IR (channels → instrument + note specs + loop).
- `tools/audio/render_sfx_stream.py` (new): execute ScummVM's
  `parseSlot`/`updateSlot`/`processNoteEnvelope` semantics in Python at
  the correct timer rate, producing per-frame frequency/level curves;
  map the most salient channel (SFX are 1-3 channels; pick 1, optionally
  2 later) onto a SID voice-relative mini-stream (§5.3) using the
  archetype patch mapping from `map_adlib_to_sid.py`.
- Corpus is 33 effects / 1,810 B source; pre-rendered streams are short
  (most < 2 s ≈ < 100 frames) — expect **5-15 KB total**, cart-trivial.
- Ear-validation path: render each mini-stream to WAV via the host
  harness (§8.1) and A/B against ScummVM's playback. Some effects will
  need hand-tweaked patches; 33 is a curatable number.

### 7.2 What plays SFX

The same driver tick: after the music frame, if an SFX is active,
advance its mini-stream and apply its writes to the stolen voice's
register base. One active SFX at a time (the corpus and MI1's usage
don't justify more; the slot count is a constant, revisit if a scene
demands two).

### 7.3 Voice arbitration (the "temporary drop" requirement)

- Track headers name a **preferred steal voice** (default V3 — the
  downmix already routes "everything else" there; V1 bass and V2 lead
  are the musical identity). Hand-authored tracks state theirs in the
  sidecar.
- `SND_START(sfx)`: if no SFX active → steal the preferred voice:
  set a `voice_diverted` flag; write gate-off for that voice; SFX owns
  registers base..base+6. If an SFX is already active → new one plays
  iff its priority ≥ current (SCUMM resource priority byte), else
  dropped.
- **While diverted, music writes to that voice's registers go to the
  shadow only** (one compare in the write path — the reg_index/7 voice
  id against `voice_diverted`). The music stream keeps advancing at
  full rate; nothing desyncs.
- **Handback** (SFX end marker, `SND_STOP`, or preemption): replay the
  7 shadow bytes for that voice to the chip. The voice rejoins the
  music mid-phrase with correct freq/wave/ADSR; at worst one note's
  attack is lost — the rare-SFX-over-music case sounds right.
- Music started while an SFX is active: the new track's steal voice
  applies immediately (SFX keeps the voice until it ends).

### 7.4 Global-register ownership

Music owns filter ($D415-$D417) and master volume ($D418). SFX streams
may not contain reg_index 21-24 (the converter rejects them). This
sidesteps all filter-fighting; if an effect needs filter it gets a
non-filtered patch approximation.

## 8. Host tooling and test harness

### 8.1 `tools/audio/sid2stream.py` (new — the ingestion keystone)

- Input: PSID v2 file (+ JSON sidecar: loop frame, timer rate or
  "derive from AdLib SO_xxx", steal voice, max frames).
- Emulate the 6502 (vendor a small pure-Python core or use `py65`):
  load, call `init(A=song)`, then `play` once per frame; trap all
  stores to $D400-$D418; emit one Format-A frame record per play call.
- Validations built in: reject multi-speed tunes (play re-arms CIA/
  raster for >1×/frame), reject writes outside $D400-$D418 during play
  (KERNAL/IO side effects won't exist on the cart), warn on filter use
  in tracks marked for V3-steal if the filter routes V3.
- Loop handling: an explicit loop frame in the sidecar (preferred);
  fallback: detect stream periodicity and propose one.
- Output: `.sidstream` binary + stats (bytes, bytes/min, writes/frame
  histogram, per-voice activity) — the stats gate the size decisions in
  §9.

### 8.2 Round-trip audio check (before any C64 work)

Assemble a **host test player**: a minimal PSID whose play routine is
*the same stream-advance core the cart driver will use* (ca65, shared
`.s` include), with the stream embedded. Render via
`sidplayfp -w out.wav` and listen / diff against the source `.sid`
rendered the same way. This one harness (a) validates `sid2stream.py`,
(b) unit-tests the exact 6502 inner loop that ships, and (c) replaces
the undebugged `generate_sid_tune.py` output path — the
frequency-table bug becomes moot for hand-authored tunes (pitch comes
from the captured register writes, not from our note table).

### 8.3 On-target testing (VICE)

Canonical launch per CONTRIBUTING.md. Additions for audio work:

- VICE sound output works headless via `-sounddev wav -soundarg
  /tmp/.../out.wav` for automated capture; A/B the first N seconds
  against the host render (register-level determinism makes this a
  near-bit-exact comparison tool, not just an ear test).
- Dev-only debug hook (precedent: save menu's $28/$29 hooks): a
  keyboard-triggered `SND_START` of an arbitrary id for exercising
  the mailbox and SFX arbitration without walking to the room.
- Soak: leave the intro looping ≥ 30 min under the IRQ, then play
  through room transitions, save/load, and pause — watching for the
  classic corruptions (shadow desync ⇒ wrong bank after IRQ ⇒ wild PC).

## 9. Space budget and reconciliation

RAM (funded — 950 B MAIN slack, budget 0.5 KB):

| Item | Est. |
|---|---|
| IRQ stub + $FFFE vectors + shadow-discipline stores | 120–180 B (LOWCODE) |
| Driver state block + SID shadow + mailbox ring | 90–120 B (LOWCODE) |
| VM handler glue (in VM ROM bank — free cart, not MAIN) | 0 B MAIN |
| `music_timer_tick` replacement body | ±0 (replaces ~50 B fake) |
| **Total MAIN** | **~250–350 B** ✓ under budget |

Cart (the contended resource — 77.6 KB pool then, animation catalog
wants the same pool):

| Item | Est. |
|---|---|
| Driver module (code + sound table) | ~2–3 KB (bank 3 ROML) |
| SFX mini-streams (33) | ~5–15 KB |
| SO_110 + SO_101 streams (M1/M2 showcase) | ~15–35 KB (**measure at M1**) |
| Full 17-track soundtrack | unknown until measured; raw AdLib is 84 KB, Format A may exceed it for dense tunes |

Levers, in order, if the measured full soundtrack blows the pool:
1. **Decimation** — trim/early-loop the 2-3 biggest tracks (SO_110
   alone is a quarter of the corpus).
2. **Format B** for pipeline-generated tracks (hand-authored showcase
   tracks stay Format A).
3. Wide-room/bundle zx0 compression (the known big lever, benefits the
   animation catalog too).
4. Two-cart edition (moots the whole contention; the cart-1 seam is
   already sized "for EGA costume frames + SID audio").

Decision gate: at M2 exit, with real numbers for 2 tracks + all SFX,
project the full-soundtrack size and pick levers *before* converting
the remaining 15 tracks.

## 10. Bytecode / VM / converter work items

### 10.1 Opcode allocation

Free exact bytes in the SCUMM64 space: `$08, $2F, $35, $3C, $3D, $3F,
$53, $54, $56`. But beware the dispatcher's masked matching: the
existing startSound branch matches `(op & $1F) == $1C` — a naive
`$3C` stopSound would be swallowed by it (the same class of bug as the
$7C/$7D exclusion). Therefore:

**One sound-command opcode, `$1C`, fixed 4 bytes** (subsumes the
existing reservation; simplifies the dispatcher branch to an exact
match):

```
$1C  subop  id_lo  id_hi
     subop: bits 0-2 = command (0=startSound, 1=stopSound,
            2=stopAllSounds), bit 7 = id operand is a var index
            (id_lo/hi = var number) rather than an immediate
```

**One sound-query opcode** from the free list (proposal: `$3D`,
verified against variant masking with `tools/checks/check_opcode_map.py`
before committing), fixed size:

```
$3D  flags  id_lo  id_hi  result_var
     flags bit7 = id is var index; result encoding identical to the
     other result-var opcodes (match GETOWN's encoding)
```

Both entries go into `OPCODE_SIZES` **in the same commit as the VM
handlers** (`$1C` changes from 2 → 4!) — this is the Critical Converter
Invariant; a desynced size silently corrupts every later message index.
Also update `tools/convert/disasm_mi64.py` so the disassembler tracks the new
formats, and re-run the full script regen (a full regen can also carry
other, unrelated converter changes into rooms: commit those separately).

### 10.2 Converter changes (`tools/convert/scumm2mi64/`)

- Remove `start_sound`, `stop_sound`, `stop_music` from the skip lists
  (`ls.py:3702`, `oc.py:1509`); emit `$1C` records. `sound_kludge`
  stays dropped. `Resource.loadSound` stays dropped (data is always in
  ROM).
- Replace the `is_sound_running` constant-0 stubs (`ls.py:3525`,
  `oc.py:1482`) with `$3D` emission.
- Emit the **sound table** (§5.4) from the packed sound data — the
  packer assigns banks/addresses, the converter writes the table into
  the driver bank.
- Var-form ids (`startSound(Var[87])` etc.) ride the subop bit-7 path;
  the VM resolves the var at execute time (the ids in Var[75]/Var[87]
  are set by the scripts themselves — no converter-side resolution).

### 10.3 VM handlers (`src/vm/`)

- `$1C`: decode subop, resolve var-form id, push (cmd, id) into the
  mailbox ring; for startSound with a music-typed id (one table lookup,
  or unconditionally per ScummVM — it resets for any sound when
  VAR_MUSIC_TIMER != 0xFF) write Var[14] = 0. Drop the old
  param-skip stub and its $7C/$7D exclusion dance (exact match now).
- `$3D`: resolve id, read driver state block (always-visible — no bank
  switch, callable mid-VM-tick), store SCUMM-style result (nonzero if
  running) to the result var.
- Mailbox-full policy: overwrite-oldest is wrong for stop-after-start;
  spin is forbidden (VM runs under SEI in the ROM-call env — the IRQ
  can't drain it). 4 entries hold three commands per tick; a diagnostic
  byte (SND_DIAG) counts overflows.  As built: stopSound(id)
  with a START(id) still queued rewrites that entry into the stop in
  place (ScummVM's Sound::stopSound clears _soundQue likewise) — MI1's
  pot handler starts the plop (31) and SC_105, nested in the same tick,
  does stop 66 / stop 31 / start 28: four pushes, the explosion dropped.

### 10.4 Behavioral re-activations to verify (not code, test items)

- **Room-music guards become live**: EN scripts re-run on every room
  entry; `isSoundRunning` truthfulness is what prevents the bar music
  restarting on each re-entry. startSound emission and truthful
  isSoundRunning MUST land in the same milestone (M2) — shipping one
  without the other regresses (restart-on-entry, or guards that
  never start music).
- **Busy-wait loops** (SC_057/104/105/128/149) now gate on real
  duration. One-shot tracks must genuinely END (the `$FF` marker →
  running flag cleared) or those scripts hang. Looping tracks report
  running-forever — correct, the scripts that wait on them
  (SC_149 end) also `stopSound` from a path driven by VAR_MUSIC_TIMER
  pacing, so the timer rate calibration (§6.6) is what unblocks them.
- **Intro pacing**: the 51 SC_149 thresholds were authored against the
  AdLib timer. With the real rate the cards must land on the music and
  the endCutscene must fire. This is M2's headline acceptance test.

## 11. Risk register

| Risk | Exposure | Mitigation |
|---|---|---|
| Bank-shadow desync (a $DE00/$DE02 writer missed) | wild PC / corrupted ROM reads, intermittent — the nastiest class | dedicated M1 commit + writer audit checklist; soak test with assert-IRQ before the real player lands; shadow-before-hardware store order |
| IRQ during KERNAL-out window ($01=$35 installers) | crash via RAM $FFFE garbage | RAM vectors at $FFFA/$FFFE installed at boot (§6.2); audit that installer paths are SEI-wrapped anyway |
| Lost ticks in >20 ms SEI windows ($D019 latch holds only one) | tempo hiccup / drift during heavy frames | steady-state frames are <20 ms by construction (51.3 fps measured); room loads run IRQ-enabled; accept rare single-frame slip — no catch-up logic (KISS), revisit only if audible |
| Format A too big for 17 tracks | cart contention with animation catalog | measurement gate at M2 exit; levers ranked in §9 |
| Intro timer-rate mismatch vs SC_149 thresholds | cards drift off the music, or end-wait hangs | calibrate against the thresholds (max threshold ≈ track end) at M2; the sidecar rate is per-track tunable |
| `isSoundRunning` truthfulness re-activates dormant script paths beyond the five known loops | subtle scene stalls | corpus grep already enumerates all 24 sites; playtest each affected room at M2/M3 (SC_057, SC_098, SC_104, SC_105, SC_117, SC_127, SC_128, SC_134, SC_140, SC_145, SC_149, rooms 28/79/81/82) |
| Two IRQ-touched state writers (VM mailbox write vs IRQ pump) | torn 3-byte commands | ring buffer with single-writer head / single-reader tail (index bytes, no SEI needed); id bytes written before the head bump |
| Player audible quality (patches, downmix) disappoints on real SID | rework of data, not architecture | hand-authored `.sid`s are the quality path for showcase tracks; pipeline tunes iterate via the §8.2 WAV loop with zero C64 involvement |
| OPCODE_SIZES desync ($1C 2→4) | silent corpus-wide message corruption | same-commit rule (§10.1) + full regen + the existing A/B probe tooling |

## 12. Milestones

Each milestone is a separate commit series; risky integrations are
isolated from the strict improvements so they can be reverted alone. Every milestone ends with build green
64/64, `check_mem_collisions.py` clean, and a VICE smoke test.

**M0 — Host ingestion + round-trip audio (no C64 changes)**
`sid2stream.py` + the shared-core host test player (§8.1-8.2).
Exit: hand-authored SO_110/SO_101 `.sid`s (or, until delivered, the
pipeline-generated ones) convert to `.sidstream`, render to WAV via
sidplayfp, and the sound is approved by ear. Stream sizes reported.

**M1 — Engine skeleton: IRQ + shadows + one hardcoded track**
(a) bank-shadow discipline commit + soak (§6.3); (b) RAM vectors +
raster IRQ + LOWCODE stub; (c) driver module in bank 3 playing one
build-time-embedded track from boot. No bytecode changes; the track id
is a dev-build test hook, not engine knowledge.
Exit: music plays from boot in VICE, survives 30-min soak, room
transitions, F5 menu, save/load disk I/O; MAIN cost measured ≤ 0.5 KB.

**M2 — Bytecode integration: the game starts its own music**
Opcodes ($1C rework + $3D), converter emission, sound table,
VAR_MUSIC_TIMER real (fake tick deleted), timer-rate calibration.
Exit: cold boot → intro plays SO_110 with cards paced to the music and
a clean endCutscene; walking into the Scumm Bar starts SO_101 exactly
once (guard works); leaving/re-entering doesn't restart it; stopSound
sites verified. Full-soundtrack size projection → §9 decision gate.

**M3 — Sound effects**
SFX parse + pre-render tools, mini-stream packing, voice
steal/handback + priority arbitration.
Exit: a scripted SFX plays over running music with V3 dropping and
returning cleanly (audible + register-dump verified); SFX-only rooms
work; priority preemption exercised via the debug hook.

**M4 — Polish + rollout**
Pause-menu policy wiring, save/load interaction check (load → room
re-entry EN restarts music via the guard — verify), remaining tracks
converted per the M2 size decision, per-room playtest of all 24
isSoundRunning sites, docs updated (architecture.md memory map, this
plan marked as-built).
Exit: a play-through of Part 1 with sound; budget doc reconciled.

## 13. Open questions (at design time)

1. **Pause-menu music**: keep playing (default) or pause on entry?
2. **Hand-authored `.sid` constraints** (§8.1): single-speed PAL
   vsync confirmed? Can the sidecar loop-frame + preferred steal voice
   come with each delivery?
3. **SFX curation**: all 33 effects, or curate the set (some are
   near-duplicates)? Affects M3 scope only, not architecture.
4. **Filter policy**: is filter use in music acceptable knowing V3-steal
   momentarily removes a filtered voice (§7.4), or should showcase
   tracks avoid routing the steal voice through the filter?

## 14. As-built notes

Deviations and discoveries from implementation — the sections above stay
as the design record; this is what actually shipped.

**M0.** Format A gained one control byte: `$80` =
BANK_ADVANCE (packer-inserted, consumed by the cart fetch, invisible to
the core — records never split across a bank edge). sid2stream collapses
same-frame rewrites of level-sensitive registers to their final value
(control regs keep every gate transition) and spills >24-write frames
into the next frame (≤20 ms smear, counted in stats) — SO_110 had 63
such frames from same-tick preempt chains. Loop jumps inject an
end→loop-state register delta at the loop record so they are correct by
construction. Round-trip = register-exact for both pipeline tunes;
stream sizes: SO_110 14,280 B / 93.5 s, SO_101 3,817 B / 23 s loop.
The first player.s never actually loops (its END marker sleeps
~21 min first) — the stream player loops correctly instead.

**M1a.** The shadows live in EasyFlash cart RAM
$DF00/$DF01, not low RAM — always visible, immune to every sweep,
identically addressable from all link images (census in romcall.h; rules
in rom/efshadow.inc; checker tools/checks/check_bank_shadow.py). The full
writer audit found the plan's premise about rom_copier backwards: ALL
$0300-blob CLIs fired while blob bytes covered the KERNAL IRQ vector at
$0314 — those CLIs are now NOPs, and roomload re-enables IRQs only
after restoring vectors, with shadows stamped, around the long zx0
stretch. $0314 is restored from a canonical holder (SND_IRQ_VEC,
$1D1E/$1D1F) so the handler survives room loads. SEI-covered blocks
that end cart-off are exempt from shadowing (rule 3) — only the
trampoline needed instrumentation (entry stamps + JMP ef_romcall_exit).
Fullscreen loads and the $0340 copier stay SEI'd: music holds sustained
notes for those ~4-15 frames (hiccup on fullscreen room entry only; the
intro loads BEFORE its music starts, so the showcase is unaffected).

**M1b/c.** Two hard-won corrections to §6.2:

1. *$01 discipline*: cart ROML at $8000 needs LORAM=1 AND HIRAM=1; the
   main loop runs $01=$35 ($36 pre-highram-reclaim), so the IRQ body must force $01=$37 around the
   driver call and restore it (first boot crashed into a BRK → KERNAL
   RESTOR silently unhooked the vectors — the failure left the game
   running, music dead).
2. *IRQ delivery is only ~41 Hz under gameplay*: SEI'd ROM-call
   stretches routinely span >1 frame and the VIC latch holds ONE
   pending IRQ, so ~18% of frames deliver no tick (measured in the
   bar).  See the tempo post-mortem below for what was tried and what
   ships.

Driver state layout is snd/snd_state.inc (fixed EF-RAM equates, three
link images share it). The driver reaches its RAM fetch helper via
`jmp (SND_FETCH_VEC)` — cross-image calls have no link-time addresses.
Bank 3 ROML is withdrawn from the objimg free pool (§9 contention now
real: −7,936 B vs the anim budget); driver+SO_101 use $8100-$9FFx.
M1 auto-plays the embedded bar track from boot via a marked TEMPORARY
dev hook in main() — M2 deletes it.

### M1 tempo post-mortem — READ BEFORE TOUCHING snd_tick

Two tempo models were built and compared by ear:

- *Tick-per-IRQ* (naive): every IRQ delivery advances one stream frame.
  Under gameplay SEI pressure that is ~41 Hz → the tune plays uniformly
  ~18% slow.  Verdict: slow, but musically coherent.
- *CIA frame-clock catch-up* (burst ≤4 frames per IRQ to hold a 50 Hz
  average): verdict — WORSE.  "Most of the notes aren't even
  played/perceived", tempo audibly "slows down and accelerates."

Why the catch-up fails musically: a burst replays several frames'
register writes back-to-back MICROSECONDS apart.  Inter-onset intervals
are destroyed — a gate-off and the following gate-on collapse together,
the envelope never opens, and any note shorter than the burst window
vanishes.  Average tempo is the wrong invariant; **what the ear needs
is real time between successive frames' writes** (≥ ~1 raster frame).
Rule for all future work: NEVER apply more than one stream frame's
writes per real frame of time.

**What ships now** (snd_rom.s snd_tick): at most ONE stream frame per
IRQ delivery; any backlog is DISCARDED (resync), never replayed.  The
CIA1 TA/TB frame clock (armed in snd_irq_install; TA = 19656 cycles =
one PAL frame, TB cascaded off TA, CIA IRQs stay masked) remains as
(a) a guard so delivery >50 Hz can never over-advance (elapsed==0 →
skip), and (b) a live lag diagnostic: (snd_frame_last − $DC06) & $FF.

**The actual fix is raising DELIVERY to ≥50 Hz, not catching up.**
Ranked next steps (called "M2-pre"):

1. *Multi-point delivery* (small, do first):
   - Arm a SECOND raster line: the handler alternates $D012 between two
     compares (e.g. 120 and 276) → two IRQ opportunities per frame.
     The elapsed==0 guard makes surplus deliveries free.  A SEI stretch
     now has to span BOTH crossings to cost a delivery.
   - And/or a main-loop pump: call SND_TICK once per game-loop
     iteration through a $01=$37 + bank-3 + shadows-safe bracket (clone
     _snd_dev_start_embedded's SEI'd wrapper in snd/snd_irq.s) at the
     wait_raster point.  Gameplay then doesn't depend on the IRQ at
     all; the IRQ covers room loads / disk I/O — its original purpose.
   Verify with the lag diagnostic: should hover 0-1 in gameplay and,
   after a room load, drain by ≤1 per frame.  Then re-listen.
2. *Skip-with-state-fastforward* (only if discarded load-gaps become
   audible): when discarding a backlog, walk the skipped records
   updating the 25-byte SHADOW only, then flush shadow→chip once (the
   same collapse semantics sid2stream's dedup uses).  Fixes the
   "discarded gate-off leaves a note ringing" edge without replaying
   onsets.
3. *Shrink the SEI windows* (big, last resort): make the $0200
   trampoline CLI after stamping shadows — requires shadowing every
   mid-ROM-call bank flip that rule 3 currently exempts ($1A00
   bank17↔18 stub, mask loader stub $18AE, scroll column helpers,
   get_room_message @banksel, sprite_rom helpers, …) while keeping
   every $0300-blob window SEI'd.  Full re-audit of
   tools/checks/check_bank_shadow.py's "sei-covered" inventory required.

**Scope note on conversion quality**: BOTH builds were judged "a long
shot from a proper conversion".  M0's round-trip proves the cart
stream is register-exact against the source .sid — so beyond the
delivery-rate issue above, remaining quality complaints live in the
pipeline DOWNMIX (the .sid authoring), not in the driver.
Discriminator for any future "sounds wrong" report: render the same
.sid with sidplayfp (WAVs in tools/audio/sid/build/roundtrip/) and compare by
ear.  If the sidplayfp render sounds equally wrong, the fix belongs in
the downmix / hand-authored .sids (§8.1) — don't touch the engine.

Open at M1 exit: a real-hardware test and a tempo listen on the
shipped tick-per-delivery build.  CIA caveat for M4: anything that
reprograms CIA1 TA/TB (real-HW IEC timing?) warps the frame clock
briefly; the delta math self-heals.

### M2-pre as-built — delivery raised, three pump points

All three items of the ranked list above landed (multi-point delivery in
full; SEI-shrink not needed):

1. **Dual raster line** — snd_irq_body alternates the compare between
   line 120 and line 276 (bit 8 via $D011; per-fire re-arm, self-healing
   against `switch_to_bitmap`'s bit-8 clobber).  State: `snd_line_next`
   ($DF65).
2. **Main-loop pump** — `snd_main_pump` (snd_irq.s, LOWCODE), called at
   the top of the game loop after wait_raster.  SEI-bracketed rule-4-style
   flip that exits by restoring the EF shadows; caller contract is
   live-mapping == shadows.
3. **VM-tick pump** — the decisive one.  vm_cache_opcode (vm_fetch.s,
   VM cart image) counts down `SND_PUMP_CTR` and pumps every
   `SND_PUMP_PERIOD` (8) opcodes through `SND_PUMP_VEC` ($DF67, poked by
   snd_irq_install — SND_FETCH_VEC precedent).  Valid because opcode
   fetch runs at trampoline level where the $0200 template has stamped
   the shadows; never pump from inner rule-3 bank flips.

**Diagnostics**: `SND_SKIP_COUNT` ($DF66) counts musical frames DISCARDED
by the resync — the true tempo-slip metric.  Tempo = (50 − skips/s)/50.

**Measured (bar, post_trials state, idle)** — the key discovery is that
M1's "41 Hz delivery" overstated tempo: deliveries double-up inside one
frame-clock window after long SEI stretches, so delivery count ≠ advance
count.  Instrumented apples-to-apples:

| Build | deliveries/s | skips/s | true advance |
|---|---|---|---|
| M1 scheme (single line, no pumps) | 37 | 24 | **26/s (48% slow)** |
| + dual line + main-loop pump | 67 | 19 | 31/s |
| + VM-tick pump (ships) | 102 | **9** | **41/s (18% slow)**, lag pinned 0 |

The residual ~9 skips/s all sample inside bank 17 (VM image): single
long opcodes (findObject-class) that an opcode-granularity pump cannot
split.  Next lever if it is still audible: pump inside the heavy
VM helpers themselves, or the perf work (the 10 fps main loop is the
same root cause).  Room loads still skip (SEI'd by design) — resync
discards, music resumes on-beat after the load.

### Hand-authored dev track + stream JUMP record

The M1 embedded track became a hand-authored PSID ("The
Secret of Monkey Island", Pedro / La Vaca Blasa 2022; 9 subsongs,
vsync PAL) — subsong 4 = Scumm Bar, loop period detected by frame-dump
periodicity: 1088 frames = 21.76 s, loop-to-start.  §8.2 round-trip:
register-exact PASS (4,729 writes); A/B WAVs in
tools/audio/sid/build/roundtrip/.  This removed the pipeline downmix from
the listening path — remaining quality complaints were the tune itself.
(It was a test placeholder: with Format B the bar track went back to the
pipeline, `plan_format_b.md`.)

The 10,566 B stream outgrows bank 3 ROML (7,936 B minus 306 B driver),
which forced the first real multi-region stream support:

- **Format A change**: `$80` is now an explicit 3-byte JUMP record
  — `$80 target_bank target_page` → continue at target_bank:$page00.
  Supersedes the never-shipped auto-increment BANK_ADVANCE (§5.1);
  M2's stream packer can use it to chain streams through scattered
  pool tails instead of needing contiguous bank runs.  Flat host
  streams never contain it (sid2stream doesn't emit it).
- gen_snd_track.py splits an oversized track at a record boundary:
  part 1 (7,396 B) rides bank 3 behind the driver and ends with a
  jump; part 2 (3,173 B) lands at bank 43 $A000 (was wholly free);
  build_crt.py places it from snd_track2.json and withdraws the range
  from the objimg pool BEFORE the $FF safety net.  Loop target must
  stay in part 1 (dev_start links it; gen_snd_track asserts).
- Verified on target: 418 s continuous audio capture, ~19 loop
  passes crossing the jump seam and looping back, zero silent
  windows, skips ~0/s at the intro.  Measurement gotcha for the
  record: rapid `nc` monitor probes return stale buffered responses
  and reads past a growing WAV's EOF read as silence — both produced
  convincing phantom bugs; trust only paced
  single-connection probes (measure.py pattern) and completed WAVs.

### M2 as-built

Deviations from §10 and what the acceptance run showed:

- **Opcode bytes**: SOUND_CMD is `$1C` as planned, but the query is
  **`$3F`**, not $3D — $3D turned out to be OP_FINDINV (a live VM
  handler the converter doesn't emit yet) and $3E is WALKTO|$20 (an
  emitted variant encoding the free-byte survey missed).  Lesson for
  future allocations: a byte is free only if it clears the OP_ defines
  AND the OPCODE_SIZES variant keys AND the masked dispatch bases —
  check_opcode_map is the arbiter (now 125 exact / 6 masked).
- **Both fixed opcodes are 4 bytes** with bit 7 of the first param byte
  selecting the var-form (id_lo = converter-remapped global index).
  There is no $9C; the converter stages locals through a scratch global.
- **Handler split**: Bank 17 was byte-for-byte full (C handlers
  overflowed by 459 B; even thin ones by 11 B) and Bank 18 nearly so
  (C bodies overflowed 143 B).  Final shape: vm_rom.c fetches the 3
  operand bytes into comm $03B4-$03B6 and trampolines via $1A00
  (FUNC $5A/$5B); the bodies are asm in vm/conv_sound.s and resolve
  var-form ids themselves ($CC20 + 2*idx fixed-RAM read).  NOTE:
  $0380-$03BF doubles as the ego-sprite frame temp (and text buffers
  bleed there) — comm bytes in this range are safe ONLY under the
  established single-opcode lifetime, and store-watchpoints on them
  are useless (they fire every animated frame).
- **Sound table**: generated data assembled INTO the driver
  (snd/snd_table.inc from tools/audio/gen_snd_tracks.py + the manifest
  data/sid/tracks.json): 128-byte id→slot+1 index + 9 B/slot header
  (flags incl. loop + steal-voice bits, stream bank/addr, absolute
  loop bank/addr — the "loop must stay in part 1" restriction is
  gone — and the 8.8 timer rate).  Streams pack into manifest regions
  chained by JUMP records; sndrom.cfg caps the driver at $87FF so
  code can never silently overlap stream data.
- **Command ring** ($DFF0, head $DFFC writer-owned / tail $DFFD
  reader-owned, 4×3 B): pumped at the top of every snd_tick.  The
  query counts pending STARTs in the ring as "running" so
  startSound(X); while (isSoundRunning(X)) can't race the pump.
  snd_irq_install clears ids/run flags/timer acc — EF RAM powers up
  as garbage (a cold boot read snd_sfx_run=$FF).
- **VAR_MUSIC_TIMER**: absolute copy of the accumulator integer bits
  ($DF14/15) every frame, ScummVM-style; scripts' Var[14]=0 writes are
  overwritten by design — the observable reset is startSound (VM
  handler zeroes Var[14], driver zeroes the accumulator).
- **Acceptance (clean cold boot, VICE)**: intro starts SO_110 through
  the mailbox on its own; timer end value 274 vs 275 predicted from
  rate × track length (§6.6 calibration holds); one-shot end clears
  the running flag, SC_149's end-wait completes and the game reaches
  the lookout.  First bar entry posts exactly one START 101; the
  track loops across its bank5→bank6 jump seam; re-entry takes the
  source's bit-453 path and leaves the music running (the original's
  own idiom — the guard only exists on the first-visit path).
  Room 33's stopSound sites post STOPs that correctly don't affect
  other music.  532 s SID-register capture across the full run.
- **Testing gotchas** (repeat offenders): teleporting via $CF60 twice
  in quick succession (second poke while a change may be in flight)
  hard-hung the game once — give room changes generous settling time;
  and never teleport while $CFA5 ≠ 0 (the lookout intro scene runs
  ~7 min after boot — a mid-scene teleport produced a phantom
  "guard doesn't fire" bug that cost real debugging time).

**§9 decision-gate numbers (M2 exit)**: shipped 2 tracks = 24,852 B
placed; pool leftover 52,282 B.  Format-A/raw ratio measured on SO_110
= 0.66; remaining 15 tracks ≈ 58 KB raw → **projected ≈ 38 KB Format A,
plus 5-15 KB M3 SFX ⇒ ≈ 43-53 KB future ask vs 51 KB pool.**  It fits
without Format B only if the animation catalog concedes the pool —
the §9 levers (decimate the big tracks, Format B for pipeline tunes,
wide-room zx0) were to be chosen before converting the remaining 15.
(Cart 1 was to ship only ~11 of the 17 tracks — recompute when the list
is picked.  Format B, `plan_format_b.md`, settled it.)

### M3 as-built — sound effects

Cheaper than budgeted: **34 unique SFX payloads** (70 SO ids dedup to 34
by content; 20 payloads are shared) render to **5,768 B of mini-streams**
vs the 5-15 KB §9 estimate.  Driver code + table cost ~500 B of the
bank-3 module (1,251 B total, cap $87FF untouched).

**Host tools.**  `tools/audio/parse_adlib_sfx.py` (grammar per startSfx —
survey mode prints the dedup table) and `tools/audio/render_sfx_stream.py`:
executes Player_AD's parseSlot/updateSlot/processNote/processNoteEnvelope
+ getRnd byte-for-byte at the original rates (472 Hz callback, SFX
update = /4 = 118 Hz; C-truncation division, uint8 wraps and the
mid-update `currentOffset += 11` continue quirks all mirrored), samples
OPL state at 50 Hz, and maps the most salient channel (Σ gate·loudness;
override hook `data/sid/sfx_overrides.json`) to a SID voice:

- pitch — fnum/block **× carrier MULT** → Hz → SID freq, per frame;
- gate — OPL B0 bit5; off→on inside a frame emits an off,on pair
  (SID envelope retrigger; the M1 "never burst" rule is per-frame
  onsets, a deliberate same-frame gate pair is fine);
- level — SID has no per-voice volume: the software carrier-TL curve
  drives the SUSTAIN nibble (tracks decays while gated; percussive
  patches carrier-SL=15 force S=0 + mapped decay);
- timbre — waveform via map_adlib_to_sid.pick_waveform + a noise
  heuristic (loud modulator TL≤8 + feedback≥6); ADSR rate nibbles
  **inverted** (AdLib higher=faster, SID higher=slower —
  map_adlib_to_sid.map_adsr copies them straight, a dormant polarity
  bug in that analysis tool; not reused).

The corpus only ever modulates freq_A0, carrier_TL and 'none', so
nothing else is mapped.  One-shots are rendered to their real END
(60 s retry cap) because busy-wait scripts poll isSoundRunning on
them; 5 payloads genuinely never end (drones with loop_note/$80 —
same in the original engine, scripts stop them explicitly) and become
LOOP minis cut at 200 frames.  Ear-path: 34 preview WAVs + the VICE
demo in `tools/audio/sid/build/` (mini at base 0 = voice-1 stream + volume
record → the §8.2 host player unchanged).

**Format/§5.3 deviations.**  Mini-stream frame 0 always writes ALL
SEVEN voice registers — the stolen voice holds live music values, and
it makes loop-to-start seam-free by construction.  No 4-byte stream
header: flags/priority live in the sound table only.  Minis pack
contiguously (never JUMP-split; largest is 927 B).  New region: bank 7
ROMH tail $A100 (bank 6 alone was 466 B short); regions retain 7.5 KB.

**Sound table.**  `snd_table_idx` value partition: 1..16 = music
slot+1 (slot*9 math unchanged), ≥32 (`SND_SFX_IDX_BASE`) = SFX slot+32
— `snd_sfx_hdrs` is 5 B/slot (prio, bank, addr_lo/hi, flags bit0=loop).
MAX_SFX_SLOTS = 48 (snd_sfx_start's slot*5 stays 8-bit).

**Driver.**  The RAM fetch helper now works on a GENERIC cursor
(`snd_str_ptr/bank`, $DF6D) so one helper serves both streams;
`snd_music_frame` copies the music cursor in/out around the M0-verified
core (core file untouched; zero LOWCODE growth).  SFX runtime state at
$DF70-$DF79.  snd_sfx_advance applies records CHIP-DIRECT at
`divert_base+reg` — the shadow stays music's, so handback = replay 7
shadow bytes.  snd_start_id finally consumes the steal-voice flag bits
(→ `snd_steal_base`, default V3); the music-start register clear now
goes THROUGH snd_sid_write so an in-flight SFX isn't clobbered, and the
diversion moves to the new track's preferred voice immediately (§7.3).
Priority per ScummVM allocateSfxSlot: new ≥ current preempts, else
dropped.  No music running → SFX start writes the $D418 volume floor
($0F) via the shadow.  snd_irq_install now zeroes the SID shadow
(EF-RAM powers up as garbage and handback REPLAYS the shadow) and
`snd_main_pump`'s cheap-out is `music_run | sfx_run`.  No VM or
converter changes — $1C/$3F already carry SFX ids; conv_sound.s
already reads snd_sfx_*.

**Verified (VICE, fresh cold boot).**  15/15 monitor-driven battery
(mailbox poked at $DFF0 — this IS the §8.3 debug hook, zero code):
steal + natural end + handback, priority drop AND preempt, loop drone
runs >7 s then stopSound handback, stopAllSounds kills both, no-music
volume floor, SND_DIAG 0 throughout, and the bar track (started via
mailbox, exercising the refactored music path incl. steal-bit parse
and divert-aware clear) still looping across its bank5→6 JUMP seam
after all SFX traffic.  Demo WAV shows SFX peaks ~2× the music bed.
An ear pass in play was the remaining M3 exit item.

**M3 follow-up (ear-pass findings).**  Two in-game
silences traced and fixed:

1. *Village doors silent* — startSound(2)/(3) was amputated at TWO
   conversion layers predating the class-bit system: SC_025/026 shipped
   as hardcoded setState stubs (build_global_scripts.py), AND every
   caller's `startScript(25/26,[door,..])` was inlined as bare SETSTATE
   (opcodes.py GLOBAL_SCRIPT_SETSTATE via oc.py/ls.py).  Both retired;
   SC_025/026 convert normally (classOfIs is real now; VAR_ME=Var[7] is
   maintained by converted SC_002).  Restores creaks, the class-6
   locked check + message, and the second door half.  Ring-verified on
   a clean boot.  Sounds 2/3 flow on doors game-wide.
2. *Room-48 pulley "two-tone beep"* — three stacked causes: (a) SFX
   30/32 rendered as a clean pulse tone (FM-hiss source; fixed via the
   first sfx_overrides.json entry → noise); (b) snd_parts.json didn't
   depend on the minis, so re-renders never reached the cart (Makefile
   fixed); (c) open when this was written: LS_203's pre-ride
   setBoxFlags(10..15, L8) unlock is dropped (the converter dropped a
   setBoxFlags whose flags value comes from a variable) — the cable walk
   no-ops, so stopSound(10) clips the whir instantly.  A
   walkbox-conversion bug, not audio.
   Related single-slot note: Meathook-side SC_044 layers sounds 32+42;
   42 (prio 10) is dropped under 32 (prio 100) per §7.3 — first real
   "scene demands two SFX" instance, should layering be wanted.

**Harness gotchas (new, repeat offenders in waiting).**
1. The VICE text monitor defaults to `bank ram` — reads of $DFxx then
   return C64 RAM under I/O, not EasyFlash RAM.  `bank io` first, or
   every driver-state probe silently reads garbage (cost one full
   phantom-failure test run).
2. A long-lived VICE instance ran a STALE cart image while the file on
   disk was current — kill and relaunch after every rebuild, then
   verify live code identity (read the SND_FETCH_VEC target bytes from
   RAM) before debugging "the new code".
3. Headless WAV capture needs the `-sound` flag in front of
   `-sounddev wav -soundarg <file>` on this VICE build, and the WAV
   header is only finalized on clean exit (parse killed captures raw).

### Audio-less carts must silence the sound table

Carts built with `"audio": false` (cart2, cart2min, cart3) skip stream
placement, but the bank-3 driver is shared and its `snd_table.inc` holds
cart-1 stream addresses. On those carts the addresses point into room
data. While they happened to land on `$FF` space, a startSound read an END
record and stopped. Once a repack moved four SFX into bank 43's tail, which
is room 5 on cart 2, the door creak fetched record length `$76` and copied
237 bytes from `snd_rec_buf` ($DF33) into $E000 high RAM. The cart-2 replay
hung at event 23.

Fix: the driver exports its id table's address at `$8106`, and
`build_crt.py` zeroes the 128-byte table when the cart has no audio, so
every id is ignored and isSoundRunning reports 0. Stream placement also
now asserts that the target bytes are `$FF`, because the gap check trusts
the packer's accounting. One room-placement path (single-bank rooms with
the bundle in ROMH) does not consult the audio claims; on an audio cart
that assert is what would catch it.

### Per-cart track lists

MI1's carts 2 and 3 play music.  Nothing changed in the engine or the
packer's placement; the pieces were:

- `tools/audio/gen_snd_tracks.py --cart <id>` (the Makefile passes `CART_ARG`,
  and `snd_parts.json` already depended on `CART_STAMP`): by default a
  track ships on every cart whose `game.json` `rooms[]` holds its home
  room (the LFL that stores the resource).  That is only a default: a
  SCUMM `startSound(id)` names a global resource number and can run in
  any room, and MI1 never writes a music id inline — SC_001 loads
  Var[75..97] with 101..118 (151..168 for the other sound card) and every
  start is `startSound(Var[N])`.  So the fortune teller's theme (115,
  stored in room 29) is started by room 65's entry script and by the
  pass-out cutscene SC_105 (room 14's pot), both cart-2 rooms; the
  credits SC_127 start the circus and hell-cliff themes; the church
  close-up (room 45) starts the hell-cliff theme.  `tools/audio/audit_music_carts.py`
  derives each cart's needs from the scripts (literal ids, Var[N] via
  every literal moved into it, global scripts via their callers' rooms)
  and fails when a cart lacks a track its scripts start — run it after
  changing a cart's room list.  It ignores scratch variables (one that
  also takes small literals: MI1's Var[100] is a random-SFX picker and a
  verb-loop counter whose bound 101 is not the bar theme) and the
  scripts the manifest lists under `audit_ignore_scripts` (MI1's SC_004,
  the developers' debug key handler, has shortcuts into the credits).
  Where the default is wrong the manifest entry names its carts with
  `"carts": [...]` (at the time: 100, 113, 115; 100 is NOT on cart 2 although rooms 70/72 are — nothing starts it in parts 2-3).  A sound id whose
  AdLib resource is byte-identical to a listed track plays that track's
  slot (MI1's part cards: 104 in room 96 == 105/106/107 in rooms
  97/98/95; before this, parts 2-4 started an "absent" id and their cards
  were silent), and those copies' rooms count for cart membership.  A cart with
  `"audio": false` (cart2min) gets an empty table and no SFX; the SFX
  minis ship on every audio cart.  The id → slot table is therefore
  per cart: slot numbers differ between carts, and the parts are placed
  from the top of the regions on each cart.
- The manifest regions were already free on carts 2 and 3:
  `SND_ROMH_CLAIMS` withdraws them from the room pool on every cart, not
  only on audio carts (the cart-2/cart-3 freemaps showed all five
  regions untouched).  So no per-cart regions.
- `game.json`: cart2 and cart3 `"audio": true`; `tracks.json` gained the
  four tracks whose home rooms are only on cart 2 (53, 102, 111, 116;
  automatic downmixes, not curated yet).
- `src/snd/snd_parts.json`, `snd_table.inc` and `parts/*.bin` are now
  build artifacts (`.gitignore`): they are per game and per cart, and a
  tracked copy went stale on every GAME/CART switch (an Indy3 build left
  empty tables in the tree).  A clean checkout regenerates them on the
  first `make`.

Per cart (sizes from the build logs at the time):

| Cart | Tracks (home rooms on the cart) |
|---|---|
| cart1 | 110 101 100 103 104 108 109 112 113 114 115 117 118 |
| cart2 | 110 104 115 53 102 111 116 (105/106 → 104) |
| cart3 | 110 100 103 104 112 113 114 117 118 (107 → 104) |

110 (intro) rides along on carts 2 and 3 because room 10 is on them;
nothing starts it there (the audit reports it as "extra").

## 15. ROM-call IRQ windows

**Symptom (heard in play):** music tempo "slowing and accelerating", worst in the
lookout dialogue — a scene with three animated sprites, text, no scrolling.

**Measurement** (VICE, `watch store $DF66` + CPU history; `watch store
$DF13` for a per-frame delivery timestamp; `break $0200`/`$4241` for
per-ROM-call durations):

- Every dropped frame was attributed to the `CLI; RTS` of `ef_romcall_exit`:
  the `$0200` trampoline enters every ROM call with `SEI`, so a call longer
  than a frame delivers nothing.  §14's tempo model then DISCARDS the missed
  frame (no catch-up), and the next delivery lands early relative to the
  late one — the "stall then rush" heard in play.
- Lookout dialogue, per pass: `VM_FUNC_TICK` 16 ms (pumped internally, fine),
  `MASK_FUNC_SPRITE` 10.8 ms x3, `WALK_FUNC_FIND_BOX` 7.5 ms,
  `BMPTEXT_FUNC_SEGMENT` 13-25 ms.  Per dialogue line: the text save shares
  `$C000` with the mask buffer, so `mask_load_view` reruns —
  `MASK_FUNC_LOAD_DATA` 42 ms + `ROOMLOAD_FUNC_ZX0_RAW` 102 ms — i.e. 6-7
  music frames dropped every ~2.6 s.  Result: 55% of frames >5 ms late.
- Intro (room 10): `SCROLL8_FUNC_LOAD_WIDE_MASK` 60 ms x15, ~30% of frames
  >5 ms late.

**Fix — open the IRQ inside the long, RAM-only ROM functions.**  A ROM
function may run with I=0 when (a) the live mapping equals the EF shadows —
true at trampoline level, the `$0200` template stamps `(bank,$07)` — and
(b) every `$DE00/$DE02` store it can reach is shadow-first (efshadow.inc
rule 1) or php/sei..plp-bracketed, and (c) it has no VIC-timed section and
does not touch ZP `$1C-$1F`.  Windows opened (a `cli` in the dispatcher,
nothing re-asserts SEI because `ef_romcall_exit` CLIs anyway):

| bank | functions | why safe |
|---|---|---|
| 4 actor | IDs 0-14 (actor + mask) | only writer = loader stub, now shadow-first; LOWCODE sprite helpers bracket their own flips |
| 8 scroll | walk/speed 5-11, 17, 18, 20, 21; `LOAD_WIDE_MASK` 14 | no writer in walkbox/speed code; mask helper now shadow-first |
| 18 text | `BMPTEXT_FUNC_*` 0-4; `ROOMLOAD_FUNC_ZX0_RAW` $43 | font → bitmap only; zx0 is RAM→RAM in-bank |

Kept SEI'd: bundle load (`$0340` copier, rule 3), coarse scroll / column
loads (8K-mode column helper; the shift now pumps instead, section 16), `load_view` (has its own
window around zx0 and must close it for the `$0314`-clobbering blobs),
every `CONV_FUNC_*`, the VM (already pumps every 8 opcodes).

Side effects: mask loader stub 67→76 B (`$18AE-$18F9`, still under
`str29_buf` at `$1900`), mask helper 119→125 B (`$0AC2-$0B3E`, one byte
under the `$0B40` copier sweep).  `check_bank_shadow.py` inventory rules
updated; counts unchanged.

To open another window later: confirm the function is in the
`check_bank_shadow.py` inventory with no rule-3 ("sei-covered by the
trampoline") writer, grep it for `$D011/$D012` waits, then add its ID to the
dispatcher's window test.  Measure before/after with the watch recipes above.

## 16. Music pump inside the coarse scroll shift

**Symptom:** music slows while walking in a scrolling room, on Format B and
Format C (iMUSE) alike.

**Cause:** the VSP=0 coarse shift (`gfx/scroll_speed.s`, bank 4 speedcode,
18 rows of 312 B bitmap + 39 + 39 B) costs about 76k cycles, nearly four PAL
frames, and runs under the `$0200` trampoline's SEI.  The raster IRQ cannot
deliver, `snd_tick` discards the backlog (section 14, never burst), and
musical time stops: **exactly 3 frames discarded per column**.  The cursor,
also stepped from the IRQ, froze for the same span.

**Fix:** `jsr pump` (a `jmp (SND_PUMP_VEC)` thunk, the VM's precedent) after
each of rows 0-16, in both directions.  No IRQ window is opened, so a row's
pixels and colours still move as one unit.  The pump contract holds: the
`h_spd_*` hop stamps `EF_BANK_SHADOW = 4`, the mode shadow is the
trampoline's `$07`, `$01 = $37`, I = 1.  Delivery lands within ~4.2k
cycles (~4 ms) of the frame.  Cost: 105 B of bank 4 ROML; an idle pump is
~120 cycles, about 0.5% of a column's walking time.

**Measured** on the woodtick cart (MI2, Format C, street song 101), ego
walking the street end to end at y = 47, warp off, 4 legs per build, emulated
time from the VICE stopwatch, `SND_SKIP_COUNT` read with `bank io` (a `bank
cpu` read can land while I/O is banked out and return RAM):

| build | col/s | discarded frames per leg (56 cols) | music tempo while scrolling |
|---|---|---|---|
| before | 4.49-4.69 | 168 every leg (3.00 / col) | **72-73%** |
| pump every row | 4.49-4.51 | **0** | **100%** |
| pump every 2nd row | 4.50-4.70 | 0 | 100% |

Walk legs land on one of two pass quanta (~11.93 s or ~12.45 s) in every
build, so the col/s spread is quantization, not cost.  Every-other-row also
holds 0 discards at half the calls but ~8.6 ms worst lateness; every row
ships.
