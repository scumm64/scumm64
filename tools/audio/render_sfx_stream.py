#!/usr/bin/env python3
"""Pre-render SCUMM AdLib SFX into SCUMM64 SID voice-relative mini-streams.

The SCUMM SFX format is a procedural mini-language with software
envelopes and RNG — instead of
interpreting it on the C64, this tool executes ScummVM's
Player_AD::parseSlot/updateSlot/processNote/processNoteEnvelope
semantics (engines/scumm/players/player_ad.cpp) in Python at the
original rates (472 Hz callback, SFX update every 4th = 118 Hz),
captures the emulated OPL2 register state once per 50 Hz PAL frame,
and maps the most salient channel onto a SID voice.

Output grammar = Format A (§5.1) restricted to voice-RELATIVE register
indices 0-6 (§5.3); the cart driver adds the stolen voice's register
base at play time.  Frame 0 always writes ALL SEVEN voice registers —
the stolen voice holds live music values, so the mini-stream must fully
initialize it (this also makes loop-to-start correct by construction).

AdLib → SID mapping (kept lean; the corpus only modulates freq_A0,
carrier_TL and 'none'):
  pitch  : F-num/block (+ carrier MULT) → Hz → SID 16-bit freq, exact,
           per frame
  gate   : OPL B0 bit 5 → SID control bit 0; off→on inside one frame
           becomes an off,on write pair (retrigger)
  level  : SID has no per-voice volume — the software carrier-TL curve
           drives the SUSTAIN nibble (the SID envelope tracks sustain
           DOWNWARD while gated; rising curves are approximated by the
           attack phase).  Percussive patches (carrier SL=15) force
           sustain 0 + mapped decay so the note dies on its own.
  timbre : waveform from the patch archetype heuristic
           (map_adlib_to_sid.pick_waveform); ADSR rate nibbles inverted
           (AdLib higher=faster, SID higher=SLOWER — note that
           map_adlib_to_sid.map_adsr copies them straight, which is a
           polarity bug; not reused here).

Per-SFX overrides (waveform, salient channel, loop cap, priority, a SID
pitch sweep for FM-noise patches …) come from the optional overrides
JSON — data, not code (see --overrides).

Usage:
    # one effect, human-readable trace
    python3 tools/audio/render_sfx_stream.py data/unpacked/.../SO_022/AD.dmp

    # whole corpus -> minis + manifest (the packer's input)
    python3 tools/audio/render_sfx_stream.py --emit-all data/unpacked \
        --out-dir data/sid/sfx [--wav]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

HERE = str(TOOLS)
sys.path.insert(0, HERE)

from decode_adlib_patches import decode_patch          # noqa: E402
from map_adlib_to_sid import pick_waveform             # noqa: E402
from parse_adlib_sfx import (parse_sfx,                # noqa: E402
                             strip_chunk_header)
from sid2stream import write_sidstream                 # noqa: E402

# ---------------------------------------------------------------------------
# Player_AD constants (player_ad.cpp)
# ---------------------------------------------------------------------------

CALLBACK_HZ = 472.0
FRAME_HZ = 50.0
CALLBACKS_PER_FRAME = CALLBACK_HZ / FRAME_HZ           # 9.44

OPERATOR_OFFSET_TABLE = [0, 3, 1, 4, 2, 5, 8, 11, 9, 12, 10, 13,
                         16, 19, 17, 20, 18, 21]
NOTE_BIAS_TABLE = [0x00, 0x00, 0x3F, 0x00, 0x3F, 0x00, 0x00]
NUM_STEPS_TABLE = [1, 4, 6, 8, 10, 14, 18, 24,
                   36, 64, 100, 160, 240, 340, 600, 1200]
NOTE_ADJUST_SCALE_TABLE = [255, 7, 63, 15, 63, 15, 63]
NOTE_ADJUST_TABLE = [0, 4369, 8738, 13107, 17476, 21845, 26214, 30583,
                     34952, 39321, 43690, 48059, 52428, 56797, 61166, 65535]
USE_OPERATOR_TABLE = [False, False, True, True, True, True, False]
CHANNEL_OFFSET_TABLE = [0, 1, 2, 3, 4, 5, 6, 7, 8, 8, 7]
CHANNEL_OPERATOR_OFFSET_TABLE = [0, 0, 1, 1, 0, 0, 0]
BASE_REGISTER_TABLE = [0xA0, 0xC0, 0x40, 0x20, 0x40, 0x20, 0x00]
REGISTER_MASK_TABLE = [0xFF, 0x0E, 0x3F, 0x0F, 0x3F, 0x0F, 0x00]
REGISTER_SHIFT_TABLE = [0, 1, 0, 0, 0, 0, 0]
MULT_TABLE = [0.5, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 10, 12, 12, 15, 15]

STATE_OFF, STATE_PARSE, STATE_PLAY = 0, 1, 2
NOTE_PREINIT, NOTE_ATTACK, NOTE_DECAY = -1, 0, 1
NOTE_SUSTAIN, NOTE_RELEASE, NOTE_DEAD = 2, 3, 4

OPL_HZ = 49716.0
SID_PAL_HZ = 985248.0
SID_FREQ_FACTOR = 16777216.0 / SID_PAL_HZ              # reg = Hz * this

WAVE_BITS = {"noise": 0x80, "pulse": 0x40, "saw": 0x20, "triangle": 0x10}

# SID release-nibble → ms (PAL datasheet) for the end tail.
SID_RELEASE_MS = [6, 24, 48, 72, 114, 168, 204, 240,
                  300, 750, 1500, 2400, 3000, 9000, 15000, 24000]

ONESHOT_CAP_FRAMES = 750        # 15 s first try for one-shots
EXTENDED_CAP_FRAMES = 3000      # 60 s retry before declaring "never ends"
LOOP_CAP_FRAMES = 200           # 4 s per loop pass, then loop-to-start
MAX_TAIL_FRAMES = 50            # 1 s of release breathing room before $FF
MAX_IDLE_RUN = 126


# ---------------------------------------------------------------------------
# Player_AD SFX engine (register-faithful)
# ---------------------------------------------------------------------------

class Note:
    def __init__(self):
        self.state = NOTE_PREINIT
        self.playTime = 0
        self.sustainTimer = 0
        self.instrumentValue = 0
        self.bias = 0
        self.preIncrease = 0
        self.adjust = 0
        self.env_step = 0
        self.env_stepIncrease = 0
        self.env_stepCounter = 0
        self.env_timer = 0


class Channel:
    def __init__(self, hw, start):
        self.hw = hw
        self.state = STATE_PARSE
        self.cur = start
        self.start = start
        self.instrumentData = [0] * 7
        self.notes = [Note(), Note()]
        self.first_instrument = None    # raw 14 bytes, for the patch map


class SfxEngine:
    """Player_AD's SFX half: one SfxSlot, hw channels 0..N-1."""

    def __init__(self, payload: bytes, channel_starts: List[int]):
        self.data = payload
        self.regs = [0] * 256
        self.rndSeed = 1
        self.sfxTimer = 4
        self.write_log: List[Tuple[int, int]] = []
        self.channels = [Channel(hw, start)
                         for hw, start in enumerate(channel_starts)]
        self.writeReg(0xBD, 0x00)      # startSfx

    # -- register helpers ---------------------------------------------------
    def writeReg(self, r, v):
        v &= 0xFF
        self.regs[r] = v
        self.write_log.append((r, v))

    def readReg(self, r):
        return self.regs[r]

    def getRnd(self):
        if self.rndSeed & 1:
            self.rndSeed >>= 1
            self.rndSeed ^= 0xB8
        else:
            self.rndSeed >>= 1
        return self.rndSeed

    def _special_reg(self, hw, offset):
        if USE_OPERATOR_TABLE[offset]:
            reg = OPERATOR_OFFSET_TABLE[
                CHANNEL_OPERATOR_OFFSET_TABLE[offset] + hw * 2]
        else:
            reg = CHANNEL_OFFSET_TABLE[hw]
        return reg + BASE_REGISTER_TABLE[offset]

    def writeRegisterSpecial(self, hw, value, offset):
        if offset == 6:
            return
        reg = self._special_reg(hw, offset)
        rv = self.readReg(reg) & (~REGISTER_MASK_TABLE[offset] & 0xFF)
        rv |= (value & 0xFF) << REGISTER_SHIFT_TABLE[offset]
        self.writeReg(reg, rv)

    def readRegisterSpecial(self, hw, default, offset):
        if offset == 6:
            return 0
        reg = self._special_reg(hw, offset)
        rv = default if default else self.readReg(reg)
        rv &= REGISTER_MASK_TABLE[offset]
        return rv >> REGISTER_SHIFT_TABLE[offset]

    # -- setup ----------------------------------------------------------------
    def setupOperator(self, opr, off):
        for i, base in enumerate((0x20, 0x40, 0x60, 0x80, 0xE0)):
            self.writeReg(base + opr, self.data[off + i])

    def setupChannel(self, hw, instrOffset):
        off = instrOffset + 2
        self.writeReg(0xC0 + hw, self.data[off])
        self.setupOperator(OPERATOR_OFFSET_TABLE[hw * 2 + 0], off + 1)
        self.setupOperator(OPERATOR_OFFSET_TABLE[hw * 2 + 1], off + 6)

    def clearChannel(self, ch):
        self.writeReg(0xA0 + ch.hw, 0x00)
        self.writeReg(0xB0 + ch.hw, 0x00)

    def noteOffOn(self, hw):
        rv = self.readReg(0xB0 | hw)
        self.writeReg(0xB0 | hw, rv & 0xDF)
        self.writeReg(0xB0 | hw, rv | 0x20)

    # -- note state machine ----------------------------------------------------
    def setupNoteEnvelopeState(self, note, steps, adjust):
        note.preIncrease = 0
        if abs(adjust) > steps:
            note.preIncrease = 1
            note.adjust = int(adjust / steps)          # C trunc-toward-0
            note.env_stepIncrease = abs(adjust) % steps
        else:
            note.adjust = adjust
            note.env_stepIncrease = abs(adjust)
        note.env_step = steps
        note.env_stepCounter = 0
        note.env_timer = steps

    def processNoteEnvelope(self, note):
        if note.preIncrease:
            note.instrumentValue += note.adjust
        note.env_stepCounter += note.env_stepIncrease
        if note.env_stepCounter >= note.env_step:
            note.env_stepCounter -= note.env_step
            note.instrumentValue += -1 if note.adjust < 0 else 1
        note.env_timer -= 1
        return note.env_timer == 0

    def processNote(self, note, ch, off):
        note.state += 1
        if note.state == NOTE_DEAD:
            return True
        ido = self.data[off] & 0x07
        note.bias = NOTE_BIAS_TABLE[ido]
        dataValue = ch.instrumentData[ido] if note.state == NOTE_ATTACK else 0
        v = self.readRegisterSpecial(ch.hw, dataValue, ido)
        if note.bias:
            v = (note.bias - v) & 0xFF
        note.instrumentValue = v
        if note.state == NOTE_SUSTAIN:
            note.sustainTimer = NUM_STEPS_TABLE[self.data[off + 3] >> 4]
            if self.data[off] & 0x40:
                note.sustainTimer = \
                    ((self.getRnd() << 8) * note.sustainTimer >> 16) + 1
        else:
            if note.state == NOTE_RELEASE:
                timer1 = self.data[off + 3] & 0x0F
                timer2 = 0
            else:
                timer1 = self.data[off + note.state + 1] >> 4
                timer2 = self.data[off + note.state + 1] & 0x0F
            adjust = ((NOTE_ADJUST_TABLE[timer2] *
                       NOTE_ADJUST_SCALE_TABLE[ido]) >> 16) \
                - note.instrumentValue
            self.setupNoteEnvelopeState(note, NUM_STEPS_TABLE[timer1], adjust)
        return False

    def parseNote(self, note, ch, off):
        if self.data[off] & 0x80:
            note.state = NOTE_PREINIT
            self.processNote(note, ch, off)
            note.playTime = 0
            if self.data[off] & 0x20:
                note.playTime = (self.data[off + 4] >> 4) * 118 \
                    + (self.data[off + 4] & 0x0F) * 8

    # -- record parsing / per-tick update ---------------------------------------
    def parseSlot(self, ch):
        while True:
            cur = ch.cur
            cmd = self.data[cur] if cur < len(self.data) else 0xFF
            if cmd == 1:
                raw = self.data[cur + 1:cur + 15]
                ch.instrumentData[0] = raw[0]
                ch.instrumentData[1] = raw[2]
                ch.instrumentData[2] = raw[9]
                ch.instrumentData[3] = raw[8]
                ch.instrumentData[4] = raw[4]
                ch.instrumentData[5] = raw[3]
                ch.instrumentData[6] = 0
                if ch.first_instrument is None:
                    ch.first_instrument = bytes(raw)
                self.setupChannel(ch.hw, cur + 1)
                self.writeReg(0xA0 + ch.hw, raw[0])
                self.writeReg(0xB0 + ch.hw, raw[1] & 0xDF)
                ch.cur += 15
            elif cmd == 2:
                ch.state = STATE_PLAY
                self.noteOffOn(ch.hw)
                self.parseNote(ch.notes[0], ch, cur + 1)
                self.parseNote(ch.notes[1], ch, cur + 6)
                return
            elif cmd == 0x80:
                ch.cur = ch.start
            else:                       # next-channel marker or 0xFF: done
                self.clearChannel(ch)
                ch.state = STATE_OFF
                return

    def updateSlot(self, ch):
        base = ch.cur + 1
        for num in (0, 1):
            off = base + num * 5
            if not (self.data[off] & 0x80):
                continue
            note = ch.notes[num]
            updateNote = False
            if note.state == NOTE_SUSTAIN:
                note.sustainTimer -= 1
                if note.sustainTimer == 0:
                    updateNote = True
            else:
                updateNote = self.processNoteEnvelope(note)
                if note.bias:
                    self.writeRegisterSpecial(
                        ch.hw, (note.bias - note.instrumentValue) & 0xFF,
                        self.data[off] & 0x07)
                else:
                    self.writeRegisterSpecial(
                        ch.hw, note.instrumentValue & 0xFF,
                        self.data[off] & 0x07)
            if updateNote:
                if self.processNote(note, ch, off):
                    if not (self.data[off] & 0x08):
                        ch.cur += 11
                        ch.state = STATE_PARSE
                        continue
                    elif self.data[off] & 0x10:
                        self.noteOffOn(ch.hw)
                    note.state = NOTE_PREINIT
                    self.processNote(note, ch, off)
            if self.data[off] & 0x20:
                note.playTime -= 1
                if note.playTime == 0:
                    ch.cur += 11
                    ch.state = STATE_PARSE

    def update_tick(self):
        """One 118 Hz SFX update (updateSfx body, single slot)."""
        for ch in self.channels:
            if ch.state == STATE_PARSE:
                self.parseSlot(ch)
            elif ch.state == STATE_PLAY:
                self.updateSlot(ch)

    def callback(self):
        """One 472 Hz timer callback."""
        self.sfxTimer -= 1
        if self.sfxTimer:
            return
        self.sfxTimer = 4
        self.update_tick()

    @property
    def done(self):
        return all(ch.state == STATE_OFF for ch in self.channels)


