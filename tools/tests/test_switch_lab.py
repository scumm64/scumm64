#!/usr/bin/env python3
"""The switch lab's mixer and its register-dump PSID.  The tests that need the game
files skip without them."""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from tests.game_env import game_env, game_fixture, module_game  # noqa: E402

GAME = module_game("mi2-dos")
with game_env(GAME):
    import formatb        # noqa: E402
    import sid_release    # noqa: E402
    import switch_lab     # noqa: E402

_game = game_fixture(GAME)

HAVE_GAME = (REPO / "data/mi2-dos/unpacked/DISK01/LE/LF_007/SO_101/ADL.dmp").exists()
need_game = pytest.mark.skipif(not HAVE_GAME, reason="no MI2 game files")


def frames_with(n, notes):
    """notes: {(frame, voice): freq_lo}; each is a full note-on."""
    out = [formatb.empty_frame() for _ in range(n)]
    for (f, v), lo in notes.items():
        b = formatb.VOICE_BASE[v]
        out[f][v] = [(b, lo), (b + 1, 0), (b + 2, 0), (b + 3, 8), (b + 5, 9), (b + 6, 0xF0),
                     (b + 4, 0x41)]
    return out


def writes_to(out, reg):
    return [(f, val) for f, fo in enumerate(out) for r, val in fo if r == reg]


def test_steal_hands_over_on_the_new_songs_first_note():
    a = frames_with(20, {(1, 0): 0x11, (12, 0): 0x12, (12, 1): 0x13})
    b = frames_with(20, {(10, 0): 0x21})
    out, rep = switch_lab.mix(a, b, 5, "steal")
    assert writes_to(out, 0x00) == [(1, 0x11), (10, 0x21)]   # 12's old note is lost
    assert writes_to(out, 0x07) == [(12, 0x13)]              # other voice still old
    assert rep["handover"] == [10, None, None]
    assert rep["old_notes"] == 1


def test_handover_drops_the_gate_first_so_the_envelope_restarts():
    a = frames_with(20, {(1, 0): 0x11})
    b = frames_with(20, {(10, 0): 0x21})
    out, _ = switch_lab.mix(a, b, 5, "steal")
    assert writes_to(out, 0x04) == [(1, 0x41), (10, 0x40), (10, 0x41)]


def test_cut_releases_at_the_start_even_with_no_new_note():
    a = frames_with(20, {(1, 0): 0x11, (8, 0): 0x12})
    b = frames_with(20, {(10, 0): 0x21})
    out, _ = switch_lab.mix(a, b, 5, "cut")
    assert writes_to(out, 0x04) == [(1, 0x41), (5, 0x40), (10, 0x41)]
    assert writes_to(out, 0x00) == [(1, 0x11), (10, 0x21)]


def test_tail_keeps_the_voice_until_the_old_songs_last_note():
    a = frames_with(20, {(1, 0): 0x11, (12, 0): 0x12})
    b = frames_with(20, {(10, 0): 0x21, (15, 0): 0x22})
    out, rep = switch_lab.mix(a, b, 5, "tail", tail=(0,))
    assert writes_to(out, 0x00) == [(1, 0x11), (12, 0x12), (15, 0x22)]
    assert rep["new_notes"] == 1


def test_sequential_moves_the_new_song_past_the_old_one():
    a = frames_with(30, {(1, 0): 0x11, (12, 0): 0x12})
    b = frames_with(30, {(6, 0): 0x21})
    out, rep = switch_lab.mix(a, b, 5, "sequential")
    assert rep["shift"] == 8 and rep["bf"] == 13
    assert writes_to(out, 0x00) == [(1, 0x11), (12, 0x12), (14, 0x21)]


def test_stall_freezes_every_later_write():
    a = frames_with(20, {(1, 0): 0x11, (8, 0): 0x12})
    b = frames_with(20, {})
    out, _ = switch_lab.mix(a, b, 15, "steal", stall=(5, 7))
    assert writes_to(out, 0x00) == [(1, 0x11), (15, 0x12)]


@need_game
def test_player_renders_sound(tmp_path):
    import wave
    lab = switch_lab.Lab()
    out = tmp_path / "p.wav"
    rep = switch_lab.player(lab, 111, 101, door=12.0, tail=(2,), out_wav=out)
    assert rep["to_start"] > rep["turn"] > rep["door"]
    with wave.open(str(out)) as w:
        pcm = w.readframes(w.getnframes())
    assert max(pcm) > 0 and len(pcm) > 44100


