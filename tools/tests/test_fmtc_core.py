#!/usr/bin/env python3
"""The 6502 Format C player against tools/audio/formatc.py Driver, the executable spec:
every SID write of every frame, through the real SC_096 on all door pairs."""
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from tests.game_env import game_env, game_fixture, module_game  # noqa: E402

GAME = module_game("mi2-dos")
with game_env(GAME):
    py65 = pytest.importorskip("py65.devices.mpu6502")

    from sid_release import fade_nibble, release_nibble  # noqa: E402
    import formatc        # noqa: E402
    import switch_lab     # noqa: E402
    from imuse_player.runner import run as run_script  # noqa: E402

_game = game_fixture(GAME)

if not (REPO / "data/mi2-dos/unpacked/DISK01/LE/LF_007/SO_101/ADL.dmp").exists():
    pytest.skip("no MI2 game files", allow_module_level=True)

#: Doors whose script fades the old song, or relays to a song that is then faded.
FADE_PAIRS = [(101, 107), (107, 101), (152, 182), (121, 112), (211, 222)]
SIDS = (101, 103, 104, 110, 111, 152, 107, 182, 121, 112, 211, 222)
INSIDE = (104, 103, 152, 110, 111)
PAIRS = [(101, s) for s in INSIDE] + [(s, 101) for s in INSIDE]
LOAD, RESET, FRAME, COMMAND, SONGS = 0x2000, 0x2000, 0x2003, 0x2006, 0x2009
FC_CMD = 0x1C20 + 106
FC_BEAT, FC_TRIGGERS = 0xDF47, 0xDF4A
SONG_AT = 0x4000


def build(tmp):
    subprocess.run(["cl65", "-t", "none", "--asm-include-dir", str(REPO / "src/snd"),
                    "-C", "fmtc_host.cfg", "-m", str(tmp / "fc.map"), "-o", str(tmp / "fc.bin"),
                    "fmtc_host.s"], check=True, cwd=REPO / "tools/audio/sid", capture_output=True)
    obj = REPO / "tools/audio/sid/fmtc_host.o"
    if obj.exists():
        obj.unlink()
    return (tmp / "fc.bin").read_bytes()


class Mem(bytearray):
    def __setitem__(self, a, v):
        if isinstance(a, int) and 0xD400 <= a <= 0xD418:
            self.log.append((a - 0xD400, v))
        super().__setitem__(a, v)


class Core:
    def __init__(self, image, songs):
        self.mem = Mem(0x10000)
        self.mem.log = []
        self.mem[LOAD:LOAD + len(image)] = image
        at = SONG_AT
        table = bytearray()
        for sid, data in songs.items():
            self.mem[at:at + len(data)] = data
            table += bytes([sid, at & 0xFF, at >> 8])
            at += len(data)
        assert at < 0xD000
        self.mem[SONGS:SONGS + len(table)] = table
        self.cpu = py65.MPU(memory=self.mem)
        self.call(RESET)

    def call(self, addr):
        c = self.cpu
        c.stPush(0xFF)
        c.stPush(0xFE)
        c.pc = addr
        start = c.processorCycles
        for _ in range(200000):
            c.step()
            if c.pc == 0xFFFF:
                return c.processorCycles - start
        raise AssertionError(f"${addr:04X} did not return")

    def frame(self):
        self.mem.log = []
        cycles = self.call(FRAME)
        return list(self.mem.log), cycles

    def command(self, args):
        b = formatc.encode_command(args)
        if b is None:
            return
        for i, v in enumerate(b):
            self.mem[FC_CMD + i] = v
        self.call(COMMAND)
        return list(self.mem.log)


@pytest.fixture(scope="module")
def image(tmp_path_factory):
    return build(tmp_path_factory.mktemp("fc"))


@pytest.fixture(scope="module")
def lab():
    return switch_lab.Lab()


@pytest.fixture(scope="module")
def songs(lab):
    return formatc.compile_all(lab, SIDS, tail={s: (2,) for s in INSIDE})


