#!/usr/bin/env python3
"""Every script of a v5 SCUMM game, with where it lives.

Mirrors ScummVM engines/scumm/resource.cpp (readIndexFile: RNAM, DSCR;
readRoomsOffsets: LOFF) and the v5 room layout (ROOM/LSCR, ENCD, EXCD,
OBCD/CDHD + VERB).  Offsets in DSCR are relative to the room's ROOM block.

Each Script has: kind ('global' | 'local' | 'entry' | 'exit' | 'verb'),
room, id (script number, or object id for 'verb'), verb (verb number for
'verb'), code (bytecode), file_offset (of code[0]) and a readable name.

    python3 -m imuse_player.scripts            # counts per kind
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import struct
import sys
from dataclasses import dataclass

from .resources import DEFAULT_DIR, Game, _blocks


@dataclass
class Script:
    kind: str
    room: int
    id: int
    code: bytes
    file_offset: int
    verb: int = -1
    obj_name: str = ""

    @property
    def name(self):
        if self.kind == "global":
            return "SC_%03d" % self.id
        if self.kind == "local":
            return "LS_%03d" % self.id
        if self.kind == "entry":
            return "ENCD"
        if self.kind == "exit":
            return "EXCD"
        return "OBJ_%d%s/verb %d" % (self.id, " (%s)" % self.obj_name if self.obj_name else "",
                                     self.verb)


def room_names(game):
    """RNAM: (room u8, name 9 bytes XOR 0xFF) until room 0."""
    out = {}
    for tag, off, size in _blocks(game.index, 0, len(game.index)):
        if tag != "RNAM":
            continue
        p = off + 8
        while p < off + size and game.index[p]:
            raw = bytes(b ^ 0xFF for b in game.index[p + 1:p + 10])
            out[game.index[p]] = raw.split(b"\0")[0].decode("latin1")
            p += 10
    return out


def _dscr(game):
    for tag, off, size in _blocks(game.index, 0, len(game.index)):
        if tag == "DSCR":
            p = off + 8
            n = struct.unpack("<H", game.index[p:p + 2])[0]
            rooms = game.index[p + 2:p + 2 + n]
            offs = struct.unpack("<%dI" % n, game.index[p + 2 + n:p + 2 + 5 * n])
            return {sid: (rooms[sid], offs[sid]) for sid in range(n) if rooms[sid]}
    return {}


def all_scripts(game):
    d = game.data
    room_of = {v: k for k, v in game.room_offs.items()}
    out = []
    # global scripts, by id
    for sid, (room, rel) in sorted(_dscr(game).items()):
        if room not in game.room_offs:
            continue
        o = game.room_offs[room] + rel
        if d[o:o + 4] != b"SCRP":
            continue
        size = struct.unpack(">I", d[o + 4:o + 8])[0]
        out.append(Script("global", room, sid, d[o + 8:o + size], o + 8))
    # room scripts
    for tag, off, size in _blocks(d, 0, len(d)):
        if tag != "LECF":
            continue
        for t2, o2, s2 in _blocks(d, off + 8, off + size):
            if t2 != "LFLF":
                continue
            for t3, o3, s3 in _blocks(d, o2 + 8, o2 + s2):
                if t3 != "ROOM":
                    continue
                room = room_of.get(o3, -1)
                for t4, o4, s4 in _blocks(d, o3 + 8, o3 + s3):
                    if t4 == "LSCR":
                        out.append(Script("local", room, d[o4 + 8], d[o4 + 9:o4 + s4], o4 + 9))
                    elif t4 == "ENCD":
                        out.append(Script("entry", room, 0, d[o4 + 8:o4 + s4], o4 + 8))
                    elif t4 == "EXCD":
                        out.append(Script("exit", room, 0, d[o4 + 8:o4 + s4], o4 + 8))
                    elif t4 == "OBCD":
                        out.extend(_verbs(d, room, o4, s4))
    return out


def _verbs(d, room, off, size):
    obj, name, verb = 0, "", None
    for t, o, s in _blocks(d, off + 8, off + size):
        if t == "CDHD":
            obj = struct.unpack("<H", d[o + 8:o + 10])[0]
        elif t == "OBNA":
            name = d[o + 8:o + s].split(b"\0")[0].decode("latin1")
        elif t == "VERB":
            verb = (o, s)
    if not verb:
        return []
    o, s = verb
    entries, p = [], o + 8
    while p < o + s and d[p]:
        entries.append((d[p], struct.unpack("<H", d[p + 1:p + 3])[0]))
        p += 3
    # each verb's code runs from its offset to the next distinct offset
    starts = sorted({e for _, e in entries})
    out = []
    for vb, e in entries:
        nxt = next((x for x in starts if x > e), s)
        out.append(Script("verb", room, obj, d[o + e:o + nxt], o + e, vb, name))
    return out


def main(argv=None):
    g = Game(argv[0] if argv else DEFAULT_DIR)
    scripts = all_scripts(g)
    kinds = {}
    for s in scripts:
        kinds[s.kind] = kinds.get(s.kind, 0) + 1
    print(kinds, "bytes", sum(len(s.code) for s in scripts))
    names = room_names(g)
    print("%d room names, e.g. %s" % (len(names), dict(list(names.items())[:8])))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
