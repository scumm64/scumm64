#!/usr/bin/env python3
"""Compile a SID-downmix voice-timeline IR into a playable PSID v2 file.

Pipeline:

  1. Read the IR (events + per-channel SID patches).
  2. Build a frame-stamped event stream at 50 Hz (PAL vsync).
  3. Emit `tune_data.s` containing:
        FREQ_LO/FREQ_HI tables (128 entries each, PAL-tuned)
        PATCH_WAVEFORM/AD/SR/PW_LO/PW_HI tables (8 entries each)
        EVENT_DATA: 5-byte records, terminated by an END marker.
  4. Assemble + link with ca65/ld65 against tools/audio/sid/player.s.
  5. Wrap the resulting raw binary in a PSID v2 header.

Output: data/sid/<LF>/<SO>__<policy>[__<tag>].sid

Usage:
    python3 tools/audio/generate_sid_tune.py \\
        data/ir/sid_downmix/LF_010/SO_110__pinned-dedicated__swap-ch0-ch1.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import math
import os
import struct
import subprocess
import sys
from typing import Dict, List, Tuple

sys.path.insert(0, str(TOOLS))
from adlib_pitch import event_sid_note  # noqa: E402

# PAL clock frequency for SID. RSID/PSID assume PAL by default.
PAL_CLOCK_HZ = 985_248
SID_ACCUM_BITS = 24
SID_ACCUM = 1 << SID_ACCUM_BITS    # 16,777,216

# 50 Hz PAL vsync. Call rate of the play routine.
PLAYER_HZ = 50

# Note-on events carry `sid_note`: the MIDI note of the pitch Player_AD
# actually sounds (note bias, octave/block and carrier MULT) -- computed by
# tools/audio/adlib_pitch.py in the downmix.  The table is indexed by that note.
NOTE_TABLE_SIZE = 128

# SID waveform bits
WF_TRIANGLE = 0x10
WF_SAW      = 0x20
WF_PULSE    = 0x40
WF_NOISE    = 0x80

WAVEFORM_BITS = {
    "triangle": WF_TRIANGLE,
    "saw":      WF_SAW,
    "pulse":    WF_PULSE,
    "noise":    WF_NOISE,
}

VOICE_TO_INDEX = {"V1": 0, "V2": 1, "V3": 2}

EVENT_REC_SIZE = 5
END_MARKER = 0xFF


def midi_freq_hz(note: int) -> float:
    """Concert-pitch frequency for MIDI note (A4=440)."""
    return 440.0 * (2.0 ** ((note - 69) / 12.0))


def sid_freq_value(hz: float) -> int:
    """SID register value for an oscillator frequency (PAL)."""
    v = int(round(hz * SID_ACCUM / PAL_CLOCK_HZ))
    return max(0, min(0xFFFF, v))


def build_freq_tables() -> Tuple[List[int], List[int]]:
    lo, hi = [], []
    for n in range(NOTE_TABLE_SIZE):
        v = sid_freq_value(midi_freq_hz(n))
        lo.append(v & 0xFF)
        hi.append((v >> 8) & 0xFF)
    return lo, hi


def build_patches(ir: Dict, channels: int = 8) -> Tuple[List[int], List[int], List[int], List[int], List[int]]:
    """Per-source-channel SID patch bytes: 8 channels for tools/audio/sid/player.s,
    16 for Format B (iMUSE songs use all of MIDI's).

    Returns (waveform, AD, SR, pw_lo, pw_hi).
    """
    waveform = [0] * channels
    ad       = [0] * channels
    sr       = [0] * channels
    pw_lo    = [0] * channels
    pw_hi    = [0] * channels

    for v in ("V1", "V2", "V3"):
        vinfo = ir["voice_assignments"][v]
        patches = vinfo.get("patches", {})
        for ch_str, p in patches.items():
            ch = int(ch_str)
            if not (0 <= ch < channels):
                continue
            wf_name = p.get("waveform", "triangle")
            wf = WAVEFORM_BITS.get(wf_name, WF_TRIANGLE)
            waveform[ch] = wf
            a = p.get("attack",  0) & 0x0F
            d = p.get("decay",   0) & 0x0F
            s = p.get("sustain", 0) & 0x0F
            r = p.get("release", 0) & 0x0F
            ad[ch] = (a << 4) | d
            sr[ch] = (s << 4) | r
            # Default pulse width: 50% (12-bit value 0x800)
            if wf == WF_PULSE:
                pw_lo[ch] = 0x00
                pw_hi[ch] = 0x08
    return waveform, ad, sr, pw_lo, pw_hi


def music_tick_hz(adlib_ticks: int) -> float:
    """Effective tick rate (file-delta-units per second) — see
    render_adlib_midi.compute_tempo_us. Non-Loom shift = 1, so the
    denominator is 256 >> 1 = 128."""
    return 472.0 * adlib_ticks / 128.0


def music_tick_to_frame(t: int, hz: float) -> int:
    """Convert an event's music tick to a 50 Hz frame index."""
    return int(round(t * PLAYER_HZ / hz))


def build_event_stream(ir: Dict, src_ir: Dict) -> Tuple[bytes, int]:
    """Pack the voice-timeline events into the player's 5-byte format.

    Returns (data_bytes, num_events). Includes the END_MARKER record.
    """
    adlib_ticks = src_ir["header"]["ticks"]
    hz = music_tick_hz(adlib_ticks)

    have = {int(c) for v in ir["voice_assignments"].values()
            for c in v.get("patches", {})}
    missing = sorted({e["channel"] for e in ir["events"]
                      if e["type"] == "note_on" and e["channel"] not in have})
    if missing:
        raise SystemExit(f"note_ons on channels {missing} have no SID patch "
                         "(they would play waveform 0 = silence); rerun "
                         "tools/audio/downmix_to_sid_voices.py")

    out = bytearray()
    n = 0
    for e in ir["events"]:
        kind = e["type"]
        if kind not in ("note_on", "note_off"):
            continue
        voice_idx = VOICE_TO_INDEX[e["voice"]]
        if kind == "note_on":
            action = voice_idx                  # 0/1/2
            note = event_sid_note(e) & 0x7F
            src_ch = e["channel"] & 0x07
        else:
            action = 0x80 | voice_idx           # $80/$81/$82
            note = 0
            src_ch = 0

        frame = music_tick_to_frame(e["t"], hz)
        out += struct.pack("<HBBB", frame & 0xFFFF, action, note, src_ch)
        n += 1

    # END marker: arbitrary frame, voice_action = $FF
    out += struct.pack("<HBBB", 0xFFFF, END_MARKER, 0, 0)
    n += 1
    return bytes(out), n


def emit_byte_table(name: str, values: List[int]) -> str:
    rows = []
    for i in range(0, len(values), 16):
        chunk = values[i:i + 16]
        rows.append("    .byte " + ", ".join(f"${v:02X}" for v in chunk))
    return f".export {name}\n{name}:\n" + "\n".join(rows) + "\n"


def emit_blob(name: str, data: bytes) -> str:
    rows = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        rows.append("    .byte " + ", ".join(f"${v:02X}" for v in chunk))
    return f".export {name}\n{name}:\n" + "\n".join(rows) + "\n"


def write_tune_data_s(out_path: str, ir: Dict, src_ir: Dict) -> Dict:
    freq_lo, freq_hi = build_freq_tables()
    waveform, ad, sr, pw_lo, pw_hi = build_patches(ir)
    event_blob, n_events = build_event_stream(ir, src_ir)

    s = []
    s.append("; auto-generated by tools/audio/generate_sid_tune.py — do not edit")
    s.append("")
    s.append(".rodata")
    s.append("")
    s.append(emit_byte_table("FREQ_LO", freq_lo))
    s.append(emit_byte_table("FREQ_HI", freq_hi))
    s.append(emit_byte_table("PATCH_WAVEFORM", waveform))
    s.append(emit_byte_table("PATCH_AD", ad))
    s.append(emit_byte_table("PATCH_SR", sr))
    s.append(emit_byte_table("PATCH_PW_LO", pw_lo))
    s.append(emit_byte_table("PATCH_PW_HI", pw_hi))
    s.append(emit_blob("EVENT_DATA", event_blob))

    with open(out_path, "w") as f:
        f.write("\n".join(s))

    return {
        "n_events":      n_events,
        "patch_table":   {"waveform": waveform, "ad": ad, "sr": sr,
                          "pw_lo": pw_lo, "pw_hi": pw_hi},
        "event_bytes":   len(event_blob),
    }


def assemble(player_s: str, tune_data_s: str, cfg: str, build_dir: str
             ) -> Tuple[str, Dict[str, int]]:
    """Run ca65 + ld65; return (binary_path, label_map)."""
    os.makedirs(build_dir, exist_ok=True)
    player_o = os.path.join(build_dir, "player.o")
    data_o   = os.path.join(build_dir, "tune_data.o")
    bin_path = os.path.join(build_dir, "tune.bin")
    map_path = os.path.join(build_dir, "tune.map")

    subprocess.run(["ca65", "-t", "none", "-o", player_o, player_s], check=True)
    subprocess.run(["ca65", "-t", "none", "-o", data_o,  tune_data_s], check=True)
    subprocess.run(
        ["ld65", "-C", cfg, "-m", map_path, "-o", bin_path, player_o, data_o],
        check=True,
    )

    # Parse the linker map for our two entry-point labels.
    labels = {}
    with open(map_path) as f:
        in_labels = False
        for line in f:
            if "Exports list by name:" in line or "Exports list by value:" in line:
                in_labels = True
                continue
            if in_labels:
                # Format: NAME    Value   (segment)  ...
                tok = line.split()
                if len(tok) >= 2 and tok[1].isalnum():
                    try:
                        labels[tok[0]] = int(tok[1], 16)
                    except ValueError:
                        pass
    return bin_path, labels


def write_psid(out_path: str, tune_bin: bytes, load_addr: int,
               init_addr: int, play_addr: int, song_name: str) -> int:
    """Wrap a tune binary in a PSID v2 header. Returns total file size."""
    header = bytearray(0x7C)        # 124-byte header for PSID v2
    header[0:4] = b"PSID"
    struct.pack_into(">H", header, 0x04, 2)            # version 2
    struct.pack_into(">H", header, 0x06, 0x7C)         # data offset
    struct.pack_into(">H", header, 0x08, load_addr)    # load address
    struct.pack_into(">H", header, 0x0A, init_addr)    # init address
    struct.pack_into(">H", header, 0x0C, play_addr)    # play address
    struct.pack_into(">H", header, 0x0E, 1)            # songs
    struct.pack_into(">H", header, 0x10, 1)            # start song
    struct.pack_into(">I", header, 0x12, 0)            # speed: 0 = vsync
    name_b = song_name.encode("latin-1")[:31]
    header[0x16:0x16 + len(name_b)] = name_b
    author_b = b"SCUMM64 SID downmix"
    header[0x36:0x36 + len(author_b)] = author_b
    released_b = b"2026 Anthropic / mi64"
    header[0x56:0x56 + len(released_b)] = released_b
    # Flags: bit 1 = MUS data (no), bits 2-3 = clock (1=PAL), bits 4-5 = SID model (any)
    flags = (1 << 2)
    struct.pack_into(">H", header, 0x76, flags)
    # start_page=0, page_length=0, secondary/tertiary SID = 0 (already)

    blob = bytes(header) + tune_bin
    with open(out_path, "wb") as f:
        f.write(blob)
    return len(blob)


def derive_sid_path(ir_path: str) -> str:
    """data/ir/sid_downmix/LF_xxx/SO_yyy__<...>.json -> data/sid/LF_xxx/SO_yyy__<...>.sid"""
    norm = os.path.abspath(ir_path)
    parts = norm.split(os.sep)
    if "ir" in parts:
        i = parts.index("ir")
        parts[i] = "sid"
        # Drop the "sid_downmix" intermediate dir if present
        if i + 1 < len(parts) and parts[i + 1] == "sid_downmix":
            parts.pop(i + 1)
        out = os.sep.join(parts)
        if out.endswith(".json"):
            out = out[:-5] + ".sid"
        return out
    base = os.path.splitext(os.path.basename(ir_path))[0] + ".sid"
    from game_paths import GamePaths
    return str(GamePaths().sid_dir / base)


def main() -> int:
    here = str(TOOLS)
    default_player = os.path.join(here, "audio/sid", "player.s")
    default_cfg    = os.path.join(here, "audio/sid", "player.cfg")
    default_build  = os.path.join(here, "audio/sid", "build")

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to voice-timeline IR JSON")
    ap.add_argument("--out", default=None,
                    help="output .sid path (default: data/sid/<LF>/<basename>.sid)")
    ap.add_argument("--player", default=default_player)
    ap.add_argument("--cfg",    default=default_cfg)
    ap.add_argument("--build",  default=default_build)
    args = ap.parse_args()

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "sid_voice_timeline":
        sys.exit(f"expected type=sid_voice_timeline, got {ir.get('type')!r}")

    src_path = ir["metadata"]["source_ir"]
    with open(src_path) as f:
        src_ir = json.load(f)

    os.makedirs(args.build, exist_ok=True)
    tune_data_s = os.path.join(args.build, "tune_data.s")
    info = write_tune_data_s(tune_data_s, ir, src_ir)

    bin_path, labels = assemble(args.player, tune_data_s, args.cfg, args.build)
    with open(bin_path, "rb") as f:
        tune_bin = f.read()

    init_addr = labels.get("entry_init", 0x1000)
    play_addr = labels.get("entry_play", 0x1003)

    out_path = args.out or derive_sid_path(args.ir)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    song_name = os.path.splitext(os.path.basename(args.ir))[0]
    size = write_psid(out_path, tune_bin, load_addr=0x1000,
                      init_addr=init_addr, play_addr=play_addr,
                      song_name=song_name)

    print(f"Wrote {out_path}  ({size} bytes)")
    print(f"  init=${init_addr:04X}  play=${play_addr:04X}  load=$1000")
    print(f"  events: {info['n_events']} ({info['event_bytes']} bytes)")
    print(f"  tune binary: {len(tune_bin)} bytes ($1000..${0x1000+len(tune_bin)-1:04X})")
    print(f"  play with: vsid {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
