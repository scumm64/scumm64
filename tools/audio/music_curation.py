#!/usr/bin/env python3
"""Curated AdLib -> SID downmix: the model behind tools/curation/music_curate.py.

A curation entry (one per sound id, in data/<game>/music_curation.json):

    {
      "voices":   {"V1": [1, 0], "V2": [2], "V3": [3, 4]},
      "removed":  {"5": [3, 17]},
      "channels": {"2": {"waveform": "pulse", "octave": 1,
                         "adsr": [0, 9, 0, 6]}},
      "chords":   "top",
      "notes":    "free text"
    }

voices    Each SID voice plays a PRIORITY LIST of source channels, first =
          highest.  A note goes to a free voice that lists its channel (the
          voice where the channel ranks highest; on a tie, the voice whose
          higher-ranked channels play their next note latest); if none is free
          it preempts a voice whose current holder ranks no higher than it.
          A channel may sit on several voices (it then spreads over them).
          A channel on no voice is silent.
removed   Per channel, the k-th note-ons (0-based, stream order) to delete.  The
          key is "<channel>" for the only or main track, and "<track>:<channel>"
          for another SMF track of an iMUSE song.
channels  Per channel overrides of the automatic SID patch: waveform
          (triangle|saw|pulse|noise), octave shift, ADSR nibbles; and
          "arp": true -- a note that would lose a same-tick collision to
          another arp channel's note joins it as an arpeggiated chord
          (up to 3 notes, cycled every frame, lowest first) instead.
          "velocity": [offset, per, lo, hi] -- sustain = offset + vel/per, clamped
          to lo..hi (Player_AD itself ignores velocity); "vibrato" / "pwm": the
          player's LFOs (formatb.py MOD_*); "soft": start at the sustain level,
          hiding the SID attack's full-volume peak.
derived   Channel -> {"of", "from", "until", "lo", "hi", "len"}: a new channel
          (an unused number, 8..15) that takes the notes of source channel "of"
          with from <= t < until (file ticks) and lo <= note <= hi.  It starts
          with the source's automatic patch, and has its own voices, overrides
          and removed notes (k still counts the SOURCE channel's note-ons).
          "len" caps the note length in ticks; "cut": true ends every note at
          "until" at the latest.  Use: one part of a song needs
          other routing than the rest; a channel carries two parts.
          List derived channels AFTER the others in "voices", so ranks of the
          rest do not move.
chords    Same-tick collisions on one voice keep ONE note, never a 0-length
          flicker: "top" keeps the highest pitch of the higher-priority
          channel (default), "last" keeps the last in stream order.

Everything game-specific is data: sound ids and channel numbers come from
the curation file and the original resources.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import bisect
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

HERE = TOOLS
sys.path.insert(0, str(HERE))
import adlib_pitch                                   # noqa: E402
import imuse_ir                                      # noqa: E402
import adlib_clock                                   # noqa: E402
from map_adlib_to_sid import map_instrument          # noqa: E402
from downmix_to_sid_voices import route_channels, ARCHETYPE_PRIORITY  # noqa: E402

VOICES = ("V1", "V2", "V3")
WAVEFORMS = ("triangle", "saw", "pulse", "noise")


# ------------------------------------------------------------------ tracks

def room_names(unpacked: Path) -> Dict[int, str]:
    p = unpacked / "roomnames.xml"
    if not p.exists():
        return {}
    return {int(a): b for a, b in
            re.findall(r"<id>(\d+)</id>\s*<name>([^<]*)</name>", p.read_text())}


IMUSE_MIN_SECONDS = 15.0     # below this an iMUSE sound is a jingle or an effect


def list_imuse_tracks(base: Path, names: Dict[int, str], every: bool = False) -> List[Dict]:
    """Unique iMUSE songs (ADL.dmp, unpack_v5.py) with a track long enough to be music;
    the curation file's "focus" ids come first, and always show.  every: the short ones
    too, for a cart whose scripts start them."""
    focus = [int(i) for i in load_curation(base).get("focus", [])]
    seen: Dict[bytes, Dict] = {}
    rows = []
    for adl in sorted((base / "unpacked").glob("*/LE/LF_*/SO_*/ADL.dmp")):
        raw = adl.read_bytes()
        so = int(re.search(r"SO_(\d+)", str(adl)).group(1))
        room = int(re.search(r"LF_(\d+)", str(adl)).group(1))
        if raw[8:] in seen:
            seen[raw[8:]]["dups"].append(so)
            seen[raw[8:]]["dup_rooms"][so] = room
            continue
        song = imuse_ir.load_song(adl, so)
        seconds = max(r["seconds"] for r in imuse_ir.track_rows(song))
        if not every and so not in focus and seconds < IMUSE_MIN_SECONDS:
            continue
        row = {"id": so, "room": room, "name": names.get(room, "?"), "ad": str(adl),
               "dups": [], "dup_rooms": {}, "ir": f"imuse:{so}", "format": "imuse",
               "focus": so in focus}
        seen[raw[8:]] = row
        rows.append(row)
    return sorted(rows, key=lambda r: (r["id"] not in focus, r["id"]))


def list_tracks(base: Path, every: bool = False) -> List[Dict]:
    """Unique music resources: AD.dmp with the $80 music flag, plus iMUSE songs."""
    unpacked = base / "unpacked"
    names = room_names(unpacked)
    seen: Dict[bytes, Dict] = {}
    rows = []
    for ad in sorted(unpacked.glob("*/LE/LF_*/SO_*/AD.dmp")):
        raw = ad.read_bytes()
        if len(raw) < 9 or raw[8] != 0x80:
            continue
        room = int(re.search(r"LF_(\d+)", str(ad)).group(1))
        so = int(re.search(r"SO_(\d+)", str(ad)).group(1))
        key = raw[6:]
        if key in seen:
            seen[key]["dups"].append(so)
            seen[key]["dup_rooms"][so] = room
            continue
        row = {"id": so, "room": room, "name": names.get(room, "?"),
               "ad": str(ad), "dups": [], "dup_rooms": {},
               "ir": str(base / "ir" / "sounds" / f"LF_{room:03d}" / f"SO_{so:03d}.json")}
        seen[key] = row
        rows.append(row)
    rows.sort(key=lambda r: r["id"])
    return rows + list_imuse_tracks(base, names, every)


def load_ir(track: Dict, smf_track: int = 0) -> Dict:
    if track.get("format") == "imuse":
        song = imuse_ir.load_song(track["ad"], track["id"])
        return imuse_ir.build_ir(song, smf_track, track["ad"])
    p = Path(track["ir"])
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, str(HERE / "audio/parse_adlib_sound.py"),
                        track["ad"], "--out", str(p), "--quiet"],
                       check=True, capture_output=True)
    ir = json.loads(p.read_text())
    # Player_AD's clock is per game (adlib_clock.py): Loom's tempo events and
    # timer constants.  Untagged = the constant-rate MI1 clock, unchanged.
    kind = adlib_clock.game_clock(Path(track["ad"]))
    if kind:
        ir["adlib_clock"] = kind
    return ir


def sec_per_unit(ir: Dict) -> float:
    """Seconds per file tick.  With a declared clock (Loom) the rate changes
    at tempo events; this is the track's average, for displays and envelope
    lengths.  Frame placement uses adlib_clock.Clock directly."""
    clk = adlib_clock.clock_of(ir)
    if clk is not None:
        dur = ir["stats"]["duration_ticks"]
        return clk.sec(dur) / dur if dur else clk.spu[0]
    return 128.0 / (472.0 * ir["header"]["ticks"])


# ---------------------------------------------------------------- channels

def channel_info(ir: Dict) -> Dict[int, Dict]:
    """Active source channels -> what the curator shows about them."""
    ticks = ir["header"]["ticks"]
    out = {}
    for ins in ir["instruments"]:
        m = map_instrument(ins, ir["events"], ticks)
        if m["archetype"] == "INACTIVE":
            continue
        ch = ins["channel"]
        notes = [e["note"] for e in ir["events"]
                 if e["type"] == "note_on" and e["channel"] == ch]
        raw = bytes.fromhex(ins["raw"])
        sp = m["sid_patch"]
        out[ch] = {
            "channel": ch,
            "archetype": m["archetype"],
            "count": len(notes),
            "lo": min(notes), "hi": max(notes),
            "auto": {"waveform": sp["waveform"],
                     "adsr": [sp["attack"], sp["decay"], sp["sustain"], sp["release"]]},
            "car_mult": adlib_pitch.carrier_mult(raw),
            "patch": m["adlib_summary"],
            "sid_patch": sp,
        }
        if str(ch) in ir.get("silent", {}):
            out[ch]["silent"] = ir["silent"][str(ch)]
    return out


def derive_ir(ir: Dict, entry: Dict) -> Dict:
    """The IR with the entry's derived channels split off.  Events carry
    k = the source channel's note-on index, so removals stay stable."""
    der = entry.get("derived") or {}
    if not der:
        return ir
    rules = sorted((int(c), d) for c, d in der.items())
    events, kcount, open_on = [], {}, {}
    for e in ir["events"]:
        e = dict(e)
        if e["type"] == "note_on":
            src = e["channel"]
            e["k"] = kcount.get(src, 0)
            kcount[src] = e["k"] + 1
            cap = None
            for c, d in rules:
                if (d["of"] == src and d["from"] <= e["t"]
                        and (d["until"] is None or e["t"] < d["until"])
                        and d["lo"] <= e["note"] <= d["hi"]):
                    e["channel"] = c
                    ends = [e["t"] + d["len"]] if d["len"] is not None else []
                    if d["cut"] and d["until"] is not None:
                        ends.append(d["until"])
                    cap = min(ends, default=None)
                    break
            open_on.setdefault((src, e["note"]), []).append((e["channel"], cap))
        elif e["type"] == "note_off":
            lst = open_on.get((e["channel"], e["note"]))
            if lst:
                c, cap = lst.pop(0)
                e["channel"] = c
                if cap is not None:
                    e["t"] = min(e["t"], cap)
        events.append(e)
    events.sort(key=lambda e: e["t"])          # stable; only "len" and "cut" move events
    have = {i["channel"]: i for i in ir["instruments"]}
    for c, d in rules:
        if c in have or not 0 <= c <= 15 or d["of"] not in have:
            raise ValueError(f"derived channel {c} of {d['of']}: number in use or no source")
    return dict(ir, events=events, instruments=ir["instruments"] + [
        dict(have[d["of"]], channel=c) for c, d in rules])


