#!/usr/bin/env python3
"""Format C: compiled iMUSE songs.

A song is every SMF track it can reach, each compiled to three Format B voice
streams and one control stream, plus a label table.  compile_song() builds it from
the curator's per-track IR; Driver is the executable spec of the 6502 player, the
role formatb.decode_track plays for Format B.

Layout, offsets from the song's start, position independent:
  +0  flags (0: a voice's END stops it; loops are control GOTOs)
  +1  timer rate (2, unused: 0)   +3  n_inst   +4  n_labels   +5  n_keys
  +6  label table offset (2)      +8  key table offset (2)
  +10 tail mask (bit v: the old song keeps voice v until its last note)
  +11 reserved (5)                +16 n_inst x 5 instrument bytes, as in Format B
Label: 4 x offset (2): V1, V2, V3, control.  Label 0 is the start of track 0.
Key:   track, beat, tick lo, tick hi, label: where a script's jump can land.

Control stream, read before the voices each frame, in tick order:
  $00            END: the track is over, so the song stops
  $01 id         MARKER id
  $02 id label   HOOK: if jump hook id is armed, disarm it and go to label
  $03 label      GOTO label
  $04 n          BEAT n, low byte: only in a song whose beat scripts read
  $80+n          WAIT n frames (1..127)

A label splits the voice streams at its frame, so entering one needs no saved wait
or instrument: every voice waits 1 and the next note sets its own instrument.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import collections
import re
import sys
from pathlib import Path

_TOOLS = TOOLS
sys.path.insert(0, str(_TOOLS))

import formatb                                   # noqa: E402
import imuse_ir                                  # noqa: E402
import music_curation as mc                      # noqa: E402
from sid_release import fade_nibble              # noqa: E402
from generate_sid_tune import (build_freq_tables, build_patches,  # noqa: E402
                               music_tick_hz, music_tick_to_frame)

TPB = 480
C_END, C_MARKER, C_HOOK, C_GOTO, C_BEAT, C_WAIT = 0x00, 0x01, 0x02, 0x03, 0x04, 0x80
#: iMUSE's get_param numbers the player answers.
PARAM_BEAT, PARAM_HOOK = 7, 18
SPEED_NORMAL = 128
WAIT_MAX = 127
HEADER = 16
LABEL_BYTES = 8
KEY_BYTES = 5
MAX_QUEUE = 16


class FormatCError(Exception):
    pass


def tick_of(beat, tick):
    return (beat - 1) * TPB + tick


def _skips(path, track_no):
    out = []
    for e, _t in path["played"]:
        if e.kind == "hook_jump" and e.data["hook"] == 0 and e.data["track"] == track_no:
            to = tick_of(e.data["beat"], e.data["tick"])
            if to > e.tick:
                out.append((e.tick, to))
    return out


def tick_to_t(path, track_no, tick):
    """A track's tick -> time played, or raise if no play path reaches it."""
    back = 0
    for a, b in _skips(path, track_no):
        if a < tick < b:
            tick = b
        if b <= tick:
            back += b - a
    return tick - back


def reachable_notes(ir, entry, first_t):
    """The track's IR without the notes the curator removed and those before the first
    point anything can enter it.  An ending starts mid-track, and its unplayed bars
    must not take voices from the notes that do play.  Removal goes first, because
    its note numbers count the bars that go."""
    removed = mc.removed_notes(entry, ir.get("track", 0))
    kept, counts, opened, last = [], {}, {}, 0
    for e in ir["events"]:
        key = (e["channel"], e["note"])
        if e["type"] == "note_on":
            k = counts.get(e["channel"], 0)
            counts[e["channel"]] = k + 1
            keep = (e["channel"], k) not in removed and e["t"] >= first_t
            opened.setdefault(key, []).append(keep)
        else:
            keep = opened[key].pop(0) if opened.get(key) else False
        if keep:
            kept.append(dict(e, delta=e["t"] - last))
            last = e["t"]
    stats = dict(ir["stats"], note_on=sum(e["type"] == "note_on" for e in kept),
                 note_off=sum(e["type"] == "note_off" for e in kept))
    return dict(ir, events=kept, stats=stats)


