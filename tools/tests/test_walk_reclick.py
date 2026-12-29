"""A click during a walk must never send the walker back the way it came.

Runs the real walker (gfx/walkbox_asm.s, Bank 8) on py65 over a made-up
corridor.  Two ways it used to turn round before going on:

  * on the last leg the stored box stayed the box BEFORE the target's, so a
    second click routed from there, back through the edge already crossed;
  * the crossing point was computed from the low byte of the walker's x, so
    past x=255 it was the wrong end of a wide shared edge.
"""
import os
import shutil
import subprocess
import sys

import pytest

pytest.importorskip("py65")
from py65.devices.mpu6502 import MPU  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "..", "src")
MODULES = ("scroll_dispatch", "scroll_rom", "walkbox_asm", "actor_speed", "scroll_cursor")

INIT, FIND_EGO_BOX, START, UPDATE = 5, 16, 10, 11
PARAM, RESULT, SLOT, FUNC = 0xCF00, 0xCF08, 0xCF06, 0xCF07
SAVED_ACTOR, WALKDATA_PTR = 0x03DE, 0xCF1A
ACTOR_ROOM_TABLE = 0xCEE6           # EGO_BOX_STAMP counts only in a real room
WALKDATA = 0x0C20


def assemble(out):
    objs = []
    for m in MODULES:
        obj = os.path.join(out, m + ".o")
        subprocess.run(["ca65", "-t", "none", "-I", "game", "-I", "vm", "-I", "gfx",
                        "-o", obj, "gfx/%s.s" % m], cwd=SRC, check=True)
        objs.append(obj)
    rom = os.path.join(out, "scroll.bin")
    subprocess.run(["ld65", "-C", "gfx/scrollcode.cfg", "-o", rom] + objs + ["none.lib"],
                   cwd=SRC, check=True)
    return open(rom, "rb").read()