def base_channel(entry: Dict, ch: int) -> int:
    d = (entry.get("derived") or {}).get(str(ch))
    return d["of"] if d else ch


def entry_channel_info(ir: Dict, entry: Dict) -> Dict[int, Dict]:
    """channel_info plus the entry's derived channels.  Patches are always the
    SOURCE channel's: an envelope fit must not move when notes are split off."""
    info = channel_info(ir)
    der = entry.get("derived") or {}
    if der:
        ev = derive_ir(ir, entry)["events"]
        for c, d in der.items():
            notes = [e["note"] for e in ev if e["type"] == "note_on" and e["channel"] == int(c)]
            if d["of"] in info and notes:
                info[int(c)] = dict(info[d["of"]], channel=int(c), count=len(notes),
                                    lo=min(notes), hi=max(notes))
        for c in list(info):
            notes = [e["note"] for e in ev if e["type"] == "note_on" and e["channel"] == c]
            if notes:
                info[c] = dict(info[c], count=len(notes), lo=min(notes), hi=max(notes))
    return info


def from_downmix_args(cfg: Dict) -> Optional[Dict]:
    """Translate a music_downmix.json pinned-dedicated entry (CLI args) into
    a curation entry: --keep channels rank 1 on V1..V3, --vN-fill channels
    rank 2 on voice N, --drop channels on no voice."""
    if cfg.get("policy") != "pinned-dedicated":
        return None
    a = cfg.get("args", [])
    opts = {a[i]: a[i + 1] for i in range(0, len(a) - 1, 2)}
    chans = lambda s: [int(x.strip().lower().replace("ch", ""))
                       for x in (s or "").split(",") if x.strip()]
    voices = {v: [] for v in VOICES}
    for v, c in zip(VOICES, chans(opts.get("--keep"))):
        voices[v].append(c)
    for i, v in enumerate(VOICES):
        voices[v] += chans(opts.get(f"--v{i + 1}-fill"))
    return {"voices": voices, "removed": {}, "channels": {}, "chords": "top"}


