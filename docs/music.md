# Music — AdLib → SID conversion

The goal is automatic conversion of MI1 EGA's AdLib soundtrack to SID tunes that play on the
real C64 hardware — same spirit as the rest of the asset pipeline, but
the output target is one of the most idiosyncratic chips ever shipped.

This doc covers the source format, the conversion tooling, and the
fixes the SID output needed. The cart plays the result through the
Format B player (see "Curation GUI"); the first standalone PSID attempt
and its debugging notes are kept at the end.

## Quick map

```
data/unpacked/<DISK>/LE/LF_<room>/SO_<id>/AD.dmp     ← raw AdLib chunks (90 sounds)
                                                       byte 8 == $80 → music, else SFX

data/ir/sounds/LF_<room>/SO_<id>.json                ← parsed AdLib IR
                                                       (header + 8 instrument patches + event stream)

data/ir/sid_downmix/LF_<room>/SO_<id>__<policy>[__<tag>].json
                                                     ← 3-voice SID timeline (downmix output)

data/midi/sounds/LF_<room>/SO_<id>_typed.mid         ← 8-channel "what the original sounds like" preview
data/midi/sid_downmix/LF_<room>/SO_<id>__<policy>[__<tag>].mid
                                                     ← downmix preview, GM patches mimicking SID waveforms
data/midi/sid_downmix/EXPERIMENTS.md                 ← human-maintained index of policies + per-song variants

data/sid/LF_<room>/SO_<id>__<policy>[__<tag>].sid    ← actual PSID v2 tune (currently NOT usable — see below)

tools/audio/sid/player.s                                   ← 6502 SID player (PSID-compatible)
tools/audio/sid/player.cfg                                 ← ld65 linker layout
tools/audio/sid/build/                                     ← ca65/ld65 intermediate output
```

## Source format

MI1 EGA (and other v3/v4 SCUMM titles) ship music as `SO_<id>`
sub-resources inside each room's LF_NNN container. Each `SO_xxx`
directory in our unpacked tree holds two files:

- `AD.dmp` — AdLib FM (OPL2)
- `WA.dmp` — Sound Blaster digitised sample (we are ignoring these for SID)

### Chunk header (v3/v4)

`AD.dmp` starts with the SCUMM v3/v4 chunk header:

```
[0..3] size  (LE u32, equals the file size)
[4..5] tag   (ASCII "AD")
[6..]  payload
```

ScummVM strips this 6-byte header before passing the payload to
`Player_AD`.

### Music vs SFX

Within the payload, byte index 2 (file offset 8) discriminates:

```
$80  → music track (the format documented below)
$01  → SFX (a different event format we have not parsed yet)
```

20 of the 90 sounds are music; 17 of those are unique by content hash.
SFX accounts for the rest.

### Music payload header (after stripping the 6-byte chunk header)

| Offset | Meaning |
|--------|---------|
| 0..1   | priority, hardware channel (player ignores, irrelevant for our use) |
| 2      | `$80` music flag |
| 3      | tempo divider (`musicTicks` in ScummVM) |
| 4      | loop flag (0 = looping, 1 = one-shot) |
| 5..6   | loop start offset (LE), relative to the event stream start |
| 7..9   | reserved (zero in MI1) |
| 10     | instrument count *N* (≤ 8) |
| 11..10+N | per-instrument channel index (1-based) |
| 16+i*16+3 | start of the 16-byte block for instrument *i* (the player skips +2 within, leaving 14 useful bytes) |
| 0x93   | start of the event stream |

### Instrument patch (14 bytes per instrument, after the player's +2 skip)

**IR byte numbering differs from this table.** The adlib_sound IR's `raw`
field keeps the two bytes the player skips, so in IR terms C0 = `raw[2]`,
modulator = `raw[3..7]`, carrier = `raw[8..12]`, rhythm flag = `raw[13]`.
A rhythm-mode instrument takes its fixed A0/B0 pitch from `raw[0..1]`.

