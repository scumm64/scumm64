#!/usr/bin/env python3
"""Human-readable decoder for the 14-byte AdLib FM instrument patches in
parsed AdLib sound IR.

Reads the IR JSON produced by parse_adlib_sound.py and prints, for each
instrument, the OPL2 register fields decoded into their semantic meaning:
FM topology (feedback / connection), per-operator waveform, frequency
multiplier, total level (with dB), key-scale level, ADSR rates, and
flags. Also annotates each channel with note-range stats from the event
stream so it's easy to tell at a glance whether a patch is being used as
a bass, pad, or lead in the actual music.

Reference: ScummVM engines/scumm/players/player_ad.cpp setupChannel +
setupOperator. The 14 bytes the parser stores per instrument map to
register writes as follows (after the player's internal +2 skip):

    [0..1]  bookkeeping (player ignores)
    [2]     0xC0+ch  : feedback (bits 1-3) + connection (bit 0)
    [3]     0x20+op0 : AM/VIB/EG/KSR/MULT   (modulator)
    [4]     0x40+op0 : KSL/TL
    [5]     0x60+op0 : AR/DR
    [6]     0x80+op0 : SL/RR
    [7]     0xE0+op0 : waveform
    [8..12] same for op1 (carrier)
    [13]    rhythm-mode flag (0 = melodic)

Usage:
    python3 tools/audio/decode_adlib_patches.py data/ir/sounds/LF_028/SO_101.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import sys
from typing import Dict, List


# OPL2 frequency multipliers for the MULT field (bits 0-3 of 0x20+op).
# Yamaha YM3812 datasheet: 0->0.5x, 1..10 linear, 11=10, 12=12, 13=12, 14=15, 15=15.
_MULT_TABLE = [0.5, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 12, 12, 15, 15]

_WAVEFORMS = {
    0: "sine",
    1: "half-sine",
    2: "full-rect",
    3: "quarter",
}

_KSL_DB_PER_OCT = {0: "off", 1: "1.5 dB/oct", 2: "3 dB/oct", 3: "6 dB/oct"}

# Coarse human characterizations for AR/DR/RR rates 0..15. The OPL2 rate
# generator is non-linear and the actual time also depends on the note's
# block/F-num (key-scale rate), so these labels are approximations meant
# for at-a-glance reading, not playback.
_RATE_LABELS = ["inf", "vslow", "vslow", "vslow",
                "slow", "slow", "slow", "slow",
                "med", "med", "med", "med",
                "fast", "fast", "fast", "instant"]


def decode_fb_cnt(byte: int):
    """Decode 0xC0+ch register byte."""
    cnt = byte & 0x01
    fb  = (byte >> 1) & 0x07
    return {
        "raw":         byte,
        "connection":  "additive" if cnt else "FM (mod->carrier)",
        "feedback":    fb,                # 0..7
    }


def decode_op_20(byte: int) -> Dict:
    return {
        "raw":           byte,
        "tremolo (AM)":  bool(byte & 0x80),
        "vibrato":       bool(byte & 0x40),
        "envelope":      "sustained" if (byte & 0x20) else "percussive",
        "key_scale_rate": bool(byte & 0x10),
        "mult_field":    byte & 0x0F,
        "mult":          _MULT_TABLE[byte & 0x0F],
    }


def decode_op_40(byte: int) -> Dict:
    ksl = (byte >> 6) & 0x03
    tl  = byte & 0x3F                     # 0=loudest, 63=quietest, 0.75 dB/step
    return {
        "raw":            byte,
        "ksl":            ksl,
        "ksl_meaning":    _KSL_DB_PER_OCT[ksl],
        "total_level":    tl,
        "attenuation_dB": round(tl * 0.75, 2),
    }


def decode_op_60(byte: int) -> Dict:
    ar = (byte >> 4) & 0x0F
    dr = byte & 0x0F
    return {
        "raw":      byte,
        "attack":   ar,
        "decay":    dr,
        "attack_label":  _RATE_LABELS[ar],
        "decay_label":   _RATE_LABELS[dr],
    }


def decode_op_80(byte: int) -> Dict:
    sl = (byte >> 4) & 0x0F                # 0=loudest, 15=quietest (~3 dB/step, 15=-inf)
    rr = byte & 0x0F
    return {
        "raw":            byte,
        "sustain_level":  sl,
        "sustain_dB":     "-inf" if sl == 15 else round(-3.0 * sl, 1),
        "release":        rr,
        "release_label":  _RATE_LABELS[rr],
    }


def decode_op_e0(byte: int) -> Dict:
    wf = byte & 0x03
    return {
        "raw":      byte,
        "waveform": wf,
        "name":     _WAVEFORMS.get(wf, f"?({wf})"),
    }


def decode_patch(raw_hex: str) -> Dict:
    raw = bytes.fromhex(raw_hex)
    if len(raw) < 14:
        return {"error": f"patch too short ({len(raw)} bytes)"}
    return {
        "skip_bytes":     [raw[0], raw[1]],
        "fb_cnt":         decode_fb_cnt(raw[2]),
        "modulator": {
            "0x20": decode_op_20(raw[3]),
            "0x40": decode_op_40(raw[4]),
            "0x60": decode_op_60(raw[5]),
            "0x80": decode_op_80(raw[6]),
            "0xE0": decode_op_e0(raw[7]),
        },
        "carrier": {
            "0x20": decode_op_20(raw[8]),
            "0x40": decode_op_40(raw[9]),
            "0x60": decode_op_60(raw[10]),
            "0x80": decode_op_80(raw[11]),
            "0xE0": decode_op_e0(raw[12]),
        },
        "rhythm_flag":    raw[13],
    }


def channel_note_stats(events: List[Dict], channel: int) -> Dict:
    notes = [e["note"] for e in events
             if e["type"] == "note_on" and e["channel"] == channel]
    if not notes:
        return {"count": 0}
    return {
        "count":         len(notes),
        "min":           min(notes),
        "max":           max(notes),
        "span_semitones": max(notes) - min(notes),
        "median":        sorted(notes)[len(notes) // 2],
    }


def fmt_patch_text(idx: int, channel: int, dec: Dict, note_stats: Dict) -> str:
    out = []
    out.append(f"--- Instrument {idx} (AdLib channel {channel}) ---")
    nr = note_stats
    if nr["count"]:
        out.append(f"  Plays: {nr['count']} notes, range {nr['min']}..{nr['max']} "
                   f"({nr['span_semitones']} semitones), median {nr['median']}")
    else:
        out.append(f"  Plays: (no notes in this stream)")

    fb = dec["fb_cnt"]
    out.append(f"  Topology: {fb['connection']}, feedback={fb['feedback']}/7")

    for label, op in [("Modulator (op0)", dec["modulator"]),
                      ("Carrier   (op1)", dec["carrier"])]:
        m20 = op["0x20"]
        m40 = op["0x40"]
        m60 = op["0x60"]
        m80 = op["0x80"]
        me0 = op["0xE0"]
        flags = []
        if m20["tremolo (AM)"]:    flags.append("AM")
        if m20["vibrato"]:         flags.append("VIB")
        if m20["envelope"] == "sustained":
            flags.append("EG=sustain")
        else:
            flags.append("EG=percuss")
        if m20["key_scale_rate"]:  flags.append("KSR")
        flags_s = " ".join(flags)
        out.append(f"  {label}:")
        out.append(f"    waveform: {me0['name']}        mult: {m20['mult']}x   "
                   f"flags: {flags_s}")
        out.append(f"    level:    TL={m40['total_level']:>2} "
                   f"({m40['attenuation_dB']} dB attenuation)   "
                   f"KSL={m40['ksl']} ({m40['ksl_meaning']})")
        out.append(f"    envelope: A={m60['attack']:>2} ({m60['attack_label']})  "
                   f"D={m60['decay']:>2} ({m60['decay_label']})  "
                   f"S={m80['sustain_level']:>2} ({m80['sustain_dB']} dB)  "
                   f"R={m80['release']:>2} ({m80['release_label']})")

    if dec["rhythm_flag"]:
        out.append(f"  Rhythm:   {dec['rhythm_flag']} (BD/SD/TT/CY/HH — not melodic)")
    else:
        out.append(f"  Rhythm:   0 (melodic)")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to IR JSON from parse_adlib_sound.py")
    ap.add_argument("--json", action="store_true",
                    help="emit decoded patches as JSON instead of text")
    args = ap.parse_args()

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")

    decoded = []
    for ins in ir["instruments"]:
        dec = decode_patch(ins["raw"])
        decoded.append({
            "instr_index":      ins["instr_index"],
            "channel":          ins["channel"],
            "raw_hex":          ins["raw"],
            "decoded":          dec,
            "note_stats":       channel_note_stats(ir["events"], ins["channel"]),
        })

    if args.json:
        print(json.dumps({
            "source_ir":   args.ir,
            "instruments": decoded,
        }, indent=2))
        return 0

    print(f"=== AdLib patch decode: {args.ir} ===")
    print(f"Header: priority={ir['header']['priority']}, "
          f"ticks={ir['header']['ticks']}, "
          f"looping={ir['header']['looping']}, "
          f"instruments={ir['header']['instr_count']}")
    print()
    for d in decoded:
        print(fmt_patch_text(d["instr_index"], d["channel"],
                             d["decoded"], d["note_stats"]))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
