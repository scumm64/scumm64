"""box_flags_raw (game/actor_scale.s) must answer the flags byte of EVERY box.

It once added box*16 with the carry its own shifts had left, so boxes 16-31
and 48-63 answered the byte after their flags, the first neighbour's number:
MI2's Woodtick bridge (box 20, neighbour 19) read as "always face east" and
Guybrush crossed it westwards walking backwards.
"""
import os
import re
import shutil
import subprocess

import pytest

pytest.importorskip("py65")
from py65.devices.mpu6502 import MPU  # noqa: E402

SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src")
CODE, WALKDATA, BOX_SIZE, FLAGS_OFF = 0x4000, 0xCFA2, 17, 8


@pytest.fixture(scope="module")
def code(tmp_path_factory):
    if not (shutil.which("ca65") and shutil.which("ld65")):
        pytest.skip("cc65 not installed")
    text = open(os.path.join(SRC, "game", "actor_scale.s")).read()
    body = re.search(r"^box_flags_raw:.*?^\s+rts\b", text, re.S | re.M).group(0)
    d = tmp_path_factory.mktemp("boxflags")
    (d / "t.s").write_text("ptr1 = $10\ntmp1 = $12\n" + body + "\n")
    (d / "t.cfg").write_text("MEMORY { M: start = $4000, size = $100, file = %O; }\n"
                             "SEGMENTS { CODE: load = M, type = ro; }\n")
    subprocess.run(["ca65", "t.s", "-o", "t.o"], cwd=d, check=True)
    subprocess.run(["ld65", "-C", "t.cfg", "-o", "t.bin", "t.o"], cwd=d, check=True)
    return (d / "t.bin").read_bytes()


@pytest.mark.parametrize("boxes", [0x0D29, 0x0C00, 0x0CFF])   # page-crossing bases
def test_every_box(code, boxes):
    m = MPU()
    m.memory[CODE:CODE + len(code)] = list(code)
    m.memory[0xCF1A:0xCF1C] = [WALKDATA & 255, WALKDATA >> 8]
    m.memory[WALKDATA:WALKDATA + 3] = [64, boxes & 255, boxes >> 8]
    for b in range(64):
        rec = boxes + b * BOX_SIZE
        m.memory[rec:rec + BOX_SIZE] = [0xEE] * BOX_SIZE
        m.memory[rec + FLAGS_OFF] = b
    m.memory[0x0200:0x0206] = [0x20, CODE & 255, CODE >> 8, 0x4C, 0x03, 0x02]
    got = []
    for b in range(64):
        m.a, m.pc = b, 0x0200
        while m.pc != 0x0203:
            m.step()
        got.append(m.a)
    assert got == list(range(64))
