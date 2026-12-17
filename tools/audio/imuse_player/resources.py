#!/usr/bin/env python3
"""Sound resources of a v5 SCUMM game (MI2, FOA): sound id -> SOU children.

Mirrors ScummVM engines/scumm/resource.cpp (readResTypeList for DSOU,
readRoomsOffsets for LOFF) and sound.cpp readSoundResource (the SOU child
walk).  Data files are XOR 0x69 (<game>.000 = index, <game>.001 = data).

Layout facts that are easy to get wrong:
  - DSOU: u16 count, count x u8 room, count x u32 offset; the offset is
    relative to that room's ROOM block (LOFF gives the ROOM block's file
    offset), so the SOUN block sits at loff[room] + offset.
  - Inside 'SOU ' the children's size fields EXCLUDE their own 8-byte
    header (readSoundResource adds 8), unlike every other v5 block.

    python3 -m imuse_player.resources [GAME_DIR]      # census
    python3 -m imuse_player.resources GAME_DIR --dump 7 out_dir
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import collections
import os
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

def _default_dir():
    """$IMUSE_GAME_DIR, else MI2's source_local (data/mi2-dos/local.json, the
    folder the unpack tools read), else "" (the caller passes a folder)."""
    if os.environ.get("IMUSE_GAME_DIR"):
        return os.environ["IMUSE_GAME_DIR"]
    try:
        sys.path.insert(0, str(TOOLS))
        from game_paths import GamePaths
        return GamePaths("mi2-dos").source_local()
    except Exception:
        return ""


DEFAULT_DIR = _default_dir()
XOR = 0x69


def _find(game_dir, name):
    """`name` in `game_dir` whatever its case (MONKEY2.000 or monkey2.000)."""
    want = name.lower()
    for p in Path(game_dir).iterdir():
        if p.name.lower() == want:
            return p
    raise FileNotFoundError("no %s in %s" % (name, game_dir))


def _load(path):
    raw = Path(path).read_bytes()
    return bytes(b ^ XOR for b in raw)


def _blocks(data, start, end):
    """Iterate standard v5 blocks (size field includes the header)."""
    off = start
    while off + 8 <= end:
        tag = data[off:off + 4].decode("latin1")
        size = struct.unpack(">I", data[off + 4:off + 8])[0]
        if size < 8 or off + size > end:
            raise ValueError("bad block %r size %d at 0x%x" % (tag, size, off))
        yield tag, off, size
        off += size


@dataclass
class Sound:
    id: int
    room: int
    offset: int                     # file offset of the SOUN block
    basetag: str = ""               # 'SOU ', 'MIDI', ...
    children: dict = field(default_factory=dict)   # tag -> bytes incl. header

    @property
    def adl(self):
        return self.children.get("ADL ")

    @property
    def rol(self):
        return self.children.get("ROL ")


class Game:
    def __init__(self, game_dir=DEFAULT_DIR, stem=None):
        if not game_dir:
            raise FileNotFoundError("no game folder: set IMUSE_GAME_DIR or "
                                    "data/mi2-dos/local.json source_local")
        game_dir = Path(game_dir)
        if stem is None:
            idx = sorted(game_dir.glob("*.000"))
            if not idx:
                raise FileNotFoundError("no *.000 index in %s" % game_dir)
            stem = idx[0].stem
        self.index = _load(_find(game_dir, stem + ".000"))
        self.data = _load(_find(game_dir, stem + ".001"))
        self.room_offs = self._read_loff()
        self.sounds = self._read_dsou()

    def _read_loff(self):
        for tag, off, size in _blocks(self.data, 0, len(self.data)):
            if tag != "LECF":
                continue
            for t2, o2, s2 in _blocks(self.data, off + 8, off + size):
                if t2 == "LOFF":
                    n = self.data[o2 + 8]
                    out = {}
                    for i in range(n):
                        p = o2 + 9 + 5 * i
                        out[self.data[p]] = struct.unpack("<I", self.data[p + 1:p + 5])[0]
                    return out
        raise ValueError("no LOFF block")

    def _read_dsou(self):
        for tag, off, size in _blocks(self.index, 0, len(self.index)):
            if tag != "DSOU":
                continue
            p = off + 8
            n = struct.unpack("<H", self.index[p:p + 2])[0]
            rooms = self.index[p + 2:p + 2 + n]
            offs = struct.unpack("<%dI" % n, self.index[p + 2 + n:p + 2 + 5 * n])
            sounds = {}
            for sid in range(n):
                room = rooms[sid]
                if room == 0 or room not in self.room_offs:
                    continue
                s = Sound(sid, room, self.room_offs[room] + offs[sid])
                self._read_soun(s)
                sounds[sid] = s
            return sounds
        raise ValueError("no DSOU block")

    def _read_soun(self, s):
        d = self.data
        tag = d[s.offset:s.offset + 4].decode("latin1")
        if tag != "SOUN":
            raise ValueError("sound %d: expected SOUN at 0x%x, got %r" % (s.id, s.offset, tag))
        base = s.offset + 8
        s.basetag = d[base:base + 4].decode("latin1")
        total = struct.unpack(">I", d[base + 4:base + 8])[0]
        if s.basetag != "SOU ":
            s.children[s.basetag] = d[base:base + total + 8]
            return
        p, pos = base + 8, 0
        while pos < total:
            ctag = d[p:p + 4].decode("latin1")
            csize = struct.unpack(">I", d[p + 4:p + 8])[0] + 8
            s.children[ctag] = d[p:p + csize]
            p += csize
            pos += csize


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("game_dir", nargs="?", default=DEFAULT_DIR)
    ap.add_argument("--dump", nargs=2, metavar=("SOUND_ID", "OUT_DIR"),
                    help="write each child of one sound as <tag>.bin")
    a = ap.parse_args(argv)
    g = Game(a.game_dir)
    if a.dump:
        sid, out = int(a.dump[0]), Path(a.dump[1])
        out.mkdir(parents=True, exist_ok=True)
        for tag, blob in g.sounds[sid].children.items():
            (out / ("%03d_%s.bin" % (sid, tag.strip()))).write_bytes(blob)
        return
    c = collections.Counter()
    nbytes = collections.Counter()
    for s in g.sounds.values():
        c[s.basetag] += 1
        for t, b in s.children.items():
            c["  " + t] += 1
            nbytes["  " + t] += len(b)
    print("%d sounds" % len(g.sounds))
    for k, v in sorted(c.items()):
        print("%-8r %4d  %8s" % (k, v, nbytes.get(k, "")))


if __name__ == "__main__":
    sys.exit(main())
