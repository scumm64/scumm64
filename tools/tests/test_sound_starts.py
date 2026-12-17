#!/usr/bin/env python3
"""soundKludge in dialect.sound_kludge "queries_and_starts" and "relay"; sound ids go
through dialect.sound_id_remap."""
import json
import os
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
from tests.game_env import game_env, game_fixture, module_game  # noqa: E402

GAME = module_game("mi2-dos")
with game_env(GAME):
    from scumm2mi64 import game_config, util                      # noqa: E402
    from scumm2mi64.opcodes import OP_SOUND_CMD, SND_CMD_START, SND_CMD_STOPALL    # noqa: E402
    from scumm2mi64.util import OP_SOUND_KLUDGE                   # noqa: E402

_game = game_fixture(GAME)


class Conv:
    def __init__(self):
        self.out = []

    def emit(self, *b):
        self.out.append(b)


def lit(v):
    return {"type": "literal", "value": v}


def run(args):
    conv = Conv()
    remap = {"152": 99}
    with mock.patch.object(game_config, "sound_kludge_mode",
                           return_value="queries_and_starts"), \
         mock.patch.object(game_config, "sound_id",
                           side_effect=lambda s: remap.get(str(s), s)):
        util.emit_sound_kludge(conv, {"args": [lit(a) for a in args]})
    return conv.out


@pytest.mark.parametrize("args,song", [
    ([271, 8, 104], 104),      # queued for a marker: SC_096
    ([8, 175], 175),           # direct
    ([271, 8, 152], 99),       # remapped
])
def test_start_becomes_sound_cmd(args, song):
    assert run(args) == [(OP_SOUND_CMD, SND_CMD_START, song, 0)]


@pytest.mark.parametrize("args", [
    [271, 9, 104],             # queued stop: the next start replaces the song
    [271, 268, 104, 0, 1],     # hook
    [270, 104, 1],             # trigger
    [271, -1],
    [-1],
])
def test_other_commands_drop(args):
    assert run(args) == []


def test_status_asks_about_the_cart_id():
    loaded = []
    with mock.patch.object(util, "_emit_var_load_check", return_value=True), \
         mock.patch.object(util, "_emit_var_load",
                           side_effect=lambda conv, a: loaded.append(a)):
        out = run([13, 152])
    assert loaded == [lit(13), 99]
    assert out == [(OP_SOUND_KLUDGE, 2)]


def relay(args):
    conv = Conv()
    loaded = []
    remap = {"152": 99}
    with mock.patch.object(game_config, "sound_kludge_mode", return_value="relay"), \
         mock.patch.object(game_config, "sound_id",
                           side_effect=lambda s: remap.get(str(s), s)), \
         mock.patch.object(util, "_emit_var_load_check", return_value=True), \
         mock.patch.object(util, "_emit_var_load",
                           side_effect=lambda c, a: loaded.append(a if isinstance(a, int)
                                                                  else a["value"])):
        util.emit_sound_kludge(conv, {"args": [lit(a) for a in args]})
    return loaded, conv.out


@pytest.mark.parametrize("args,want", [
    ([270, 152, 1], [270, 99, 1]),
    ([271, 8, 152], [271, 8, 99]),
    ([271, 9, 152], [271, 9, 99]),
    ([271, 263, 101, 2, 4, 400], [271, 263, 101, 2, 4, 400]),
    ([271, 268, 152, 0, 1], [271, 268, 99, 0, 1]),
    ([268, 152, 0, 1], [268, 99, 0, 1]),           # direct, through the ring
    ([263, 101, 2, 4, 400], [263, 101, 2, 4, 400]),
    ([264, 101, 2, 4, 400], [263, 101, 2, 4, 400]),  # a scan lands where a jump does
    ([262, 152, 0], [262, 99, 0]),
    ([271, 262, 152, 128], [271, 262, 99, 128]),
    ([256, 152, 7], [256, 99, 7]),                 # the beat needs the song and the param
    ([279, 0], [279]),
    ([271, -1], [271, -1]),
    ([271, 65535], [271, 65535]),   # how the script reader hands it over
    ([272], [272]),
    ([13, 152], [13, 99]),
    ([269, 152, 0, 60], [269, 99, 10]),            # the time becomes a release nibble
    ([271, 269, 152, 0, 120], [271, 269, 99, 12]),
])
def test_relay_keeps_what_the_player_knows(args, want):
    loaded, out = relay(args)
    assert loaded == want
    assert out == [(OP_SOUND_KLUDGE, len(want))]


@pytest.mark.parametrize("args", [
    [-1],                          # flush: a query answers at once
    [271, 268, 101, 2, 3, 1],      # part hook
    [269, 101, 40, 60],            # fade to a level: the SID cannot
    [271, 269, 101, 127, 60],      # the same, queued
    [267, 101, 4, 1],              # part toggle
    [278, 101, 1, 90],             # part volume
])
def test_relay_drops_the_rest(args):
    assert relay(args) == ([], [])


def test_relay_stop_all_is_the_sound_cmd():
    assert relay([11]) == ([], [(OP_SOUND_CMD, SND_CMD_STOPALL, 0, 0)])


def test_relay_direct_start_is_the_sound_cmd():
    assert relay([8, 152]) == ([], [(OP_SOUND_CMD, SND_CMD_START, 99, 0)])
