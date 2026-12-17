# Plan — Zak FM-Towns M8: the sound table, from the C64 original

Status: **design (2026-12-16), nothing built.** Zak's carts are all
`"audio": false` and `data/zak-towns/sid/tracks.json` is empty. This note
replaces the M8 row of [plan_zak_fmtowns_v3.md](plan_zak_fmtowns_v3.md)
("a small SID SFX table, from fan-made MIDIs"): the 1988 C64 release has
the real Lucasfilm SID sounds, and the pairing study (that plan, "The C64
original as the sound source") mapped them onto the Towns sound ids.

## 1. Goal

Play Zak's sound effects and music on the cart from the C64 release's own
SID data, through the existing driver, with **no engine change**:

- every Towns sound id the scripts start, and that has a C64 counterpart,
  plays that C64 sound;
- the C64 ambience that Towns replaced with CD room music plays again
  where the room music would;
- the theme, the ending and the death screen play as music.

Out of scope: multi-voice effects (decided 2026-12-16: Zak's audio is
minimal, effects are folded onto one voice, §5), the Towns PCM and CD
audio, fan MIDIs.

## 2. What exists

**Driver** (`src/snd/snd_rom.s`, always on the cart; `"audio": false`
only empties the table, so switching audio on costs no RAM):

| Feature | Limit |
|---|---|
| Sound table: id -> music slot or SFX slot | ids **0-127** (`snd_start_id` ignores the rest) |
| Music: Format B tracks (notes, instruments, vibrato/PWM) | 16 slots per cart (`MAX_SLOTS`) |
| SFX: Format A mini-streams, voice-relative registers 0-6 | **one voice, one at a time**; 48 slots per cart (`MAX_SFX_SLOTS`, the slot*5 8-bit math) |
| SFX header | priority, bank, address, loop flag (bit 0) |
| `isSoundRunning`, `stopSound`, `stopAllSounds` | truthful for table sounds |
| `VAR_MUSIC_TIMER` | Zak keeps `"music_timer": "cd"` (frames since the last `startSound`) |

The Format A music path is retired: music must be Format B.

**Pipeline** (`tools/audio/gen_snd_tracks.py`): `data/<game>/sid/tracks.json`
lists music tracks per cart and names an SFX manifest
(`sfx_manifest.json`: `{ids, file, priority, loop, ...}` per mini, written
by a renderer); the packer places everything into the manifest's cart
regions and emits `snd_table.inc` + `snd_parts.json`. MI1 and Loom use it
with AdLib sources (`render_sfx_stream.py`, `music_curation.py`).

**Zak side** (from the study):

- `tools/audio/zak_c64_extract.py`: the C64 sound resources from the
  user's `zak1.d64`/`zak2.d64` into `unpacked/c64/sounds/`.
- `tools/audio/player_sid.py`: ScummVM's `player_sid.cpp` in Python;
  renders any C64 sound to per-frame SID writes at 50 Hz (NTSC timing kept,
  pitch scaled to PAL).
- `recipes/reference/c64_sounds.json`: the by-ear table (Towns id -> C64
  id, plus new ids 5-7 that the recipe's source patches start, and
  Towns-only sounds); `unpacked/c64/sound_match_draft.json`: the matcher's
  draft for the rest (101 of 117 C64 ids).

## 3. Layers and inputs

The table is curation (a reasonable player could want the Towns release
silent), so it stays in the reference recipe, and vanilla builds stay silent.
This is a proposal: Q2 gave vanilla a small effect table (from fan MIDIs);
with the C64 sounds as recipe curation, vanilla would have none (§10).

The sound data comes from a **second input**, the user's C64 disks
(`local.json` `c64_source_local`). Like every input it is never committed:
the renderer writes into derived, git-ignored files. A build with the
recipe but without the C64 extraction builds silent and says why (the same
way a missing optional input is reported today), never fails.

## 4. The table

`c64_sounds.json` becomes the only source the build reads. Its `pairs`
grow from the reviewed 12 entries to every entry the game needs:

1. **Promote the draft.** Each draft entry moves into `pairs` with its
   basis kept (`"basis": "offset+context"` etc.); the reviewed ones keep
   `"ear"`. A later listening pass in the game changes bases to `"ear"` or
   fixes entries; the matcher stays a tool for re-checking, not a build
   step.
2. **Music or effect** is a per-entry field (`"kind": "music"|"sfx"`),
   defaulting to the C64 resource's own music flag. Music: 93 (theme,
   C64 95), the ending (C64 102), the death screen (C64 103, then 104).
   The C64 ambience behind Towns room music (134 -> 85, 122 -> 110,
   130 -> 122) stays `"sfx"` with loop: Towns starts and stops room music
   with `startSound`/`stopSound(Var[305])`, which an SFX slot answers the
   same way, and a one-voice loop is what the C64 played.