def run_both(lab, songs, image, frm, to, door, seed, after):
    """Both players through the same door; compares as it goes.  -> frame cycles."""
    spec = formatc.Driver(songs)
    core = Core(image, {k: songs[k] for k in (frm, to)})
    spec_songs = {k: songs[k] for k in (frm, to)}
    spec.songs = spec_songs
    spec.start(frm)
    core.mem.log = []
    core.command([8, frm])
    pending = list(core.mem.log)
    cycles = []

    def step(n, label):
        nonlocal pending
        for k in range(n):
            want = spec.frame()
            core.mem.log = []
            got, cyc = core.frame()
            cycles.append(cyc)
            got = pending + got
            pending = []
            assert got == want, (label, k, got, want)
    step(int(door * 50), "before")
    random.seed(seed)

    def execute(batch):
        nonlocal pending
        out = []
        for c in batch:
            c = [0 if v is None else v for v in c]
            out.append(spec.command(*c))
            core.mem.log = []
            core.command(c)
            pending += core.mem.log
        return out
    switch_lab.run_door_steps(lab, frm, to, execute,
                              lambda sid: 1 if spec.find(sid) is not None else 0)
    step(int(after * 50), "after")
    return cycles


@pytest.mark.parametrize("frm,to", PAIRS + FADE_PAIRS)
def test_core_matches_the_spec(lab, songs, image, frm, to):
    run_both(lab, songs, image, frm, to, 12.0, 1, 14.0)


def test_the_comparison_sees_a_real_handover(lab, songs, image):
    """Guards against the tests above passing on silence: the new song really takes
    voices, and tail V3 really holds V3 past the others."""
    spec = formatc.Driver({k: songs[k] for k in (111, 101)})
    d, frames = None, []
    spec.start(111)
    for _ in range(600):
        frames.append(spec.frame())

    def execute(batch):
        return [spec.command(*[0 if v is None else v for v in c]) for c in batch]
    random.seed(1)
    run_script(lab.script, [15, 7], execute=execute,
               is_running=lambda sid: 1 if spec.find(sid) is not None else 0)
    seen = {}
    both_seen = False
    for f in range(600, 1200):
        both_seen = both_seen or None not in spec.slots
        frames.append(spec.frame())
        new = spec.find(101)
        for v in range(3):
            if new is not None and spec.owner[v] == new and v not in seen:
                seen[v] = f
    assert both_seen
    assert set(seen) == {0, 1, 2}
    assert seen[2] > max(seen[0], seen[1])
    assert sum(len(fo) for fo in frames) > 1000


def test_a_fade_lets_go_at_the_rate_of_its_length(lab, songs):
    spec = formatc.Driver({152: songs[152], 182: songs[182]})
    spec.start(152)
    for _ in range(600):
        spec.frame()
    owned = [v for v in range(3) if spec.owner[v] == spec.find(152)]
    sr = list(spec.sr_reg)
    assert owned
    spec.command(269, 152, 0, 60)
    spec.command(8, 182)
    writes = spec.frame()
    assert spec.find(152) is None and spec.find(182) is not None
    for v in owned:
        base = (0, 7, 14)[v]
        assert (base + 6, (sr[v] & 0xF0) | fade_nibble(60)) in writes
        assert (base + 4, spec.ctrl_reg[v]) in writes and spec.ctrl_reg[v] & 1 == 0


def test_a_fade_to_another_level_changes_nothing(songs):
    """The SID has no per-voice volume, and silence would be worse than no fade."""
    spec = formatc.Driver({152: songs[152]})
    spec.start(152)
    spec.frame()
    spec.command(269, 152, 40, 180)
    assert spec.find(152) is not None and spec.out == []
    assert formatc.encode_command([269, 152, 40, 180]) is None
    assert formatc.encode_command([271, 269, 152, 40, 180]) is None


def test_a_queued_fade_runs_at_its_marker(lab, songs, image):
    """Both players, the fade waiting in the queue for the song's first marker."""
    sid = 101
    spec = formatc.Driver({sid: songs[sid]})
    core = Core(image, {sid: songs[sid]})
    spec.start(sid)
    core.mem.log = []
    core.command([8, sid])
    pending = list(core.mem.log)

    def frame():
        nonlocal pending
        want = spec.frame()
        got, _ = core.frame()
        assert pending + got == want
        pending = []
    for _ in range(100):
        frame()
    marker = 0
    for c in ([270, sid, marker], [271, 269, sid, 0, 60], [271, -1]):
        spec.command(*c)
        core.command(c)
    pending = []
    for _ in range(3000):
        frame()
        if spec.find(sid) is None:
            break
    assert spec.find(sid) is None, "the song never reached its marker"
    assert any(k == "trigger_fired" for _f, _s, k, _i in spec.log)


