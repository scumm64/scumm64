#!/usr/bin/env python3
"""Heuristic AdLib-to-SID patch mapper.

Reads parsed AdLib sound IR (from parse_adlib_sound.py), classifies each
AdLib instrument into an archetype based on its FM parameters and the way
it's used in the actual event stream, and proposes a SID voice
configuration (waveform, ADSR, pulse width, gate semantics, modulators).

This is the FIRST sketch of the heuristic table. Output is meant to be
read and tuned by ear: for each channel it prints both the AdLib facts
that drove the classification and the proposed SID config, so a human
can scan and say "no, that's wrong" with full context.

The mapping is per-AdLib-instrument, not per-SID-voice. Voice allocation
(which SID voice gets which AdLib instrument, time-multiplexing for the
percussion bus, etc.) is a separate downstream problem and not handled
here.

Heuristic rules (cascading; first match wins per axis):

ARCHETYPE
    DRUM           : channel plays a single distinct note value (range == 0)
    BASS           : median note < 50 AND not DRUM
    LEAD_SUSTAINED : carrier sustain level < 15  AND span > 12
    PLUCK          : carrier sustain level == 15 AND span > 0  AND not BASS
    PAD            : carrier sustain level < 15  AND span <= 12 AND not LEAD/BASS
    UNKNOWN        : everything else (treated as PLUCK by default)

WAVEFORM
    DRUM                                            -> noise
    inharmonic mult ratio (after GCD-reduction,
        both num and den > 1)                       -> pulse (PWM)
    high mult (max(mod, carrier) >= 4)
        with non-sine carrier                       -> pulse
    sine carrier, feedback >= 5, mult ratio == 1:1  -> saw
    sine carrier, low feedback, simple ratio        -> triangle
    fallback                                        -> pulse

ADSR
    Attack/Decay/Release map directly from the AdLib carrier rates
    (AdLib AR/DR/RR are already 4-bit; SID is 4-bit; both use higher=faster).
    SID Sustain = 15 - AdLib_carrier_SL  (AdLib 0 = loudest -> SID 15 = loudest).
    Percussive carriers (S=15 in AdLib) become S=0 in SID + a finite decay,
    so the note dies on its own; the driver can ignore note-off.

GATE
    DRUM, PLUCK, percussive (carrier S=15)  -> fire-and-forget (ignore note-off)
    LEAD_SUSTAINED, PAD                     -> honor note-off -> release

MODIFIERS
    AdLib AM bit on either op  -> SID PWM sweep (LFO on pulse width)
    AdLib VIB bit on either op -> SID driver-side vibrato on frequency

Usage:
    python3 tools/audio/map_adlib_to_sid.py data/ir/sounds/LF_028/SO_101.json
    python3 tools/audio/map_adlib_to_sid.py <ir.json> --out path.json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import math
import os
import sys
from typing import Dict, List, Optional

# Reuse the patch decoder so we don't duplicate the byte->semantics logic.
sys.path.insert(0, str(TOOLS))
from decode_adlib_patches import decode_patch  # noqa: E402
from adlib_envelope import fit_adsr, channel_note_stats  # noqa: E402


# -----------------------------------------------------------------------------
# Archetype classification
# -----------------------------------------------------------------------------

def channel_note_facts(events: List[Dict], channel: int) -> Dict:
    notes = [e["note"] for e in events
             if e["type"] == "note_on" and e["channel"] == channel]
    if not notes:
        return {"count": 0, "distinct": 0}
    return {
        "count":     len(notes),
        "distinct":  len(set(notes)),
        "min":       min(notes),
        "max":       max(notes),
        "median":    sorted(notes)[len(notes) // 2],
        "span":      max(notes) - min(notes),
    }


def classify_archetype(decoded: Dict, facts: Dict) -> Dict:
    """Return {archetype, reasoning[]}."""
    reasoning = []
    carrier_sl = decoded["carrier"]["0x80"]["sustain_level"]
    span = facts.get("span", 0)
    median = facts.get("median", 64)
    distinct = facts.get("distinct", 0)
    count = facts.get("count", 0)

    if count == 0:
        reasoning.append("instrument slot declared in song header but never plays a note "
                         "-> INACTIVE (excluded from corpus stats)")
        return {"archetype": "INACTIVE", "reasoning": reasoning}

    if distinct <= 1 and count > 0:
        reasoning.append(f"distinct notes = {distinct} -> single-pitch percussion hit")
        return {"archetype": "DRUM", "reasoning": reasoning}

    if median < 50:
        reasoning.append(f"median note = {median} (< 50) -> low register, BASS")
        return {"archetype": "BASS", "reasoning": reasoning}

    if carrier_sl < 15 and span > 12:
        reasoning.append(f"carrier sustain={carrier_sl} (<15) and span={span} (>12) -> LEAD_SUSTAINED")
        return {"archetype": "LEAD_SUSTAINED", "reasoning": reasoning}

    if carrier_sl == 15 and span > 0:
        reasoning.append(f"carrier sustain=15 (silent sustain), span={span} -> percussive PLUCK")
        return {"archetype": "PLUCK", "reasoning": reasoning}

    if carrier_sl < 15 and span <= 12:
        reasoning.append(f"carrier sustain={carrier_sl} (<15), narrow span={span} -> PAD")
        return {"archetype": "PAD", "reasoning": reasoning}

    reasoning.append(f"no archetype matched; fallback PLUCK (carrier S={carrier_sl}, span={span})")
    return {"archetype": "PLUCK", "reasoning": reasoning}


# -----------------------------------------------------------------------------
# Mult-ratio analysis
# -----------------------------------------------------------------------------

def reduce_ratio(a: float, b: float):
    """Return (num, den, is_simple_integer, is_inharmonic).

    Convert the (mod_mult, carrier_mult) pair to integer ratio. AdLib mults
    include 0.5 and integers. We multiply both by 2 to clear halves, then
    divide by GCD. is_simple_integer is True if the reduced denominator==1.
    is_inharmonic is True if both reduced num and den are >1.
    """
    ax, bx = int(round(a * 2)), int(round(b * 2))
    g = math.gcd(ax, bx) or 1
    num, den = ax // g, bx // g
    is_int = (den == 1) or (num == 1)
    is_inharmonic = (num > 1 and den > 1)
    return num, den, is_int, is_inharmonic


# -----------------------------------------------------------------------------
# Waveform selection
# -----------------------------------------------------------------------------

def pick_waveform(decoded: Dict, archetype: str) -> Dict:
    reasoning = []
    if archetype == "DRUM":
        reasoning.append("archetype DRUM -> noise")
        return {"waveform": "noise", "reasoning": reasoning}

    mod_mult = decoded["modulator"]["0x20"]["mult"]
    car_mult = decoded["carrier"]["0x20"]["mult"]
    car_wave = decoded["carrier"]["0xE0"]["waveform"]
    feedback = decoded["fb_cnt"]["feedback"]

    num, den, is_int, inharmonic = reduce_ratio(mod_mult, car_mult)

    if inharmonic:
        reasoning.append(
            f"mod:carrier = {mod_mult}:{car_mult} -> reduced {num}:{den} "
            f"(both >1) -> inharmonic -> pulse with PWM")
        return {"waveform": "pulse", "pwm": "static_50pct",
                "reasoning": reasoning}

    if max(mod_mult, car_mult) >= 4 and car_wave != 0:
        reasoning.append(
            f"max mult >= 4 ({max(mod_mult, car_mult)}) and carrier waveform "
            f"!= sine ({car_wave}) -> harmonically rich -> pulse")
        return {"waveform": "pulse", "pwm": "static_50pct",
                "reasoning": reasoning}

    if car_wave == 0 and feedback >= 5 and mod_mult == car_mult:
        reasoning.append(
            f"sine carrier, feedback={feedback} (>=5), 1:1 mult -> "
            f"feedback-rich quasi-sawtooth -> saw")
        return {"waveform": "saw", "reasoning": reasoning}

    if car_wave == 0 and feedback < 5 and is_int:
        reasoning.append(
            f"sine carrier, low feedback ({feedback}), simple {num}:{den} "
            f"ratio -> mostly fundamental -> triangle")
        return {"waveform": "triangle", "reasoning": reasoning}

    reasoning.append(
        f"fallback: car_wave={car_wave}, feedback={feedback}, mults "
        f"{mod_mult}:{car_mult} -> pulse")
    return {"waveform": "pulse", "pwm": "static_50pct",
            "reasoning": reasoning}


# -----------------------------------------------------------------------------
# ADSR mapping
# -----------------------------------------------------------------------------

def map_adsr(decoded: Dict, archetype: str, note: int, gate_ms: float) -> Dict:
    """Map the AdLib carrier envelope to SID ADSR by fitting loudness
    curves (tools/audio/adlib_envelope.py) at the channel's typical pitch and a
    long-ish (90th percentile) note length.

    Replaces the 2026-05 nibble copy, which had the rate polarity backwards
    (AdLib 15 = fastest, SID 15 = slowest 8 s attack) and made most music
    notes nearly inaudible.  Drums are fitted too (no fixed override)."""
    fit = fit_adsr(decoded["carrier"], note, gate_ms)
    gate_off = archetype in ("LEAD_SUSTAINED", "PAD")
    return {
        "attack":  fit["attack"],
        "decay":   fit["decay"],
        "sustain": fit["sustain"],
        "release": fit["release"],
        "gate_release": gate_off,
        "fit": fit,
        "reasoning": [f"loudness-curve fit at note {note}, {gate_ms:.0f} ms: "
                      f"mean error {fit['fit_gate_db']} dB held, "
                      f"{fit['fit_release_db']} dB release"],
    }


# -----------------------------------------------------------------------------
# Modifiers (AM/VIB)
# -----------------------------------------------------------------------------

def detect_modifiers(decoded: Dict) -> Dict:
    am = decoded["modulator"]["0x20"]["tremolo (AM)"] or decoded["carrier"]["0x20"]["tremolo (AM)"]
    vib = decoded["modulator"]["0x20"]["vibrato"] or decoded["carrier"]["0x20"]["vibrato"]
    return {
        "pwm_lfo":     am,            # if pulse, sweep PW slowly
        "pitch_vibrato": vib,         # driver-side ~6.4 Hz pitch LFO
    }


# -----------------------------------------------------------------------------
# Top-level mapping
# -----------------------------------------------------------------------------

DEFAULT_TICKS = 180      # typical MI1 header tempo, for callers without one


def map_instrument(ir_instrument: Dict, events: List[Dict],
                   ticks: int = DEFAULT_TICKS) -> Dict:
    """`ticks` = the song header's tempo divider; it sets the real note
    lengths the envelope fit uses (file delta units/s = 472*ticks/128)."""
    decoded = decode_patch(ir_instrument["raw"])
    facts = channel_note_facts(events, ir_instrument["channel"])
    arch = classify_archetype(decoded, facts)
    wf = pick_waveform(decoded, arch["archetype"])
    fit_note, fit_ms = channel_note_stats(events, ir_instrument["channel"],
                                          128.0 / (472.0 * ticks))
    adsr = map_adsr(decoded, arch["archetype"], fit_note, fit_ms)
    mods = detect_modifiers(decoded)
    return {
        "instr_index":  ir_instrument["instr_index"],
        "channel":      ir_instrument["channel"],
        "facts":        facts,
        "adlib_summary": {
            "topology":  decoded["fb_cnt"]["connection"],
            "feedback":  decoded["fb_cnt"]["feedback"],
            "mod_mult":  decoded["modulator"]["0x20"]["mult"],
            "car_mult":  decoded["carrier"]["0x20"]["mult"],
            "car_wave":  decoded["carrier"]["0xE0"]["name"],
            "car_AR":    decoded["carrier"]["0x60"]["attack"],
            "car_DR":    decoded["carrier"]["0x60"]["decay"],
            "car_SL":    decoded["carrier"]["0x80"]["sustain_level"],
            "car_RR":    decoded["carrier"]["0x80"]["release"],
        },
        "archetype":    arch["archetype"],
        "sid_patch": {
            "waveform":     wf["waveform"],
            "pwm":          wf.get("pwm"),
            "attack":       adsr["attack"],
            "decay":        adsr["decay"],
            "sustain":      adsr["sustain"],
            "release":      adsr["release"],
            "gate_release": adsr["gate_release"],
            "envelope_fit": adsr["fit"],
            "pwm_lfo":      mods["pwm_lfo"],
            "pitch_vibrato": mods["pitch_vibrato"],
        },
        "reasoning": {
            "archetype": arch["reasoning"],
            "waveform":  wf["reasoning"],
            "adsr":      adsr["reasoning"],
        },
    }


# -----------------------------------------------------------------------------
# Reporting
# -----------------------------------------------------------------------------

def fmt_one(m: Dict) -> str:
    out = []
    f = m["facts"]
    a = m["adlib_summary"]
    s = m["sid_patch"]
    out.append(f"--- Instrument {m['instr_index']} (AdLib ch{m['channel']}) -> {m['archetype']} ---")
    if f.get("count"):
        out.append(f"  Plays: {f['count']} notes, {f['distinct']} distinct, "
                   f"range {f['min']}..{f['max']} (span {f['span']}), median {f['median']}")
    out.append(f"  AdLib: {a['topology']}, fb={a['feedback']}, "
               f"mult {a['mod_mult']}:{a['car_mult']}, carrier {a['car_wave']}, "
               f"ADSR {a['car_AR']}/{a['car_DR']}/{a['car_SL']}/{a['car_RR']}")
    out.append(f"  SID:   waveform={s['waveform']}" +
               (f", pwm={s['pwm']}" if s["pwm"] else "") +
               f", ADSR={s['attack']}/{s['decay']}/{s['sustain']}/{s['release']}, "
               f"gate_release={s['gate_release']}" +
               (", pwm_lfo" if s["pwm_lfo"] else "") +
               (", vibrato" if s["pitch_vibrato"] else ""))
    out.append(f"  Why archetype: {m['reasoning']['archetype'][0]}")
    out.append(f"  Why waveform:  {m['reasoning']['waveform'][0]}")
    return "\n".join(out)


def archetype_summary(maps: List[Dict]) -> str:
    counts: Dict[str, int] = {}
    for m in maps:
        counts[m["archetype"]] = counts.get(m["archetype"], 0) + 1
    return ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("ir", help="path to IR JSON from parse_adlib_sound.py")
    ap.add_argument("--out", default=None,
                    help="optional path to write the SID-patch IR JSON")
    args = ap.parse_args()

    with open(args.ir) as f:
        ir = json.load(f)
    if ir.get("type") != "adlib_sound":
        sys.exit(f"expected type=adlib_sound, got {ir.get('type')!r}")

    maps = [map_instrument(ins, ir["events"], ir["header"]["ticks"])
            for ins in ir["instruments"]]

    print(f"=== Heuristic AdLib->SID mapping: {args.ir} ===")
    print(f"Archetype counts: {archetype_summary(maps)}")
    print()
    for m in maps:
        print(fmt_one(m))
        print()

    if args.out:
        out_ir = {
            "version":     "1.0",
            "type":        "sid_patch_proposal",
            "metadata": {
                "source_ir":   args.ir,
                "tool":        "map_adlib_to_sid.py",
            },
            "archetype_counts": {k: sum(1 for m in maps if m["archetype"] == k)
                                 for k in {m["archetype"] for m in maps}},
            "instruments": maps,
        }
        os.makedirs(os.path.dirname(args.out), exist_ok=True) if os.path.dirname(args.out) else None
        with open(args.out, "w") as f:
            json.dump(out_ir, f, indent=2)
        print(f"// wrote SID-patch IR: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