# ---------------------------------------------------------------------------
# 50 Hz sampling
# ---------------------------------------------------------------------------

def run_engine(payload: bytes, channel_starts: List[int], cap_frames: int):
    """Per-frame snapshots: for each frame, one dict per channel
    {fnum, block, gate, mult, att, retrig} — state at frame END plus
    whether the gate saw an off→on edge inside the frame.
    Returns (engine, frames, ended_at_frame_or_None)."""
    eng = SfxEngine(payload, channel_starts)
    frames = []
    acc = 0.0
    ended_at = None
    for f in range(cap_frames):
        eng.write_log.clear()
        acc += CALLBACKS_PER_FRAME
        n = int(acc)
        acc -= n
        for _ in range(n):
            eng.callback()
        snap = []
        for ch in eng.channels:
            b0 = eng.regs[0xB0 + ch.hw]
            a0 = eng.regs[0xA0 + ch.hw]
            car_op = OPERATOR_OFFSET_TABLE[ch.hw * 2 + 1]
            att = eng.regs[0x40 + car_op] & 0x3F
            mult = MULT_TABLE[eng.regs[0x20 + car_op] & 0x0F]
            gate = bool(b0 & 0x20)
            edges = [bool(v & 0x20) for r, v in eng.write_log
                     if r == 0xB0 + ch.hw]
            retrig = False
            g: Optional[bool] = None
            for e in edges:
                if g is False and e:
                    retrig = True
                g = e
            snap.append({"fnum": a0 | ((b0 & 3) << 8),
                         "block": (b0 >> 2) & 7,
                         "gate": gate, "mult": mult, "att": att,
                         "retrig": retrig})
        frames.append(snap)
        if eng.done:
            ended_at = f
            break
    return eng, frames, ended_at