3. **Ids at or above 128.** Room music 130 and 134 are set at run time
   (`Var[302] = 130/134` in the room entry scripts, read by SC_034). Two
   recipe source patches change those literals to free ids below 128
   (free and never started by a Towns script: 26, 79, 85, 101, 102, 104,
   105, 108, 121, 124), and the table keys use the new ids. Same-length
   patches: the literal is a 2-byte word in a `Var = word` opcode.
4. **Computed ids** need every value covered: the Kinshasa dance's notes
   (`Local[3]` = 78 and up, C64 80 and up), `Var[213]` (30, 47, 68, 84 or
   the last sound) and room 10 LS_209's 75. The build lists any id the scripts can start (literal
   or from a known value set) that has no table entry, as a warning.
5. **Identical resources share one mini** (C64 89 and 124 are
   byte-identical): `gen_snd_tracks` already accepts several ids per mini
   (`"ids": [...]`).

## 5. Effects: `render_c64_sfx.py`

A new renderer (`tools/audio/render_c64_sfx.py`, the C64 counterpart of
`render_sfx_stream.py`) writes `data/zak-towns/sid/sfx/` (derived,
git-ignored) and `sfx_manifest.json` from `c64_sounds.json` +
`unpacked/c64/sounds/`:

- **Render** each C64 sound with `player_sid.render()`.
- **Fold to one voice.** Keep the voice that sounds longest (most
  gated frames); a per-entry `"voice": 0|1|2` overrides it. 55 of the 99
  C64 effects use one voice; the other 44 lose their second and third
  voices. Register indices become voice-relative 0-6, and frame 0 writes
  all seven (the stolen voice holds live music values; the existing minis
  follow the same rule).
- **Global registers** ($D415-$D418: filter and volume) are dropped: the
  music owns them. If an effect depends on the filter, its entry says so
  and gets a hand override.
- **Loops.** The C64 driver loops some effects forever. The renderer looks
  for an exact period in the folded voice (found for 11 of the 24 looping
  effects, 0.2-17 s) and stores one period with the loop flag. The other
  13 drift or use noise; they store a capped segment (default 3 s,
  per-entry `"loop_frames"`) and loop it.
- **Priority** comes from the C64 resource's priority byte (byte 4, which
  `player_sid`'s `startSound` compares, `soundPrio = song[4]`), scaled to the
  driver's range; per-entry override.

**Size, measured** (single voice, 50 Hz): one-shot effects 33.2 KB for
the whole game, periodic loops about 1.3 KB, capped loops about 3.6 KB:
**about 38 KB in all**, split over three carts.

## 6. Music: Format B from the C64 song data

Four tracks: theme 85.5 s, ending 49.2 s, death screen 38.6 s, the loop
after it 27.9 s. As Format A full streams they would be 12.4, 7.4, 6.1 and
3.6 KB, but the driver no longer plays Format A music.

