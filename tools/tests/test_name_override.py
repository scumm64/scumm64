#!/usr/bin/env python3
"""game/name_override.s (limits.object_names form), setObjectName's table, run on a host 6502 against a
Python model of its rules: a rename replaces the old name, text stops at 31
chars, a full table drops the oldest name no actor owns (else the oldest), and
a room change drops every name no actor owns (ScummVM's
killScriptsAndResources)."""
import random
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
py65 = pytest.importorskip("py65.devices.mpu6502")

MAX_OBJECTS, COMPACT_ID_BASE, BYTES = 229, 20, 255
OBJ_STATE, NAME_BUF, ARG = 0x1DF4, 0x03C0, 0x0300
LOAD = 0x2000
TEXT = 0x7000               # where the test puts a new name

CFG = """MEMORY { ZP: start=$02, size=$1A, type=rw;
                 RAM: start=$2000, size=$4000, file=%O; }
SEGMENTS { ZEROPAGE: load=ZP, type=zp;
           HICODE: load=RAM, type=ro; LOWCODE: load=RAM, type=rw;
           CODE: load=RAM, type=ro; BSS: load=RAM, type=bss; }
"""
STUB = f"""
.exportzp ptr1, ptr2, ptr3, ptr4, tmp1, tmp2, tmp3, tmp4
.export popax
.segment "ZEROPAGE"
ptr1: .res 2
ptr2: .res 2
ptr3: .res 2
ptr4: .res 2
tmp1: .res 1
tmp2: .res 1
tmp3: .res 1
tmp4: .res 1
.segment "CODE"
popax:  lda ${ARG:04X}
        ldx ${ARG + 1:04X}
        rts
"""


def build(tmp, saved, nbytes=BYTES):
    (tmp / "game_limits.inc").write_text(
        f"MAX_OBJECTS = {MAX_OBJECTS}\nCOMPACT_ID_BASE = {COMPACT_ID_BASE}\n"
        f"NAME_TABLE_BYTES = {nbytes}\nNAME_TABLE_SAVED = {saved}\n")
    (tmp / "host.cfg").write_text(CFG)
    (tmp / "stub.s").write_text(STUB)
    # A copy: ca65 looks beside the source first, and src/game holds the last
    # build's game_limits.inc.
    (tmp / "name_override.s").write_bytes((REPO / "src/game/name_override.s").read_bytes())
    objs = []
    for src in (tmp / "name_override.s", tmp / "stub.s"):
        o = tmp / (src.stem + ".o")
        subprocess.run(["ca65", "-g", "-I", str(tmp), "-o", str(o), str(src)],
                       check=True, capture_output=True, text=True)
        objs.append(str(o))
    subprocess.run(["ld65", "-C", str(tmp / "host.cfg"), "-Ln", str(tmp / "lbl"),
                    "-o", str(tmp / "bin"), *objs], check=True, capture_output=True, text=True)
    syms = {}
    for line in (tmp / "lbl").read_text().splitlines():
        _, addr, name = line.split()
        syms[name.lstrip(".")] = int(addr, 16)
    return (tmp / "bin").read_bytes(), syms


class Table:
    """The 6502 code, called the way cc65 calls it."""

    def __init__(self, image, syms):
        self.mem = bytearray(0x10000)
        self.mem[LOAD:LOAD + len(image)] = image
        self.s = syms
        self.cpu = py65.MPU(memory=self.mem)

    def call(self, name, a=0, x=0):
        c = self.cpu
        c.stPush(0xFF)
        c.stPush(0xFE)
        c.pc, c.a, c.x = self.s[name], a, x
        for _ in range(500000):
            c.step()
            if c.pc == 0xFFFF:
                return c.a | c.x << 8
        raise AssertionError(f"{name} did not return")

    def owner(self, obj, who):
        self.mem[OBJ_STATE + 2 * obj + 1] = who

    def set(self, obj, text):
        raw = text.encode("latin-1") + b"\0"
        self.mem[TEXT:TEXT + len(raw)] = raw
        self.mem[ARG], self.mem[ARG + 1] = obj & 0xFF, obj >> 8
        self.call("_name_override_set", TEXT & 0xFF, TEXT >> 8)

    def get(self, obj):
        p = self.call("_name_override_get", obj & 0xFF, obj >> 8)
        if p == 0:
            return None
        assert p == NAME_BUF
        end = self.mem.index(0, NAME_BUF)
        return self.mem[NAME_BUF:end].decode("latin-1")

    def room_change(self):
        self.call("_name_override_room_change")

    def used(self):
        return self.mem[self.s["name_table"]]