def choose_channel(frames: List[List[Dict]], override: Dict) -> int:
    if "channel" in override:
        return override["channel"]
    n = len(frames[0]) if frames else 1
    scores = [0] * n
    for snap in frames:
        for c, st in enumerate(snap):
            if st["gate"]:
                scores[c] += 63 - st["att"]
    return max(range(n), key=lambda c: scores[c])


# ---------------------------------------------------------------------------
# AdLib → SID mapping
# ---------------------------------------------------------------------------

def adlib_hz(fnum: int, block: int, mult: float) -> float:
    return fnum * OPL_HZ / (1 << (20 - block)) * mult


def invert_rate(adlib_rate: int) -> int:
    """AdLib AR/DR/RR: higher = faster.  SID A/D/R: higher = SLOWER."""
    return max(0, min(15, 15 - adlib_rate))


def sid_patch_for(instr14: bytes, override: Dict) -> Dict:
    """SID waveform + ADSR nibbles from the channel's instrument bytes.

    instr14 layout (parse_adlib_sfx INSTRUMENT record): [0]=A0 [1]=B0
    [2]=C0 [3..7]=modulator [8..12]=carrier [13]=pad — identical to the
    music patch layout decode_patch expects ([0..1] are skip bytes)."""
    decoded = decode_patch(instr14.hex())
    if "waveform" in override:
        wave = override["waveform"]
        wave_why = [f"override: {wave}"]
    else:
        # SFX noise heuristic: a loud modulator (strong FM) plus high
        # feedback is a noise-ish source; else the music mapper's rules.
        mod_att = decoded["modulator"]["0x40"]["total_level"]
        fb = decoded["fb_cnt"]["feedback"]
        if mod_att <= 8 and fb >= 6:
            wave, wave_why = "noise", [
                f"mod TL {mod_att} (loud) + feedback {fb} -> noise"]
        else:
            pick = pick_waveform(decoded, "SFX")
            wave, wave_why = pick["waveform"], pick["reasoning"]
    car = decoded["carrier"]
    patch = {
        "wave": wave, "wave_bit": WAVE_BITS[wave],
        "attack": invert_rate(car["0x60"]["attack"]),
        "decay": invert_rate(car["0x60"]["decay"]),
        "release": invert_rate(car["0x80"]["release"]),
        "adlib_sl": car["0x80"]["sustain_level"],
        "why": wave_why,
    }
    patch["percussive"] = (patch["adlib_sl"] == 15)
    if patch["percussive"]:
        # OPL envelope would decay to silence while gated — mirror with
        # sustain 0; keep the mapped decay so the note dies similarly.
        patch["sustain_base"] = 0
    else:
        patch["sustain_base"] = 15 - patch["adlib_sl"]
        if patch["adlib_sl"] == 0:
            # Sustain level 0 dB: the OPL decay goes nowhere, so any fade
            # is the software TL curve, which emit_mini writes into the
            # SUSTAIN nibble every frame.  The SID only follows a lowered
            # sustain at its DECAY rate, and the copied AdLib decay (Loom's
            # distaff notes: 4 -> SID 11, ~2.4 s over the range) kept the
            # note near full level through a 0.8 s fade, so it was cut off
            # loud at the handback.  Decay 0 tracks the sustain within a
            # frame (2026-11-17; with the dB level mapping: -14.0 dB at
            # key-off against the original's -14.2).
            patch["decay"] = 0
    for k in ("attack", "decay", "release", "sustain_base", "freq_sweep"):
        if k in override:
            patch[k] = override[k]
    return patch


