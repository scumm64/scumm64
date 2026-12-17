#!/usr/bin/env python3
"""SID envelope generator model (reSID 0.16 envelope.cc semantics), for
finding notes the chip itself silences.

The trap it exists for: a voice retriggered while its envelope sits at $FF
(sustain 15, or a note still at its attack peak) with no release step in
between.  The new attack's first step increments $FF -> $00, and the chip
then FREEZES the counter at zero until the next gate-on ("verified by
sampling ENV3", reSID-fp EnvelopeGenerator.cpp).  The note sounds for the
ADSR-bug delay (up to ~33 ms) and then goes silent.  Format B's same-frame
OFF + NOTE did exactly that to every other note of SO_103 (church organ);
formatb.hard_restart() is the fix, this module the check.

Model: one voice, cycle-exact rate counter (15-bit, period match, skips
$8000 like the chip), exponential counter, hold_zero.  Time advances by
skipping to the next counter match, so a whole track runs in well under a
second.  Writes inside a frame land WRITE_SPACING cycles apart, roughly the
6502 player's pace.

Usage:
  python3 tools/audio/sid_envelope.py --game mi1-ega [--id 103]   # shipped tracks
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import sys

RATE_PERIOD = (9, 32, 63, 95, 149, 220, 267, 313, 392, 977, 1954, 3126,
               3907, 11720, 19532, 31251)
FRAME_CYCLES = 19656           # PAL frame (= the driver's 50 Hz tick)
WRITE_SPACING = 30
ATTACK, DECAY_SUSTAIN, RELEASE = 0, 1, 2
EXP_PERIOD = {0xFF: 1, 0x5D: 2, 0x36: 4, 0x1A: 8, 0x0E: 16, 0x06: 30, 0x00: 1}


class Envelope:
    def __init__(self):
        self.counter = 0
        self.state = RELEASE
        self.period = RATE_PERIOD[0]
        self.exp_counter = 0
        self.exp_period = 1
        self.env = 0
        self.hold_zero = True
        self.gate = 0
        self.a = self.d = self.s = self.r = 0
        self.wrapped = False        # an attack step went $FF -> $00

    def _step(self):
        if self.state != ATTACK:
            self.exp_counter += 1
            if self.exp_counter != self.exp_period:
                return
        self.exp_counter = 0
        if self.hold_zero:
            return
        if self.state == ATTACK:
            self.env = (self.env + 1) & 0xFF
            if self.env == 0:
                self.wrapped = True
            if self.env == 0xFF:
                self.state = DECAY_SUSTAIN
                self.period = RATE_PERIOD[self.d]
        elif self.state == DECAY_SUSTAIN:
            if self.env != self.s * 0x11:
                self.env -= 1
        else:
            self.env = (self.env - 1) & 0xFF
        if self.env in EXP_PERIOD:
            self.exp_period = EXP_PERIOD[self.env]
            if self.env == 0:
                self.hold_zero = True

    def advance(self, n):
        while n > 0:
            if self.counter < self.period:
                d = self.period - self.counter
            else:                   # ADSR bug: wrap through $7FFF, skip $8000
                d = (0x7FFF - self.counter) + self.period
            if d > n:
                c = self.counter + n
                if c > 0x7FFF:
                    c = c - 0x7FFF
                self.counter = c
                return
            n -= d
            self.counter = 0
            self._step()

    def write(self, reg, val):
        if reg == 4:
            g = val & 1
            if g and not self.gate:
                self.state = ATTACK
                self.period = RATE_PERIOD[self.a]
                self.hold_zero = False
            elif self.gate and not g:
                self.state = RELEASE
                self.period = RATE_PERIOD[self.r]
            self.gate = g
        elif reg == 5:
            self.a, self.d = val >> 4, val & 15
            if self.state == ATTACK:
                self.period = RATE_PERIOD[self.a]
            elif self.state == DECAY_SUSTAIN:
                self.period = RATE_PERIOD[self.d]
        elif reg == 6:
            self.s, self.r = val >> 4, val & 15
            if self.state == RELEASE:
                self.period = RATE_PERIOD[self.r]


def frozen_notes(frames):
    """frames: per-frame dicts {0|1|2: [(abs_reg, val)], ...} (formatb's
    render/decode shape).  -> [(frame, voice)] for every gate-on whose
    attack wrapped $FF -> $00 (the note goes silent)."""
    out = []
    for v in range(3):
        e = Envelope()
        now = 0
        on_frame = None
        for f, fo in enumerate(frames):
            t0 = f * FRAME_CYCLES
            for i, (reg, val) in enumerate(fo.get(v, ())):
                at = t0 + i * WRITE_SPACING
                e.advance(at - now)
                now = at
                was = e.gate
                e.write(reg - 7 * v, val)
                if e.gate and not was:
                    if on_frame is not None and e.wrapped:
                        out.append((on_frame, v))
                    on_frame, e.wrapped = f, False
        e.advance(t0 + FRAME_CYCLES - now)
        if on_frame is not None and e.wrapped:
            out.append((on_frame, v))
    return out


def main():
    sys.path.insert(0, __import__("os").path.dirname(__file__))
    from pathlib import Path
    import formatb
    import music_curation as mc
    from game_paths import GamePaths

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--game")
    ap.add_argument("--id", type=int, action="append")
    args = ap.parse_args()
    base = Path(GamePaths(args.game).base) if args.game else Path(GamePaths().base)
    import json
    manifest = json.loads((base / "sid" / "tracks.json").read_text())
    ids = args.id or [t["id"] for t in manifest["tracks"]]
    tracks = {t["id"]: t for t in mc.list_tracks(base)}
    curation = mc.load_curation(base)["tracks"]
    dm = mc.downmix_path(base)
    dcfg_all = json.loads(dm.read_text()) if dm.exists() else {}
    total = 0
    for sid in ids:
        if sid not in tracks:
            continue
        ir = mc.load_ir(tracks[sid])
        entry = curation.get(str(sid)) or mc.default_entry(ir, dcfg_all.get(str(sid)))
        tl = mc.timeline(ir, entry, tracks[sid]["ir"])
        side = mc.fmtb_side(ir)
        frames = formatb.render_timeline(tl, ir, side)
        notes = sum(1 for e in tl["events"] if e["type"] == "note_on")
        bad = frozen_notes(frames)
        total += len(bad)
        print(f"SO_{sid:03d}: {len(bad):4d} of {notes:5d} notes silenced"
              + (f"  first at frames {[f for f, _ in bad[:6]]}" if bad else ""))
    print(f"total {total}")


if __name__ == "__main__":
    main()