class Model:
    def __init__(self, owners):
        self.e, self.owners = [], owners      # [(id, text)], oldest first

    def room_owned(self, obj):
        if obj >= 0xE000 or obj < COMPACT_ID_BASE:
            return False
        if obj >= MAX_OBJECTS:
            return True
        return self.owners.get(obj, 0) in (0, 15)

    def set(self, obj, text):
        text = text[:31]
        self.e = [p for p in self.e if p[0] != obj]
        while sum(len(t) + 3 for _, t in self.e) + len(text) + 3 > BYTES:
            k = next((i for i, (o, _) in enumerate(self.e) if self.room_owned(o)), 0)
            del self.e[k]
        self.e.append((obj, text))

    def get(self, obj):
        return next((t for o, t in self.e if o == obj), None)

    def room_change(self):
        self.e = [p for p in self.e if not self.room_owned(p[0])]


@pytest.fixture(scope="module")
def image(tmp_path_factory):
    return build(tmp_path_factory.mktemp("names"), 1)


def test_unsaved_build_links(tmp_path):
    """Without object_names.saved the table stays in BSS and is not exported."""
    _, syms = build(tmp_path, 0)
    assert "_name_override_room_change" in syms


def test_without_object_names_the_old_table_assembles(tmp_path):
    """NAME_TABLE_BYTES = 0 (MI1, Loom, Indy3): the 4-slot table, no pruning."""
    _, syms = build(tmp_path, 0, 0)
    assert "_name_override_get" in syms and "_name_override_room_change" not in syms


def test_rename_replaces_and_truncates(image):
    t = Table(*image)
    t.set(124, "bucket")
    t.set(124, "bucket o' mud")
    assert t.get(124) == "bucket o' mud"
    assert t.used() == len("bucket o' mud") + 3
    long = "Things You Can Catch By Reading a Library Book"
    t.set(30, long)
    assert t.get(30) == long[:31]
    assert t.get(31) is None


def test_room_change_keeps_only_what_an_actor_owns(image):
    t = Table(*image)
    t.owner(124, 1)        # carried: the mud bucket
    t.owner(74, 15)        # still in its room
    t.owner(76, 0)         # no owner
    for obj, name in ((124, "bucket o' mud"), (74, "spit"), (76, "dime"),
                      (16217, "wart remover"), (230, "bundle object"),
                      (5, "actor"), (0xFE05, "verb")):
        t.set(obj, name)
    t.room_change()
    kept = {o: t.get(o) for o in (124, 74, 76, 16217, 230, 5, 0xFE05)}
    assert kept == {124: "bucket o' mud", 74: None, 76: None, 16217: None,
                    230: None, 5: "actor", 0xFE05: "verb"}
    t.owner(230 - 2, 2)    # an id in the upper half of obj_state ($1DF4 + 2*228)
    t.set(228, "upper half")
    t.room_change()
    assert t.get(228) == "upper half"


def test_voodoo_shop_jars_all_keep_their_labels(image):
    """Room 21's LS_211 renames all ten jars on entry; with three items carried,
    every jar keeps its label (the old table kept four)."""
    t = Table(*image)
    for obj, name in ((124, "bucket o' mud"), (74, "spit encrusted paper"),
                      (76, "1 pieces o' eight and 2 dimes")):
        t.owner(obj, 1)
        t.set(obj, name)
    jars = ["wart remover", "cat de-wormer", "Ash-2-life", "skink toes",
            "Eau d'Mojo", "bat wax", "fruit cocktail", "spider lungs",
            "Golden Tongue", "Tender Touch"]
    for _ in range(2):     # entering, then looking at a jar reruns LS_211
        for i, name in enumerate(jars):
            t.set(16217 + i, name)
    assert [t.get(16217 + i) for i in range(10)] == jars
    assert t.get(124) == "bucket o' mud"


def test_full_table_drops_room_names_before_carried_ones(image):
    t = Table(*image)
    t.owner(124, 1)
    t.set(124, "bucket o' mud")
    for i in range(40):
        t.set(16000 + i, f"room thing {i:02d}")
    assert t.get(124) == "bucket o' mud"
    assert t.get(16039) == "room thing 39"
    assert t.used() <= BYTES


def test_against_the_model(image):
    rng = random.Random(7)
    for _ in range(4):
        t = Table(*image)
        owners = {}
        m = Model(owners)
        ids = [20, 21, 74, 124, 127, 200, 228, 5, 16217, 16218, 40059, 0xFE01]
        for step in range(400):
            r = rng.random()
            if r < 0.1:
                o = rng.choice([i for i in ids if COMPACT_ID_BASE <= i < MAX_OBJECTS])
                who = rng.choice([0, 1, 2, 15])
                owners[o] = who
                t.owner(o, who)
            elif r < 0.17:
                t.room_change()
                m.room_change()
            else:
                o = rng.choice(ids)
                n = "".join(rng.choice("abcdefgh '") for _ in range(rng.randint(1, 45)))
                t.set(o, n)
                m.set(o, n)
            assert t.used() == sum(len(x) + 3 for _, x in m.e), step
            for o in ids:
                assert t.get(o) == m.get(o), (step, o)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
