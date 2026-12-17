# Format B — note/instrument music for the SID driver

Status: **shipped** — host encoder + reference decoder, the 6502 player
(cart driver and host PSID share one core), arpeggio, cart integration
(Format A music retired; §9) and the vibrato / pulse-sweep instrument bits
(§6).  Nothing open.  Supersedes the "reserved, do not
implement speculatively" note in `docs/archive/plan_sid_audio.md` §5.2 — the
condition that note set ("the full soundtrack outgrows the cart budget")
has been met.  Tool: `tools/audio/formatb.py`.

## 1. Why now

Cart 1 has 30.6 KB of audio placed (2 music tracks = 24.9 KB, all 34 SFX
= 5.8 KB) inside 38.1 KB of reserved regions, and ~19 KB free on the whole
cart.  The plan needed **at least 6 more tracks on cart 1** (lookout
intro, part-1 screen, fettuccini, voodoo lady, forest maze, love theme;
church optional; possibly more).  In Format A every track costs 10-14 KB,
so not one more fits.

Decisions that shape this plan:

- **SCUMM64's music comes from our AdLib pipeline**, converted
  algorithmically and faithfully (project principle: convert, don't
  re-author).  The hand-authored Pedro PSID was a test placeholder and
  is not shipping — SO_101 goes back to the pipeline too.
- Hand-authored `.sid` files remain possible for future SCUMM64 titles
  (other contributors, artists) — Format A stays in the driver for them.
- The downmix/converter quality is poor and is a separate piece of work.
  Format B must not freeze its output shape (see §6).

## 2. Why Format A was chosen, and why that no longer binds

Format A (`plan_sid_audio.md` §5.1) is a recorded per-frame SID register
stream.  It was chosen because:

1. The ingestion path had to accept arbitrary hand-authored PSIDs (requirement
   #2) — recording writes under emulation is player-agnostic.
2. It needs no RAM.  A tracker PSID needs its player + data in RAM at
   fixed addresses (the Pedro file: 7,702 B at $0A00-$2816 — bundle RAM
   and bitmap in SCUMM64) and usually self-modifies, so it cannot run from
   cart ROM.  MAIN had ~950 B free at design time.
3. Every write names its register, so per-voice separation — and with
   it pause/resume and SFX voice steal/handback via the 25-byte shadow —
   is trivial.
4. Round-trips register-exact against the source.

Its cost is size: it spends bytes on every register change.  Reason 1
no longer applies to SCUMM64's music (pipeline tunes are note events before
they are ever a PSID), so the note-level representation the pipeline
already has can be stored directly.  Reasons 2-4 are kept by the Format B
design below.

## 3. Format (v1 as measured)

A track = header + instrument table + three per-voice streams, all in
one bank half (no JUMP needed: tracks are 1-5 KB).  Offsets below are
from the track start; the cart packer relocates them to CPU addresses.

### Header (16 B + 5 B per instrument)

| Off | Field |
|---|---|
| 0 | flags: bit0 loop, bits 4-5 preferred SFX-steal voice (Format A convention) |
| 1-2 | timer_rate, 8.8 VAR_MUSIC_TIMER increments per frame |
| 3 | n_inst |
| 4-9 | voice start offsets, 3 × 16-bit |
| 10-15 | voice loop offsets, 3 × 16-bit ($FFFF = none) |
| 16.. | instruments: waveform, AD, SR, PW lo, PW hi |

### Per-voice stream grammar

| Byte | Meaning |
|---|---|
| `$00-$7F` | NOTE n — note-on, freq-table index n (MIDI numbering, PAL) |
| `$80-$BF` | OFF + WAIT k (k = 0..63): gate off keeping the waveform, then idle k frames |
| `$C0-$EF` | WAIT k (k = 1..48) |
| `$F0-$F7` | INST i (0..7) |
| `$F8 i` | INST i (0..255) |
| `$F9 n` | WAIT n (1..255) |
| `$FA lo hi len` | CALL — play `len` bytes at lo/hi, then return (one level, no nesting) |
| `$FB a n` | NOTE n with arpeggio: the voice cycles n, a |
| `$FC a b n` | NOTE n with arpeggio: the voice cycles n, a, b |
| `$FD-$FE` | reserved (instrument programs, §6) |
| `$FF` | END — loop to the voice's loop offset, or stop |

A voice processes records until a WAIT; `WAIT k` resumes it k frames
later.  Within a frame, voices run V1, V2, V3.