def song_ir(track: Dict) -> Dict:
    """The IR of the song's fullest track: some songs' track 0 is only a stub the scripts
    jump out of, and a mix built from it would route none of the music."""
    if track.get("format") != "imuse":
        return load_ir(track, 0)
    song = imuse_ir.load_song(track["ad"], track["id"])
    irs = [imuse_ir.build_ir(song, n, track["ad"]) for n in range(len(song.tracks))]
    return max(irs, key=lambda ir: (ir["stats"]["note_on"], -ir.get("track", 0)))


def default_entry(ir: Dict, downmix_cfg: Optional[Dict] = None) -> Dict:
    """Start from the hand-picked music_downmix.json variant when it is a
    pinned-dedicated one, else from the automatic routing: per voice, its
    channels in archetype-priority order."""
    if downmix_cfg:
        e = from_downmix_args(downmix_cfg)
        if e:
            return e
    ticks = ir["header"]["ticks"]
    mapped = [m for m in (map_instrument(i, ir["events"], ticks)
                          for i in ir["instruments"])
              if m["archetype"] != "INACTIVE"
              and str(m["channel"]) not in ir.get("silent", {})]
    _routing, inverse = route_channels(mapped)
    arch = {m["channel"]: m["archetype"] for m in mapped}
    voices = {v: sorted(inverse.get(v, []),
                        key=lambda c: -ARCHETYPE_PRIORITY.get(arch[c], 2))
              for v in VOICES}
    return {"voices": voices, "removed": {}, "channels": {}, "chords": "top"}


