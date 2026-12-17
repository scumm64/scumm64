"""The game a single-game test module runs as, without leaking it.

pytest imports every test module before it runs any test, so a module that
sets SCUMM64_GAME at import time and leaves it set makes every later module
run as that game (MI1's verb-slot and planted-sequence tests ran against MI2
data that way).  A module that needs its game while importing does

    GAME = module_game("mi2-dos")
    with game_env(GAME):
        import formatc

    _game = game_fixture(GAME)

and the game is set only for its imports and while its own tests run.
"""
import contextlib
import os

import pytest


def module_game(default):
    """$SCUMM64_GAME (or the old $MI64_GAME) when set, else `default`."""
    return os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", default))


@contextlib.contextmanager
def game_env(game):
    """SCUMM64_GAME=game inside the block; the previous value after it."""
    old = os.environ.get("SCUMM64_GAME")
    os.environ["SCUMM64_GAME"] = game
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("SCUMM64_GAME", None)
        else:
            os.environ["SCUMM64_GAME"] = old


def game_fixture(game):
    """An autouse, module-scoped fixture that sets the game for the module."""
    @pytest.fixture(autouse=True, scope="module")
    def _game():
        with game_env(game):
            yield
    return _game