def level_to_sustain(att: int, patch: Dict, att_ref: int = 0) -> int:
    """Carrier TL attenuation (0 = loud, 63 = silent; 0.75 dB per step) →
    SID sustain nibble, scaled by the patch's chip sustain ceiling.

    The SID's envelope output is linear AMPLITUDE (sustain s = level
    s*$11), TL is decibels, so the level goes through 10^(dB/20); it was
    mapped as a straight line until 2026-11-17, which left a fade ~25 dB
    down at half volume (Loom's distaff notes: key-off at TL 33 played at
    sustain 8/15 and the 1 s tail then cut a loud note -- the "chopped off"
    ending heard in play).  Measured from `att_ref`, the effect's loudest
    frame: its peak stays at the patch ceiling, as before and as the music
    (which peaks at full level), and only the fade's shape changes."""
    if patch["percussive"]:
        return 0
    db = -0.75 * max(0, att - att_ref)
    amp = 10.0 ** (db / 20.0)
    return max(0, min(15, int(round(amp * patch["sustain_base"]))))


def emit_mini(frames: List[List[Dict]], salient: int,
              patch: Dict) -> Tuple[List[List[Tuple[int, int]]], Dict]:
    """Voice-relative (reg, val) writes per frame for the salient channel.

    Frame 0 writes all seven registers (module docstring); later frames
    are deltas against the previously EMITTED state."""
    out: List[List[Tuple[int, int]]] = []
    prev: Dict[int, int] = {}
    ad = (patch["attack"] << 4) | patch["decay"]
    stats = {"rising_sus_frames": 0, "retrigs": 0}
    # the effect's loudest carrier level while gated (level_to_sustain)
    gated = [snap[salient]["att"] for snap in frames if snap[salient]["gate"]]
    att_ref = min(gated) if gated else 0

    for f, snap in enumerate(frames):
        st = snap[salient]
        writes: List[Tuple[int, int]] = []

        def w(reg, val):
            if prev.get(reg) != val:
                writes.append((reg, val))
                prev[reg] = val

        hz = adlib_hz(st["fnum"], st["block"], st["mult"])
        if patch.get("freq_sweep"):
            # An FM-noise patch (loud modulator, high feedback) carries its
            # character in the sidebands, not in the carrier pitch, which
            # may sit near 0 Hz; SID noise clocked that slowly is silence.
            # The override names the SID pitch: a geometric sweep from
            # [0] to [1] over the effect (equal values = constant).
            lo, hi = patch["freq_sweep"]
            t = f / max(1, len(frames) - 1)
            hz = lo * (hi / lo) ** t
        sfreq = min(0xFFFF, int(round(hz * SID_FREQ_FACTOR)))
        sus = level_to_sustain(st["att"], patch, att_ref)
        ctrl = patch["wave_bit"] | (1 if st["gate"] else 0)

        if f == 0:
            # full voice init, unconditional
            for reg, val in ((0, sfreq & 0xFF), (1, sfreq >> 8),
                             (2, 0x00), (3, 0x08),      # PW = $800 (50%)
                             (5, ad), (6, (sus << 4) | patch["release"]),
                             (4, ctrl)):
                writes.append((reg, val))
                prev[reg] = val
            out.append(writes)
            continue

        w(0, sfreq & 0xFF)
        w(1, sfreq >> 8)
        if sus > (prev.get(6, 0) >> 4):
            stats["rising_sus_frames"] += 1
        w(6, (sus << 4) | patch["release"])
        if st["retrig"] and st["gate"]:
            stats["retrigs"] += 1
            # explicit off,on pair — envelope retrigger
            writes.append((4, ctrl & 0xFE))
            writes.append((4, ctrl))
            prev[4] = ctrl
        else:
            w(4, ctrl)
        out.append(writes)
    return out, stats