Register semantics (one definition: `VoiceWriter` in the tool):
NOTE writes freq lo, freq hi, PW lo, PW hi, AD, SR, then ctrl =
waveform|gate — exactly the order of the first PSID player,
`tools/audio/sid/player.s`.  OFF
writes ctrl = the voice's last waveform.  Track start sets volume $0F.

CALL safety rules (enforced by the encoder): source and replaced runs
are whole records; the decoder state entering both is equal (current
instrument, current waveform — equal state + equal bytes = equal
writes); sources stay literal; a replaced run never contains END or
straddles a voice's loop seam (it may start at it).  Sources may be in
another voice — records are voice-relative.

## 4. Verification (all automated in `tools/audio/formatb.py`)

Three renderings, each per-frame, per-voice ordered SID writes:

- **spec** — what the downmix IR means: frame f plays every event whose
  rounded frame is f.
- **decode** — the Python reference Format B player on the encoded
  bytes.  This is the executable spec for the 6502 driver.
- **legacy** — the spec renderer with the first PSID player's quirks
  (init clears $D418..$D400; output frame k plays IR frame k+1, so
  IR-frame-0 events were skipped).

Checks: decode == spec over the track plus a second pass from the loop
point (covers the seam); legacy == the pipeline PSID run under
sid2stream's 6502 emulator, raw writes.  The second check proves the
spec is exactly what the existing pipeline plays, so **Format B loses nothing
against the shipped Format A**.  The spec deliberately drops the two
quirks of that player.

Results: **14/14 downmix variants decode == spec; both
shipped tunes legacy == PSID, register-exact.**

## 5. Measured sizes

| Track (shipped variant) | Format A | Format B flat | Format B + CALL | vs A |
|---|---|---|---|---|
| SO_110 intro, 93.5 s | 14,280 B | 5,115 B | **4,511 B** | 3.2× |
| SO_101 bar, 23 s loop | 3,817 B | 1,298 B | **1,256 B** | 3.0× |

Other SO_110 variants: 3.4-6.6 KB; SO_101: 1.3-1.7 KB.

What moved the numbers:

- **Merging OFF with the following wait** (`$80-$BF`) was the big grammar
  win: "gate off, then gap" is the most common record pair (829 in
  SO_110).  −14% over a plain NOTE/OFF/WAIT grammar.
- **CALL (ROM-direct back-reference) is worth only 3-12%**, not the ~2×
  a zlib probe suggested.  zlib's gain is mostly entropy coding and
  3-byte fragments, neither usable by a ROM-direct player.  Exact long
  repeats are rare because (a) 14.23 AdLib ticks per 50 Hz frame makes
  identical phrases round to different wait sequences, and (b) the
  source itself is not quantised — SO_110 has 295 distinct tick
  durations.  Encoding waits in ticks instead of frames was measured
  **worse** (6,325 vs 5,075 B body with CALLs).
- Header + instruments: 31-51 B per track.

Projection for the cart-1 ask: 6-7 tracks, all shorter than SO_110, at
~1.3-4.5 KB each ≈ 10-20 KB, against ~21 KB freed by converting SO_110
and SO_101 to Format B (24.9 KB → ~5.8 KB) plus the 7.5 KB still free in
the regions.  **It fits without taking graphics space**, with the §7
caveat about pipeline changes.

## 6. Designed-in extension: instrument programs

The pipeline's instruments were static (the IR carries `pwm_lfo`,
`pitch_vibrato`, `gate_release` flags that nothing honours yet).  When
the converter adds expression, it must land as **instrument
data run by the driver per frame** (vibrato, PW sweep, arpeggio/pitch
tables — tracker-style), never as extra stream records.  That keeps
stream size independent of expressiveness, which is exactly where
Format A pays most.  Reserved bytes `$FB-$FE` and the 8-bit INST index
leave room; the v1 instrument row (5 B) gains a program pointer then.
Do not build it before the converter work decides what it needs.

**Built later (vibrato, pulse sweep).**  Bits 1-2 of the instrument's
waveform byte (masked off before the chip): vibrato +-freq/256 over 8 frames,
pulse width $200-$B00 over 96 frames.  No state: the LFO phase is the voice's
WAIT counter, so the encoder splits a modulated note's waits into a remainder
plus whole 96s (`formatb.mod_waits`).  `soft_start` needs no player support: a
waveform-0 twin of the instrument plays the first frame and hides the attack's
$FF peak.  The 148 B are assembled only with `SND_MOD`, which
`gen_snd_tracks.py` sets (`snd/snd_mod.inc`) when a track on the cart uses the
bits; that cart's bank-3 music starts at $8A00.  All other drivers are
byte-identical.  Not available in Format C.