def test_psid_player_writes_exactly_the_mix(tmp_path):
    py65 = pytest.importorskip("py65.devices.mpu6502")
    frames = [[(0x18, 0x0F), (0x00, 0x11)], [], [(0x04, 0x41), (0x05, 0x12), (0x0B, 0x40)], []]
    frames += [[(i % 25, i & 0xFF)] for i in range(300)]        # crosses data pages
    sid = tmp_path / "t.sid"
    switch_lab.write_psid(frames, sid)
    raw = sid.read_bytes()[0x7C:]

    class Mem(bytearray):
        log = None

        def __setitem__(self, a, v):
            if isinstance(a, int) and 0xD400 <= a < 0xD420:
                self.log.append((a - 0xD400, v))
            super().__setitem__(a, v)
    mem = Mem(0x10000)
    mem[0x1000:0x1000 + len(raw)] = raw
    cpu = py65.MPU(memory=mem)

    def call(addr):
        cpu.stPush(0xFF)
        cpu.stPush(0xFE)
        cpu.pc = addr
        for _ in range(3000):
            cpu.step()
            if cpu.pc == 0xFFFF:
                return
        raise AssertionError("routine did not return")
    Mem.log = []
    mem.log = Mem.log
    call(0x1000)
    for want in frames:
        Mem.log = []
        mem.log = Mem.log
        call(0x1003)
        assert Mem.log == want
    Mem.log = []
    mem.log = Mem.log
    call(0x1003)                                 # past the end: silent, no crash
    assert Mem.log == []


@need_game
@pytest.mark.parametrize("sid", [101, 103, 104, 110, 111, 152])
def test_captured_notes_match_the_format_b_spec_before_the_door(sid):
    """Nothing armed: what the engine plays is what the curator's IR says."""
    import music_curation as mc
    lab = switch_lab.Lab()
    other = 101 if sid != 101 else 111
    s = switch_lab.schedule(lab, sid, other, door=14.0, after=0.0)
    got, _ = switch_lab.song_frames(lab, sid, s)
    t = lab.tracks[sid]
    ir = mc.load_ir(t, 0)
    tl = mc.timeline(ir, lab.entry(sid), t["ir"])
    side = dict(mc.fmtb_side(ir))
    spec = formatb.render_timeline(tl, ir, side, passes=4)

    def ons(frames, v):
        # A note-off can share the frame, so compare what the note leaves in the
        # registers, not the write order.
        return [(f, tuple(sorted(dict(fo[v]).items())))
                for f, fo in enumerate(frames) if switch_lab._note_on(fo[v], v)]
    end = 13 * 50
    for v in range(3):
        want = [x for x in ons(spec, v) if x[0] < end]
        have = ons(got, v)[:len(want)]
        assert len(have) == len(want)
        for x, y in zip(have, want):
            assert abs(x[0] - y[0]) <= 1 and x[1] == y[1], (v, x, y)


# --- fades -----------------------------------------------------------------------

def held(n, at=1, voice=0, sr=0xA0):
    """One held note on `voice` from frame `at`, sustain level sr >> 4."""
    out = frames_with(n, {(at, voice): 0x11})
    b = formatb.VOICE_BASE[voice]
    out[at][voice] = [(r, sr if r == b + 6 else val) for r, val in out[at][voice]]
    return out


def test_master_fade_falls_then_comes_back_before_the_new_song():
    a = held(200)
    b = frames_with(200, {(120, 0): 0x21})
    out, rep = switch_lab.fade_mix(a, b, 100, 50, 100, "master")
    vols = writes_to(out, switch_lab.REG_MODE_VOL)
    falling = [v for f, v in vols if f < rep["end"]]
    assert falling == sorted(falling, reverse=True) and falling[0] == 15
    assert rep["end"] == 120 - switch_lab.MASTER_RESTORE
    assert vols[-1] == (rep["end"] + switch_lab.MASTER_RESTORE, 15)
    assert rep["end"] + switch_lab.MASTER_RESTORE <= rep["first"]
    # The old note is let go, fast, as the volume starts back up.
    assert (rep["end"], 0xA0) in writes_to(out, 0x06)
    assert (rep["end"], 0x40) in writes_to(out, 0x04)


def test_master_steps_are_small_on_the_way_back():
    out, rep = switch_lab.fade_mix(held(200), None, 200, 50, 100, "master")
    back = [v for f, v in writes_to(out, switch_lab.REG_MODE_VOL) if f >= rep["end"]]
    assert back[-1] == 15 and max(y - x for x, y in zip(back, back[1:])) <= 2