Decoded as direct OPL2 register writes:

| Byte | OPL2 reg | Field |
|------|----------|-------|
| 0    | `$C0+ch` | feedback (bits 1-3) + connection (bit 0) |
| 1    | `$20+op0` | modulator: AM / VIB / EG-type / KSR / MULT |
| 2    | `$40+op0` | modulator: KSL + total level |
| 3    | `$60+op0` | modulator: AR + DR |
| 4    | `$80+op0` | modulator: SL + RR |
| 5    | `$E0+op0` | modulator: waveform (0=sine, 1=halfsine, 2=fullrect, 3=quarter) |
| 6..10 | (same five for op1 = carrier) |
| 11   | (rhythm flag) | non-zero = AdLib percussion mode (BD/SD/TT/CY/HH); zero = melodic |

### Event stream (from offset 0x93 onward)

```
[command + payload][delta]   — repeating, with implicit pre-delay of 40 ticks before event #1
```

Commands:

```
$80..$8F    NOTE_OFF on channel = cmd & $0F, then [note][vel]   (3 bytes)
$90..$9F    NOTE_ON  on channel = cmd & $0F, then [note][vel]   (3 bytes)
$FF nn      META — nn selects the meta event:
              $2F (47): end-of-track, no payload
              $58 (88): debug/time-sig, fixed 5-byte payload
              $51 (81): tempo, [len][len bytes]
              other:    [len][len bytes]
```

Delta encoding (per-event, *after* the command):

```
0          (1 byte)   immediate, no time gap
1..127     (1 byte)   N ticks
$80..$FF   (2 bytes)  custom VLQ: ((b0-$80) << 7) | b1   — max 16383
```

### Critical timing detail

After parsing each VLQ delta, the player applies:

```c
_nextEventTimer >>= (GID_LOOM ? 2 : 1);   // player_ad.cpp:537
if (!_nextEventTimer) _nextEventTimer = 1;
```

So *file deltas are halved* before use (non-Loom). Any consumer that
reads the IR's raw deltas without this shift plays back at half speed.
The first MIDI render of SO_101 played at 0.5× for exactly this reason.

### Pitch

The first pipeline played AdLib note *n* as MIDI note *n*. That is right only for
patches whose carrier multiplier is 2. Player_AD sounds:

```
setupFrequency: f = max(note - 31, 0); block = f / 12; fnum = _noteFrequencies[f % 12]
OPL2:           Hz = fnum * 49716 / 2^(20 - block) * MULT[carrier $20 & $0F]
```

So the true MIDI note is about n + 12*log2(MULT/2), and notes below 31
all sound as 31. Most MI1 tracks had channels one or two octaves off, and
a few 16 to 35 semitones off. `tools/audio/adlib_pitch.py` is the one
implementation. The downmix writes the resulting `sid_note` on every
note_on, and `generate_sid_tune.py`, `formatb.py` and
`render_sid_voice_midi.py` refuse a timeline without it. AdLib's note
table is about 16 cents flat of concert pitch, so rounding to the SID's
equal-tempered table leaves a near-constant offset of at most 30 cents.
An end-to-end check ran every PSID on the emulated 6502: 0 of 7,571
gate-ons off by more than 51 cents, against 339 of 422 for the old bar PSID.

### Envelopes and silent filler channels

Most music notes were barely audible, for two reasons.

- **Envelope polarity.** `map_adlib_to_sid.map_adsr` copied AdLib rate
  nibbles into the SID. AdLib 15 is the fastest rate, SID 15 the slowest
  (8 s attack), so leads and basses got an 8 s attack and plucks 0.5 s.
  `tools/audio/adlib_envelope.py` now fits SID A/D/S/R to the carrier's
  loudness curve: OPL2 rate tables with key-scale rate, SL in 3 dB steps,
  the EG-type bit, against an exact model of the SID envelope counter.
  It fits at the channel's median note and 90th-percentile note length.
  Notes more than 6 dB quieter than the AdLib carrier: SO_101 302/417
  before, 2/417 after; at most 3 per track across all 17.
