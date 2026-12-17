#!/usr/bin/env python3
"""Render a 3-voice SID-downmix timeline to MIDI for listening.

Consumes the voice-timeline IR produced by downmix_to_sid_voices.py and
emits a 3-track MIDI file — one MIDI track per SID voice — with each
voice's GM patch chosen from the SID waveform of whatever channel
currently owns the voice. Voice patches change at note-on time when the
source AdLib channel changes (V3 is a bus, so this happens often).

This is the listening sibling of render_adlib_midi_typed.py: that one
gives you the original 8 channels with character-mapped GM patches; this
one gives you the 3 voices the downmix produced. Comparing the two by
ear is the test of whether the downmix policy is doing OK.

GM mapping reused from render_adlib_midi_typed:
    SID noise    -> MIDI ch 9 percussion (drum kit, note remapped)
    SID triangle -> GM 73 (Flute)
    SID saw      -> GM 81 (Lead 2 sawtooth)
    SID pulse    -> GM 80 (Lead 1 square)

V1 and V2 always go to one melodic MIDI channel each. V3 is more
complex: it can host both percussion and melodic patches across
different note-ons. We emit V3 to channel 9 (drums) when the current
note's patch is noise, and to a melodic channel otherwise. The result
is that V3's part flips between drums and a synth lead — exactly what
the SID driver will be doing too.

Usage:
    python3 tools/audio/render_sid_voice_midi.py data/ir/sid_downmix/LF_028/SO_101.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from typing import Dict, List, Tuple

sys.path.insert(0, str(TOOLS))
from render_adlib_midi import (
    vlq, meta_event, track_name_meta, tempo_meta, end_of_track_meta,
    build_mtrk, build_header, compute_tempo_us,
    ADLIB_CALLBACK_HZ, ADLIB_TICK_LIMIT, NON_LOOM_VLQ_SHIFT,
    DEFAULT_PPQN,
)
from render_adlib_midi_typed import WAVEFORM_TO_GM, adlib_note_to_drum
from adlib_pitch import event_sid_note  # noqa: E402


VOICES = ("V1", "V2", "V3")
# V1, V2 melodic; V3 alternates between melodic & percussion. Reserve MIDI
# channels: 0 for V1, 1 for V2, 2 for V3-melodic, 9 for V3-percussion.
MIDI_CH_MELODIC = {"V1": 0, "V2": 1, "V3": 2}
MIDI_CH_PERCUSSION_V3 = 9


def resolve_target(voice_name: str, source_channel: int,
                   patches_by_channel: Dict[int, Dict]) -> Tuple[int, int, str]:
    """Return (midi_channel, gm_program, kind) for a note on this voice.

    V1 and V2 stay on their assigned melodic MIDI channel. V3 swings
    between its melodic channel and channel 9 (drums) per-note based on
    the source patch's waveform.
    """
    patch = patches_by_channel.get(source_channel, {})
    wf = patch.get("waveform", "triangle")
    program, kind = WAVEFORM_TO_GM.get(wf, (0, "melodic"))
    if voice_name == "V3" and kind == "percussion":
        return MIDI_CH_PERCUSSION_V3, program, kind
    return MIDI_CH_MELODIC[voice_name], program, "melodic"


def build_voice_track(voice_name: str, voice_events: List[Dict],
                      patches_by_channel: Dict[int, Dict]) -> bytes:
    """Single-pass MTrk emit. Tracks held (source_channel, source_note) ->
    (midi_channel, midi_note) so each note_off goes out on the same MIDI
    channel/note as its matching note_on.
    """
    body = bytearray()
    body += vlq(0) + track_name_meta(voice_name)
    last_t = 0
    held: Dict[Tuple[int, int], Tuple[int, int]] = {}
    current_program_per_ch: Dict[int, int] = {}    # midi_ch -> last program

    for e in voice_events:
        delta = e["t"] - last_t
        if e["type"] == "note_on":
            mch, prog, kind = resolve_target(voice_name, e["channel"], patches_by_channel)
            if kind == "melodic" and current_program_per_ch.get(mch) != prog:
                body += vlq(delta) + bytes([0xC0 | mch, prog & 0x7F])
                delta = 0
                current_program_per_ch[mch] = prog
            mnote = (adlib_note_to_drum(e["note"]) if kind == "percussion"
                     else event_sid_note(e))
            body += vlq(delta) + bytes([0x90 | mch, mnote & 0x7F, e["vel"] & 0x7F])
            held[(e["channel"], e["note"])] = (mch, mnote)
            last_t = e["t"]
        elif e["type"] == "note_off":
            key = (e["channel"], e["note"])
            if key in held:
                mch, mnote = held.pop(key)
            else:
                # No matching note_on emitted (shouldn't happen but defensive)
                mch, _, kind = resolve_target(voice_name, e["channel"], patches_by_channel)
                mnote = adlib_note_to_drum(e["note"]) if kind == "percussion" else e["note"]
            body += vlq(delta) + bytes([0x80 | mch, mnote & 0x7F, 0x40])
            last_t = e["t"]

    if held:
        # Defensive: emit a final off for anything left held so the file is
        # still well-formed if the simulator ever leaves dangling state.
        for (src_ch, src_note), (mch, mnote) in held.items():
            print(f"  warning: {voice_name} hanging note "
                  f"src=ch{src_ch}/n{src_note} midi=ch{mch}/n{mnote} — "
                  f"emitting tail-off",
                  file=sys.stderr)
            body += vlq(0) + bytes([0x80 | mch, mnote & 0x7F, 0x40])

    body += vlq(0) + end_of_track_meta()
    return build_mtrk(bytes(body))


def derive_out_path(ir_path: str) -> str:
    """data/ir/sid_downmix/LF_xxx/SO_yyy__<policy>.json
       -> data/midi/sid_downmix/LF_xxx/SO_yyy__<policy>.mid

    Preserves the __<policy> suffix verbatim so listeners can scan a
    directory and tell experiments apart at a glance.
    """
    norm = os.path.abspath(ir_path)
    parts = norm.split(os.sep)
    if "ir" in parts:
        i = parts.index("ir")
        parts[i] = "midi"
        out = os.sep.join(parts)
        if out.endswith(".json"):
            out = out[:-5] + ".mid"
        return out
    base = os.path.splitext(os.path.basename(ir_path))[0] + ".mid"
    from game_paths import GamePaths
    return str(GamePaths().base / "midi" / "sid_downmix" / base)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to voice-timeline IR JSON")
    ap.add_argument("--source-ir", default=None,
                    help="path to original AdLib IR (for ticks/tempo). "
                         "Default: read from voice-timeline metadata.")
    ap.add_argument("--out", default=None)
    ap.add_argument("--ppqn", type=int, default=DEFAULT_PPQN)
    args = ap.parse_args()

    with open(args.ir) as f:
        vir = json.load(f)
    if vir.get("type") != "sid_voice_timeline":
        sys.exit(f"expected type=sid_voice_timeline, got {vir.get('type')!r}")

    src_path = args.source_ir or vir.get("metadata", {}).get("source_ir")
    if not src_path:
        sys.exit("need source IR for tempo (use --source-ir)")
    with open(src_path) as f:
        src_ir = json.load(f)

    adlib_ticks = src_ir["header"]["ticks"]
    end_t = src_ir["stats"]["duration_ticks"]
    tempo_us = compute_tempo_us(adlib_ticks, args.ppqn)

    # Patches indexed by source AdLib channel. The IR stores per-voice
    # patches keyed by str(channel); flatten.
    patches_by_channel: Dict[int, Dict] = {}
    for v in VOICES:
        vinfo = vir["voice_assignments"][v]
        for ch_str, patch in vinfo.get("patches", {}).items():
            patches_by_channel[int(ch_str)] = patch

    # Split events per voice
    per_voice: Dict[str, List[Dict]] = {v: [] for v in VOICES}
    for e in vir["events"]:
        per_voice[e["voice"]].append(e)
    # Do NOT re-sort per_voice[v] here. The downmix simulator emits events
    # in the correct chronological order — including same-tick chains like
    # OFF(preempt), ON(new), OFF(preempt), ON(newer) when multiple note_ons
    # land on the same voice in one tick. Re-sorting with off-before-on
    # flips those chains and creates orphaned ON events that never see a
    # matching OFF, producing the "black MIDI" hanging-notes effect.

    # Conductor track
    title = os.path.splitext(os.path.basename(args.out or "downmix"))[0]
    body = bytearray()
    body += vlq(0) + track_name_meta(title)
    body += vlq(0) + tempo_meta(tempo_us)
    body += vlq(end_t) + end_of_track_meta()
    tracks = [build_mtrk(bytes(body))]

    for v in VOICES:
        tracks.append(build_voice_track(v, per_voice[v], patches_by_channel))

    smf = build_header(len(tracks), args.ppqn)
    for t in tracks:
        smf += t

    out_path = args.out or derive_out_path(args.ir)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(smf)

    duration_s = end_t * (ADLIB_TICK_LIMIT >> NON_LOOM_VLQ_SHIFT) / \
                 (ADLIB_CALLBACK_HZ * adlib_ticks)
    print(f"Wrote {out_path}  ({len(smf)} bytes, {duration_s:.1f}s, "
          f"{len(tracks)} tracks)")
    print(f"Voice event counts: " +
          ", ".join(f"{v}={len(per_voice[v])}" for v in VOICES))
    return 0


if __name__ == "__main__":
    sys.exit(main())
