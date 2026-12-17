#!/usr/bin/env python3
"""Format C against the host iMUSE: the same door commands must produce the same
markers, triggers, jumps, starts and stops, each within one frame, and the notes
approved in the switch lab."""
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from tests.game_env import game_env, game_fixture, module_game  # noqa: E402

GAME = module_game("mi2-dos")
with game_env(GAME):
    import formatc        # noqa: E402
    import switch_lab     # noqa: E402

_game = game_fixture(GAME)

if not (REPO / "data/mi2-dos/unpacked/DISK01/LE/LF_007/SO_101/ADL.dmp").exists():
    pytest.skip("no MI2 game files", allow_module_level=True)

INSIDE = (104, 103, 152, 110, 111)
PAIRS = [(101, s) for s in INSIDE] + [(s, 101) for s in INSIDE]
KINDS = ("marker", "trigger_fired", "started", "stopped", "jump")
# A song starts on a frame and rounds each of its own events to a frame.
TOLERANCE = 2 / 50


@pytest.fixture(scope="module")
def lab():
    return switch_lab.Lab()


@pytest.fixture(scope="module")
def songs(lab):
    return formatc.compile_all(lab, (101, 103, 104, 110, 111, 152))


def host_events(lab, frm, to, door, seed, after):
    """The host's event log, as (seconds, sound, kind)."""
    from imuse_player.adlib_driver import OPL_CALLBACK_HZ
    from imuse_player.imuse import Renderer
    from imuse_player.runner import run as run_script
    import random
    random.seed(seed)
    r = Renderer(lab.load, chip=switch_lab._NullChip())
    im = r.imuse
    im.start_sound(frm)
    for _ in range(int(door * OPL_CALLBACK_HZ)):
        r.step()

    def execute(batch):
        for c in batch:
            im.sound_kludge(*[0 if v is None else v for v in c])
        return im.sound_kludge(-1) or []
    run_script(lab.script, [switch_lab.SONG_ROOM[frm], switch_lab.SONG_ROOM[to]],
               execute=execute, is_running=im.sound_status)
    for _ in range(int(after * OPL_CALLBACK_HZ)):
        r.step()
    out = []
    for t, sound, kind, info in im.event_log:
        args = info.get("args") or []
        if kind == "command" and args[:1] == [263]:
            out.append((t / OPL_CALLBACK_HZ, sound, "jump"))
        elif kind == "jump" and info.get("hook") != 0:
            out.append((t / OPL_CALLBACK_HZ, sound, "jump"))
        elif kind in KINDS and kind != "jump":
            out.append((t / OPL_CALLBACK_HZ, sound, kind))
    return out


@pytest.mark.parametrize("frm,to", PAIRS)
@pytest.mark.parametrize("door,seed", [(12.0, 1), (7.3, 2), (21.7, 3)])
def test_door_matches_the_host(lab, songs, frm, to, door, seed):
    after = 16.0
    d, _frames = formatc.run_door(lab, songs, frm, to, door, seed, after)
    mine = [(f / 50, sid, kind) for f, sid, kind, _ in d.log if kind in KINDS]
    host = host_events(lab, frm, to, door, seed, after)
    assert not d.misses
    end = door + after - 0.2
    mine = [e for e in mine if e[0] < end]
    host = [e for e in host if e[0] < end]
    # Same events; order can differ only inside a frame, so match per sound and kind.
    for sid in {e[1] for e in host} | {e[1] for e in mine}:
        for kind in KINDS:
            a = [e[0] for e in mine if e[1] == sid and e[2] == kind]
            b = [e[0] for e in host if e[1] == sid and e[2] == kind]
            assert len(a) == len(b), (sid, kind, a[:6], b[:6])
            for x, y in zip(a, b):
                assert abs(x - y) <= TOLERANCE, (sid, kind, x, y)


def test_a_voice_never_goes_back_to_the_old_song():
    d = formatc.Driver({})
    old, new = formatc._Slot.__new__(formatc._Slot), formatc._Slot.__new__(formatc._Slot)
    old.tail, new.tail, old.serial, new.serial = 0, 0, 1, 2
    d.slots = [old, new]
    d.owner = [0, 0, 0]
    assert d._claim(1, 0)                # the new song takes it
    assert d.owner[0] == 1
    assert not d._claim(0, 0)            # the old song cannot have it back
    assert d.owner[0] == 1
    old.tail = 0b010
    assert not d._claim(1, 1)            # tail: locked while the old song plays
    assert d.owner[1] == 0
    d.slots[0] = None
    assert d._claim(1, 1)                # free once it has stopped
    assert d.owner[1] == 1


def note_ons(frames):
    """Per voice: (frame, freq lo, freq hi, control) of each note-on."""
    out = [[], [], []]
    for f, fo in enumerate(frames):
        for v in range(3):
            base = switch_lab.formatb.VOICE_BASE[v]
            regs = {}
            for r, val in fo:
                if base <= r < base + 7:
                    regs[r - base] = val
            if regs.get(4, 0) & 1 and 0 in regs and 1 in regs:
                out[v].append((f, regs[0], regs[1], regs[4]))
    return out


@pytest.mark.parametrize("frm,to", PAIRS)
def test_notes_match_the_approved_mix(lab, songs, frm, to):
    door, seed, after = 12.0, 1, 14.0
    d, frames = formatc.run_door(lab, songs, frm, to, door, seed, after)
    s = switch_lab.schedule(lab, frm, to, door, 0.0, seed, after)
    a, _ = switch_lab.song_frames(lab, frm, s)
    b, _ = switch_lab.song_frames(lab, to, s)
    bf = int(round(s["to_start"] * 50))
    mix, _ = switch_lab.mix(a, b, bf, "steal")
    want, have = note_ons(mix), note_ons(frames)
    total = missing = 0
    for v in range(3):
        hs = list(have[v])
        for w in want[v]:
            total += 1
            hit = next((h for h in hs if abs(h[0] - w[0]) <= 2 and h[1:] == w[1:]), None)
            if hit is None:
                missing += 1
            else:
                hs.remove(hit)
    assert total > 50
    assert missing / total <= 0.02, f"{missing} of {total} notes differ"
