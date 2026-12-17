#!/usr/bin/env python3
"""iMUSE song -> the IR the music curator already works on (parse_adlib_sound.py's
adlib_sound shape), one IR per SMF track, so simulate/timeline/Format B stay as
they are.  tools/audio/imuse_player is the model: it has to agree with what plays there
(tools/tests/test_imuse_ir.py checks timing and pitch against its driver).

What differs from a Player_AD IR:

  t            SMF ticks.  header.ticks is the value that makes Player_AD's
               472 * ticks / 128 units/s come out right, so it is not an integer;
               ir["timing"] holds the real tempo.
  raw          The 30 B AdLibInstrument as the 14 register bytes Player_AD patches
               use (adlib_pitch.py's layout): AD and SR are stored inverted, and
               the levels are worked out as setupChannel writes them at full volume.
  note         What sounds: the part's transpose is already applied.
  pitch_model  adlib_pitch picks the driver's playNote from this.

The linear reading of a track follows its unconditional jumps (hook 0).  A forward one
skips part of the track, often setup bars right at the start; t runs on across it, so
t is time played, not a position in the track.  A backward one is the loop: intro,
then back to a point after it.  A jump to another track ends this track's reading.
Conditional hooks are scripts' business and are ignored here, as they are in a song
nobody armed.

unmodelled: what the song does that this IR leaves out, so its time or pitch is only
approximate there.  None of the Woodtick songs does any of it on an audible channel.

silent: channels the listener never hears unless a script steps in: the part is
allocated off, or set to volume 0 before it plays.  They stay in the IR (a script
can turn a part on), and the automatic routing leaves them out.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import dataclasses
import sys
from pathlib import Path

HERE = TOOLS
sys.path.insert(0, str(HERE))

from imuse_player import smf                                    # noqa: E402
from imuse_player.adlib_driver import (GM_INSTRUMENT_0, Instrument,   # noqa: E402
                                       LOOKUP, VOLUME_TABLE, BASE_TEMPO_US)

TIMER_TO_ADLIB_UNITS = 128.0 / 472.0   # Player_AD: units/s = 472 * ticks / 128
PITCH_MODEL = "imuse-playnote-v1"      # adlib_pitch.adlib_note_hz
FULL_VELOCITY = 127
FULL_PART_VOLUME = 31                  # mcKeyOn: part.volEff >> 2


def load_song(path, sound_id=-1):
    return smf.parse_song(Path(path).read_bytes(), sound_id)


def tempo_us(song):
    for tr in song.tracks:
        for e in tr:
            if e.kind == "meta" and e.data.get("type") == 0x51:
                return e.data["usec_per_beat"]
    return 500000                       # MidiParser's default


def sec_per_tick(song):
    """MidiParser: a tick lasts psec us of music time, and each timer callback
    (BASE_TEMPO_US of real time) advances (BASE_TEMPO_US * speed >> 7) of it."""
    psec = (tempo_us(song) + (song.division >> 2)) // song.division
    speed = song.mdhd.get("speed") or 128
    return psec * 1e-6 * BASE_TEMPO_US / ((BASE_TEMPO_US * speed) >> 7)


def instrument_bytes(event):
    """The 30 B instrument of an adlib_instr_part event (sysexHandler_Scumm 16)."""
    payload = event.raw[1:-1] if event.raw.endswith(b"\xF7") else event.raw[1:]
    n = len(payload) - 1
    return smf.decode_nibbles(payload[3:], n - 2)[:30]


def _level(level, wave):
    """Total level register (0x40) as mcKeyOn + setupChannel write it at full
    velocity and part volume: iMUSE levels count up, the register counts down."""
    vol = min(0x3F, (level & 0x3F) + LOOKUP[FULL_VELOCITY >> 1][wave >> 2])
    return (level | 0x3F) - VOLUME_TABLE[LOOKUP[vol][FULL_PART_VOLUME]]


def registers_from_instrument(data):
    """30 B AdLibInstrument -> Player_AD's 14 raw patch bytes.  The modulator level
    only ever gets the volume table in two-operator (additive) mode; in FM mode
    setupChannel is handed the unscaled vol1."""
    i = Instrument(data)
    additive = i.feedback & 1
    mod_vol = min(0x3F, (i.modLevel & 0x3F) + LOOKUP[FULL_VELOCITY >> 1][i.modWave >> 2])
    mod_level = _level(i.modLevel, i.modWave) if additive else (i.modLevel | 0x3F) - mod_vol
    return bytes((
        0, 0,                           # Player_AD's rhythm fnum: never used here
        i.feedback,
        i.modChar, mod_level & 0xFF, ~i.modAD & 0xFF, ~i.modSR & 0xFF, i.modWave & 3,
        i.carChar, _level(i.carLevel, i.carWave) & 0xFF,
        ~i.carAD & 0xFF, ~i.carSR & 0xFF, i.carWave & 3,
        0,                              # rhythm mode: not on iMUSE's AdLib
    ))


def _s8(v):
    return v - 256 if v >= 128 else v


def _part_transpose(alloc, player_transpose):
    t = _s8(alloc.data["transpose"])
    return 0 if t == -128 else max(-12, min(12, t + player_transpose))


def linear_path(track, track_no):
    """How a track plays with no hook armed -> {played: [(event, t)], end, loop_t,
    jump}: t = time played in ticks; jump = the hook that ended it, if any."""
    played, skipped, skips = [], 0, []
    for e in track:
        if skips and e.tick < skips[-1][1]:
            continue                     # inside a forward jump
        t = e.tick - skipped
        played.append((e, t))
        if e.kind != "hook_jump" or e.data["hook"] != 0:
            continue
        to = (e.data["beat"] - 1) * smf.TICKS_PER_BEAT + e.data["tick"]
        if e.data["track"] != track_no:
            return {"played": played, "end": t, "loop_t": None, "jump": e}
        if to > e.tick:
            skipped += to - e.tick
            skips.append((e.tick, to))
            continue
        # The loop.  A target inside a skip lands where that skip landed.
        back = sum(b - a for a, b in skips if b <= to)
        for a, b in skips:
            if a < to < b:
                to, back = b, back + (b - a)
        return {"played": played, "end": t, "loop_t": to - back, "jump": e}
    return {"played": played, "end": played[-1][1] if played else 0,
            "loop_t": None, "jump": None}


def silent_channels(song):
    """channel -> why it stays silent unless a script acts, from the setup of track 0."""
    first_note = {}
    for e in song.tracks[0]:
        if e.kind == "note_on":
            first_note.setdefault(e.chan, e.tick)
    out = {}
    last_volume = {}
    for e in song.tracks[0]:
        if e.kind == "part_alloc" and not e.data["on"]:
            out[e.chan] = "part off"
        elif e.kind == "cc" and e.data["ctrl"] == 7:
            last_volume[e.chan] = e.data["value"]
    for ch, v in last_volume.items():
        if v == 0:
            out.setdefault(ch, "volume 0")
    return out


def unmodelled(song, played, silent):
    """Features of this reading the IR does not follow."""
    kinds = {}
    for e, _t in played:
        kinds.setdefault(e.kind, set()).add(e.chan)
    tempos = sum(e.kind == "meta" and e.data.get("type") == 0x51 for tr in song.tracks for e in tr)
    out = []
    if tempos > 1:
        out.append("tempo changes")
    if {str(c) for c in kinds.get("bend", ())} - set(silent):
        out.append("pitch bends")
    if "loop" in kinds:
        out.append("loop messages")
    if "program" in kinds:
        out.append("instrument changes")
    if any(e.kind == "cc" and e.data["ctrl"] == 64 for e, _t in played):
        out.append("sustain pedal")
    return out


def build_ir(song, track=0, source=""):
    """One SMF track of `song` as a Player_AD-shaped IR."""
    setup = song.tracks[0]
    player_transpose = _s8(song.mdhd.get("transpose", 0) or 0)
    patches, transpose = {}, {}
    for e in setup:
        if e.kind == "adlib_instr_part":
            patches.setdefault(e.chan, instrument_bytes(e))
        elif e.kind == "part_alloc":
            transpose.setdefault(e.chan, _part_transpose(e, player_transpose))

    path = linear_path(song.tracks[track], track)
    events, last = [], 0
    for e, t in path["played"]:
        if e.kind not in ("note_on", "note_off"):
            continue
        note = e.data["note"] + transpose.get(e.chan, 0)
        row = {"t": t, "delta": t - last, "type": e.kind, "channel": e.chan, "note": note}
        if e.kind == "note_on":
            row["vel"] = e.data["vel"]
        events.append(row)
        last = t

    used = sorted({e["channel"] for e in events} | set(patches))
    instruments = []
    for idx, ch in enumerate(used):
        data = patches.get(ch, GM_INSTRUMENT_0)
        instruments.append({"instr_index": idx, "channel": ch, "channel_1based": ch + 1,
                            "raw": registers_from_instrument(data).hex(),
                            "adlib30": bytes(data).hex(), "rhythm_flag": 0})

    loop_t = path["loop_t"]
    spt = sec_per_tick(song)
    silent = {str(c): why for c, why in silent_channels(song).items()}
    return {
        "version": "1.0", "type": "adlib_sound", "pitch_model": PITCH_MODEL,
        "metadata": {"source_file": str(source), "song_id": song.sound_id},
        "track": track,
        "timing": {"tempo_us": tempo_us(song), "division": song.division,
                   "speed": song.mdhd.get("speed") or 128, "sec_per_unit": spt},
        "header": {"ticks": TIMER_TO_ADLIB_UNITS / spt, "looping": loop_t is not None,
                   "loop_t": loop_t},
        "jump": None if path["jump"] is None else dict(path["jump"].data),
        "silent": silent,
        "unmodelled": unmodelled(song, path["played"], silent),
        "instruments": instruments,
        "events": events,
        "stats": {"duration_ticks": path["end"],
                  "note_on": sum(e["type"] == "note_on" for e in events),
                  "note_off": sum(e["type"] == "note_off" for e in events)},
    }


def track_rows(song):
    """What the curator's track selector shows, one row per SMF track."""
    rows = []
    for ti in range(len(song.tracks)):
        path = linear_path(song.tracks[ti], ti)
        rows.append({"track": ti,
                     "notes": sum(e.kind == "note_on" for e, _t in path["played"]),
                     "seconds": round(path["end"] * sec_per_tick(song), 2),
                     "loops": path["loop_t"] is not None})
    return rows