def _removed_key(key) -> str:
    return ":".join(str(int(p)) for p in str(key).split(":"))


def removed_notes(entry: Dict, smf_track: int = 0) -> set:
    """(channel, k) removed from this SMF track; a bare channel is the main one."""
    out = set()
    for key, ks in entry["removed"].items():
        parts = str(key).split(":")
        trk, ch = (0, parts[0]) if len(parts) == 1 else parts
        if int(trk) == smf_track:
            out.update((int(ch), k) for k in ks)
    return out


def normalize(entry: Dict) -> Dict:
    e = {"voices": {v: [int(c) for c in entry.get("voices", {}).get(v, [])]
                    for v in VOICES},
         "removed": {_removed_key(c): sorted({int(k) for k in ks})
                     for c, ks in entry.get("removed", {}).items() if ks},
         "channels": {}, "chords": entry.get("chords", "top")}
    for c, o in entry.get("channels", {}).items():
        o2 = {}
        if o.get("waveform") in WAVEFORMS:
            o2["waveform"] = o["waveform"]
        if int(o.get("octave", 0) or 0):
            o2["octave"] = max(-3, min(3, int(o["octave"])))
        if o.get("adsr") and len(o["adsr"]) == 4:
            o2["adsr"] = [max(0, min(15, int(x))) for x in o["adsr"]]
        for flag in ("arp", "vibrato", "pwm", "soft"):
            if o.get(flag):
                o2[flag] = True
        if o.get("velocity") and len(o["velocity"]) == 4:
            o2["velocity"] = [float(x) if i == 1 else int(x)
                              for i, x in enumerate(o["velocity"])]
        if o2:
            e["channels"][str(int(c))] = o2
    der = {str(int(c)): {"of": int(d["of"]), "from": int(d.get("from", 0)),
                         "until": None if d.get("until") is None else int(d["until"]),
                         "lo": int(d.get("lo", 0)), "hi": int(d.get("hi", 127)),
                         "len": None if d.get("len") is None else int(d["len"]),
                         "cut": bool(d.get("cut"))}
           for c, d in (entry.get("derived") or {}).items()}
    if der:
        e["derived"] = der
    if entry.get("notes"):
        e["notes"] = str(entry["notes"])
    return e


# ---------------------------------------------------------------- simulate