- **Fillers had no patch.** `pinned-dedicated` filler channels
  (`--vN-fill`) were left out of `voice_assignments.patches`, so the PSID
  played them with waveform 0. The intro's bass and high lead were silent
  (266 of 1,747 notes). The downmix now writes a patch for every channel
  that plays on a voice, and `generate_sid_tune.py` refuses a note_on
  without one.

Still not modelled: carrier total level (per-instrument loudness; the SID
has no per-voice volume), the SID ADSR-delay bug on fast retriggers (no
hard restart), and the SFX renderer's simpler 15-minus-rate inversion.

### Silenced notes: the envelope wrap

"Missing notes" — a note that starts and dies within ~30 ms (every other
note of SO_103's organ) — was the SID itself, not a stolen voice.  Format B
retriggered a voice with OFF and NOTE in the same frame.  With the envelope
at $FF (sustain 15, or a note still at its attack peak) and no release step
in between, the new attack's first step wraps $FF -> $00 and the chip
freezes the counter at zero until the next gate-on (reSID-fp: "verified by
sampling ENV3").  reSID and VICE reproduce it; sidplayfp's default reSIDfp
does NOT, so render with `--resid` when auditioning.  164 notes across 9 of
MI1's 17 tracks were affected.

`formatb.hard_restart()` (encoder only — format, player and spec unchanged)
moves the previous note's OFF to g frames before the retrigger, g = enough
for one release step in the worst case (ADSR-bug wrap + delivery jitter),
and only when the envelope may be at $FF when the gate drops.  When there
is no room for the gap (1-frame notes), the next note plays legato (no OFF:
the NOTE only retunes).  Several NOTEs of one voice in one frame collapse to
the last (`collapse_same_frame`; the others were inaudible register writes).
`python3 tools/audio/sid_envelope.py` models the envelope (reSID semantics) over
every shipped track and must report `total 0`.

### Curation GUI

```
python3 tools/curation/music_curate.py        # http://127.0.0.1:5065
```

Generated downmixes are a starting point, not the answer. The curator
gives the curator levers without composing note by note:

- **Original reference.** `tools/audio/adlib_music_render.py` ports Player_AD's
  music path line by line onto the Nuked OPL emulator (compiled from a
  local ScummVM checkout by `tools/audio/opl_nuked.py`; set `SCUMMVM_SRC`).
  Whole track, one channel solo, or only the kept channels and notes.
- **Channel selector.** Each SID voice plays a priority list of source
  channels (`tools/audio/music_curation.py` documents the rules). Same-tick
  collisions keep one note, so curated tracks have no zero-length notes.
- **Per-channel overrides.** Waveform, octave, ADSR.
- **Arpeggio.** A per-channel option: same-tick collisions between arp
  channels become chords the voice cycles every frame, instead of losing
  notes.
- **Derived channels** (JSON only, `derived`). Split notes off a source
  channel by time and pitch into a channel with its own voices and patch:
  one section of a song can be routed differently, or a channel that carries
  two parts gets two voices. Saving in the curator keeps them.
- **Velocity, vibrato, pulse sweep, soft start** (JSON only, per channel).
  Player_AD ignores velocity; `velocity` maps it to SID sustain. SO_110's
  intro uses all of them.
- **Note removal.** Click a note in the piano roll. Every source note is
  drawn with its fate: kept, cut short, lost a collision, dropped,
  removed, or on no voice. Voice lanes show what each SID voice plays.

The SID preview is the cart's own Format B player (host PSID), so what
the curator plays is what the cart plays.  It writes only
`data/<game>/music_curation.json`. A curated entry wins
over `music_downmix.json` in `render_music_previews.py`, and
`python3 tools/audio/music_curation.py build <id> out.sid` builds the PSID that
would ship. Shipping it to the cart (tracks.json) stays a manual step.

### Timing drift (open)

Player_AD waits `max(delta >> 1, 1)` player ticks per nonzero delta, but
the IR's `t` is the raw delta sum, and the pipeline times events from `t`.
Odd deltas therefore drift: tracks run 0.4-1.8% slow, up to 1.7 s over the
93.5 s intro. Fixing it means timing events from the shifted sum instead.

### Phantom instrument slots

Song headers declare up to 8 instrument-channel bindings, but not all
slots emit notes. MI1 EGA: 132 declared slots, **116 active**, 16
phantoms (most extreme: SO_103 declares 8 but only ch0 plays). Any
per-channel analysis must filter against the active set in the event
stream. The `INACTIVE` archetype in `map_adlib_to_sid.py` handles this
upstream.

## Pipeline overview

```
AD.dmp ──parse──> adlib_sound IR ──┬──> render_adlib_midi.py     (neutral 8-track preview)
                                   ├──> render_adlib_midi_typed.py (typed 8-track preview)
                                   ├──> decode_adlib_patches.py    (human-readable patch dump)
                                   ├──> analyze_adlib_polyphony.py (voice-collision report)
                                   ├──> map_adlib_to_sid.py        (per-channel SID config proposal)
                                   ├──> survey_adlib_corpus.py     (corpus-wide stats)
                                   ├──> cluster_sid_patches.py     (library-size estimation)
                                   └──> downmix_to_sid_voices.py ──> sid_voice_timeline IR
                                                                       │
                                                                       ├──> render_sid_voice_midi.py (downmix preview)
                                                                       └──> generate_sid_tune.py     ──> .sid file
                                                                                                          │
                                                                                                          └──> vsid (broken — see below)
```

## Tools

All under `tools/`. Each tool is a focused, single-IR-in / single-out
unit; chaining them is just running them in sequence with the previous
output as input.

| Tool | Reads | Writes |
|------|-------|--------|
| `parse_adlib_sound.py`    | `AD.dmp`           | `adlib_sound` IR JSON |
| `decode_adlib_patches.py` | `adlib_sound` IR   | text (per-instrument decode) |
| `analyze_adlib_polyphony.py` | `adlib_sound` IR | text (voice-collision histograms) |
| `map_adlib_to_sid.py`     | `adlib_sound` IR   | per-channel SID config + archetype |
| `survey_adlib_corpus.py`  | (walks `data/unpacked`) | text (corpus stats) |
| `cluster_sid_patches.py`  | (walks `data/unpacked`) | text (cluster summary) |
| `render_adlib_midi.py`    | `adlib_sound` IR   | neutral 8-channel `.mid` |
| `render_adlib_midi_typed.py` | `adlib_sound` IR | character-mapped 8-channel `.mid` |
| `downmix_to_sid_voices.py` | `adlib_sound` IR  | `sid_voice_timeline` IR |
| `render_sid_voice_midi.py` | `sid_voice_timeline` IR | 3-track `.mid` for ear-checking the downmix |
| `generate_sid_tune.py`    | `sid_voice_timeline` IR | PSID v2 `.sid` |
| `adlib_pitch.py`          | (library) | AdLib note + patch -> SID note, per Player_AD |
| `render_music_previews.py` | every music `AD.dmp` + `data/<game>/music_downmix.json` | `data/<game>/music_previews/*.mp3` (gitignored); `--before` adds A/B renders of the PSIDs in `data/<game>/sid/` |
| `tools/audio/sid/player.s`      | (assembled by `generate_sid_tune.py`) | embedded in the .sid binary |

## Findings from the MI1 EGA corpus

### Library-size for the SID instrument table

Concerns "how many distinct SID patches do we need to design by hand?"

```
88  raw AdLib patches (by exact 14-byte hash, active slots only)
31  strict SID-config clusters (exact heuristic output tuple)
 9  loose clusters (archetype + waveform + gate semantics)
```

**Top 3 strict clusters cover 50 % of slots; top 11 cover 80 %.** The
9 loose clusters are essentially the "kinds of sounds" the composer used:

| Loose cluster                   | Slots | %     |
|---------------------------------|------:|------:|
| DRUM + noise + fire&forget      | 29    | 25.0% |
| PLUCK + triangle + fire&forget  | 24    | 20.7% |
| PLUCK + pulse + fire&forget     | 20    | 17.2% |
| BASS + saw + fire&forget        | 15    | 12.9% |
| LEAD_SUSTAINED + saw + gate     |  9    |  7.8% |
| LEAD_SUSTAINED + pulse + gate   |  7    |  6.0% |
| PAD + saw + gate                |  6    |  5.2% |
| PAD + pulse + gate              |  5    |  4.3% |
| PAD + triangle + gate           |  1    |  0.9% |

**A hand-tuned library of ~10 SID patches covers the entire MI1 EGA
score.** That is the budget the patch-mapping work should plan against.

### Structural patterns (composer fingerprint)

Cross-track patch reuse is real: the iconic 6:4-mult inharmonic FM lead
("Scumm Bar tinkle") shows up in both SO_101 ch2 and SO_110 ch2, with
identical operator parameters. The 0.5:0.5 percussion patch in SO_101
ch5 and SO_110 ch5 is byte-for-byte the same. There is a clear
"instrument vocabulary" we'll be tuning against once.

### Per-track structure

Every active track has exactly **one** BASS slot (15 of 17 unique tracks;
the two exceptions are SO_103 — many-pluck stack — and SO_053 — short
PAD-only sting). PLUCK + DRUM together account for ~67 % of slots.
Sustained leads are a minority. The natural 3-voice SID allocation
shape is therefore:

- **V1** = bass
- **V2** = primary lead
- **V3** = everything else (percussion bus + secondary leads + plucks)

### Per-channel polyphony surprise

The polyphony analyzer found "no over-budget" for any 3-of-N subset of
SO_101's 8 channels. We took that to mean each channel plays one note
at a time. **Wrong.** ch2 (the iconic lead) self-overlaps up to 4 notes
simultaneously — the AdLib player allocates fresh hardware OPL voices
for each. SID can't do this with one voice; downmix preempts cost ~50 %
of ch2's note-ons in any policy that doesn't allow channel spillover.

## IR formats

### `adlib_sound` (parser output)

```json
{
  "version": "1.0", "type": "adlib_sound",
  "metadata":   { source_file, file_size, ... },
  "header":     { priority, hw_channel, music_flag, ticks, looping, loop_offset_payload, instr_count, instr_channels },
  "instruments": [{ instr_index, channel, raw, rhythm_flag, ... }],
  "events":     [{ t, delta, type, channel, note, vel } ...],
  "stats":      { total_events, note_on, note_off, duration_ticks, notes_per_channel, distinct_notes }
}
```

`t` is in **raw file delta units** — DO NOT divide by 2 in the IR; that
shift is the consumer's responsibility (player_ad.cpp does it).

### `sid_voice_timeline` (downmix output)

```json
{
  "version": "1.0", "type": "sid_voice_timeline",
  "metadata":   { source_ir, tool, policy, spill_channel, decay_ticks, ... },
  "voice_assignments": {
      "V1": { channels: [...], archetypes: [...], patches: { "<ch>": <sid_patch> } },
      "V2": { ... },
      "V3": { ... }
  },
  "events": [{ t, voice ("V1"|"V2"|"V3"), type, channel, note, vel?, archetype?, reason? }],
  "stats":  { policy, note_on_in/out, preempted, dropped_by_priority, spilled, contention_per_voice, ... }
}
```

Events are emitted in chronological order. **Never re-sort by
`(t, off-first)`** — same-tick preempt chains rely on the natural
emission order.

## Downmix policies

All implemented in `tools/audio/downmix_to_sid_voices.py`. Each policy can be
saved with a custom `--tag` so per-song variants live side by side.

| Policy                  | Routing | Contention rule |
|-------------------------|---------|-----------------|
| `hard-preempt`          | static (BASS→V1, primary lead→V2, rest→V3) | new note always preempts held |
| `priority`              | same as above | new preempts iff archetype priority ≥ held; else dropped |
| `priority-spill`        | same | priority + primary lead can spill V2→V3 when V2 is busy |
| `priority-decay`        | same | priority + held LEAD's effective priority decays 1 step per 200 ticks |
| `priority-spill-decay`  | same | both extensions stacked |
| `priority-pinned`       | same routing | tier overrides via `--keep / --secondary / --last`; `--drop` excludes channels |
| `pinned-dedicated`      | **dynamic**: `--keep ch0,ch2,ch3` positions them at V1/V2/V3 with no sharing; tier-1+ fillers find any open voice (with optional `--vN-fill` per-voice constraints) | tier-based; tier-0 never preempted |

Archetype priority (used by the auto-classifying policies):

```
LEAD_SUSTAINED (4) > PAD/BASS (3) > PLUCK (2) > DRUM (1)
```

The policies are *additive in expressivity*: each new one solves a
problem the previous left open, but none has clearly dominated for all
tracks. The intent — recorded in the EXPERIMENTS.md TODO section — is a
per-song policy map (`data/sid_downmix_map.json`) like the existing
`regenerate_scripts.sh` mechanism, picking the right policy per track.

### Best-by-ear so far

For SO_110 (intro/credits — the dense one):

```bash
python3 tools/audio/downmix_to_sid_voices.py data/ir/sounds/LF_010/SO_110.json \
    --policy pinned-dedicated --tag swap-ch0-ch1 \
    --keep ch1,ch2,ch3 \
    --v1-fill ch0 \
    --v2-fill ch4 --v3-fill ch4 \
    --drop ch5,ch6,ch7
```

By ear this sounds right, at least when rendered to MIDI through
GM-patch substitutes. ch0's sustained high-lead fills the pluck-pattern
silences on V1, ch2 owns V2, ch3 owns V3, bass sneaks in between V2
and V3 (never on V1), and the noisy drums + secondary plucks are
silent. See `data/midi/sid_downmix/EXPERIMENTS.md` for the full set of
SO_110 variants and what each one tries.

For SO_101 (Scumm Bar): the `priority` policy reads cleanly through
GM patches; we never built a manual `pinned-dedicated` variant for it.

## SID render — broken on first attempt

`tools/audio/generate_sid_tune.py` does build a structurally valid PSID v2:

- Magic / version / addresses / speed / flags fields all parse.
- `file <out>.sid` reports it as PlaySID v2.2+ correctly.
- ld65 produces clean code at $1000 and tables/data immediately after.
- Event stream is 5-byte records, sorted by 50 Hz frame, terminated by
  the `$FF` END_OF_SONG marker.
- ca65 builds without warnings.

But played in `vsid`, the first result was unusable, and it was not
debugged further at the time.

Likely culprits ranked by suspicion:

1. **Frequency table is wrong.** *(Confirmed and fixed, see "Pitch" above; the guess below was close but missed the carrier MULT.)* We map AdLib note number 1:1 to MIDI
   note number, then convert to SID accumulator value via the standard
   PAL formula. AdLib's `setupFrequency` does a `note - 31` bias and
   reads from a 12-entry F-num table, with octave derived from the
   high bits. Our 1:1 mapping ignores that bias. Quick fix to try:
   `transposed = adlib_note - 31 + base_midi`; experiment with `base_midi`
   in 36..60 range until pitches sound right against the typed MIDI
   reference. See `setupFrequency` in `player_ad.cpp` lines 651-667.
2. **Player IRQ timing is fine but tempo math may be off.** We compute
   per-event frame as `t * 50 / music_tick_hz` where
   `music_tick_hz = 472 * adlib_ticks / 128`. Verifying in seconds:
   SO_110 = 66575 ticks / 712 Hz = 93.5 s; player runs at 50 Hz so the
   last frame is round(66575 * 50 / 712) = 4675 frames = 93.5 s. That
   matches the MIDI render duration, so probably OK.
3. **PSID speed=0 = vsync** but vsync is 50 Hz on PAL, 60 Hz on NTSC.
   If vsid defaults to NTSC, music plays 1.2× too fast. Worth checking.
4. **Voice register-base offsets**: `voice_offset_table` is `$00, $07,
   $0E`. SID voice strides are 7 bytes, so this is correct.
5. **NOTE_OFF clears gate but leaves waveform** — correct SID idiom.
6. **Patch programming order**: we set freq → PW → ADSR → control with
   gate. That's the standard order and shouldn't be wrong.
7. **PSID flags**: we set bit 2 (PAL clock). Some players require also
   setting bits 4-5 for SID model. If vsid is strict, that might matter.
8. **Init clears `$D400..$D418`** — should be safe but `$D418` master
   volume gets re-set after, so OK.
9. **Master volume at $0F** ✓.
10. **Stack underflow / state corruption** — the player uses the IRQ
    stack but its local state is in zero page so this should be fine.

"Unusable" covers silence, distortion, noise and wrong pitches, which all
map to different fixes. **First debug step: capture VICE/vsid output (or use `siddump`) to see the
actual SID register writes the player is producing**, then compare
against what we expect from the IR.

A faster validation loop than vsid would be to feed the .sid through
`sidplayfp -w` (renders WAV) — saves the click-and-listen latency.
`sidplayfp` is not currently installed; quick `apt install sidplayfp` or
`sidplayfp` package should provide it.

## Load-bearing invariants

Check these before re-touching this code:

- File deltas are halved by the player before use; consumers must match.
- Instrument-slot bindings ≠ active channels; filter by the event stream.
- Voice-timeline events must not be re-sorted off-before-on; same-tick
  preempt chains rely on emit order.

## Next steps for the standalone PSID (partly superseded)

Pitch and envelopes have since been fixed (above) and the cart plays
music through the Format B player; these were the original next steps
for `generate_sid_tune.py`. The MIDI side is in good shape: there is a
downmix that sounds right for SO_110 (`pinned-dedicated__swap-ch0-ch1`) and the policy
toolkit handles per-song customization with `--tag`.

The SID side needs debugging. Suggested order:

1. **Install `sidplayfp` and render `.sid → .wav`** so we can iterate
   without launching vsid each time.
2. **Sanity check what the player is actually doing.** Either trace
   register writes via VICE's monitor, or use `siddump` on the .sid
   to dump the per-frame register-write log.
3. **Calibrate the frequency table.** Likely wrong by a constant
   transposition. The relative pitches should already be correct.
4. **Verify the SID patches translate.** Our heuristic copies AdLib
   ADSR nibbles directly to SID ADSR; that's a first-pass guess. SID's
   envelope shape and rate curve differ from AdLib's. The 9 loose
   clusters (above) tell us how few we need to hand-tune.
5. **Iterate on the SID patch library.** Once one or two patches sound
   plausible, we can plug them into the existing IR pipeline (override
   the `sid_patch` per source channel) and the rest cascades.

If the SID side proves harder than expected, a fallback path is to
render the `sid_voice_timeline` IR through a software SID emulator
(reSID via `pyresid` or libsidplayfp bindings) and capture WAV directly,
keeping the asm-player work for a later milestone when the patch
mapping is stable.
