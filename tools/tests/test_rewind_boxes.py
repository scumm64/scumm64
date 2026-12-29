"""game.json rewind_boxes: convert_room reverses the listed backwards boxes."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import toolpath  # noqa: E402,F401
import convert_room  # noqa: E402
import game_paths  # noqa: E402


def box(*c):
    return dict(zip(("ul", "ur", "lr", "ll"), c))


@pytest.fixture
def listed(monkeypatch):
    monkeypatch.setattr(game_paths.GamePaths, "manifest",
                        lambda self: {"rewind_boxes": {"10": [1], "_note": ""}})


def test_reverses_only_the_listed_box(listed):
    good = box((0, 0), (10, 0), (10, 10), (0, 10))
    back = box((0, 0), (0, 10), (10, 10), (10, 0))
    boxes = [dict(good), dict(back)]
    convert_room.rewind_boxes(boxes, 10)
    assert boxes == [good, good]
    boxes = [dict(good), dict(back)]
    convert_room.rewind_boxes(boxes, 11)
    assert boxes == [good, back]


def test_refuses_a_box_that_is_not_backwards(listed):
    good = box((0, 0), (10, 0), (10, 10), (0, 10))
    with pytest.raises(ValueError):
        convert_room.rewind_boxes([good, dict(good)], 10)