class _Track:
    def __init__(self, song, sid, t, entry, whole, no, first_tick):
        self.no = no
        self.path = imuse_ir.linear_path(song.tracks[no], no)
        first_t = tick_to_t(self.path, no, first_tick)
        self.ir = reachable_notes(mc.load_ir(t, no), entry, first_t)
        self.tl = mc.timeline(self.ir, dict(entry, removed={}), t["ir"])
        # Patches come from the whole song, as on the cart today.
        for v, va in self.tl["voice_assignments"].items():
            va["patches"].update(whole["voice_assignments"][v]["patches"])
        self.hz = music_tick_hz(self.ir["header"]["ticks"])
        self.frames = self.frame(self.ir["stats"]["duration_ticks"])

    def frame(self, t):
        return music_tick_to_frame(t, self.hz)

    def frame_of_tick(self, tick):
        return self.frame(tick_to_t(self.path, self.no, tick))


def reachable(song, runtime):
    """Labels (track, tick) and the tracks they need, from the start and the
    scripts' jumps, following every hook."""
    labels, todo, seen = set(), [(0, 0)], set()
    todo += [(k, tick_of(b, t)) for k, b, t in runtime]
    while todo:
        trk, tick = todo.pop()
        labels.add((trk, tick))
        if trk in seen:
            continue
        seen.add(trk)
        for e, _t in imuse_ir.linear_path(song.tracks[trk], trk)["played"]:
            if e.kind != "hook_jump":
                continue
            to = tick_of(e.data["beat"], e.data["tick"])
            if e.data["hook"] == 0 and e.data["track"] == trk and to > e.tick:
                continue                       # a skip the path already took
            todo.append((e.data["track"], to))
    return labels, sorted(seen)