def simulate(ir: Dict, entry: Dict) -> Tuple[List[Dict], List[Dict]]:
    """-> (voice_events, notes).

    notes: one row per source note_on, {ch, k, note, t0, t1, status, voice,
    end}.  status: kept | shortened (cut by a later note) | arp (plays
    inside another note's arpeggiated chord) | cut (lost a same-tick
    collision) | dropped (no voice could take it) | removed | unrouted
    (channel on no voice).  end = when it actually stopped
    sounding on the SID (t units)."""
    entry = normalize(entry)
    ir = derive_ir(ir, entry)
    voices = entry["voices"]
    removed = removed_notes(entry, ir.get("track", 0))
    rank = {v: {c: i for i, c in enumerate(voices[v])} for v in VOICES}
    chords_top = entry["chords"] != "last"
    arp_ch = {int(c) for c, o in entry["channels"].items() if o.get("arp")}
    chord: Dict[int, List[int]] = {}      # holder note index -> members

    # identity: k = per-channel note_on index in stream order; pair offs
    notes: List[Dict] = []
    kcount: Dict[int, int] = {}
    open_on: Dict[Tuple[int, int], List[int]] = {}
    seq = []
    for e in ir["events"]:
        if e["type"] == "note_on":
            ch = e["channel"]
            k = e.get("k", kcount.get(ch, 0))
            kcount[ch] = k + 1
            row = {"ch": ch, "k": k, "note": e["note"], "vel": e.get("vel", 0),
                   "t0": e["t"], "t1": None, "status": None, "voice": None,
                   "end": None}
            notes.append(row)
            open_on.setdefault((ch, e["note"]), []).append(len(notes) - 1)
            seq.append(("on", e["t"], len(notes) - 1))
        elif e["type"] == "note_off":
            lst = open_on.get((e["channel"], e["note"]))
            if lst:
                i = lst.pop(0)
                notes[i]["t1"] = e["t"]
                seq.append(("off", e["t"], i))
    total = ir["stats"]["duration_ticks"]
    for n in notes:
        if n["t1"] is None:
            n["t1"] = total
    # offs before ons at the same tick (AdLib frees, then allocates)
    seq.sort(key=lambda s: (s[1], 0 if s[0] == "off" else 1))

    # per channel, the onset ticks of its live notes: the free-voice
    # tie-break looks ahead for the next note that would preempt us
    onsets: Dict[int, List[int]] = {}
    for n in notes:
        if (n["ch"], n["k"]) not in removed:
            onsets.setdefault(n["ch"], []).append(n["t0"])
    for lst in onsets.values():
        lst.sort()

    def next_preempt(v, ch, t):
        """First tick >= t at which a channel outranking ch on v starts."""
        best = float("inf")
        for c, r in rank[v].items():
            if r < rank[v][ch] and c in onsets:
                lst = onsets[c]
                j = bisect.bisect_left(lst, t)
                if j < len(lst):
                    best = min(best, lst[j])
        return best

    holder: Dict[str, Optional[int]] = {v: None for v in VOICES}
    out: List[Optional[Dict]] = []
    on_slot: Dict[int, int] = {}

    def emit_off(v, t, reason):
        i = holder[v]
        out.append({"t": t, "voice": v, "type": "note_off",
                    "channel": notes[i]["ch"], "note": notes[i]["note"],
                    "reason": reason})
        notes[i]["end"] = t
        for m in chord.get(i, ()):
            notes[m]["end"] = t
        holder[v] = None

    for kind, t, i in seq:
        n = notes[i]
        ch = n["ch"]
        if kind == "off":
            for v in VOICES:
                if holder[v] == i:
                    emit_off(v, t, "note_off")
            continue
        if (ch, n["k"]) in removed:
            n["status"] = "removed"
            continue
        cands = [v for v in VOICES if ch in rank[v]]
        if not cands:
            n["status"] = "unrouted"
            continue
        # rank ties: the voice whose higher-ranked channels play again
        # latest, so the note is not preempted at once while another
        # equally good voice sits idle
        free = sorted((v for v in cands if holder[v] is None),
                      key=lambda v: (rank[v][ch], -next_preempt(v, ch, t),
                                     VOICES.index(v)))
        target = free[0] if free else None
        if target is None:
            ok = [v for v in cands
                  if rank[v][ch] <= rank[v].get(notes[holder[v]]["ch"], 99)]
            if ok:
                # take the voice whose holder matters least, then the oldest
                target = min(ok, key=lambda v: (-rank[v].get(notes[holder[v]]["ch"], 99),
                                                notes[holder[v]]["t0"]))
        if target is None:
            n["status"] = "dropped"
            continue
        h = holder[target]
        if (h is not None and notes[h]["t0"] == t and ch in arp_ch
                and notes[h]["ch"] in arp_ch and len(chord.get(h, ())) < 2
                and n["note"] not in [notes[m]["note"] for m in chord.get(h, ())]
                and n["note"] != notes[h]["note"]):
            # same-tick collision between arp channels: join the chord
            chord.setdefault(h, []).append(i)
            n["status"], n["voice"] = "arp", target
            continue
        if h is not None and notes[h]["t0"] == t:
            # same-tick collision: exactly one note survives
            hn = notes[h]
            keep_old = (chords_top and hn["ch"] == ch and hn["note"] > n["note"])
            if keep_old:
                n["status"] = "cut"
                continue
            out[on_slot.pop(h)] = None
            hn["status"], hn["voice"], hn["end"] = "cut", None, None
            for m in chord.pop(h, ()):
                notes[m]["status"], notes[m]["voice"], notes[m]["end"] = "cut", None, None
            holder[target] = None
        elif h is not None:
            notes[h]["status"] = "shortened"
            emit_off(target, t, "preempt")
        holder[target] = i
        n["status"], n["voice"] = "kept", target
        on_slot[i] = len(out)
        out.append({"t": t, "voice": target, "type": "note_on", "channel": ch,
                    "note": n["note"], "vel": n["vel"], "k": n["k"]})
    for v in VOICES:
        if holder[v] is not None:
            emit_off(v, total, "song_end")
    for h, members in chord.items():
        if h in on_slot:
            out[on_slot[h]]["arp_src"] = [[notes[m]["ch"], notes[m]["note"]]
                                          for m in members]
    return [e for e in out if e is not None], notes