## 7. Pipeline findings (for the converter work)

- **39% of SO_110's notes are zero-length** (679 of 1,747 in the
  shipped variant; 110 of 424 in SO_101).  All but one are `preempt`
  offs at the same tick as their note-on: when several source notes
  land on one SID voice in the same tick, the downmix plays each and
  immediately kills it, so only the last survives.  On the SID that is
  a gate on/off flicker inside one frame.  It costs ~1.5 KB of SO_110's
  4.5 KB in Format B and adds nothing audible (or adds clicks).  Emit
  only the survivor in `downmix_to_sid_voices.py` — but never re-sort its
  output events off-before-on: a same-tick preempt chain is emitted as
  `OFF(prev), ON1, OFF1, ON2, ...`, and a sort with an off-first key pulls
  OFFs ahead of their ONs, leaving hanging notes.  Sort stably on `t` only.
- Frame rounding: 1-3 events per track round past the track end and are
  dropped (`note: N event(s) at or past frame … dropped`).
- The first PSID player skipped IR frame 0 and ran one frame early
  (§4 legacy).  The Format B spec fixes both.

- **Pitch fixed** (`docs/music.md`, "Pitch"): NOTE indices
  are now the downmix's `sid_note`, not the raw AdLib note. Sizes are
  unchanged (SO_110 still 4,511 B), and all three checks pass against the
  regenerated pipeline PSID.

## 7b. Budget (as measured during the work)

Sizes are Format B with CALLs, encoded from the curator's starting
entries (`tools/audio/music_curation.py`; same-tick collisions keep one note).
"Dense" puts every active channel on all three voices, an upper bound on
what curation can add.  Track-to-cart is what the scripts start on the
cart's rooms (`tools/audio/audit_music_carts.py`; `docs/archive/plan_sid_audio.md`
"Per-cart track lists"), not the track's home room.

| Cart | Tracks | Music (built) | + SFX | Room for it |
|---|---|---|---|---|
| cart1 | 100 101 103 104 108 109 110 112 113 114 115 117 118 | 13.5 KB (dense bound 18.7 KB) | 5.8 KB | 38.1 KB of audio regions already reserved |
| cart2 | 53 102 104 110 111 115 116 | 8.0 KB | 5.8 KB | the same 37.6 KB of regions, free on this cart too |
| cart3 | 100 103 104 110 112 113 114 117 118 | 10.3 KB | 5.8 KB | same regions |

All 17 tracks: 17.8 KB (dense 24.2 KB).  Cart 1 then spent 24.9 KB on
just two Format A tracks; with Format B its whole list plus SFX needs
19.5-24.5 KB, so 13-18 KB of the reserved regions could go back to
graphics.

**Driver code (bank 3, $8100-$87FF window, 1,792 B).**  It was 1,251 B.
Dropping Format A *music* saves ~170 B (`snd_music_frame`,
`snd_music_advance`, `snd_stream_seek_loop`); SFX keep their own
advance and the shared fetch.  Format B adds ~300-450 B of code plus a
frequency table (~170-214 B for MIDI 0-106, less if trimmed to the notes
used).  Estimate 1,550-1,750 B: fits the window, tightly.  If not, the
cap can move, because the $8800 ROML tail no longer has to hold the
intro's first Format A chunk.

**RAM.**  MAIN has 62 B free and HITAIL 55 B, so neither can host the
player or music data, and HIRAM is unreadable from the IRQ.  EasyFlash
RAM ($DF00-$DFFF) is FULL.  Format B state (~25-30 B: per voice ptr,
return ptr, call count, wait, inst, waveform) fits only by reclaiming
Format A music state: the music cursor/loop fields $DF0C-$DF12 (7 B), and
`snd_rec_buf` shrinking from 49 B to the 15 B an SFX record needs
(34 B).  That makes ~41 B.  The fetch helper must then clamp the record
length to the buffer (a cart-2 hang was an unclamped
copy).  Consequence: a hand-authored Format A *music* track would no
longer be playable; Format A remains for SFX only.

**Carts 2 and 3** (done): no per-cart regions were needed —
`build_crt.py` withdraws the manifest regions from the room pool on every
cart (`SND_ROMH_CLAIMS`), so the cart-1 regions are free on carts 2 and 3
as well.  `gen_snd_tracks.py --cart` (run per cart by the Makefile) ships
only the tracks whose home room the cart packs, and both carts are
`"audio": true` (`docs/archive/plan_sid_audio.md` §14, "Per-cart track lists").