def box(x1, y1, x2, y2, adjacent):
    """An axis-aligned box, corners in game x, as WalkBox.to_bytes lays it out."""
    adj = (list(adjacent) + [255] * 8)[:8]
    return bytes([x1 // 2, y1, x2 // 2, y1, x2 // 2, y2, x1 // 2, y2, 0] + adj)


class Walker:
    def __init__(self, rom, boxes, edges=b"\0"):
        self.m = MPU()
        self.mem = self.m.memory
        self.mem[0x8000:0x8000 + len(rom)] = list(rom)
        data = b"".join(boxes) + edges
        self.mem[WALKDATA] = len(boxes)
        self.mem[WALKDATA + 1] = (WALKDATA + 3) & 255
        self.mem[WALKDATA + 2] = (WALKDATA + 3) >> 8
        self.mem[WALKDATA + 3:WALKDATA + 3 + len(data)] = list(data)
        self.mem[WALKDATA_PTR:WALKDATA_PTR + 2] = [WALKDATA & 255, WALKDATA >> 8]
        self.cycles = 0
        self.mem[ACTOR_ROOM_TABLE] = 1
        self.call(INIT)

    def call(self, func):
        self.mem[FUNC] = func
        self.mem[SLOT] = 0
        self.mem[0x0200:0x0206] = [0x20, 0x00, 0x80, 0x4C, 0x03, 0x02]
        self.m.pc = 0x0200
        start = self.m.processorCycles
        while self.m.pc != 0x0203:
            self.m.step()
        self.cycles = self.m.processorCycles - start

    def word(self, a):
        v = self.mem[a] | self.mem[a + 1] << 8
        return v - 65536 if v & 0x8000 else v

    def put(self, a, x, y):
        self.mem[a:a + 4] = [x & 255, x >> 8 & 255, y & 255, y >> 8 & 255]

    def place(self, x, y):
        self.x, self.y = x, y

    def click(self, x, y):
        self.put(SAVED_ACTOR, self.x, self.y)
        self.put(PARAM, x, y)
        self.call(START)

    def step(self):
        self.put(PARAM, self.x, self.y)
        self.call(UPDATE)
        self.x, self.y = self.word(PARAM), self.word(PARAM + 2)
        return self.mem[RESULT]

    def walk(self, limit=2000):
        xs = [self.x]
        for _ in range(limit):
            going = self.step()
            xs.append(self.x)
            if not going:
                return xs
        raise AssertionError("the walk never ended at %d,%d" % (self.x, self.y))

    def ego_box(self):
        self.put(PARAM, self.x, self.y)
        self.call(FIND_EGO_BOX)
        return self.mem[RESULT]


@pytest.fixture(scope="module")
def rom(tmp_path_factory):
    if not (shutil.which("ca65") and shutil.which("ld65")):
        pytest.skip("cc65 not installed")
    if not os.path.exists(os.path.join(SRC, "game", "game_limits.inc")):
        pytest.skip("no game_limits.inc: build a cart first")
    return assemble(str(tmp_path_factory.mktemp("walker")))


CORRIDOR = [box(0, 130, 100, 134, [1]), box(100, 130, 300, 134, [0, 2]),
            box(300, 130, 400, 134, [1])]


@pytest.mark.parametrize("start,first,second", [
    (60, 280, 290), (60, 390, 396), (390, 20, 10), (290, 20, 10)])
def test_second_click_ahead_never_turns_back(rom, start, first, second):
    sign = 1 if second > start else -1
    n = 0
    while True:                         # the second click after n steps, for every n
        w = Walker(rom, CORRIDOR)
        w.place(start, 132)
        w.click(first, 132)
        for _ in range(n):
            if not w.step():
                return
        w.click(second, 132)
        xs = w.walk()
        assert all((b - a) * sign >= 0 for a, b in zip(xs, xs[1:])), (n, xs[:12])
        assert w.x == second
        n += 1


def test_stored_box_follows_the_walker_on_the_last_leg(rom):
    w = Walker(rom, CORRIDOR)
    w.place(60, 132)
    w.click(390, 132)
    seen = [w.ego_box()]
    while w.step():
        b = w.ego_box()
        if b != seen[-1]:
            seen.append(b)
        if 104 < w.x < 296:
            assert b == 1, w.x
        if w.x > 304:
            assert b == 2, w.x
    assert seen == [0, 1, 2]


def test_crossing_point_past_x_255(rom):
    # a wide box under another, sharing the edge y=130, x 300..400
    boxes = [box(300, 130, 400, 140, [1]), box(300, 110, 400, 130, [0])]
    w = Walker(rom, boxes)
    w.place(380, 138)
    w.click(390, 112)
    assert min(w.walk()) >= 380


def test_walk_snap_room_keeps_to_the_path(rom):
    # game.json walk_snap_rooms: a line box down, then a slanted one to the
    # right.  The click is above the slanted one, so straight there cuts the bend.
    text = open(os.path.join(SRC, "game", "game_limits.inc")).read()
    macro = text.split(".macro GAME_WALK_SNAP_ROOMS", 1)[1].split(".endmacro", 1)[0]
    room = int(macro.split(".byte", 1)[1].split(";", 1)[0])
    if not room:
        pytest.skip("the last built game lists no walk_snap_rooms")

    def line(x1, y1, x2, y2, adj):
        return bytes([x1 // 2, y1, x1 // 2, y1, x2 // 2, y2, x2 // 2, y2, 0]
                     + (adj + [255] * 8)[:8])

    boxes = [line(100, 40, 100, 100, [1]), line(100, 100, 200, 120, [0])]
    for listed in (True, False):
        w = Walker(rom, boxes)
        w.mem[ACTOR_ROOM_TABLE] = room if listed else 255
        w.place(100, 40)
        w.click(180, 104)
        cut = 0
        while w.step():
            if w.y < 90:
                cut = max(cut, w.x - 100)
        assert (cut <= 4) == listed             # down the line, or straight there
        if listed:
            assert 170 <= w.x <= 190            # on the line, not at its corner
            assert abs(w.y - (100 + (w.x - 100) / 5)) <= 2
        else:
            assert (w.x, w.y) == (180, 104)