# ---------------------------------------------------------------- timeline

def patch_for(info: Dict, override: Dict) -> Dict:
    p = dict(info["sid_patch"])
    if override.get("waveform"):
        p["waveform"] = override["waveform"]
    if override.get("adsr"):
        p["attack"], p["decay"], p["sustain"], p["release"] = override["adsr"]
    for key, name in (("vibrato", "vibrato"), ("pwm", "pwm_sweep"), ("soft", "soft_start")):
        if override.get(key):
            p[name] = True
    return p


def timeline(ir: Dict, entry: Dict, ir_path: str) -> Dict:
    entry = normalize(entry)
    events, notes = simulate(ir, entry)
    pitch = adlib_pitch.annotate(events, derive_ir(ir, entry))
    patches = adlib_pitch.channel_patches(derive_ir(ir, entry))
    model = ir.get("pitch_model", adlib_pitch.PITCH_MODEL)

    def fold(n):
        while n > adlib_pitch.SID_MAX_NOTE:
            n -= 12
        while n < 0:
            n += 12
        return n

    def octave(ch):
        return 12 * entry["channels"].get(str(ch), {}).get("octave", 0)

    for e in events:
        vel = entry["channels"].get(str(e["channel"]), {}).get("velocity")
        if e["type"] == "note_on" and vel:
            e["sustain"] = max(vel[2], min(vel[3], int(vel[0] + e["vel"] / vel[1])))
        if e["type"] == "note_on":
            e["sid_note"] = fold(e["sid_note"] + octave(e["channel"]))
            if e.get("arp_src"):
                # each member keeps its own channel's pitch mapping; the
                # chord plays lowest first (a rising arpeggio)
                notes_ = {e["sid_note"]} | {
                    fold(adlib_pitch.sid_note(n, patches[c], model) + octave(c))
                    for c, n in e.pop("arp_src")}
                chord_ = sorted(notes_)[:3]
                e["sid_note"] = chord_[0]
                if len(chord_) > 1:
                    e["arp"] = chord_[1:]
    info = entry_channel_info(ir, entry)
    played = {v: sorted({e["channel"] for e in events
                         if e["type"] == "note_on" and e["voice"] == v})
              for v in VOICES}
    return {
        "version": "1.0", "type": "sid_voice_timeline",
        "metadata": {"source_ir": ir_path, "tool": "music_curation.py",
                     "policy": "curated", "curation": entry,
                     "pitch": pitch},
        "voice_assignments": {
            v: {"channels": entry["voices"][v],
                "patches": {str(c): patch_for(info[c], entry["channels"].get(str(c), {}))
                            for c in sorted(set(played[v]) | set(entry["voices"][v]))
                            if c in info}}
            for v in VOICES},
        "events": events,
        "stats": summarize(notes),
    }


