#!/usr/bin/env python3
"""tools/audio/player_sid.py (the SCUMM v0/v1 C64 driver port).

The synthetic tests need no game data.  The Zak tests read the extraction
(tools/audio/zak_c64_extract.py -> data/zak-towns/unpacked/c64/sounds/) and skip
without it.
"""
import pathlib
import struct

import pytest

import player_sid as P

ROOT = pathlib.Path(__file__).resolve().parents[2]
ZAK_SOUNDS = ROOT / "data" / "zak-towns" / "unpacked" / "c64" / "sounds"
need_zak = pytest.mark.skipif(not ZAK_SOUNDS.is_dir(), reason="no Zak C64 extraction")


def sfx(chunks, prio=2):
    """One voice, no pulse/filter channels: flags byte 0, so the song data
    starts at +6: waveform, filter byte, then the chunk stream."""
    # u16 size, 2 unused, prio, flags, then waveform $10, filter byte 0
    rest = bytes([0, 0, prio, 0x00, 0x10, 0x00]) + b"".join(chunks)
    return struct.pack("<H", len(rest) + 2) + rest


def test_glide_then_release():
    # chunk 1: attack | freq | AD/SR -- freq $1234, 3 steps of +$10
    c1 = bytes([0x0D]) + struct.pack("<HHH", 0x1234, 3, 0x0010) + bytes([0x29, 0xA0])
    c2 = bytes([0x00])                  # end: release the channel
    p = P.PlayerSID({50: sfx([c1, c2])})
    p.startSound(50)
    freqs, gates = [], []
    for _ in range(8):
        w = dict(p.tick())
        v = 2 * 7                       # voice 3 (channel 2 is reserved first)
        if v in w:
            freqs.append(w[v] | (w[v + 1] << 8))
        if v + 4 in w:
            gates.append(w[v + 4])
    # onTimer processes the queued start and then runs updateFreq in the
    # same tick, so the first write already carries one step; after three
    # steps the counter runs out, the end chunk releases, the value stays.
    assert freqs[:4] == [0x1244, 0x1254, 0x1264, 0x1264]
    assert gates[0] & 1                 # attack phase
    assert p.getSoundStatus(50) == 0    # released after the counter ran out
    assert p.busyChannelBits == 0


def test_stop_sound_releases():
    c1 = bytes([0x0D]) + struct.pack("<HHH", 0x1000, 500, 0) + bytes([0x00, 0xF0])
    p = P.PlayerSID({7: sfx([c1, b"\x00"])})
    p.startSound(7)
    p.tick()
    assert p.getSoundStatus(7) == 1
    p.stopSound(7)
    assert p.getSoundStatus(7) == 0
    assert p.usedChannelBits == 0


def test_retime_keeps_every_write():
    ticks = [[(0, i)] for i in range(60)]
    frames = P.retime(ticks, 60.0)
    assert sum(len(f) for f in frames) == 60
    assert len(frames) == 51


@need_zak
def test_zak_music_lengths():
    sounds = P.load_sounds(str(ZAK_SOUNDS))
    # theme, ending, death screen: end on their own (2026-12-16 port)
    for nr, secs in ((95, 85.5), (102, 49.2), (103, 38.6)):
        frames, info = P.render(sounds, nr, seconds=200)
        assert info["music"] and info["ended"]
        assert abs(info["seconds"] - secs) < 0.5, (nr, info)


@need_zak
def test_zak_dance_sfx_end():
    sounds = P.load_sounds(str(ZAK_SOUNDS))
    for nr in (120, 124, 2, 10):
        _, info = P.render(sounds, nr, seconds=20)
        assert info["ended"] and not info["music"], (nr, info)
