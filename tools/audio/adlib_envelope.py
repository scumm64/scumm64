#!/usr/bin/env python3
"""AdLib (OPL2) carrier envelope -> SID ADSR, fitted by loudness curve.

The old mapping (map_adlib_to_sid.map_adsr) copied AdLib's rate nibbles
into the SID.  The polarities are opposite: AdLib rate 15 is the FASTEST,
SID 15 the SLOWEST (8 s attack), so most music notes never got loud.
Sustain was mapped linearly although AdLib SL is in 3 dB steps, and the
EG-type bit (does the note hold at SL, or keep fading while held?) was
ignored.

This module models both envelopes in time and picks the SID nibbles whose
loudness curve (dB, floored at FLOOR_DB) best matches the AdLib carrier's
for a note of the channel's typical pitch and length.

OPL2 model (YM3812 application manual timing tables):
  effective rate  RATE = 4*R + Rks, Rks = (block*2 + fnum bit 9) >> (KSR ? 0 : 2)
  attack 0->max   2826 ms at RATE 4, halving every 4 RATE steps; R=15 instant
  decay/release   96 dB in 39280 ms at RATE 4, halving every 4 RATE steps,
                  linear in dB
  sustain level   SL * 3 dB (SL 15 = 93 dB); EG-type 0 = keep decaying at the
                  release rate after reaching SL even while the key is held
SID model: the 6581/8580 envelope generator (rate counter periods and the
exponential decay divider), stepped exactly; its output is linear 0..255.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import math
from functools import lru_cache
from typing import Dict, List, Tuple

FLOOR_DB = -48.0
PAL_HZ = 985_248
SID_RATE_PERIOD = [9, 32, 63, 95, 149, 220, 267, 313,
                   392, 977, 1954, 3126, 3907, 11720, 19532, 31251]
SID_ATTACK_MS = [2, 8, 16, 24, 38, 56, 68, 80,
                 100, 250, 500, 800, 1000, 3000, 5000, 8000]
STEP_MS = 4.0


# ----------------------------------------------------------------- OPL side

def _rks(note: int, ksr: bool) -> int:
    f = max(note - 31, 0)
    block = min(f // 12, 7)
    fnum = [0x200, 0x21E, 0x23F, 0x261, 0x285, 0x2AB,
            0x2D4, 0x300, 0x32E, 0x35E, 0x390, 0x3C7][f % 12]
    v = block * 2 + ((fnum >> 9) & 1)
    return v if ksr else v >> 2


def opl_attack_ms(r: int, rks: int) -> float:
    if r == 0:
        return math.inf
    rate = min(4 * r + rks, 63)
    if rate >= 60:
        return 0.0
    return 2826.0 / 2 ** ((rate - 4) / 4)


def opl_db_per_ms(r: int, rks: int) -> float:
    if r == 0:
        return 0.0
    rate = min(4 * r + rks, 63)
    return 96.0 / (39280.0 / 2 ** ((rate - 4) / 4))


def opl_curve(car: Dict, note: int, gate_ms: float, total_ms: float) -> List[float]:
    """Carrier loudness in dB (<= 0) every STEP_MS for a key held gate_ms."""
    ksr = car["0x20"]["key_scale_rate"]
    sustained = car["0x20"]["envelope"] == "sustained"
    rks = _rks(note, ksr)
    a_ms = opl_attack_ms(car["0x60"]["attack"], rks)
    d_rate = opl_db_per_ms(car["0x60"]["decay"], rks)
    r_rate = opl_db_per_ms(car["0x80"]["release"], rks)
    sl_db = -3.0 * car["0x80"]["sustain_level"]
    out = []
    level = -96.0
    t = 0.0
    phase = "A"
    while t < total_ms:
        if t >= gate_ms and phase != "R":
            phase = "R"
        if phase == "A":
            if a_ms == 0 or t >= a_ms:
                level, phase = 0.0, "D"
            else:      # OPL attack is exponential-concave: fast rise in dB
                x = t / a_ms
                level = 20 * math.log10(max(1 - (1 - x) ** 4, 1e-5))
        elif phase == "D":
            level -= d_rate * STEP_MS
            if level <= sl_db:
                level, phase = sl_db, "S"
        elif phase == "S":
            if not sustained:
                level -= r_rate * STEP_MS
        else:
            level -= r_rate * STEP_MS
        out.append(max(level, FLOOR_DB))
        t += STEP_MS
    return out


# ----------------------------------------------------------------- SID side

@lru_cache(maxsize=None)
def sid_curve(a: int, d: int, s: int, r: int,
              gate_steps: int, total_steps: int) -> Tuple[float, ...]:
    """SID envelope in dB every STEP_MS, stepped at the cycle level in
    whole rate periods (exact in time to within one period)."""
    cyc_per_step = PAL_HZ * STEP_MS / 1000.0
    out = []
    env = 0
    phase = "A"
    exp_cnt = 0
    cyc = 0.0
    sus = s * 17
    for k in range(total_steps):
        if k == gate_steps:
            phase = "R"
        end = (k + 1) * cyc_per_step
        while True:
            if phase == "D" and env <= sus:
                phase = "S"
            if phase == "S" or (phase in ("D", "R") and env == 0):
                break
            per = SID_RATE_PERIOD[a if phase == "A" else d if phase == "D" else r]
            # periods until the next level change
            need = 1 if phase == "A" else (
                (1 if env >= 94 else 2 if env >= 55 else 4 if env >= 27
                 else 8 if env >= 15 else 16 if env >= 7 else 30) - exp_cnt)
            if cyc + per * need > end:
                n = int((end - cyc) // per)
                cyc += per * n
                if phase != "A":
                    exp_cnt += n
                break
            cyc += per * need
            if phase == "A":
                env += 1
                if env >= 255:
                    env, phase, exp_cnt = 255, "D", 0
            else:
                exp_cnt = 0
                env -= 1
        out.append(max(20 * math.log10(env / 255), FLOOR_DB) if env else FLOOR_DB)
    return tuple(out)


# ------------------------------------------------------------------ fitting

def _err(x: List[float], y: Tuple[float, ...], lo: int, hi: int) -> float:
    n = max(hi - lo, 1)
    return sum(abs(x[i] - y[i]) for i in range(lo, hi)) / n


def fit_adsr(car: Dict, note: int, gate_ms: float,
             release_window_ms: float = 400.0) -> Dict:
    """Best SID A/D/S/R for this carrier at (note, gate_ms).

    Attack from the attack time (nearest on a log scale).  Decay+sustain
    jointly on the gated span, then release on the span after it."""
    gate_ms = max(gate_ms, 2 * STEP_MS)
    total_ms = gate_ms + release_window_ms
    gs = int(round(gate_ms / STEP_MS))
    ts = int(round(total_ms / STEP_MS))
    target = opl_curve(car, note, gate_ms, total_ms)

    a_ms = opl_attack_ms(car["0x60"]["attack"], _rks(note, car["0x20"]["key_scale_rate"]))
    a = min(range(16), key=lambda i: abs(math.log((SID_ATTACK_MS[i] + 1) / (min(a_ms, 1e5) + 1))))

    best = None
    for s in range(16):
        for d in range(16):
            c = sid_curve(a, d, s, 0, gs, gs)
            e = _err(target, c, 0, gs)
            if best is None or e < best[0]:
                best = (e, d, s)
    gate_err, d, s = best
    rbest = None
    for r in range(16):
        c = sid_curve(a, d, s, r, gs, ts)
        e = _err(target, c, gs, ts)
        if rbest is None or e < rbest[0]:
            rbest = (e, r)
    rel_err, r = rbest
    return {"attack": a, "decay": d, "sustain": s, "release": r,
            "fit_gate_db": round(gate_err, 1), "fit_release_db": round(rel_err, 1),
            "fit_note": note, "fit_gate_ms": round(gate_ms)}


def channel_note_stats(events: List[Dict], channel: int,
                       sec_per_unit: float) -> Tuple[int, float]:
    """(median note, 90th-percentile note length in ms) for a channel.
    A long note's curve contains every shorter note's as a prefix, so
    fitting the long one keeps short notes right too."""
    held = {}
    lens, notes = [], []
    for e in events:
        if e.get("channel") != channel:
            continue
        if e["type"] == "note_on":
            held[e["note"]] = e["t"]
            notes.append(e["note"])
        elif e["type"] == "note_off" and e["note"] in held:
            lens.append((e["t"] - held.pop(e["note"])) * sec_per_unit * 1000)
    if not notes:
        return 60, 250.0
    notes.sort()
    lens.sort()
    return notes[len(notes) // 2], (lens[min(len(lens) - 1, len(lens) * 9 // 10)]
                                    if lens else 250.0)