def summarize(notes: List[Dict]) -> Dict:
    by = {}
    for n in notes:
        s = by.setdefault(n["ch"], {})
        s[n["status"]] = s.get(n["status"], 0) + 1
    tot = {}
    for n in notes:
        tot[n["status"]] = tot.get(n["status"], 0) + 1
    return {"by_channel": {str(c): v for c, v in sorted(by.items())}, "total": tot}


# ---------------------------------------------------------------- rendering

def fmtb_side(ir: Dict) -> Dict:
    """Format B track parameters from the AdLib header.  timer_rate =
    VAR_MUSIC_TIMER increments per 50 Hz frame (Player_AD bumps the engine
    timer every 121 player ticks of 472*ticks/256 Hz).  An iMUSE song loops to
    the point after its intro, and scripts get no music timer from it."""
    if "timing" in ir:
        loop_t = ir["header"]["loop_t"]
        return {"frames": int(round(track_seconds(ir) * 50)),
                "loop_frame": None if loop_t is None
                else int(round(loop_t * sec_per_unit(ir) * 50)),
                "timer_rate": 0, "steal_voice": 2}
    clk = adlib_clock.clock_of(ir)
    # Player_AD bumps the music timer every 121 steps; a declared clock's
    # step rate is the one in force at the start (after Loom's opening tempo).
    steps = (clk.steps_per_sec(0) if clk is not None
             else 472.0 * ir["header"]["ticks"] / 256)
    return {"frames": int(round(track_seconds(ir) * 50)) + 1,
            "loop_frame": adlib_loop_frame(ir, clk),
            "timer_rate": steps / 121 / 50,
            "steal_voice": 2}


def adlib_loop_frame(ir: Dict, clk) -> Optional[int]:
    """Where a looping Player_AD song re-enters: the frame of its FIRST note,
    not frame 0.  The 40-step wait before the first event is the player's own
    start-up delay (Player_AD::startMusic `_nextEventTimer = 40`; the IR puts
    it on event 0, parse_adlib_sound.py IMPLICIT_FIRST_DELTA), not song data:
    at end-of-track a looping song jumps to its loop start with
    `_nextEventTimer = 0` and plays the first notes on the same tick.  Looping
    to 0 replayed the wait at every seam, 3-5 frames of silence in all twelve
    looping MI1 songs (the Scumm Bar, the circus tent and the voodoo lady's
    were reported).  The header's loop offset is 0 in every MI1
    song; a nonzero one is not modelled (it never was)."""
    if not ir["header"]["looping"]:
        return None
    first = min((e["t"] for e in ir["events"]
                 if e["type"] in ("note_on", "note_off")), default=0)
    if clk is not None:
        return clk.frame(first)
    import formatb
    return formatb.music_tick_to_frame(first, formatb.music_tick_hz(ir["header"]["ticks"]))


def encode_fmtb(tl: Dict, ir: Dict) -> bytes:
    import formatb
    data, _ = formatb.encode_track(tl, ir, fmtb_side(ir), use_calls=True)
    return data


def build_psid(tl: Dict, ir: Dict, out_sid: str) -> int:
    """Format B PSID whose player is the cart driver's 6502 core, so a
    preview is exactly what the cart plays.  -> track size in bytes."""
    sys.path.insert(0, str(HERE / "audio/sid"))
    from build_fmtb_psid import build
    data = encode_fmtb(tl, ir)
    build(data, out_sid)
    return len(data)


def render_sid(sid: str, wav: str, seconds: float, mute_voices=(),
               fast: bool = False, model: str = None) -> None:
    """fast: reSID with fast resampling, ~4x quicker than the default
    reSIDfp; good enough for auditioning choices.  model: force "6581" or "8580"."""
    cmd = ["sidplayfp", "-q", "-vp", f"-t{max(1, int(seconds + 0.99))}", f"-w{wav}"]
    if fast:
        cmd += ["--resid", "-rif"]
    cmd += [f"-u{v}" for v in mute_voices]
    if model:
        cmd.append({"6581": "-mof", "8580": "-mnf"}[model])
    subprocess.run(cmd + [sid], check=True, capture_output=True)