The C64 format is already notes and instruments (`player_sid`'s
`handleMusicBuffer`: per voice, note and duration records, 15-byte
instruments with ADSR, waveform and pulse). A converter
(`tools/audio/c64_music_ir.py`) turns those records, not the register
stream, into the `sid_voice_timeline` IR that `formatb.py` encodes:

- note -> nearest Format B note index (the C64 table is 12-tone; the
  converter reports any note more than a few cents off);
- instrument -> Format B instrument (ADSR, waveform, pulse width); the
  C64 vibrato or pulse sweep, where an instrument has one, maps to MOD_VIB /
  MOD_PWM, else it is dropped and listed;
- loop point: the song's own repeat.

Check: render the Format B track with `formatb.py`'s decoder and the C64
original with `player_sid`, write both as WAVs, and compare them by ear;
also report the frame-by-frame difference of the gate and frequency
registers.

Fallback if a track resists the conversion: capture `player_sid`'s register
stream into the IR instead (notes from gate-on frames), as the AdLib path
does from OPL captures.

## 7. Carts

- **Which sounds ship where:** a sound ships on the carts whose rooms or
  global scripts can start it (`audit_music_carts.py` follows script
  arguments for this; extend it to effects and to the known value sets in
  §4.4). Global-script sounds (the intro's theme and snore, death screen)
  ship on every cart that runs that script.
- **Slots:** 48 SFX and 16 music slots per cart. The game has about 97
  effect ids; each cart's count is the first thing M8.1 measures. If a
  cart is over, the effects nobody can start there are already left out;
  after that, identical or near-identical effects share a mini.
- **Space:** the regions come from each cart's freemap (leftover today:
  `sanfran` 233 KB, `world` 256 KB, `mars` 312 KB)
  and bank 3's ROML tail behind the driver (6,216 B free). About 38 KB of
  effects plus a few KB of Format B music fit easily.
- `"audio": true` per cart once its sounds are in.

## 8. Behaviour to check

- **The intro now waits for the theme.** SC_002 ends with
  `isSoundRunning(93)` in a loop, as the C64 waits for its theme; with a
  real 85-second theme the intro takes the original's time instead of
  skipping ahead. Expected, but it moves every replay recorded across the
  intro.
- **Replays.** As with Loom's audio milestone, silent-era recordings may
  drift once sounds run (`isSoundRunning` waits). Re-record the affected
  ones rather than adding sound-off switches.
- **The intro's room-51 pan** starts a second earlier (the snore patch,
  see the main plan).
- **ActorOps `Sound(...)`** (talk sounds): the Towns scripts set 0
  everywhere that matters; no work.
- **`startMusic`** stays the CD-status stub (M8's done half).

## 9. Milestones

| | Work | Done when |
|---|---|---|
| M8.1 | Promote the draft into `c64_sounds.json` (`basis`, `kind`); extend `audit_music_carts.py` to effects and value sets; per-cart id and slot counts | every startable id has an entry or a listed reason; each cart's counts are known |
| M8.2 | `render_c64_sfx.py`: fold, loop detection, priority, manifest, WAV previews | all effects render; previews sound like the C64 renders |
| M8.3 | Recipe patches for room music 130/134 -> free ids; `c64_music_ir.py` -> Format B for the four tracks | the four tracks decode and match the C64 by ear |
| M8.4 | `tracks.json` regions per cart, `"audio": true`, build all three carts | carts build with audio; slot and space reports clean |
| M8.5 | Play-through by ear; re-record replays the intro wait moved | the reviewed list of wrong pairings is empty |

## 10. Open questions

- Vanilla silent (§3)? Q2 gave vanilla a small effect table; this design
  puts all sound in the recipe.

- C64 music id 114 is started after the intro (`startMusic(114)`), where
  Towns starts room music 118. Is it Zak's apartment music? If so it is a
  fifth music track, keyed on 118.
- C64 117 (Mars tram) and 123 (keypad) are not placed (main plan).
- Whether any effect needs the filter (§5); none known yet.