def compile_song(lab_tracks, sid, entry, runtime=(), load=None, tail=(), use_calls=True,
                 beats=False):
    """-> (bytes, info).  runtime: (track, beat, tick) the scripts can jump to.
    beats: the song carries BEAT records, for scripts that read its beat."""
    t = lab_tracks[sid]
    song = load(sid) if load else imuse_ir.load_song(t["ad"], sid)
    whole = mc.timeline(mc.load_ir(t, 0), entry, t["ir"])
    labels, track_nos = reachable(song, runtime)
    tracks = {n: _Track(song, sid, t, entry, whole, n,
                        min(tick for trk, tick in labels if trk == n)) for n in track_nos}
    order = sorted(labels)
    index = {k: i for i, k in enumerate(order)}
    if order[0] != (0, 0):
        raise FormatCError("label 0 must be the start of track 0")
    if len(order) > 255:
        raise FormatCError(f"{len(order)} labels")

    # One instrument table for the song: a channel keeps one instrument.
    rows, ch2inst, table = {}, {}, []
    for tr in tracks.values():
        wf, ad, sr, pwl, pwh = build_patches(tr.tl, 16)
        for e in tr.tl["events"]:
            if e["type"] == "note_on":
                c = e["channel"] & 15
                rows.setdefault(c, (wf[c], ad[c], sr[c], pwl[c], pwh[c]))
    for c in sorted(rows):
        if rows[c] not in table:
            table.append(rows[c])
        ch2inst[c] = table.index(rows[c])
    if len(table) > 47:
        raise FormatCError(f"{len(table)} instruments")

    # Voice streams, split at every label of their track.
    voices, where, seam_of = [], {}, {}
    for n in track_nos:
        tr = tracks[n]
        fr = sorted({min(tr.frame_of_tick(tick), tr.frames) for trk, tick in order if trk == n})
        side = {"frames": tr.frames, "loop_frame": None}
        for v in range(3):
            sr_ = {}
            recs, _ = formatb.voice_records(tr.tl, tr.ir, side, v, (table, ch2inst), fr, sr_)
            where[(n, v)] = len(voices)
            seam_of[(n, v)] = sr_
            voices.append((recs, set(sr_.values())))
    plan = formatb.compress(voices, use_calls)

    # Control streams.
    ctrl, ctrl_at = bytearray(), {}
    part_hooks = 0
    for n in track_nos:
        tr = tracks[n]
        items = []
        for e, tu in tr.path["played"]:
            if e.kind == "marker":
                for mid in e.data["ids"]:
                    items.append((e.tick, 1, bytes([C_MARKER, mid & 0xFF])))
            elif e.kind == "hook_part_onoff":
                part_hooks += 1
            elif e.kind == "hook_jump":
                k, to = e.data["track"], tick_of(e.data["beat"], e.data["tick"])
                if e.data["hook"] == 0:
                    if k == n and to > e.tick:
                        continue
                    items.append((e.tick, 1, bytes([C_GOTO, index[(k, to)]])))
                else:
                    items.append((e.tick, 1, bytes([C_HOOK, e.data["hook"], index[(k, to)]])))
        if tr.path["jump"] is None:
            end = tr.path["played"][-1][0].tick if tr.path["played"] else 0
            items.append((end, 2, bytes([C_END])))
        if beats:
            last = max((e.tick for e, _t in tr.path["played"]), default=0)
            first = min(tick for trk, tick in order if trk == n)
            for tick in range(first - first % TPB, last + 1, TPB):
                if tick >= first:
                    items.append((tick, 1, bytes([C_BEAT, (tick // TPB + 1) & 0xFF])))
        for trk, tick in order:
            if trk == n:
                items.append((tick, 0, None))    # a label comes before its tick's records
        cur = 0
        for tick, _k, rec in sorted(items, key=lambda x: (x[0], x[1])):
            f = tr.frame_of_tick(tick)
            while f > cur:
                w = min(f - cur, WAIT_MAX)
                ctrl.append(C_WAIT + w)
                cur += w
            if rec is None:
                ctrl_at[(n, tick)] = len(ctrl)
            else:
                ctrl += rec

    # Layout: header, instruments, labels, keys, control, voices.
    lbl_off = HEADER + formatb.INST_BYTES * len(table)
    key_off = lbl_off + LABEL_BYTES * len(order)
    keys = sorted({(k, b, tk) for k, b, tk in runtime})
    ctrl_off = key_off + KEY_BYTES * len(keys)
    off = ctrl_off + len(ctrl)
    rec_off = {}
    for v, (recs, _s) in enumerate(voices):
        for item in plan[v]:
            if item[0] == "lit":
                rec_off[(v, item[1])] = off
                off += len(recs[item[1]][0])
            else:
                rec_off[(v, item[4])] = off
                off += formatb.CALL_COST
    body = bytearray()
    calls = 0
    for v, (recs, _s) in enumerate(voices):
        for item in plan[v]:
            if item[0] == "lit":
                body += recs[item[1]][0]
            else:
                calls += 1
                _, sv, si, n_, _d = item
                src = rec_off[(sv, si)]
                ln = sum(len(voices[sv][0][si + k][0]) for k in range(n_))
                body += bytes([formatb.OP_CALL, src & 0xFF, src >> 8, ln])
    if off > 0xFFFF or off >= 0x4000:
        raise FormatCError(f"song {sid}: {off} B does not fit one 16K bank")

    tail_mask = sum(1 << v for v in tail)
    hdr = bytearray(HEADER)
    hdr[3], hdr[4], hdr[5] = len(table), len(order), len(keys)
    hdr[6], hdr[7] = lbl_off & 0xFF, lbl_off >> 8
    hdr[8], hdr[9] = key_off & 0xFF, key_off >> 8
    hdr[10] = tail_mask
    out = bytearray(hdr)
    for row in table:
        out += bytes(row)
    for trk, tick in order:
        tr = tracks[trk]
        f = min(tr.frame_of_tick(tick), tr.frames)
        for v in range(3):
            o = rec_off[(where[(trk, v)], seam_of[(trk, v)][f])]
            out += bytes([o & 0xFF, o >> 8])
        c = ctrl_off + ctrl_at[(trk, tick)]
        out += bytes([c & 0xFF, c >> 8])
    for k, b, tk in keys:
        i = index[(k, tick_of(b, tk))]
        out += bytes([k, b, tk & 0xFF, tk >> 8, i])
    out += ctrl
    out += body
    assert len(out) == off
    return bytes(out), {"tracks": len(track_nos), "labels": len(order), "keys": len(keys),
                        "control": len(ctrl), "voices": len(body), "calls": calls,
                        "instruments": len(table), "part_hooks_ignored": part_hooks,
                        "bytes": len(out)}


# --------------------------------------------------------------------------
# The player spec
# --------------------------------------------------------------------------

class _Slot:
    def __init__(self, sid, data):
        self.sid, self.data = sid, data
        self.tail = data[10]
        self.table = [tuple(data[HEADER + 5 * i: HEADER + 5 * i + 5]) for i in range(data[3])]
        self.lbl = data[6] | data[7] << 8
        self.key = data[8] | data[9] << 8
        self.hooks = [0, 0]
        self.speed, self.acc, self.beat = SPEED_NORMAL, 0, 0
        self.ctrl = 0
        self.cwait = 0
        self.v = [dict(ptr=0, ret=None, left=0, wait=1, inst=None, wf=0, chord=[], done=False)
                  for _ in range(3)]

    def enter(self, label):
        o = self.lbl + LABEL_BYTES * label
        d = self.data
        for i, s in enumerate(self.v):
            s.update(ptr=d[o + 2 * i] | d[o + 2 * i + 1] << 8, ret=None, left=0, wait=1,
                     inst=None, chord=[], done=False)
        self.ctrl = d[o + 6] | d[o + 7] << 8
        self.cwait = 0

    def find_key(self, track, beat, tick):
        d = self.data
        for i in range(d[5]):
            p = self.key + KEY_BYTES * i
            if d[p] == track and d[p + 1] == beat and (d[p + 2] | d[p + 3] << 8) == tick:
                return d[p + 4]
        return None


class Driver:
    """Two song slots, the iMUSE command queue, and voice ownership.  frame() returns
    the frame's SID writes as [(reg, value)]."""

    def __init__(self, songs):
        self.songs = songs                  # sound id -> Format C bytes
        self.slots = [None, None]
        self.owner = [None, None, None]     # the slot index writing each voice
        self.ctrl_reg = [0, 0, 0]           # shadow of each voice's control register
        self.sr_reg = [0, 0, 0]             # and of its sustain/release register
        self.flo, self.fhi = build_freq_tables()
        self.queue = collections.deque()    # ("t", sound, marker) | ("c", args)
        self.adding = None                  # (sound, marker) still being filled
        self.frame_no = 0
        self.log = []                       # (frame, sound, kind, info)
        self.out = []
        self.volume_set = False
        self.serial = 0
        self.peak_queue = 0
        self.triggers = 0                   # iMUSE's trigger count: query_queue's answer
        self.misses = []

    # -- commands, the arguments of soundKludge
    def command(self, *args):
        a = list(args)
        if not a or a[0] == -1:
            return 0
        c = a[0]
        if c == 8:
            return self.start(a[1])
        if c == 9:
            return self.stop(a[1])
        if c == 11:
            return self.stop_all()
        if c == 13:
            return 1 if self.find(a[1]) is not None else 0
        if c == 256:
            return self.get_param(a[1], a[2])
        if c == 262:
            return self.set_speed(a[1], a[2])
        if c in (263, 264):                 # a scan lands where a jump does
            return self.jump(a[1], a[2], a[3], a[4])
        if c == 268:
            return self.set_hook(a[1], a[2], a[3])
        if c == 269:
            return self.fade(a[1], a[2], a[3])
        if c == 270:
            self.queue.append(("t", a[1], a[2]))
            self.adding = (a[1], a[2])
            self.triggers += 1
            self.peak_queue = max(self.peak_queue, len(self.queue))
            return 0
        if c == 271:
            if a[1] == -1:
                self.adding = None
                return 0
            self.queue.append(("c", a[1:]))
            self.peak_queue = max(self.peak_queue, len(self.queue))
            return 0
        if c == 272:
            self._clear_queue()
            return 0
        if c == 279:
            return self.triggers
        return 0                            # part toggles, volumes and loops: ignored

    def _clear_queue(self):
        self.queue.clear()
        self.adding = None
        self.triggers = 0

    def stop_all(self):
        for i in (0, 1):
            if self.slots[i] is not None:
                self._free(i)
        self._clear_queue()
        return 0

    def get_param(self, sid, param):
        """Beat and jump hook; -1 for the beat of a song not playing, which the scripts
        that wait on a beat take as "go on"."""
        i = self.find(sid)
        if param == PARAM_BEAT:
            return -1 if i is None else self.slots[i].beat
        if param == PARAM_HOOK and i is not None:
            return self.slots[i].hooks[0]
        return 0

    def set_speed(self, sid, speed):
        """128 is normal, 0 holds the song where it is."""
        i = self.find(sid)
        if i is not None:
            self.slots[i].speed = speed & 0xFF
        return 0

    def find(self, sid):
        for i, s in enumerate(self.slots):
            if s is not None and s.sid == sid:
                return i
        return None

    def start(self, sid):
        if sid not in self.songs:
            return -1
        if self.find(sid) is not None:
            return 0
        if None in self.slots:
            i = self.slots.index(None)
        else:
            # Both busy: the one with the fewest voices goes.
            i = min((0, 1), key=lambda k: self.owner.count(k))
            self._free(i)
        s = _Slot(sid, self.songs[sid])
        self.serial += 1
        s.serial = self.serial
        s.enter(0)
        self.slots[i] = s
        if not self.volume_set:
            self.out.append((formatb.REG_VOLUME, 0x0F))
            self.volume_set = True
        self.log.append((self.frame_no, sid, "started", None))
        return 0

    def _free(self, i):
        for v in range(3):
            if self.owner[v] == i:
                self._gate_off(v)
                self.owner[v] = None
        s = self.slots[i]
        self.slots[i] = None
        self.log.append((self.frame_no, s.sid, "stopped", None))

    def stop(self, sid):
        i = self.find(sid)
        if i is not None:
            self._free(i)
        return 0

    def fade(self, sid, target, time):
        """A fade to nothing: the song lets go now, at a release as long as the fade,
        and the slot is free for what comes next.  The SID has no per-voice volume, so a
        fade to any other level is ignored and the song plays on as it was."""
        i = self.find(sid)
        if i is None or target != 0:
            return 0
        nibble = fade_nibble(time)
        for v in range(3):
            if self.owner[v] == i:
                self._w(formatb.VOICE_BASE[v] + 6, (self.sr_reg[v] & 0xF0) | nibble)
        self._free(i)
        return 0

    def jump(self, sid, track, beat, tick):
        i = self.find(sid)
        if i is None:
            return -1
        s = self.slots[i]
        label = s.find_key(track, beat, tick)
        if label is None:
            self.misses.append((sid, track, beat, tick))
            return -1
        self._go(i, label)
        self.log.append((self.frame_no, sid, "jump", (track, beat, tick)))
        return 0

    def set_hook(self, sid, cls, value):
        i = self.find(sid)
        if i is None:
            return -1
        if cls == 0:                         # part hooks: ignored for the spike
            s = self.slots[i]
            if value != s.hooks[0]:          # HookDatas::set
                s.hooks = [value, s.hooks[0]]
        return 0

    def _go(self, i, label):
        for v in range(3):
            if self.owner[v] == i:
                self._gate_off(v)            # a jump cuts what is sounding
        self.slots[i].enter(label)

    # -- SID
    def _w(self, reg, val):
        self.out.append((reg, val))
        for v in range(3):
            if reg == formatb.VOICE_BASE[v] + 4:
                self.ctrl_reg[v] = val
            elif reg == formatb.VOICE_BASE[v] + 6:
                self.sr_reg[v] = val

    def _gate_off(self, v):
        if self.ctrl_reg[v] & 1:
            self._w(formatb.VOICE_BASE[v] + 4, self.ctrl_reg[v] & 0xFE)

    def _claim(self, i, v):
        """May slot i play a note on voice v?  It takes the voice if the holder lets go."""
        if self.owner[v] == i:
            return True
        h = self.owner[v]
        if h is not None and self.slots[h] is not None:
            if self.slots[h].serial > self.slots[i].serial:
                return False                 # a voice only passes from old to new
            if self.slots[h].tail >> v & 1:
                return False                 # tail: the old song keeps it till it stops
        self._gate_off(v)
        self.owner[v] = i
        return True

    # -- markers
    def _marker(self, sid, mid):
        self.log.append((self.frame_no, sid, "marker", mid))
        q = self.queue
        if not q or self.adding == (sid, mid):
            return
        if q[0] != ("t", sid, mid):
            return
        q.popleft()
        self.triggers -= 1
        self.log.append((self.frame_no, sid, "trigger_fired", mid))
        while q and q[0][0] == "c":
            self.command(*q.popleft()[1])

    # -- one frame
    def _control(self, i):
        s = self.slots[i]
        d = s.data
        if s.cwait:
            s.cwait -= 1
            if s.cwait:
                return True
        for _guard in range(4096):
            if self.slots[i] is not s:
                return False
            b = d[s.ctrl]
            if b & 0x80:
                s.cwait = b - C_WAIT
                s.ctrl += 1
                return True
            if b == C_END:
                self._free(i)
                return False
            if b == C_MARKER:
                mid = d[s.ctrl + 1]
                s.ctrl += 2
                self._marker(s.sid, mid)
            elif b == C_HOOK:
                hid, label = d[s.ctrl + 1], d[s.ctrl + 2]
                s.ctrl += 3
                if s.hooks[0] == hid:
                    if hid < 0x80:
                        s.hooks = [s.hooks[1], 0]
                    self.log.append((self.frame_no, s.sid, "jump", ("hook", hid)))
                    self._go(i, label)
            elif b == C_GOTO:
                label = d[s.ctrl + 1]
                self._go(i, label)
            elif b == C_BEAT:
                s.beat = d[s.ctrl + 1]
                s.ctrl += 2
            else:
                raise FormatCError(f"bad control byte ${b:02X}")
        raise FormatCError("control stream never waits")

    def _voice(self, i, v):
        s = self.slots[i]
        st = s.v[v]
        d = s.data
        base = formatb.VOICE_BASE[v]
        if st["done"]:
            return

        def fetch():
            if st["ret"] is not None and st["left"] == 0:
                st["ptr"], st["ret"] = st["ret"], None
            b = d[st["ptr"]]
            st["ptr"] += 1
            if st["ret"] is not None:
                st["left"] -= 1
            return b

        def mine():
            return self.owner[v] == i
        st["wait"] -= 1
        noted = False
        while st["wait"] <= 0:
            b = fetch()
            if b <= formatb.NOTE_MAX or b in (formatb.OP_ARP2, formatb.OP_ARP3):
                arp = []
                if b == formatb.OP_ARP2:
                    arp = [fetch()]
                elif b == formatb.OP_ARP3:
                    arp = [fetch(), fetch()]
                if arp:
                    b = fetch()
                if st["inst"] is None:
                    raise FormatCError("NOTE before INST")
                wf, ad, sr, pwl, pwh = s.table[st["inst"]]
                st["wf"] = wf
                st["chord"] = [b, *arp] if arp else []
                noted = True
                if self._claim(i, v):
                    for r, val in ((0, self.flo[b]), (1, self.fhi[b]), (2, pwl), (3, pwh),
                                   (5, ad), (6, sr), (4, wf | 1)):
                        self._w(base + r, val)
            elif b <= formatb.OFF_BASE + formatb.OFF_WAIT_MAX:
                if mine():
                    self._w(base + 4, st["wf"])
                if b > formatb.OFF_BASE:
                    st["wait"] = b - formatb.OFF_BASE
                    break
            elif b <= formatb.WAIT_BASE + formatb.WAIT_SHORT_MAX:
                st["wait"] = b - formatb.WAIT_BASE
                break
            elif b <= formatb.INST_BASE + formatb.INST_SHORT_MAX:
                st["inst"] = b - formatb.INST_BASE
            elif b == formatb.OP_INST:
                st["inst"] = fetch()
            elif b == formatb.OP_LWAIT:
                st["wait"] = fetch()
                break
            elif b == formatb.OP_CALL:
                lo, hi, ln = fetch(), fetch(), fetch()
                st["ret"], st["ptr"], st["left"] = st["ptr"], lo | hi << 8, ln
            elif b == formatb.OP_END:
                st["done"] = True
                return
            else:
                raise FormatCError(f"bad voice byte ${b:02X}")
        if not noted and st["chord"]:
            c = st["chord"]
            c.append(c.pop(0))
            if mine():
                self._w(base, self.flo[c[0]])
                self._w(base + 1, self.fhi[c[0]])

    def frame(self):
        for i in (0, 1):
            s = self.slots[i]
            if s is None:
                continue
            # A frame of song per 128 of speed: 0 holds it, more than 128 can run two.
            s.acc += s.speed
            steps, s.acc = s.acc >> 7, s.acc & 0x7F
            for _ in range(steps):
                if not self._control(i):
                    break
                for v in range(3):
                    self._voice(i, v)
        self.frame_no += 1
        out, self.out = self.out, []
        return out


def script_jumps(recipes, sid):
    """(track, beat, tick) every script recipe can jump `sid` to, dice expanded."""
    out = set()
    for r in recipes:
        for b, rg in zip(r["batches"], r["ranges"]):
            for ci, c in enumerate(b):
                c = list(c)
                off = 1 if c and c[0] == 271 else 0
                if len(c) < off + 5 or c[off] not in (263, 264) or c[off + 1] != sid:
                    continue
                if c[off] == 264 and None in (c[off + 2], c[off + 3], c[off + 4]):
                    continue                 # the converter drops a scan it cannot resolve
                ranges = rg.get(ci, rg.get(str(ci), {}))
                span = ranges.get(off + 2, ranges.get(str(off + 2)))
                tracks = range(span[0], span[1] + 1) if span else [c[off + 2]]
                for k in tracks:
                    if None in (k, c[off + 3], c[off + 4]):
                        raise FormatCError(f"unresolved jump {c} in {r['script']}")
                    out.add((k, c[off + 3], c[off + 4]))
    return sorted(out)


_CENSUS_JUMP = re.compile(r"(?:jump|scan)\(song (\d+), track (\d+), beat (\d+), tick (\d+)\)")


def census_jumps(census_data, sid):
    """(track, beat, tick) every script names for `sid`, whichever script: the door
    recipes behind script_jumps() only hold doors.  Variable targets have no literal to
    find; those on doors come through the recipes' dice."""
    out = set()
    for lst in census_data["songs"].get(str(sid), {}).values():
        for r in lst:
            for m in _CENSUS_JUMP.finditer(r["text"]):
                if int(m.group(1)) == sid:
                    out.add((int(m.group(2)), int(m.group(3)), int(m.group(4))))
    return sorted(out)


def encode_command(args):
    """soundKludge arguments -> the 6502 player's fc_cmd bytes, or None if it has no
    such command.  Sound ids and small operands are bytes; only a tick needs two."""
    a = list(args)
    c = a[0]
    if c == 8 or c == 9:
        return [c, a[1]]
    if c == 11:
        return [11]
    if c == 262:
        return [6, a[1], a[2] & 0xFF]
    if c in (263, 264):
        return [7, a[1], a[2], a[3], a[4] & 0xFF, a[4] >> 8]
    if c == 268:
        return [12, a[1], a[2], a[3]]
    if c == 269:
        return [13, a[1], fade_nibble(a[3])] if a[2] == 0 else None
    if c == 270:
        return [14, a[1], a[2]]
    if c == 271:
        if a[1] == -1:
            return [17]
        inner = encode_command(a[1:])
        return None if inner is None else [15] + inner
    if c == 272:
        return [16]
    return None


def compile_all(lab, sids, tail=None, beats=None):
    """{sound id: Format C bytes} for a switch_lab.Lab."""
    from imuse_player import census
    from imuse_player.transitions import Transitions
    data = census.load()
    recipes = Transitions(lab.game, data).recipes
    return {sid: compile_song(lab.tracks, sid, lab.entry(sid),
                              sorted(set(script_jumps(recipes, sid)) | set(census_jumps(data, sid))),
                              lab.load, (tail or {}).get(sid, ()), beats=sid in (beats or ()))[0]
            for sid in sids}


def run_door(lab, songs, frm, to, door, seed=1, after=20.0):
    """Play `frm`, run the door's real scripts at `door` seconds, go on.
    -> (Driver, frames)."""
    import random
    from switch_lab import run_door_steps
    random.seed(seed)
    d = Driver(songs)
    d.start(frm)
    frames = []
    for _ in range(int(door * 50)):
        frames.append(d.frame())

    def execute(batch):
        return [d.command(*[0 if v is None else v for v in c]) for c in batch]
    run_door_steps(lab, frm, to, execute, lambda sid: 1 if d.find(sid) is not None else 0)
    for _ in range(int(after * 50)):
        frames.append(d.frame())
    return d, frames