def true_seconds(ir: Dict) -> float:
    """Length on Player_AD's own clock: each nonzero delta d waits
    max(d >> 1, 1) player ticks (the pipeline times from raw t instead).  iMUSE
    times from t, as the pipeline does; so does a declared clock (Loom)."""
    if "timing" in ir or adlib_clock.clock_of(ir) is not None:
        return track_seconds(ir)
    ticks = sum(0 if e["delta"] == 0 else max(e["delta"] >> 1, 1)
                for e in ir["events"])
    return ticks * 256.0 / (472.0 * ir["header"]["ticks"])


def track_seconds(ir: Dict, loop_extra: float = 0.0) -> float:
    clk = adlib_clock.clock_of(ir)
    if clk is not None:
        return clk.sec(ir["stats"]["duration_ticks"]) + loop_extra
    return ir["stats"]["duration_ticks"] * sec_per_unit(ir) + loop_extra


# ------------------------------------------------------------- persistence

def _gp_for(base: Path):
    from game_paths import GamePaths
    return GamePaths(Path(base).name)


def curation_path(base: Path, write: bool = False) -> Path:
    """The saved music curation: a recipe file (plan M6), the topmost
    recipe's copy; `write` = where the curator saves (the top recipe)."""
    gp = _gp_for(base)
    return gp.recipe_write_path("music_curation.json") if write else gp.music_curation


def downmix_path(base: Path) -> Path:
    """The curator's per-track downmix choices (a recipe file, plan M6)."""
    return _gp_for(base).music_downmix


def load_curation(base: Path) -> Dict:
    p = curation_path(base)
    if p.exists():
        return json.loads(p.read_text())
    return {"comment": [
        "Music curation, written by tools/curation/music_curate.py.",
        "Schema: tools/audio/music_curation.py.  One entry per sound id; a track",
        "without an entry uses the automatic downmix."],
        "tracks": {}}


def save_entry(base: Path, sound_id: int, entry: Optional[Dict]) -> None:
    cur = load_curation(base)
    if entry is None:
        cur["tracks"].pop(str(sound_id), None)
    else:
        cur["tracks"][str(sound_id)] = normalize(entry)
    cur["tracks"] = dict(sorted(cur["tracks"].items(), key=lambda kv: int(kv[0])))
    p = curation_path(base, write=True)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cur, indent=2) + "\n")
    tmp.replace(p)


# --------------------------------------------------------------------- CLI

def main():
    import argparse
    from game_paths import GamePaths, add_game_arg
    ap = argparse.ArgumentParser(
        description="Build a PSID from the saved music curation "
                    "(data/<game>/music_curation.json).")
    add_game_arg(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="tracks and whether they are curated")
    b = sub.add_parser("build", help="curated (or automatic) track -> Format B PSID")
    b.add_argument("sound_id", type=int)
    b.add_argument("out", help="output .sid")
    b.add_argument("--timeline", help="also write the voice timeline JSON here")
    b.add_argument("--fmtb", help="also write the raw Format B track here")
    args = ap.parse_args()
    base = GamePaths(args.game).base
    tracks = {t["id"]: t for t in list_tracks(base)}
    cur = load_curation(base)["tracks"]
    if args.cmd == "list":
        for i, t in tracks.items():
            print(f"SO_{i:03d} {t['name']:<10} {'curated' if str(i) in cur else 'auto'}")
        return
    t = tracks[args.sound_id]
    ir = load_ir(t)
    dm = downmix_path(base)
    dcfg = json.loads(dm.read_text()).get(str(args.sound_id)) if dm.exists() else None
    entry = cur.get(str(args.sound_id)) or default_entry(ir, dcfg)
    tl = timeline(ir, entry, t["ir"])
    if args.timeline:
        Path(args.timeline).write_text(json.dumps(tl, indent=2))
    size = build_psid(tl, ir, args.out)
    if args.fmtb:
        Path(args.fmtb).write_bytes(encode_fmtb(tl, ir))
    print(f"{args.out}: SO_{args.sound_id:03d} Format B {size} B "
          f"({'curated' if str(args.sound_id) in cur else 'automatic'}) "
          f"{tl['stats']['total']}")


if __name__ == "__main__":
    main()
