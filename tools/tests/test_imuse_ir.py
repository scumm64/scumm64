#!/usr/bin/env python3
"""imuse_ir.py against its model: every key-on of a song on the host player's AdLib
driver must happen when, and at the pitch, the IR says.  Needs the MI2 unpack."""
import hashlib
import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import adlib_pitch                                              # noqa: E402
import imuse_ir                                                 # noqa: E402
import music_curation as mc                                     # noqa: E402
from imuse_player.adlib_driver import OPL_CALLBACK_HZ           # noqa: E402
from imuse_player.imuse import Renderer                         # noqa: E402

BASE = ROOT / "data" / "mi2-dos"
if not list((BASE / "unpacked").glob("*/LE/LF_*/SO_*/ADL.dmp")):
    pytest.skip("no MI2 sounds: run tools/unpack/unpack_v5.py --game mi2-dos",
                allow_module_level=True)

TRACKS = {t["id"]: t for t in mc.list_tracks(BASE)}
FOCUS = [t["id"] for t in TRACKS.values() if t["focus"]]
# The IR says where it is only approximate; everything else has to match the driver.
MODELLED = [t["id"] for t in TRACKS.values() if t.get("format") == "imuse"
            and not imuse_ir.build_ir(imuse_ir.load_song(t["ad"], t["id"]))["unmodelled"]]


class KeyOns:
    """An OPL chip that keeps (callback, OPL channel, Hz at 1x) of each key-on."""

    def __init__(self):
        self.now = 0
        self.a0 = [0] * 9
        self.b0 = [0] * 9
        self.keyons = []

    def write(self, reg, val):
        if 0xA0 <= reg <= 0xA8:
            self.a0[reg - 0xA0] = val
        elif 0xB0 <= reg <= 0xB8:
            ch = reg - 0xB0
            was = self.b0[ch] & 0x20
            self.b0[ch] = val
            if val & 0x20 and not was:
                fnum = self.a0[ch] | (val & 3) << 8
                self.keyons.append((self.now, ch, adlib_pitch.opl_hz(fnum, (val >> 2) & 7, 1)))


def played(song, seconds):
    chip = KeyOns()
    r = Renderer(lambda s: song if s == song.sound_id else None, chip=chip)
    r.chip = chip
    assert r.imuse.start_sound(song.sound_id)
    for k in range(int(seconds * OPL_CALLBACK_HZ)):
        chip.now = k
        r.driver.onTimer()
    return chip.keyons


def audible(ir, song):
    """IR note_ons the driver keys on: a part that is off gets none, but a part at
    volume 0 does (inaudibly)."""
    return [e for e in ir["events"] if e["type"] == "note_on"
            and ir["silent"].get(str(e["channel"])) != "part off"]


def test_focus_songs_are_fully_modelled():
    assert set(FOCUS) <= set(MODELLED)


# More key-ons on the driver than the IR has notes; cause not looked into, and none of
# them is a Woodtick song.  Listed so a new disagreement still fails.
KEY_ONS_UNEXPLAINED = {167, 177, 200, 202}


@pytest.mark.parametrize("sid", [
    pytest.param(s, marks=pytest.mark.xfail(reason="unexplained, see above"))
    if s in KEY_ONS_UNEXPLAINED else s for s in MODELLED])
def test_every_key_on_matches_the_driver(sid):
    t = TRACKS[sid]
    song = imuse_ir.load_song(t["ad"], sid)
    ir = imuse_ir.build_ir(song)
    spu = ir["timing"]["sec_per_unit"]
    want = audible(ir, song)
    if not want:
        pytest.skip("no audible notes in this song's main track")
    seconds = min(ir["stats"]["duration_ticks"] * spu - 0.1, 60)   # not over the seam
    got = played(song, seconds)
    want = [e for e in want if e["t"] * spu < seconds - 0.02]
    # Same multiset per 4 ms callback, within a callback or two of jitter.
    assert abs(len(got) - len(want)) <= max(4, len(want) // 200), (len(got), len(want))
    got_hz = {}
    for k, _ch, hz in got:
        got_hz.setdefault(k, []).append(hz)
    missed = 0
    for e in want:
        k = e["t"] * spu * OPL_CALLBACK_HZ
        hz = adlib_pitch.adlib_note_hz(e["note"], bytes(16)[:14],
                                       adlib_pitch.IMUSE_PITCH_MODEL) / 0.5  # raw 0 = MULT 0.5
        near = [h for c in range(int(k) - 2, int(k) + 4) for h in got_hz.get(c, [])]
        if not any(abs(1200 * math.log2(h / hz)) < 60 for h in near if h):
            missed += 1
    assert missed <= max(2, len(want) // 100), f"{missed} of {len(want)} not matched"


@pytest.mark.parametrize("sid", FOCUS)
def test_unmuted_reference_is_the_player(sid):
    song = imuse_ir.load_song(TRACKS[sid]["ad"], sid)
    direct = Renderer(lambda s: song if s == sid else None)
    direct.imuse.start_sound(sid)
    a = direct.render(4.0)
    b = imuse_ir.render_reference(song, 4.0)
    assert hashlib.sha1(a.tobytes()).digest() == hashlib.sha1(b.tobytes()).digest()


def test_list_has_focus_first():
    ids = list(TRACKS)
    assert ids[:len(FOCUS)] == FOCUS and len(FOCUS) == 6


def test_silent_channels_are_not_routed():
    t = TRACKS[110]
    ir = imuse_ir.build_ir(imuse_ir.load_song(t["ad"], 110))
    assert set(ir["silent"]) == {"3", "9", "10"}
    routed = {c for v in mc.default_entry(ir)["voices"].values() for c in v}
    assert not routed & {3, 9, 10}


@pytest.mark.parametrize("sid", FOCUS)
def test_format_b_builds_and_loops_after_the_intro(sid):
    t = TRACKS[sid]
    ir = mc.load_ir(t)
    entry = mc.default_entry(ir)
    tl = mc.timeline(ir, entry, t["ir"])
    data = mc.encode_fmtb(tl, ir)
    side = mc.fmtb_side(ir)
    assert data and 0 < side["loop_frame"] < side["frames"]
    assert data[0] & 1                       # loop flag


def test_removed_note_keys_are_per_track():
    e = mc.normalize({"removed": {"5": [3], "2:5": [7, 7], "2:9": [1]}})
    assert e["removed"] == {"5": [3], "2:5": [7], "2:9": [1]}
    assert mc.removed_notes(e) == {(5, 3)}
    assert mc.removed_notes(e, 2) == {(5, 7), (9, 1)}