def test_sustain_fade_steps_the_sustain_nibble_and_ties_notes_on():
    a = frames_with(100, {(1, 0): 0x11, (60, 0): 0x12})
    a[50][0] = [(0x04, 0x40)]               # the old song's note-off, before its next note
    a[1][0] = [(r, 0xA0 if r == 6 else val) for r, val in a[1][0]]
    a[60][0] = [(r, 0xA0 if r == 6 else val) for r, val in a[60][0]]
    out, _ = switch_lab.fade_mix(a, None, 100, 40, 40, "sustain")
    levels = [v >> 4 for f, v in writes_to(out, 0x06) if 40 <= f < 80]
    assert levels == sorted(levels, reverse=True) and levels[-1] < 3
    # The gate never falls inside the fade, so no note gets a new attack peak.
    assert all(v & 1 for f, v in writes_to(out, 0x04) if f < 80)
    assert (60, 0x12) in writes_to(out, 0x00)


def test_sustain_fade_drops_plucks_once_their_peak_would_stand_out():
    a = frames_with(100, {(1, 0): 0x11, (45, 0): 0x12, (75, 0): 0x13})
    for f in (1, 45, 75):
        a[f][0] = [(r, 0x00 if r == 6 else val) for r, val in a[f][0]]
    out, rep = switch_lab.fade_mix(a, None, 100, 40, 40, "sustain")
    assert (45, 0x12) in writes_to(out, 0x00)
    assert (75, 0x13) not in writes_to(out, 0x00)
    assert rep["old_notes_lost"] == 1


def test_release_fade_lets_go_once_and_the_song_stops():
    a = frames_with(100, {(1, 0): 0x11, (60, 0): 0x12})
    out, _ = switch_lab.fade_mix(a, None, 100, 40, 50, "release")
    assert (40, 0x40) in writes_to(out, 0x04)
    # 1 s * RELEASE_STRETCH: the nearest of the chip's times is 1.5 s.
    assert (40, 0xF0 | sid_release.RELEASE_S.index(1.5)) in writes_to(out, 0x06)
    assert (60, 0x12) not in writes_to(out, 0x00)


def test_filter_fade_routes_only_the_old_songs_voices():
    a = frames_with(100, {(1, 0): 0x11, (1, 1): 0x12})
    b = frames_with(100, {(50, 0): 0x21})
    out, rep = switch_lab.fade_mix(a, b, 45, 40, 30, "filter")
    assert writes_to(out, switch_lab.REG_ROUTING) == [(40, 0b111), (50, 0b110), (rep["end"], 0)]
    assert writes_to(out, switch_lab.REG_MODE_VOL) == [(40, switch_lab.LOW_PASS | 15),
                                                       (rep["end"], 15)]
    cut = [v for _f, v in writes_to(out, switch_lab.REG_CUTOFF_HI)]
    assert cut == sorted(cut, reverse=True) and cut[0] == 255


@need_game
def test_the_map_doors_do_what_the_scripts_say():
    lab = switch_lab.Lab()
    back = switch_lab.schedule(lab, 107, 101, 12.0, after=6.0)
    assert back["fade"] == pytest.approx((12.0, 1.5), abs=0.02)
    assert back["to_start"] == pytest.approx(12.0, abs=0.02)      # no relay, no wait
    out = switch_lab.schedule(lab, 101, 107, 12.0, after=6.0)
    assert out["fade"] is None and out["ending"] == 6             # a relay, as at the doors
    assert out["to_start"] > 12.5


def test_master_with_no_room_cuts_at_the_fade_not_before_it():
    a = held(100)
    b = frames_with(100, {(42, 0): 0x21})
    out, rep = switch_lab.fade_mix(a, b, 40, 40, 50, "master")
    assert rep["end"] == 40
    assert writes_to(out, 0x00)[0] == (1, 0x11)             # still the old song until then
    assert (40, 0x40) in writes_to(out, 0x04)
    assert writes_to(out, switch_lab.REG_MODE_VOL)[-1] == (40 + switch_lab.MASTER_RESTORE, 15)


@need_game
@pytest.mark.parametrize("method,least", [("wait", 1.0), ("short", 0.4)])
def test_a_held_new_song_starts_after_its_fade(method, least):
    lab = switch_lab.Lab()
    rep = switch_lab.fade_transition(lab, 152, 182, 12.0, method)
    assert rep["hold"] >= least
    assert rep["first_new_note"] >= rep["old_last_note"] + switch_lab.MASTER_RESTORE / 50 - 0.02