@pytest.mark.parametrize("seconds", [15, 30, 45, 60, 90, 120, 150, 180, 240, 270, 300, 600])
def test_the_cart_picks_the_rate_the_lab_was_heard_with(seconds):
    """Every fade time in the game: the converter's 1/60 s and the lab's 50 Hz frames."""
    assert fade_nibble(seconds) == release_nibble(round(seconds / 60 * 50) / 50)


def _both(songs, image, sids, first):
    spec = formatc.Driver({k: songs[k] for k in sids})
    core = Core(image, {k: songs[k] for k in sids})
    pending = []

    def do(*c):
        nonlocal pending
        spec.command(*c)
        core.mem.log = []
        core.command(list(c))
        pending += core.mem.log

    def run(n):
        nonlocal pending
        for _ in range(n):
            want = spec.frame()
            got, _c = core.frame()
            assert pending + got == want
            pending = []
            s = spec.find(first)
            if s is not None:
                assert core.mem[FC_BEAT + s] == spec.slots[s].beat
            assert core.mem[FC_TRIGGERS] == spec.triggers
    return spec, core, do, run


@pytest.mark.parametrize("speed", [0, 84, 128, 200, 255])
def test_speed_holds_slows_and_hurries_a_song(songs, image, speed):
    spec, _core, do, run = _both(songs, image, (152,), 152)
    do(8, 152)
    run(300)
    do(262, 152, speed)
    before = repr(spec.slots[spec.find(152)].v)
    run(400)
    if speed == 0:
        assert repr(spec.slots[spec.find(152)].v) == before


def test_the_credits_hold_at_their_marker_and_read_their_beat(lab, image):
    """SC_052: the song stops itself with a queued speed 0, the script sees the trigger go,
    starts it again and follows its beat."""
    songs = formatc.compile_all(lab, (154,), beats=(154,))
    spec, core, do, run = _both(songs, image, (154,), 154)
    do(8, 154)
    do(272)
    do(270, 154, 0)
    do(271, 262, 154, 0)
    do(271, -1)
    assert spec.command(279, 0) == 1
    for _ in range(3000):
        run(1)
        if spec.command(279, 0) == 0:
            break
    assert spec.command(279, 0) == 0
    s = spec.slots[spec.find(154)]
    assert s.speed == 0
    beat = s.beat
    run(100)
    assert s.beat == beat
    do(262, 154, 128)
    run(500)
    assert s.beat > beat
    assert spec.get_param(154, formatc.PARAM_BEAT) == s.beat


def test_a_song_not_playing_has_beat_minus_one_and_lets_scripts_go_on(songs):
    spec = formatc.Driver({152: songs[152]})
    assert spec.get_param(152, formatc.PARAM_BEAT) == -1
    assert spec.get_param(152, formatc.PARAM_HOOK) == 0


def test_stop_all_stops_both_and_clears_the_queue(songs, image):
    spec, _core, do, run = _both(songs, image, (101, 152), 101)
    do(8, 101)
    do(8, 152)
    run(200)
    do(270, 101, 0)
    do(271, 8, 152)
    do(271, -1)
    do(11)
    run(5)
    assert spec.slots == [None, None] and not spec.queue and spec.triggers == 0


def test_two_quick_doors_lose_nothing(lab, songs, image):
    """A second door before the first one's marker: the queue holds both, and the 6502
    still matches the spec write for write.  The spec's queue has no limit, so an
    overflow on the 6502 would show as a difference."""
    spec = formatc.Driver({k: songs[k] for k in (101, 111, 104)})
    core = Core(image, {k: songs[k] for k in (101, 111, 104)})
    spec.start(101)
    core.mem.log = []
    core.command([8, 101])
    pending = list(core.mem.log)

    def frames(n):
        nonlocal pending
        for _ in range(n):
            want = spec.frame()
            got, _c = core.frame()
            assert pending + got == want
            pending = []

    def door(a, b):
        nonlocal pending
        def execute(batch):
            nonlocal pending
            out = []
            for c in batch:
                c = [0 if v is None else v for v in c]
                out.append(spec.command(*c))
                core.mem.log = []
                core.command(c)
                pending += core.mem.log
            return out
        run_script(lab.script, [a, b], execute=execute,
                   is_running=lambda sid: 1 if spec.find(sid) is not None else 0)
    frames(600)
    door(7, 15)
    frames(2)
    door(7, 8)
    assert spec.peak_queue <= 14
    frames(1000)


def test_core_fits_its_budgets(image):
    assert len(image) < 0xC00
    assert 0x1C20 + 113 + 15 * 6 <= 0x1CF0
