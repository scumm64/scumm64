#!/usr/bin/env python3
"""Render parsed AdLib sound IR to a faithful multi-track MIDI file.

Reads the IR JSON produced by parse_adlib_sound.py and emits an SMF-1 file
with one MIDI track per used AdLib channel. No downmixing, no instrument
mapping — every channel keeps its events and gets a generic patch. The
goal is end-to-end parser validation: if this plays back like the
original, we know the IR is correct.

Tempo math:
    AdLib callback runs at 472 Hz. Music tick fires when the per-tick
    accumulator (`ticks` field, payload[3]) exceeds 256, so music tick
    rate = 472 * ticks / 256 Hz.

    But: after parsing each file delta as VLQ, the player applies
    `_nextEventTimer >>= 1` (non-Loom) — see player_ad.cpp:537. So one
    file-delta-unit corresponds to *half* a music tick, doubling the
    effective playback rate relative to a naive read. The IR preserves
    raw file deltas; we apply the divisor here.

    Effective rate (non-Loom): 472 * ticks / 128 Hz.
    1 file-delta-unit = 1 MIDI tick; tempo meta is set so MIDI playback
    matches the player's wall-clock pacing.

Output:
    data/midi/sounds/LF_xxx/SO_yyy.mid (mirrors the IR layout)

Usage:
    python3 tools/audio/render_adlib_midi.py data/ir/sounds/LF_028/SO_101.json
    python3 tools/audio/render_adlib_midi.py <ir.json> --out path.mid --ppqn 192
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from typing import Dict, List


ADLIB_CALLBACK_HZ = 472         # player_ad.cpp: AD_CALLBACK_FREQUENCY
ADLIB_TICK_LIMIT = 256          # player_ad.cpp: _timerLimit (non-Loom)
NON_LOOM_VLQ_SHIFT = 1          # player_ad.cpp:537: _nextEventTimer >>= 1
LOOM_VLQ_SHIFT = 2              # player_ad.cpp:537: _nextEventTimer >>= 2 (Loom)
DEFAULT_PPQN = 192


def vlq(value: int) -> bytes:
    """Standard MIDI variable-length quantity (7 bits per byte, MSB=continuation)."""
    if value < 0:
        raise ValueError(f"vlq cannot encode negative {value}")
    if value == 0:
        return b"\x00"
    out: List[int] = []
    while value > 0:
        out.append(value & 0x7F)
        value >>= 7
    out.reverse()
    for i in range(len(out) - 1):
        out[i] |= 0x80
    return bytes(out)


def meta_event(meta_type: int, data: bytes) -> bytes:
    return b"\xFF" + bytes([meta_type]) + vlq(len(data)) + data


def track_name_meta(name: str) -> bytes:
    return meta_event(0x03, name.encode("latin-1"))


def tempo_meta(us_per_quarter: int) -> bytes:
    return meta_event(0x51, us_per_quarter.to_bytes(3, "big"))


def end_of_track_meta() -> bytes:
    return meta_event(0x2F, b"")


def build_mtrk(body_with_deltas: bytes) -> bytes:
    return b"MTrk" + len(body_with_deltas).to_bytes(4, "big") + body_with_deltas


def build_header(num_tracks: int, ppqn: int) -> bytes:
    return (b"MThd"
            + (6).to_bytes(4, "big")
            + (1).to_bytes(2, "big")          # SMF format 1
            + num_tracks.to_bytes(2, "big")
            + ppqn.to_bytes(2, "big"))


def compute_tempo_us(adlib_ticks: int, ppqn: int, vlq_shift: int = NON_LOOM_VLQ_SHIFT) -> int:
    """Return microseconds-per-quarter so 1 MIDI tick == 1 file-delta-unit.

    The player divides each parsed VLQ by 2**vlq_shift (1 for non-Loom, 2 for
    Loom) before using it as a music-tick countdown. So one file-delta-unit
    in the IR corresponds to (256 >> vlq_shift) AdLib callback periods.
    """
    callbacks_per_unit = ADLIB_TICK_LIMIT / (1 << vlq_shift)   # 128 for non-Loom
    tick_period_us = callbacks_per_unit * 1_000_000 / (ADLIB_CALLBACK_HZ * adlib_ticks)
    return int(round(tick_period_us * ppqn))


def build_channel_track(midi_channel: int, channel_events: List[Dict],
                        track_name: str, program: int) -> bytes:
    """Emit a single MTrk for one AdLib channel.

    channel_events are pre-filtered note_on/note_off events for this channel,
    sorted by absolute t.
    """
    body = bytearray()
    # Track name at delta 0
    body += vlq(0) + track_name_meta(track_name)
    # Program change to generic patch
    body += vlq(0) + bytes([0xC0 | midi_channel, program & 0x7F])
    last_t = 0
    for e in channel_events:
        delta = e["t"] - last_t
        if delta < 0:
            raise ValueError(f"non-monotonic event time: {last_t} -> {e['t']}")
        if e["type"] == "note_on":
            body += vlq(delta) + bytes([0x90 | midi_channel, e["note"] & 0x7F, e["vel"] & 0x7F])
        elif e["type"] == "note_off":
            # AdLib doesn't carry meaningful note-off velocity; use standard 0x40
            body += vlq(delta) + bytes([0x80 | midi_channel, e["note"] & 0x7F, 0x40])
        else:
            continue
        last_t = e["t"]
    # End of track at delta 0 after last event
    body += vlq(0) + end_of_track_meta()
    return build_mtrk(bytes(body))


def build_conductor_track(tempo_us: int, song_title: str, end_t: int) -> bytes:
    body = bytearray()
    body += vlq(0) + track_name_meta(song_title)
    body += vlq(0) + tempo_meta(tempo_us)
    # Pad EOT to song length so DAWs show the full timeline.
    body += vlq(end_t) + end_of_track_meta()
    return build_mtrk(bytes(body))


def render(ir: Dict, out_path: str, ppqn: int, program: int) -> Dict:
    events = ir["events"]
    note_events = [e for e in events if e["type"] in ("note_on", "note_off")]
    channels = sorted({e["channel"] for e in note_events})

    # Group events per channel, preserving order
    per_ch: Dict[int, List[Dict]] = {c: [] for c in channels}
    for e in note_events:
        per_ch[e["channel"]].append(e)

    # Warn on rhythm-mode instruments — we don't translate them yet
    rhythm_channels = []
    for ins in ir.get("instruments", []):
        if ins.get("rhythm_flag", 0) != 0:
            rhythm_channels.append((ins["instr_index"], ins["channel"], ins["rhythm_flag"]))
    if rhythm_channels:
        print(f"// warning: {len(rhythm_channels)} instrument(s) use AdLib rhythm mode "
              f"(BD/SD/TT/CY/HH); emitted as melodic for now: {rhythm_channels}",
              file=sys.stderr)

    adlib_ticks = ir["header"]["ticks"]
    tempo_us = compute_tempo_us(adlib_ticks, ppqn)
    end_t = ir["stats"]["duration_ticks"]

    title = os.path.splitext(os.path.basename(out_path))[0]
    tracks = [build_conductor_track(tempo_us, title, end_t)]

    # Map AdLib channel -> MIDI channel 1-to-1, but skip channel 9 (GM drum)
    # so future percussion-aware renders stay consistent. AdLib channels run
    # 0..8 max, so this is a no-op in practice for SO_101's 0..7.
    midi_ch_for = {}
    next_midi_ch = 0
    for c in channels:
        if next_midi_ch == 9:
            next_midi_ch = 10
        midi_ch_for[c] = next_midi_ch
        next_midi_ch += 1

    for c in channels:
        # Find the instrument bound to this channel for the track-name metadata
        instr_idx = next((i["instr_index"] for i in ir["instruments"]
                         if i["channel"] == c), None)
        name = f"AdLib ch{c}" + (f" instr={instr_idx}" if instr_idx is not None else "")
        tracks.append(build_channel_track(midi_ch_for[c], per_ch[c], name, program))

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
        "bpm_displayed": 60_000_000 / tempo_us,
        "duration_ticks": end_t,
        "duration_seconds": end_t * (ADLIB_TICK_LIMIT >> NON_LOOM_VLQ_SHIFT) / (ADLIB_CALLBACK_HZ * adlib_ticks),
        "channels": channels,
        "midi_channel_map": midi_ch_for,
        "num_tracks": len(tracks),
        "file_size": len(smf),
    }


def derive_out_path(ir_path: str) -> str:
    """Mirror the IR layout under data/midi/."""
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
    return os.path.join("data", "midi", "sounds", base)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to IR JSON from parse_adlib_sound.py")
    ap.add_argument("--out", default=None,
                    help="output MIDI path (default: data/midi/... mirrored from IR)")
    ap.add_argument("--ppqn", type=int, default=DEFAULT_PPQN,
                    help=f"MIDI ticks per quarter note (default: {DEFAULT_PPQN})")
    ap.add_argument("--program", type=int, default=0,
                    help="GM program for all tracks (default: 0 = Acoustic Grand)")
    args = ap.parse_args()

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")

    out_path = args.out or derive_out_path(args.ir)
    info = render(ir, out_path, args.ppqn, args.program)

    print(f"Wrote {info['out']}  ({info['file_size']} bytes, {info['num_tracks']} tracks)")
    print(f"  ppqn:           {info['ppqn']}")
    print(f"  tempo:          {info['tempo_us']} us/quarter "
          f"({info['bpm_displayed']:.2f} BPM displayed)")
    print(f"  duration:       {info['duration_ticks']} ticks "
          f"= {info['duration_seconds']:.2f} s")
    print(f"  AdLib channels: {info['channels']}")
    print(f"  MIDI mapping:   {info['midi_channel_map']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
