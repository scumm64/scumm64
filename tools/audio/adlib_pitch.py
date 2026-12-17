#!/usr/bin/env python3
"""AdLib music pitch -> SID note, the way SCUMM v3-v5's Player_AD sounds it.

The music pipeline used to treat an AdLib note number as a MIDI note 1:1.
That is right only for patches whose carrier multiplier is 2.  What the
listener hears is set by three things (ScummVM player_ad.cpp):

  setupFrequency():  f = note - 31 (clamped at 0); octave = f // 12;
                     fnum = _noteFrequencies[f % 12]; block = octave
  OPL2:              Hz  = fnum * 49716 / 2**(20 - block)
  carrier operator:  Hz *= MULT[reg $20 & $0F]    (the audible operator)

iMUSE's AdLib driver (imuse_player/adlib_driver.py playNote) takes the same three
steps with its own table: note2 = note - 4; block = note2 // 12; fnum =
NOTE_FREQ[(note2 % 12 + 3) * 8].  An IR that declares `pitch_model` picks this.

A rhythm-mode instrument (raw[13] != 0) ignores the note: setupRhythm()
writes A0/B0 from the patch's first two bytes, the ones setupChannel()
skips.  MI1 EGA has no rhythm-mode music instruments, but other v4/v5
titles may.

IR layout reminder: an adlib_sound IR instrument's `raw` INCLUDES the two
bytes setupChannel() skips, so C0 = raw[2], modulator regs = raw[3..7],
carrier regs = raw[8..12] (carrier $20 = raw[8]), rhythm = raw[13].

The SID note is the nearest equal-tempered MIDI note to that Hz (A4=440),
folded down by octaves into the range the PAL SID frequency register can
reach.  AdLib's note table sits ~16 cents flat of concert pitch, so the
rounding error is a near-constant offset, not per-note detuning.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import math
from typing import Dict, List, Tuple

OPL_HZ = 49716                     # OPL2 sample clock (14.31818 MHz / 288)
MULT_TABLE = [0.5, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 12, 12, 15, 15]
NOTE_FREQUENCIES = [0x200, 0x21E, 0x23F, 0x261, 0x285, 0x2AB,
                    0x2D4, 0x300, 0x32E, 0x35E, 0x390, 0x3C7]

PAL_CLOCK_HZ = 985_248
SID_MAX_HZ = 0xFFFF * PAL_CLOCK_HZ / (1 << 24)       # ~3848 Hz
SID_MAX_NOTE = int(math.floor(69 + 12 * math.log2(SID_MAX_HZ / 440)))  # 106

PITCH_MODEL = "player_ad-carrier-mult-v1"
IMUSE_PITCH_MODEL = "imuse-playnote-v1"


def opl_hz(fnum: int, block: int, mult: float) -> float:
    return fnum * OPL_HZ / (1 << (20 - block)) * mult


def note_fnum_block(note: int) -> Tuple[int, int]:
    """Player_AD::setupFrequency, minus the register packing."""
    f = max(note - 31, 0)
    octave, f = divmod(f, 12)
    return NOTE_FREQUENCIES[f], min(octave, 7)


def imuse_note_fnum_block(note: int) -> Tuple[int, int]:
    """AdLibDriver.playNote with no bend or detune."""
    from imuse_player.adlib_driver import NOTE_FREQ
    note2 = (note - 4) & 0xFF
    note2 = note2 if note2 < 128 else 0
    octave, f = divmod(note2, 12)
    return NOTE_FREQ[(f + 3) << 3], min(octave, 7)


def carrier_mult(raw: bytes) -> float:
    return MULT_TABLE[raw[8] & 0x0F]


def adlib_note_hz(note: int, raw: bytes, model: str = PITCH_MODEL) -> float:
    """Audible fundamental of AdLib music note `note` on patch `raw`."""
    if model == IMUSE_PITCH_MODEL:
        fnum, block = imuse_note_fnum_block(note)
    elif raw[13]:                                     # rhythm mode
        fnum = raw[0] | ((raw[1] & 0x03) << 8)
        block = (raw[1] >> 2) & 0x07
    else:
        fnum, block = note_fnum_block(note)
    return opl_hz(fnum, block, carrier_mult(raw))


def hz_to_sid_note(hz: float) -> Tuple[int, float]:
    """(nearest MIDI note folded into SID range, cents error)."""
    exact = 69 + 12 * math.log2(hz / 440.0)
    n = int(round(exact))
    cents = (exact - n) * 100
    while n > SID_MAX_NOTE:
        n -= 12
    return max(n, 0), cents


def sid_note(note: int, raw: bytes, model: str = PITCH_MODEL) -> int:
    return hz_to_sid_note(adlib_note_hz(note, raw, model))[0]


def channel_patches(src_ir: Dict) -> Dict[int, bytes]:
    """Source channel -> raw instrument bytes, from an adlib_sound IR."""
    return {ins["channel"]: bytes.fromhex(ins["raw"])
            for ins in src_ir["instruments"]}


def annotate(events: List[Dict], src_ir: Dict) -> Dict:
    """Add `sid_note` to every note_on in a voice timeline (in place).

    Returns stats: per-channel semitone shift vs the old 1:1 mapping,
    notes folded down an octave, and the worst rounding error."""
    patches = channel_patches(src_ir)
    model = src_ir.get("pitch_model", PITCH_MODEL)
    shift: Dict[int, set] = {}
    folded = 0
    worst = 0.0
    for e in events:
        if e.get("type") != "note_on":
            continue
        raw = patches[e["channel"]]
        hz = adlib_note_hz(e["note"], raw, model)
        n, cents = hz_to_sid_note(hz)
        exact_n = int(round(69 + 12 * math.log2(hz / 440.0)))
        folded += exact_n != n
        worst = max(worst, abs(cents))
        e["sid_note"] = n
        shift.setdefault(e["channel"], set()).add(n - e["note"])
    return {"pitch_model": model,
            "shift_vs_1to1": {str(c): sorted(s) for c, s in sorted(shift.items())},
            "folded_octave_down": folded,
            "worst_round_cents": round(worst, 1)}


def event_sid_note(e: Dict) -> int:
    """The note a SID consumer plays for timeline note_on `e`."""
    if "sid_note" not in e:
        raise KeyError("voice timeline has no sid_note (pre-pitch-fix "
                       "downmix) -- rerun tools/audio/downmix_to_sid_voices.py")
    return e["sid_note"]