**Step 2 — 6502 player (bank 3).**
- Format B tick alongside the Format A core, selected by header flag
  bit1 (already reserved for this in §5.1).  Writes go through
  `snd_sid_write` / the shadow, so pause/resume and SFX steal/handback
  are unchanged.  One frame per delivery, as always (M1 post-mortem).
- State: per voice ptr (2), return ptr (2), call bytes left (1), wait
  (1), inst (1), waveform (1) = 8 B × 3 = 24 B, plus track bank and
  header pointer.  Candidate EF RAM: the reserved `$DFAD-$DFEF` (67 B)
  or `snd_rec_buf` (idle while a Format B track plays — but check the
  SFX path first).  Marker-test and run `check_mem_collisions.py`
  before claiming either.
- Code budget: the driver is 1,251 B of a 1,792 B window
  ($8100-$87FF).  Format B code (~300-450 B est.) plus a frequency
  table (256 B for 128 notes; ~192 B if trimmed to 96) will not fit in
  the 541 B left.  Raise the cap and move the bank-3 stream region's
  start in `data/mi1-ega/sid/tracks.json` + `snd/sndrom.cfg` together.
- Verification: run the assembled driver under sid2stream's py65
  emulator on each encoded track and require its writes == `decode`
  (the same register-exact bar Format A has).  Listening build = that
  driver wrapped in a PSID for sidplayfp, so the PC preview IS the cart
  player; retire `tools/audio/sid/player.s`.

**Step 3 — packing + integration.** `gen_snd_tracks.py` accepts Format B
tracks (IR + sidecar) beside Format A PSIDs; each Format B track placed
whole in one region; sound table unchanged except the format flag.
Convert SO_110 and SO_101 (pipeline variant), reclaim the freed region
space, then add the requested track list.

**Left to curation:** which downmix variant ships per track is a
listening decision (`tools/audio/music_curation.py`); Format B encodes any of
them.


## 9. As built

**Player.**  `src/snd/fmtb_core.s` is the one implementation.  The cart
driver (`snd_rom.s`) and the host PSID (`tools/audio/sid/fmtb_psid.s`, built by
`tools/audio/sid/build_fmtb_psid.py`) both include it; the includer supplies
`fmtb_read` (A = byte at (snd_zp_ptr),Y in the track's bank).  On the cart
that is `fmtb_read_ram` in MAIN (snd_irq.s, 16 B), reached through
`FMTB_READ_VEC`, because mapping the data bank unmaps the driver.  Tracks
are position independent (every pointer is an offset from the track
start) and are placed whole, so there is no JUMP record and no packer
relocation.  The track ends when all three voices stop, which clears
`snd_music_run` so isSoundRunning goes false for one-shot tracks.

**Verification.**  `python3 tools/audio/formatb.py IR --sidecar S --player`
runs the 6502 core under py65 and requires its writes == `decode_track`.
All 17 MI1 tracks pass, loop seams included, with and without arpeggios
on every channel; a one-byte corruption of a track is detected
(positive control).

**Arpeggio.**  A chord voice keeps its notes in `fmtb_note/arpa/arpb` and,
on every frame without a NOTE, rotates them one place and writes the new
head's frequency (2 SID writes).  The curator's per-channel `arp` option
merges same-tick collisions between arp channels into chords of up to 3
notes (lowest first) instead of cutting them.  CALL safety includes the
chord rotation; after a loop seam the rotation is treated as unknown
until the next NOTE, on voices that have chords.

**Cart.**  Driver 1,894 B; its window was raised one page to $8100-$88FF,
and the bank-3 audio region starts at $8900.  (Since then the cap is
$89FF, `snd/sndrom.cfg`; on a cart that uses the §6 modulation bits the
region starts at $8A00.)  EF RAM: Format B state is
`fmtb_bank`/`fmtb_base`/`FMTB_READ_VEC` at $DF0C-$DF10 (the old Format A
music cursor) and 11 x 3 B per-voice arrays at $DF43-$DF63, made by
shrinking `snd_rec_buf` to 16 B.  The SFX record fetch now turns any
count of 8 or more into END, so a bad pointer cannot overrun it.
Manifest tracks are `{"id": N}`; `gen_snd_tracks.py` builds them through
`tools/audio/music_curation.py` (saved curation, else the curator's starting
entry).  Cart 1 ships the intro (3,250 B) and the bar (1,175 B, now the
pipeline, not the placeholder PSID); with SFX the audio takes 10.2 KB of
37.9 KB reserved.

**Format A** remains only for SFX minis.  Hand-authored music PSIDs can no
longer ship (`gen_snd_tracks.py` rejects a `"sid"` entry).
