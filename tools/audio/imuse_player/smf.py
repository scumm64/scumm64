#!/usr/bin/env python3
"""iMUSE song parser: an 'ADL '/'ROL ' resource -> MDhd + SMF tracks, with
the iMUSE SysEx messages (manufacturer 0x7D) decoded into typed events.

Mirrors ScummVM engines/scumm/imuse/:
  imuse.cpp         findStartOfSound (MDhd / MThd located in the first 48 B)
  imuse_player.cpp  loadStartParameters (MDhd fields), sysEx (manufacturer
                    check, trailing F7 dropped), decode_sysex_bytes, jump
                    ((beat - 1) * 480 + tick), setLoop
  sysex_scumm.cpp   sysexHandler_Scumm (the code -> meaning table below)

Hook semantics (imuse_player.cpp maybe_*, imuse.cpp HookDatas::set): a hook
message in the stream carries an id.  id 0 fires every time; otherwise it
fires only when a script has set that hook class (jump/transpose/part
on-off/volume/program/part transpose) to the same id.  id < 0x80 is
one-shot (cleared when it fires), id >= 0x80 stays armed.  Markers are
reported to the command queue (handle_marker) to release deferred script
commands.

    python3 -m imuse_player.smf 7               # dump sound 7
    python3 -m imuse_player.smf --census        # interactive features per sound
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import struct
import sys
from dataclasses import dataclass, field

from .resources import DEFAULT_DIR, Game

TICKS_PER_BEAT = 480        # imuse_internal.h; jump/loop positions use it

# sysex_scumm.cpp codes
SYSEX_NAMES = {
    0: "part_alloc", 1: "part_shutdown", 2: "song_start",
    16: "adlib_instr_part", 17: "adlib_instr_global", 33: "param_adjust",
    48: "hook_jump", 49: "hook_transpose_global", 50: "hook_part_onoff",
    51: "hook_volume", 52: "hook_program", 53: "hook_transpose_part",
    64: "marker", 80: "loop", 81: "loop_end", 96: "set_instrument",
}
HOOK_CODES = {48, 49, 50, 51, 52, 53}


def decode_nibbles(src, n):
    """decode_sysex_bytes(src, dst, n): note the loop runs while n >= 0, so
    it yields n // 2 + 1 bytes (reading one nibble pair past n when n is even)."""
    out = bytearray()
    i = 0
    while n >= 0:
        a = src[i] if i < len(src) else 0
        b = src[i + 1] if i + 1 < len(src) else 0
        out.append(((a << 4) & 0xFF) | (b & 0x0F))
        i += 2
        n -= 2
    return bytes(out)


def be16(b, o):
    return (b[o] << 8) | b[o + 1]


def tick_to_pos(t):
    """Absolute tick -> (beat, tick) in iMUSE's 1-based beat notation."""
    return t // TICKS_PER_BEAT + 1, t % TICKS_PER_BEAT


@dataclass
class Event:
    tick: int               # absolute, in the track's division
    kind: str               # 'note_on', 'note_off', 'cc', 'program', 'bend',
                            # 'aftertouch', 'chan_pressure', 'meta', 'sysex',
                            # or an iMUSE SYSEX_NAMES value
    chan: int = -1
    data: dict = field(default_factory=dict)
    raw: bytes = b""
    status: int = 0         # event byte as MidiParser_SMF delivers it (a
                            # velocity-0 note-on is turned into 0x8n)

    def pos(self):
        return tick_to_pos(self.tick)


def decode_imuse_sysex(p):
    """p = SysEx payload after the 0x7D manufacturer byte, trailing F7 removed
    (what sysexHandler_Scumm receives).  Returns (kind, chan, data).

    n mirrors the handler's `len`: Player::sysEx decrements once for the
    manufacturer byte and once more, so it is one less than the number of
    bytes from the command code on."""
    n = len(p) - 1
    code = p[0]
    q = p[1:]                       # sysexHandler's p after `code = *p++`
    kind = SYSEX_NAMES.get(code, "imuse_%d" % code)
    chan, d = -1, {}
    if code == 0:
        chan = q[0] & 0x0F
        buf = b"\0" + decode_nibbles(q[1:], n - 1)
        d = dict(on=bool(buf[1] & 1), reverb=bool(buf[1] & 2), pri=buf[2],
                 volume=buf[3], pan=buf[4], percussion=bool(buf[5] & 0x80),
                 transpose=buf[5], detune=buf[6], bend_factor=buf[7],
                 program=buf[8])
    elif code == 1:
        chan = q[0]
    elif code == 16:
        chan = q[0] & 0x0F
        d = dict(valid=n in (62, 48))
    elif code == 17:
        d = dict(slot=q[2], valid=n in (63, 49))
    elif code == 33:
        chan = q[0] & 0x0F
        buf = decode_nibbles(q[2:], n - 2)
        d = dict(param=be16(buf, 0), value=be16(buf, 2))
    elif code == 48:
        buf = decode_nibbles(q[1:], n - 1)
        d = dict(hook=buf[0], track=be16(buf, 1), beat=be16(buf, 3),
                 tick=be16(buf, 5))
    elif code == 49:
        buf = decode_nibbles(q[1:], n - 1)
        d = dict(hook=buf[0], relative=buf[1], value=buf[2])
    elif code in (50, 51, 52, 53):
        chan = q[0] & 0x0F
        buf = decode_nibbles(q[1:], n - 1)
        d = dict(hook=buf[0], value=buf[1])
    elif code == 64:
        d = dict(ids=list(q[1:]))
    elif code == 80:
        buf = decode_nibbles(q[1:], n - 1)
        d = dict(count=be16(buf, 0), to_beat=be16(buf, 2), to_tick=be16(buf, 4),
                 from_beat=be16(buf, 6), from_tick=be16(buf, 8))
    elif code == 96:
        chan = q[0] & 0x0F
        d = dict(instrument=((q[1] & 15) << 12) | ((q[2] & 15) << 8)
                 | ((q[3] & 15) << 4) | (q[4] & 15))
    return kind, chan, d