def serialize_mini(frame_writes: List[List[Tuple[int, int]]],
                   loop: bool, tail_frames: int) -> bytes:
    """Format-A body from per-frame write lists (mini-stream flavor:
    loop point is always the stream start, so no loop-state injection).
    Appends `tail_frames` of idle before the $FF end marker so one-shot
    releases can breathe before the driver hands the voice back."""
    body = bytearray()
    idle = 0

    def flush():
        nonlocal idle
        while idle > 0:
            k = min(idle, MAX_IDLE_RUN)
            body.append(0x80 | k)
            idle -= k

    for writes in frame_writes:
        if not writes:
            idle += 1
            continue
        flush()
        assert len(writes) <= 24, "mini-stream frame exceeds record limit"
        body.append(len(writes))
        for reg, val in writes:
            assert 0 <= reg <= 6, f"non-voice-relative reg {reg} in mini"
            body.append(reg)
            body.append(val)
    if not loop:
        idle += tail_frames
    flush()
    body.append(0xFF)
    return bytes(body)


# ---------------------------------------------------------------------------
# Rendering one SFX end-to-end
# ---------------------------------------------------------------------------

def render_sfx(payload: bytes, override: Dict) -> Dict:
    sfx = parse_sfx(payload)
    starts = [ch["start_offset"] for ch in sfx["channels"]]
    looping = any(r["type"] == "loop"
                  for ch in sfx["channels"] for r in ch["records"])
    loop_cap = override.get("loop_frames", LOOP_CAP_FRAMES)
    cap = loop_cap if looping \
        else override.get("cap_frames", ONESHOT_CAP_FRAMES)
    eng, frames, ended_at = run_engine(payload, starts, cap)
    if not looping and ended_at is None:
        # Long finite sequences (SO_015 ≈ 34 s) must genuinely END —
        # busy-wait scripts poll isSoundRunning on one-shots.  Retry
        # with a generous cap; only a true drone becomes a loop.
        eng, frames, ended_at = run_engine(payload, starts,
                                           EXTENDED_CAP_FRAMES)
        if ended_at is None:
            print(f"// note: SFX never ends (drone) — looping at "
                  f"{loop_cap} frames", file=sys.stderr)
            looping = True
            frames = frames[:loop_cap]
    salient = choose_channel(frames, override)
    ch = eng.channels[salient]
    if ch.first_instrument is None:
        raise SystemExit("salient channel never defined an instrument")
    patch = sid_patch_for(ch.first_instrument, override)
    frame_writes, emit_stats = emit_mini(frames, salient, patch)
    tail = min(MAX_TAIL_FRAMES,
               SID_RELEASE_MS[patch["release"]] // 20 + 1)
    body = serialize_mini(frame_writes, looping, tail)
    return {
        "sfx": sfx,
        "body": body,
        "loop": looping,
        "frames": len(frames),
        "salient": salient,
        "patch": patch,
        # the resource's priority byte was tuned for the AdLib player's three
        # SFX slots; SCUMM64 has one, so a game may re-rank an effect (data)
        "priority": override.get("priority", sfx["priority"]),
        "emit_stats": emit_stats,
        "channel_snapshots": frames,
    }


# ---------------------------------------------------------------------------
# Preview (.sidstream on voice 1 + volume, → PSID → WAV via sidplayfp)
# ---------------------------------------------------------------------------

def write_preview(res: Dict, stem: str, build_dir: str,
                  wav: bool) -> Optional[str]:
    """Mini-stream → absolute Format-A .sidstream (voice-relative regs are
    already voice-1 absolute indices; add a master-volume write) → .sid
    via build_stream_player.py → .wav via sidplayfp (if requested)."""
    os.makedirs(build_dir, exist_ok=True)
    body = bytearray(res["body"])
    # inject volume=15 as the first record's extra write (prepend a
    # 1-write record; simpler: prepend its own record for frame 0)
    body = bytes([1, 24, 0x0F]) + body
    ss_path = os.path.join(build_dir, stem + ".sidstream")
    write_sidstream(ss_path, body, res["loop"], 1.0, 0,
                    3 if res["loop"] else 0)
    sid_path = os.path.join(build_dir, stem + ".sid")
    subprocess.run([sys.executable,
                    os.path.join(HERE, "audio/sid", "build_stream_player.py"),
                    ss_path, "-o", sid_path],
                   check=True, capture_output=True)
    if not wav:
        return None
    wav_path = os.path.join(build_dir, stem + ".wav")
    dur = max(2, int(res["frames"] / 50.0 + 1.5))
    subprocess.run(["sidplayfp", f"-t{dur}", "-w" + wav_path, sid_path],
                   check=True, capture_output=True)
    return wav_path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def load_payload(path: str) -> bytes:
    with open(path, "rb") as f:
        payload, _ = strip_chunk_header(f.read())
    if len(payload) > 2 and payload[2] == 0x80:
        sys.exit(f"{path}: music resource — use sid2stream/gen_snd_tracks")
    return payload


def print_trace(res: Dict, name: str) -> None:
    p = res["patch"]
    print(f"=== {name}: {res['frames']} frames "
          f"({res['frames'] / 50.0:.2f} s), "
          f"{'LOOP' if res['loop'] else 'one-shot'}, "
          f"{len(res['body'])} B mini-stream ===")
    print(f"priority {res['priority']}, salient channel {res['salient']}, "
          f"wave {p['wave']} (A={p['attack']} D={p['decay']} "
          f"Sbase={p['sustain_base']} R={p['release']})")
    for why in p["why"]:
        print(f"  wave: {why}")
    print(f"  emit: {res['emit_stats']}")
    for f, snap in enumerate(res["channel_snapshots"][:40]):
        st = snap[res["salient"]]
        hz = adlib_hz(st["fnum"], st["block"], st["mult"])
        print(f"  f{f:03d} gate={int(st['gate'])} "
              f"hz={hz:8.1f} att={st['att']:2d}"
              f"{' RETRIG' if st['retrig'] else ''}")
    if res["frames"] > 40:
        print(f"  ... ({res['frames'] - 40} more frames)")


def emit_all(root: str, out_dir: str, overrides_path: Optional[str],
             wav: bool) -> int:
    overrides = {}
    if overrides_path and os.path.exists(overrides_path):
        with open(overrides_path) as f:
            overrides = json.load(f)
    # collect unique payloads (many SO ids share bytes)
    by_md5: Dict[str, Dict] = {}
    for dirpath, _dirs, files in os.walk(root):
        if "AD.dmp" not in files:
            continue
        so = os.path.basename(dirpath)
        if not so.startswith("SO_"):
            continue
        payload = None
        with open(os.path.join(dirpath, "AD.dmp"), "rb") as f:
            blob = f.read()
        payload, _ = strip_chunk_header(blob)
        if len(payload) > 2 and payload[2] == 0x80:
            continue
        sid = int(so[3:])
        import hashlib
        md5 = hashlib.md5(payload).hexdigest()
        ent = by_md5.setdefault(md5, {"payload": payload, "ids": set()})
        ent["ids"].add(sid)

    os.makedirs(out_dir, exist_ok=True)
    build_dir = os.path.join(HERE, "audio/sid", "build", "sfx")
    manifest = []
    total = 0
    for md5, ent in sorted(by_md5.items(),
                           key=lambda kv: min(kv[1]["ids"])):
        canon = min(ent["ids"])
        stem = f"sfx_{canon:03d}"
        ov = overrides.get(str(canon), {})
        res = render_sfx(ent["payload"], ov)
        fname = stem + ".sfxmini"
        with open(os.path.join(out_dir, fname), "wb") as f:
            f.write(res["body"])
        try:
            write_preview(res, stem, build_dir, wav)
        except subprocess.CalledProcessError as e:
            print(f"// preview failed for {stem}: {e}", file=sys.stderr)
        manifest.append({
            "ids": sorted(ent["ids"]),
            "file": fname,
            "priority": res["priority"],
            "loop": res["loop"],
            "bytes": len(res["body"]),
            "frames": res["frames"],
            "salient_channel": res["salient"],
            "wave": res["patch"]["wave"],
            "emit_stats": res["emit_stats"],
        })
        total += len(res["body"])
        print(f"{stem}: ids {sorted(ent['ids'])} "
              f"{len(res['body']):5d} B {res['frames']:3d} frames "
              f"{'LOOP' if res['loop'] else 'once'} "
              f"wave={res['patch']['wave']}")
    mpath = os.path.join(out_dir, "sfx_manifest.json")
    with open(mpath, "w") as f:
        json.dump({"comment": "generated by tools/audio/render_sfx_stream.py "
                              "--emit-all; consumed by gen_snd_tracks.py",
                   "sfx": manifest}, f, indent=1)
    print(f"\n{len(manifest)} unique SFX, {total} B mini-streams total; "
          f"manifest: {mpath}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("path", nargs="?", help="one SFX AD.dmp to render")
    ap.add_argument("--emit-all", metavar="ROOT",
                    help="render every unique SFX under ROOT")
    from game_paths import GamePaths, default_game
    sid_dir = GamePaths(default_game()).sid_dir
    ap.add_argument("--out-dir", default=str(sid_dir / "sfx"))
    # The default used to be the pre-multigame data/sid/sfx_overrides.json,
    # which no longer exists, so a run without --overrides silently rendered
    # every SFX without its curation (found by tools/checks/verify_repro.py).
    # Now: the active game's file; an absent DEFAULT means no
    # overrides, an absent explicit path is an error.
    ap.add_argument("--overrides", default=None,
                    help="per-id override JSON (waveform, channel, ...); "
                         "default: data/<game>/sid/sfx_overrides.json")
    ap.add_argument("--wav", action="store_true",
                    help="also render preview WAVs via sidplayfp")
    args = ap.parse_args()
    if args.overrides is None:
        # a recipe file (plan M6); none in a vanilla build
        args.overrides = str(GamePaths(default_game()).sfx_overrides)
    elif not os.path.exists(args.overrides):
        ap.error(f"--overrides {args.overrides}: no such file")

    if args.emit_all:
        return emit_all(args.emit_all, args.out_dir, args.overrides, args.wav)
    if not args.path:
        ap.error("path required (or --emit-all ROOT)")
    payload = load_payload(args.path)
    name = os.path.basename(os.path.dirname(os.path.abspath(args.path)))
    overrides = {}
    if os.path.exists(args.overrides):
        with open(args.overrides) as f:
            overrides = json.load(f)
    sid = int(name[3:]) if name.startswith("SO_") else -1
    res = render_sfx(payload, overrides.get(str(sid), {}))
    print_trace(res, name)
    if args.wav:
        wav = write_preview(res, f"sfx_{sid:03d}" if sid >= 0 else "sfx",
                            os.path.join(HERE, "audio/sid", "build", "sfx"), True)
        print(f"preview WAV: {wav}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