# -------------------------------------------------------------- AdLib reference

def _filter_notes(events, track_no, mute, removed):
    """Events without the muted channels and the removed (channel, k) note_ons,
    each with the note_off that ends it.  k counts the notes that play, as the IR's
    does, so a note a forward jump skips has none."""
    played = {id(e) for e, _t in linear_path(events, track_no)["played"]}
    out, count, pending = [], {}, {}
    for e in events:
        if e.kind == "note_on":
            if id(e) in played:
                k = count.get(e.chan, 0)
                count[e.chan] = k + 1
            else:
                k = None
            if e.chan in mute or (k is not None and (e.chan, k) in removed):
                key = (e.chan, e.data["note"])
                pending[key] = pending.get(key, 0) + 1
                continue
        elif e.kind == "note_off":
            key = (e.chan, e.data["note"])
            if pending.get(key):
                pending[key] -= 1
                continue
        out.append(e)
    return out


def _setup_only(track):
    keep = ("part_alloc", "adlib_instr_part", "adlib_instr_global", "song_start")
    return [dataclasses.replace(e, tick=0) for e in track
            if e.kind in keep or (e.kind == "meta" and e.data.get("type") == 0x51)]


def reference_song(song, track=0, mute=(), removed=()):
    """A Song the host player renders.  track > 0 (an ending) has no setup of its
    own, so it plays after track 0's instrument and tempo setup."""
    mute, removed = set(mute), set(removed)
    tracks = list(song.tracks)
    body = _filter_notes(tracks[track], track, mute, removed)
    tracks[0] = body if track == 0 else _setup_only(tracks[0]) + body
    if track and not any(e.kind == "meta" and e.data.get("type") == 0x2F for e in tracks[0]):
        raise ValueError("track %d has no end" % track)
    if track:
        tracks = [tracks[0]] + [e for i, e in enumerate(tracks[1:], 1) if i != track]
    return dataclasses.replace(song, tracks=tracks)


def render_reference(song, seconds, track=0, mute=(), removed=(), rate=44100):
    """Stereo int16 samples of the song on the host player, unarmed."""
    from imuse_player.imuse import Renderer
    ref = reference_song(song, track, mute, removed)
    r = Renderer(lambda sid: ref if sid == song.sound_id else None, rate)
    if not r.imuse.start_sound(song.sound_id):
        raise ValueError("song %d did not start" % song.sound_id)
    return r.render(seconds)