def _vlq(b, i):
    v = 0
    while True:
        c = b[i]
        i += 1
        v = (v << 7) | (c & 0x7F)
        if not c & 0x80:
            return v, i


_CHAN_KINDS = {0x80: "note_off", 0x90: "note_on", 0xA0: "aftertouch",
               0xB0: "cc", 0xC0: "program", 0xD0: "chan_pressure",
               0xE0: "bend"}


def parse_track(b):
    events = []
    i, tick, status = 0, 0, 0
    while i < len(b):
        dt, i = _vlq(b, i)
        tick += dt
        c = b[i]
        if c & 0x80:
            i += 1
            if c < 0xF0:
                status = c
        else:
            c = status          # running status
        if c in (0xF0, 0xF7):
            ln, i = _vlq(b, i)
            body = b[i:i + ln]
            i += ln
            if c == 0xF0 and body and body[0] == 0x7D:
                payload = body[1:-1] if body.endswith(b"\xF7") else body[1:]
                kind, chan, d = decode_imuse_sysex(payload)
                events.append(Event(tick, kind, chan, d, body, c))
            else:
                events.append(Event(tick, "sysex", -1,
                                    dict(manufacturer=body[0] if body else None), body, c))
        elif c == 0xFF:
            mtype = b[i]
            ln, i = _vlq(b, i + 1)
            body = b[i:i + ln]
            i += ln
            d = dict(type=mtype)
            if mtype in (1, 2, 3, 4, 5, 6, 7):
                d["text"] = body.decode("latin1")
            elif mtype == 0x51:
                d["usec_per_beat"] = int.from_bytes(body, "big")
            elif mtype == 0x2F:
                d["end"] = True
            events.append(Event(tick, "meta", -1, d, body, 0xFF))
            if mtype == 0x2F:
                break
        else:
            hi, ch = c & 0xF0, c & 0x0F
            if hi in (0xC0, 0xD0):
                a1, i = b[i], i + 1
                d = dict(value=a1)
            else:
                a1, a2, i = b[i], b[i + 1], i + 2
                if hi in (0x80, 0x90):
                    d = dict(note=a1, vel=a2)
                elif hi == 0xE0:
                    d = dict(value=(a2 << 7 | a1) - 8192)
                elif hi == 0xB0:
                    d = dict(ctrl=a1, value=a2)
                else:
                    d = dict(note=a1, value=a2)
            kind = _CHAN_KINDS[hi]
            if kind == "note_on" and d["vel"] == 0:
                kind = "note_off"
                c = 0x80 | ch
            events.append(Event(tick, kind, ch, d, bytes((a1, a2)) if hi not in (0xC0, 0xD0)
                                else bytes((a1, 0)), c))
    return events


@dataclass
class Song:
    sound_id: int
    tag: str                        # 'ADL ' / 'ROL '
    mdhd: dict
    format: int
    division: int
    tracks: list                    # list[list[Event]]

    def length_ticks(self, track=0):
        t = self.tracks[track]
        return t[-1].tick if t else 0


def parse_song(blob, sound_id=-1):
    """blob = the whole child incl. its 8-byte 'ADL ' header (resources.py)."""
    tag = blob[:4].decode("latin1")
    head = blob[8:8 + 48]
    mdhd = {}
    k = head.find(b"MDhd")
    if k >= 0:
        o = 8 + k
        size = struct.unpack(">I", blob[o + 4:o + 8])[0]
        f = blob[o + 8:o + 8 + size]
        if size >= 8:
            mdhd = dict(priority=f[2], volume=f[3], pan=f[4], transpose=f[5],
                        detune=f[6], speed=f[7], used=bool(f[2] | f[3] | f[7]))
    k = blob.find(b"MThd", 8)
    if k < 0:
        raise ValueError("sound %d: no MThd" % sound_id)
    hl = struct.unpack(">I", blob[k + 4:k + 8])[0]
    fmt, ntrk, div = struct.unpack(">HHH", blob[k + 8:k + 14])
    o = k + 8 + hl
    tracks = []
    while len(tracks) < ntrk and o + 8 <= len(blob):
        ctag = blob[o:o + 4]
        clen = struct.unpack(">I", blob[o + 4:o + 8])[0]
        if ctag == b"MTrk":
            tracks.append(parse_track(blob[o + 8:o + 8 + clen]))
        o += 8 + clen
    return Song(sound_id, tag, mdhd, fmt, div, tracks)


