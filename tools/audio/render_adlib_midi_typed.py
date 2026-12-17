#!/usr/bin/env python3
"""Render parsed AdLib sound IR to MIDI with each channel's GM patch
chosen from the heuristic SID waveform mapping.

Companion to render_adlib_midi.py (which uses one neutral patch on every
channel for parser validation). This version is for *spot-checking the
cluster claims by ear*: every channel gets a GM patch picked to mimic
the SID waveform our heuristic proposes for it. If the rendered result
sounds plausibly like the original through these substitutes, the
cluster classifications are landing.

Mapping (chosen so each SID waveform has the closest distinctive GM
patch — not for fidelity, just for character):

    SID noise    -> MIDI channel 9 (percussion) with note remapped by
                    AdLib note range: low -> bass drum, mid -> snare,
                    high -> hi-hat. Drives home "this slot is rhythmic
                    not melodic".
    SID triangle -> GM 73 (Flute) — soft, mostly fundamental.
    SID saw      -> GM 81 (Lead 2 / sawtooth) — direct waveform match.
    SID pulse    -> GM 80 (Lead 1 / square) — close to a 50% pulse.

This is not how the eventual SID driver will sound; it's just a
character-level proxy in a synth a human can hear right now.

Usage:
    python3 tools/audio/render_adlib_midi_typed.py data/ir/sounds/LF_028/SO_101.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from typing import Dict, List

sys.path.insert(0, str(TOOLS))
from render_adlib_midi import (
    vlq, meta_event, track_name_meta, tempo_meta, end_of_track_meta,
    build_mtrk, build_header, compute_tempo_us,
    ADLIB_CALLBACK_HZ, ADLIB_TICK_LIMIT, NON_LOOM_VLQ_SHIFT,
    DEFAULT_PPQN, derive_out_path,
)
from map_adlib_to_sid import map_instrument


# SID waveform -> (gm_program, midi_channel_class)
# midi_channel_class: 'melodic' = pick a non-9 MIDI channel
#                     'percussion' = MIDI channel 9 with drum-kit note remap
WAVEFORM_TO_GM = {
    "triangle":  (73, "melodic"),    # Flute
    "saw":       (81, "melodic"),    # Lead 2 (sawtooth)
    "pulse":     (80, "melodic"),    # Lead 1 (square)
    "noise":     (0,  "percussion"), # GM percussion (program ignored on ch 9)
}


def adlib_note_to_drum(note: int) -> int:
    """Map AdLib note number to a GM percussion note that conveys range."""
    if note < 50:
        return 36   # Bass Drum 1
    if note < 65:
        return 38   # Acoustic Snare
    if note < 75:
        return 42   # Closed Hi-Hat
    return 49       # Crash Cymbal 1


def derive_typed_out_path(ir_path: str) -> str:
    """Mirror IR path, append _typed suffix to MIDI output."""
    base = derive_out_path(ir_path)
    if base.endswith(".mid"):
        return base[:-4] + "_typed.mid"
    return base + "_typed"


def build_channel_track_typed(midi_channel: int, channel_events: List[Dict],
                              track_name: str, program: int,
                              note_remap=None) -> bytes:
    body = bytearray()
    body += vlq(0) + track_name_meta(track_name)
    if note_remap is None:
        # Only emit a program change for melodic channels (percussion ignores it)
        body += vlq(0) + bytes([0xC0 | midi_channel, program & 0x7F])
    last_t = 0
    for e in channel_events:
        delta = e["t"] - last_t
        note = e["note"]
        if note_remap is not None:
            note = note_remap(note)
        if e["type"] == "note_on":
            body += vlq(delta) + bytes([0x90 | midi_channel, note & 0x7F, e["vel"] & 0x7F])
        elif e["type"] == "note_off":
            body += vlq(delta) + bytes([0x80 | midi_channel, note & 0x7F, 0x40])
        else:
            continue
        last_t = e["t"]
    body += vlq(0) + end_of_track_meta()
    return build_mtrk(bytes(body))


def render_typed(ir: Dict, out_path: str, ppqn: int) -> Dict:
    events = ir["events"]
    note_events = [e for e in events if e["type"] in ("note_on", "note_off")]
    channels = sorted({e["channel"] for e in note_events})

    per_ch: Dict[int, List[Dict]] = {c: [] for c in channels}
    for e in note_events:
        per_ch[e["channel"]].append(e)

    # Map each AdLib channel to its proposed SID waveform
    instr_for: Dict[int, Dict] = {}
    for ins in ir["instruments"]:
        instr_for[ins["channel"]] = ins
    archetype_for: Dict[int, str] = {}
    waveform_for: Dict[int, str] = {}
    for c in channels:
        ins = instr_for.get(c)
        if ins is None:
            archetype_for[c] = "UNKNOWN"
            waveform_for[c] = "triangle"
            continue
        m = map_instrument(ins, events)
        archetype_for[c] = m["archetype"]
        waveform_for[c] = m["sid_patch"]["waveform"]

    adlib_ticks = ir["header"]["ticks"]
    tempo_us = compute_tempo_us(adlib_ticks, ppqn)
    end_t = ir["stats"]["duration_ticks"]

    # Conductor track
    title = os.path.splitext(os.path.basename(out_path))[0]
    body = bytearray()
    body += vlq(0) + track_name_meta(title)
    body += vlq(0) + tempo_meta(tempo_us)
    body += vlq(end_t) + end_of_track_meta()
    tracks = [build_mtrk(bytes(body))]

    # Allocate MIDI channels: percussion goes on 9, melodic uses 0..15 skipping 9
    midi_ch_for: Dict[int, int] = {}
    next_melodic = 0
    for c in channels:
        wf = waveform_for[c]
        program, kind = WAVEFORM_TO_GM.get(wf, (0, "melodic"))
        if kind == "percussion":
            midi_ch_for[c] = 9
        else:
            if next_melodic == 9:
                next_melodic = 10
            midi_ch_for[c] = next_melodic
            next_melodic += 1

    summary = []
    for c in channels:
        wf = waveform_for[c]
        arch = archetype_for[c]
        program, kind = WAVEFORM_TO_GM.get(wf, (0, "melodic"))
        track_name = f"ch{c} {arch} ({wf}->GM{program if kind=='melodic' else 'drums'})"
        if kind == "percussion":
            tracks.append(build_channel_track_typed(
                midi_ch_for[c], per_ch[c], track_name, program,
                note_remap=adlib_note_to_drum))
        else:
            tracks.append(build_channel_track_typed(
                midi_ch_for[c], per_ch[c], track_name, program,
                note_remap=None))
        summary.append({"adlib_ch": c, "archetype": arch, "waveform": wf,
                        "midi_ch": midi_ch_for[c], "gm_program": program,
                        "kind": kind})

    smf = build_header(len(tracks), ppqn)
    for t in tracks:
        smf += t

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(smf)

    return {
        "out": out_path,
        "ppqn": ppqn,
        "tempo_us": tempo_us,
        "duration_seconds": end_t * (ADLIB_TICK_LIMIT >> NON_LOOM_VLQ_SHIFT) /
                           (ADLIB_CALLBACK_HZ * adlib_ticks),
        "channel_summary": summary,
        "file_size": len(smf),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to IR JSON from parse_adlib_sound.py")
    ap.add_argument("--out", default=None,
                    help="output MIDI path (default: data/midi/<...>_typed.mid)")
    ap.add_argument("--ppqn", type=int, default=DEFAULT_PPQN)
    args = ap.parse_args()

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")

    out_path = args.out or derive_typed_out_path(args.ir)
    info = render_typed(ir, out_path, args.ppqn)

    print(f"Wrote {info['out']}  ({info['file_size']} bytes, "
          f"{info['duration_seconds']:.1f}s)")
    print(f"Channel mapping:")
    print(f"  {'AdLib':>5}  {'archetype':<16} {'waveform':<10} {'MIDI':>4}  GM")
    for r in info["channel_summary"]:
        gm = "drums" if r["kind"] == "percussion" else f"prog={r['gm_program']}"
        print(f"  {'ch'+str(r['adlib_ch']):>5}  {r['archetype']:<16} {r['waveform']:<10} "
              f"{'ch'+str(r['midi_ch']):>4}  {gm}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
