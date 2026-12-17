#!/usr/bin/env python3
"""Render ORIGINAL AdLib music the way ScummVM's Player_AD plays it.

A line-by-line port of the music half of engines/scumm/players/player_ad.cpp
(startMusic, updateMusic, parseCommand, setupChannel/Operator,
setupFrequency, setupRhythm, noteOff, allocateHWChannel) driving the Nuked
OPL emulator (tools/audio/opl_nuked.py) at the original 472 Hz callback rate.

This is the curation REFERENCE: what the composer wrote, on the chip it was
written for.  Two curation hooks change only which notes start:
  mute     = set of source channels whose note-ons are skipped (solo = mute
             everything else)
  removed  = set of (channel, k): skip the k-th note-on of that channel,
             counted per pass in stream order (the same k as the adlib_sound
             IR's per-channel note_on order)

    python3 tools/audio/adlib_music_render.py AD.dmp out.wav [--solo 2] [--seconds 30]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import struct
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(TOOLS))
import opl_nuked  # noqa: E402

CALLBACK_HZ = 472
OP_OFFSET = [0, 3, 1, 4, 2, 5, 8, 11, 9, 12, 10, 13, 16, 19, 17, 20, 18, 21]
NOTE_FREQ = [0x200, 0x21E, 0x23F, 0x261, 0x285, 0x2AB,
             0x2D4, 0x300, 0x32E, 0x35E, 0x390, 0x3C7]
RHYTHM_OP = [0, 16, 20, 18, 21, 17]          # _rhythmOperatorTable
RHYTHM_CH = [0, 6, 7, 8, 8, 7]               # _rhythmChannelTable
MDVDR = [0x00, 0x10, 0x08, 0x04, 0x02, 0x01]


class Player:
    def __init__(self, ad_bytes, chip, mute=(), removed=(), loom=False):
        self.d = ad_bytes[6:] if ad_bytes[4:6] == b"AD" else ad_bytes
        self.chip = chip
        self.mute = set(mute)
        self.removed = set(removed)
        self.loom = loom
        self.hw_alloc = [False] * 9
        self.num_hw = 9
        self.vc = [{"last": 0, "freq": 0, "b0": 0} for _ in range(9)]
        self.note_k = {}
        for r, v in ((0x01, 0), (0xBD, 0), (0x08, 0), (0x01, 0x20)):
            self.w(r, v)
        self.start()

    def w(self, r, v):
        self.chip.write(r, v)

    # -- startMusic
    def start(self):
        d = self.d
        self.instr = [0] * 16
        rhythm = False
        for i in range(d[10]):
            idx = d[11 + i] - 1
            if 0 <= idx < 16:
                self.instr[idx] = i * 16 + 16 + 3
                rhythm |= d[self.instr[idx] + 13] != 0
        self.mdvdr = 0x20 if rhythm else 0
        self.limit_hw(6 if rhythm else 9)
        self.cur = 0x93
        self.next_timer = 40
        self.timer = 0
        self.w(0xBD, self.mdvdr)
        self.timer_limit = 473 if self.loom else 256
        self.ticks = d[3] * (2 if self.loom else 1)
        self.loop = d[4] == 0
        self.loop_start = self.cur + struct.unpack_from("<H", d, 5)[0]
        self.playing = True

    def limit_hw(self, n):
        for i in range(n, 9):
            self.hw_alloc[i] = False
        self.num_hw = n

    def alloc_hw(self):
        # music priority 256 over music-only channels: the original never
        # reallocates its own music channels, so only a free one will do
        for i in range(self.num_hw):
            if not self.hw_alloc[i]:
                self.hw_alloc[i] = True
                return i
        return -1

    def setup_operator(self, opr, off):
        d = self.d
        for base in (0x20, 0x40, 0x60, 0x80, 0xE0):
            self.w(base + opr, d[off])
            off += 1
        return off

    def setup_channel(self, ch, off):
        off += 2
        self.w(0xC0 + ch, self.d[off])
        off += 1
        off = self.setup_operator(OP_OFFSET[ch * 2], off)
        self.setup_operator(OP_OFFSET[ch * 2 + 1], off)

    def setup_frequency(self, ch, note):
        f = max(note - 31, 0)
        octave, f = divmod(f, 12)
        nf = NOTE_FREQ[f]
        b0 = ((octave << 2) | (nf >> 8) | 0x20) & 0xFF
        self.w(0xA0 + ch, nf & 0xFF)
        self.vc[ch]["b0"] = b0
        self.w(0xB0 + ch, b0)

    def setup_rhythm(self, ri, off):
        d = self.d
        if ri == 1:
            self.setup_channel(6, off)
            self.w(0xA6, d[off])
            self.w(0xB6, d[off + 1] & 0xDF)
            self.mdvdr |= 0x10
            self.w(0xBD, self.mdvdr)
        elif ri < 6:
            self.setup_operator(RHYTHM_OP[ri], off + 8)
            self.w(0xA0 + RHYTHM_CH[ri], d[off])
            self.w(0xB0 + RHYTHM_CH[ri], d[off + 1] & 0xDF)
            self.w(0xC0 + RHYTHM_CH[ri], d[off + 2])
            self.mdvdr |= MDVDR[ri]
            self.w(0xBD, self.mdvdr)

    def note_off(self, ch):
        self.w(0xB0 + ch, self.vc[ch]["b0"] & 0xDF)
        self.hw_alloc[ch] = False
        self.vc[ch] = {"last": 0, "freq": 0, "b0": 0}

    def stop(self):
        self.playing = False
        for i in range(9):
            if self.vc[i]["last"]:
                self.note_off(i)
        self.w(0xBD, 0)

    def vlq(self):
        d = self.d
        v = d[self.cur]
        self.cur += 1
        if v & 0x80:
            v = ((v - 0x80) << 7) | d[self.cur]
            self.cur += 1
        return v

    # -- parseCommand; True on end of track
    def command(self):
        d = self.d
        cmd = d[self.cur]
        self.cur += 1
        if cmd == 0xFF:
            cmd = d[self.cur]
            self.cur += 1
            if cmd == 47:
                if self.loop:
                    self.cur = self.loop_start
                    self.next_timer = 0
                    self.note_k = {}
                else:
                    self.stop()
                return True
            if cmd == 88:
                self.cur += 5
            elif cmd == 81:
                timing = d[self.cur + 2] | (d[self.cur + 1] << 8)
                self.ticks = 0x73000 // timing
                n = d[self.cur]
                self.cur += 1 + n
            else:
                n = d[self.cur]
                self.cur += 1 + n
            return False
        if cmd >= 0x90:
            ch = cmd - 0x90
            note = d[self.cur]
            k = self.note_k.get(ch, 0)
            self.note_k[ch] = k + 1
            skip = ch in self.mute or (ch, k) in self.removed
            io = self.instr[ch] if ch < 16 else 0
            if io and not skip:
                if d[io + 13] != 0:
                    self.setup_rhythm(d[io + 13], io)
                else:
                    hw = self.alloc_hw()
                    if hw != -1:
                        self.setup_channel(hw, io)
                        self.vc[hw]["last"] = cmd
                        self.vc[hw]["freq"] = note
                        self.setup_frequency(hw, note)
        else:
            note = d[self.cur]
            want = cmd + 0x10
            hw = next((i for i in range(9) if self.vc[i]["freq"] == note
                       and self.vc[i]["last"] == want), None)
            if hw is not None:
                self.note_off(hw)
            else:
                ch = cmd - 0x80
                io = self.instr[ch] if ch < 16 else 0
                if io and d[io + 13] != 0 and d[io + 13] < 6:
                    self.mdvdr &= MDVDR[d[io + 13]] ^ 0xFF
                    self.w(0xBD, self.mdvdr)
        self.cur += 2
        return False

    # -- updateMusic, once per 472 Hz callback
    def update(self):
        if not self.playing:
            return
        self.timer += self.ticks
        if self.timer < self.timer_limit:
            return
        self.timer -= self.timer_limit
        self.next_timer -= 1
        if self.next_timer:
            return
        while True:
            if self.command():
                if not self.playing:
                    return
                continue
            if self.d[self.cur] != 0:
                break
            self.cur += 1
        self.next_timer = self.vlq() >> (2 if self.loom else 1)
        if not self.next_timer:
            self.next_timer = 1


def render(ad_bytes, seconds, rate=44100, mute=(), removed=(), loom=False):
    """-> int16 stereo array (n, 2).  Stops early (plus a 1.5 s tail) when a
    one-shot track ends."""
    chip = opl_nuked.Chip(rate)
    p = Player(ad_bytes, chip, mute, removed, loom)
    out = []
    acc = 0.0
    per = rate / CALLBACK_HZ
    tail = None
    for _ in range(int(seconds * CALLBACK_HZ)):
        p.update()
        acc += per
        n = int(acc)
        acc -= n
        out.append(chip.generate(n))
        if not p.playing:
            tail = (tail or 0) + n
            if tail > rate * 1.5:
                break
    return np.concatenate(out) if out else np.zeros((0, 2), np.int16)


def write_wav(path, samples, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.astype(np.int16).tobytes())


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("ad")
    ap.add_argument("out")
    ap.add_argument("--seconds", type=float, default=60)
    ap.add_argument("--solo", default="", help="comma list of source channels")
    ap.add_argument("--mute", default="")
    args = ap.parse_args()
    data = Path(args.ad).read_bytes()
    mute = {int(x) for x in args.mute.split(",") if x}
    if args.solo:
        keep = {int(x) for x in args.solo.split(",")}
        mute |= set(range(16)) - keep
    s = render(data, args.seconds, mute=mute)
    write_wav(args.out, s)
    print(f"{args.out}: {len(s) / 44100:.1f} s")


if __name__ == "__main__":
    main()