# --- presentation -----------------------------------------------------------

def _fmt_event(e):
    beat, t = e.pos()
    where = "%4d.%03d" % (beat, t)
    ch = "ch%-2d" % e.chan if e.chan >= 0 else "    "
    if e.kind == "meta":
        extra = e.data.get("text") or ", ".join(
            "%s=%s" % kv for kv in e.data.items() if kv[0] != "type")
        return "%s %s meta 0x%02X %s" % (where, ch, e.data["type"], extra)
    d = " ".join("%s=%s" % kv for kv in e.data.items())
    return "%s %s %-22s %s" % (where, ch, e.kind, d)


NOISY = {"note_on", "note_off", "cc", "bend", "aftertouch", "chan_pressure"}


def dump(song, notes=False):
    print("sound %d %r  MDhd %s  format %d  division %d  tracks %d" % (
        song.sound_id, song.tag, song.mdhd, song.format, song.division,
        len(song.tracks)))
    for ti, tr in enumerate(song.tracks):
        beat, t = tick_to_pos(tr[-1].tick if tr else 0)
        print("-- track %d: %d events, ends at %d.%03d" % (ti, len(tr), beat, t))
        for e in tr:
            if notes or e.kind not in NOISY:
                print("   " + _fmt_event(e))


def summarize(song):
    """Interactive features of one song, grouped by hook class.

    Returns dict: jump {hook: [(track, beat, tick, to_track, to_beat, to_tick)]},
    part {hook: set(chan)}, other {kind: set(hook)}, markers set, loops int."""
    out = dict(jump={}, part={}, other={}, markers=set(), loops=0)
    for ti, tr in enumerate(song.tracks):
        for e in tr:
            k = e.kind
            if k == "hook_jump":
                out["jump"].setdefault(e.data["hook"], []).append(
                    (ti, *e.pos(), e.data["track"], e.data["beat"], e.data["tick"]))
            elif k == "hook_part_onoff":
                out["part"].setdefault(e.data["hook"], set()).add(e.chan)
            elif k in HOOK_CODES_NAMES:
                out["other"].setdefault(k[5:], set()).add(e.data["hook"])
            elif k == "marker":
                out["markers"].update(e.data["ids"])
            elif k == "loop":
                out["loops"] += 1
    return out


HOOK_CODES_NAMES = {"hook_transpose_global", "hook_volume", "hook_program",
                    "hook_transpose_part"}


def census(game):
    """One line per song.  J = jump hooks (id:count, * = some jump changes
    track), P = part on/off hooks (id:channels), M = marker ids."""
    print("%-4s %-4s %3s %6s  %s" % ("id", "tag", "trk", "beats", "hooks"))
    n_inter = 0
    for sid, s in sorted(game.sounds.items()):
        blob = s.adl or s.rol
        if not blob:
            continue
        song = parse_song(blob, sid)
        f = summarize(song)
        parts = []
        if f["jump"]:
            parts.append("J " + " ".join(
                "%d:%d%s" % (h, len(v), "*" if any(j[0] != j[3] for j in v) else "")
                for h, v in sorted(f["jump"].items())))
        if f["part"]:
            parts.append("P " + " ".join(
                "%d:%s" % (h, ",".join(map(str, sorted(c))))
                for h, c in sorted(f["part"].items())))
        for k, hs in sorted(f["other"].items()):
            parts.append("%s %s" % (k, ",".join(map(str, sorted(hs)))))
        if f["markers"]:
            parts.append("M " + ",".join(map(str, sorted(f["markers"]))))
        if f["loops"]:
            parts.append("loop x%d" % f["loops"])
        scripted = set(f["jump"]) - {0} or set(f["part"]) - {0} or f["other"] or f["markers"]
        n_inter += bool(scripted)
        beats = max((t[-1].tick for t in song.tracks if t), default=0) // TICKS_PER_BEAT
        print("%-4d %-4s %3d %6d  %s" % (sid, song.tag.strip(), len(song.tracks),
                                         beats, "  ".join(parts)))
    print("%d songs react to scripts (a non-zero hook or a marker)" % n_inter)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sound", nargs="?", type=int)
    ap.add_argument("--game-dir", default=DEFAULT_DIR)
    ap.add_argument("--rol", action="store_true", help="dump the ROL (MT-32) version")
    ap.add_argument("--notes", action="store_true", help="include note/cc/bend events")
    ap.add_argument("--census", action="store_true")
    a = ap.parse_args(argv)
    g = Game(a.game_dir)
    if a.census or a.sound is None:
        census(g)
        return
    s = g.sounds[a.sound]
    blob = s.rol if a.rol else (s.adl or s.rol)
    if blob is None:
        sys.exit("sound %d has no %s" % (a.sound, "ROL" if a.rol else "ADL/ROL"))
    dump(parse_song(blob, a.sound), a.notes)


if __name__ == "__main__":
    sys.exit(main())
