#!/usr/bin/env python3
"""MI2's song manifest (data/mi2-dos/sid/tracks.json).  gen_snd_tracks builds from the manifest, so it needs no
original game files; this checks the manifest against the scripts that use it."""
import json
import os
import re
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


def manifest():
    return json.loads((REPO / "data/mi2-dos/sid/tracks.json").read_text())


def test_manifest_holds_every_jump_the_scripts_can_make():
    from imuse_player import census
    from imuse_player.transitions import Transitions
    lab = switch_lab.Lab()
    data = census.load()
    recipes = Transitions(lab.game, data).recipes
    for t in manifest()["tracks"]:
        have = {tuple(j) for j in t.get("jumps", [])}
        assert set(formatc.script_jumps(recipes, t["id"])) <= have, t["id"]
        assert set(formatc.census_jumps(data, t["id"])) <= have, t["id"]


def test_census_text_names_a_scans_landing_whatever_its_zeros():
    """The credits' skip scans 154 to beat 246, tick 0: a text that dropped the zero
    tick left the build no label, and the player ignored the skip's scan."""
    from imuse_player import census
    m = formatc._CENSUS_JUMP.search(census.describe([264, 154, 0, 246, 0]))
    assert m and m.groups() == ("154", "0", "246", "0")


def _part1_rooms():
    game = json.loads((REPO / "data/mi2-dos/game.json").read_text())
    return {r["scumm_id"] for c in game["carts"] if c["id"] == "part1" for r in c["rooms"]}


def test_the_main_cart_holds_every_song_a_trigger_waits_for():
    """A trigger on a song not on the cart would never fire, and a script asking
    query_queue would wait for it for ever."""
    from imuse_player import census
    data = census.load()
    rooms = _part1_rooms()
    room_of = {s["key"]: s["room"] for s in data["scripts"]}
    waiting = {int(sid) for sid, refs in data["songs"].items()
               for r in refs.get("enqueue_trigger", []) if room_of[r["script"]] in rooms}
    assert waiting <= {t["id"] for t in manifest()["tracks"] if "part1" in t["carts"]}


def test_songs_whose_beat_scripts_read_carry_it():
    """Scripts wait on a beat: with no BEAT records it would stay 0 and they would hang."""
    from imuse_player import census
    rooms = _part1_rooms()
    read = set()
    for s in census.load()["scripts"]:
        if s["room"] in rooms and s.get("descumm"):
            read |= {int(x) for x in re.findall(r"soundKludge\(\[256,(\d+),7\]\)", s["descumm"])}
    have = {t["id"] for t in manifest()["tracks"] if t.get("beats")}
    assert read and read <= have


def test_regions_hold_the_songs():
    m = manifest()
    lab = switch_lab.Lab()
    for cart in ("part1",):
        total = sum(len(formatc.compile_song(lab.tracks, t["id"], lab.entry(t["id"]),
                                             [tuple(j) for j in t.get("jumps", [])], lab.load,
                                             beats=t.get("beats", False))[0])
                    for t in m["tracks"] if cart in t["carts"])
        assert total <= sum(r["size"] for r in m["regions"]), cart
