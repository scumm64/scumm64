#!/usr/bin/env python3
"""Switch lab: hear a song-to-song
transition on three SID voices before any 6502 work.

schedule()  runs the real door script on the host iMUSE: when the old song jumps
            to its ending, when the new song starts, which ending the dice chose.
mix()       merges the per-frame SID writes of both songs (formatb.render_timeline,
            the spec the 6502 core is tested against) under an overlap policy.
render()    plays the merged writes through a register-dump PSID and sidplayfp.
reference() renders the same command batches on the AdLib original.

Policies, for the overlap of the old ending and the new song:
  cut         the new song's start silences the old one, which releases
  steal       the old song keeps each voice until the new song's first note on it
  tail        like steal, but the voices in `tail` stay with the old song until
              its last note
  sequential  the new song waits for the old song's last note

fade_mix() is the same merge for a door whose script fades the old song out.  The SID
has no volume per voice, so a fade is one of (FADE_METHODS):
  master   $D418: every voice together, so it must end before the new song's first note;
           where it would not, it is cut short at that note
  wait     master, the new song held back until the whole fade is over
  short    master, the fade squeezed to SHORT_FADE and the new song held back only for that
  sustain  each voice's sustain level steps down; notes tie on so no attack peak returns
  release  the voices are let go on a long release: the song stops, its chord dies away
  filter   the old song's voices alone go through a closing low-pass filter

    python3 tools/curation/switch_lab.py --from 111 --to 101 --door 12 --policy steal -o out.wav
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import random
import struct
import sys
import tempfile
import wave
from pathlib import Path

_TOOLS = TOOLS
sys.path.insert(0, str(_TOOLS))

import numpy as np                                        # noqa: E402

import adlib_music_render as amr                          # noqa: E402

import formatb                                            # noqa: E402
import imuse_ir                                           # noqa: E402
import music_curation as mc                               # noqa: E402
from game_paths import GamePaths                          # noqa: E402
from sid_release import release_nibble                    # noqa: E402
from imuse_player import census                           # noqa: E402
from imuse_player.adlib_driver import OPL_CALLBACK_HZ     # noqa: E402
from imuse_player import imuse as imuse_mod               # noqa: E402
from imuse_player.imuse import Renderer                   # noqa: E402
from imuse_player.render import song_loader               # noqa: E402
from imuse_player.resources import Game                   # noqa: E402
from imuse_player.runner import run as run_script         # noqa: E402
from imuse_player.transitions import Transitions          # noqa: E402

FRAME_HZ = 50
TICKS_PER_BEAT = 480
POLICIES = ("cut", "steal", "tail", "sequential")
VOICE_NAMES = ("V1", "V2", "V3")
#: Room each Woodtick song plays in; SC_096(from room, to room) moves between them.
SONG_ROOM = {101: 7, 104: 8, 103: 9, 152: 12, 110: 14, 111: 15}
VAR_NEW_ROOM = "global:72"
SONG_MAP = 107
SILENCE = 0
#: Doors that are not SC_096(from room, to room): what the game runs, in order.
#: (script, arguments, state).  Going to the map only arms the relay, and ENCD@2 finds
#: song 107 waiting in the queue, so it leaves the queue alone.  Coming back, the song
#: restarts at once and EXCD@2 fades the map's.
DOORS = {
    (101, SONG_MAP): [("SC_096", [-1, 2], None), ("ENCD@2", [], None)],
    (SONG_MAP, 101): [("OBJ_17 (Woodtick)/verb 11@2", [], None), ("SC_096", [2, 7], None),
                      ("EXCD@2", [], {VAR_NEW_ROOM: 7})],
    (SONG_MAP, SILENCE): [("EXCD@2", [], {VAR_NEW_ROOM: 5})],
    # The hardest fades: the new song starts in the fade's own batch, its first note
    # within 0.2 s.  The scripts around them are scenes, so only that batch is sent.
    (152, 182): [[[269, 152, 0, 60], [8, 182]]],        # LS_201@13, Largo's room
    (121, 112): [[[269, 121, 0, 180], [8, 112]]],       # LS_212@60
    (211, 222): [[[269, 211, 0, 270], [8, 222]]],       # SC_160
}
FADE_METHODS = ("master", "wait", "short", "sustain", "release", "filter")
SHORT_FADE = 25                 # frames
#: Below this level a note with no sustain is dropped: its attack peak ignores the fade.
PLUCK_FLOOR = 8
FADE_DECAY = 6                  # fast enough that the envelope keeps up with the steps
FILTER_FLOOR = 2                # cutoff at the end of a filter fade
REG_CUTOFF_HI, REG_ROUTING, REG_MODE_VOL = 0x16, 0x17, 0x18
LOW_PASS = 0x10
#: Frames to bring $D418 back to 15 over.  One write is a loud click, on the 8580 too: the
#: output has a DC level the volume scales.  The voices are already silent by then.
MASTER_RESTORE = 12


class _NullChip:
    def write(self, reg, val):
        pass

    def generate(self, n):
        return np.zeros((n, 2), dtype="int16")


class Lab:
    """Everything that only needs loading once per process."""

    def __init__(self, game="mi2-dos"):
        self.gp = GamePaths(game)
        self.game = Game()
        self.load = song_loader(self.game)
        self.tracks = {t["id"]: t for t in mc.list_tracks(self.gp.base, every=True)}
        self.scripts = Transitions(self.game, census.load())
        self.script = self.scripts.program("SC_096")
        self._k = {}

    def entry(self, sid):
        cur = mc.load_curation(self.gp.base)["tracks"].get(str(sid))
        if cur:
            return mc.normalize(cur)
        return mc.default_entry(mc.song_ir(self.tracks[sid]), None)

    def note_keys(self, sid, trk):
        """(tick, channel, note) of a note in SMF track `trk` -> its k, the identity
        `removed` uses: played notes per channel, in linear_path order."""
        if (sid, trk) not in self._k:
            song = self.load(sid)
            counts, keys = {}, {}
            for e, _t in imuse_ir.linear_path(song.tracks[trk], trk)["played"]:
                if e.kind == "note_on":
                    k = counts.get(e.chan, 0)
                    counts[e.chan] = k + 1
                    keys.setdefault((e.tick, e.chan, e.data["note"]), k)
            self._k[(sid, trk)] = keys
        return self._k[(sid, trk)]


class _Capture:
    """Records what each player really plays: note events with the SMF track they
    came from, and jumps, which cut sounding notes (plan section 6)."""

    def __init__(self, im):
        self.im, self.notes = im, []
        self._send = imuse_mod.Parser.process_event
        self._jump = imuse_mod.Player.jump
        cap = self

        def process_event(parser, e, fire=True):
            if fire and e.kind in ("note_on", "note_off"):
                pl = parser.drv
                cap.notes.append((cap.im.ticks, pl.id, pl.track_index, e))
            return cap._send(parser, e, fire)

        def jump(player, track, beat, tick):
            src = player.parser.play_tick if player.parser else 0
            cap.notes.append((cap.im.ticks, player.id, None,
                              (src, (beat - 1) * TICKS_PER_BEAT + tick)))
            return cap._jump(player, track, beat, tick)
        imuse_mod.Parser.process_event = process_event
        imuse_mod.Player.jump = jump

    def close(self):
        imuse_mod.Parser.process_event = self._send
        imuse_mod.Player.jump = self._jump


def run_door_steps(lab, frm, to, execute, is_running):
    """What the game runs at this door.  -> the batches of commands it sent."""
    steps = DOORS.get((frm, to)) or [("SC_096", [SONG_ROOM[frm], SONG_ROOM[to]], None)]
    batches = []
    for step in steps:
        if isinstance(step, list):
            execute(step)
            batches.append(step)
            continue
        key, args, state = step
        res = run_script(lab.scripts.program(key), args, state=state, execute=execute,
                         is_running=is_running)
        batches += [b["commands"] for b in res["batches"]]
    return batches


def schedule(lab, frm, to, door, load_s=0.0, seed=1, after=24.0, chip=None):
    """Play `frm` from its start, run SC_096 `load_s` after `door` seconds (the door
    itself, with the change held through the room load), and go on for `after`
    seconds.  -> times in seconds from the start of `frm`, the notes each song played
    and, with a chip, the samples."""
    random.seed(seed)
    r = Renderer(lab.load, chip=chip if chip is not None else _NullChip())
    im = r.imuse
    cap = _Capture(im)
    pcm = []
    try:
        im.start_sound(frm)
        armed = door + load_s

        def advance(n):
            for _ in range(n):
                out = r.step()
                if chip is not None:
                    pcm.append(out)
        advance(int(armed * OPL_CALLBACK_HZ))
        n0 = len(im.event_log)

        def execute(batch):
            for c in batch:
                im.sound_kludge(*[0 if v is None else v for v in c])
            return im.sound_kludge(-1) or []
        batches = run_door_steps(lab, frm, to, execute, im.sound_status)
        advance(int(after * OPL_CALLBACK_HZ))
    finally:
        cap.close()

    def first(sound, kind):
        return next((e[0] / OPL_CALLBACK_HZ for e in im.event_log[n0:]
                     if e[1] == sound and e[2] == kind), None)
    # The ending: from a direct jump command at marker 0, or a hook armed at it.
    ending, turn = None, None
    for e in im.event_log[n0:]:
        if e[1] != frm:
            continue
        args = e[3].get("args") or []
        if e[2] == "jump":
            ending, turn = e[3]["track"], e[0] / OPL_CALLBACK_HZ
            break
        if e[2] == "command" and args[:1] == [263]:
            ending, turn = args[2], e[0] / OPL_CALLBACK_HZ
            break
    # The script's fade of the old song, if it has one: (start, seconds).
    fade = next(((e[0] / OPL_CALLBACK_HZ, e[3]["args"][3] / 60.0) for e in im.event_log[n0:]
                 if e[2] == "command" and e[3].get("args", [0])[:3] == [269, frm, 0]), None)
    out = {"from": frm, "to": to, "door": door, "armed": armed, "ending": ending, "fade": fade,
           "turn": turn, "to_start": first(to, "started"), "from_stop": first(frm, "stopped"),
           "batches": batches,
           "notes": cap.notes,
           "length": armed + after}
    if chip is not None:
        out["pcm"] = np.concatenate(pcm)
    return out


def played_ir(lab, sid, sched):
    """A one-track IR of the notes `sid` really played, on the shared clock, and the
    song's entry with its removed notes already taken out."""
    t = lab.tracks[sid]
    main = mc.load_ir(t, 0)
    entry = lab.entry(sid)
    spu = mc.sec_per_unit(main)
    song = lab.load(sid)
    transpose, ptr = {}, imuse_ir._s8(song.mdhd.get("transpose", 0) or 0)
    for e in song.tracks[0]:
        if e.kind == "part_alloc":
            transpose.setdefault(e.chan, imuse_ir._part_transpose(e, ptr))
    ev, opened, removed_on, gone = [], {}, set(), {}
    # A note's time is the song's own tick, carried through each jump, so a chord
    # stays on one tick and every note lands in the frame the curator's IR gives it.
    start = 0.0 if sid == sched["from"] else sched["to_start"]
    offset = int(round(start / spu))

    def close_all(tu):
        for (ch, note), n in sorted(opened.items()):
            if n:
                ev.append((tu, 0, "note_off", ch, note, 0))
        opened.clear()

    for _ticks, who, trk, e in sched["notes"]:
        if who != sid:
            continue
        if trk is None:
            src, target = e
            close_all(src + offset)
            offset += src - target
            continue
        tu = e.tick + offset
        note = e.data["note"] + transpose.get(e.chan, 0)
        if e.kind == "note_on":
            k = lab.note_keys(sid, trk).get((e.tick, e.chan, e.data["note"]))
            if trk not in gone:
                gone[trk] = mc.removed_notes(entry, trk)
            if k is not None and (e.chan, k) in gone[trk]:
                removed_on.add((e.chan, note))
                continue
            opened[(e.chan, note)] = opened.get((e.chan, note), 0) + 1
            ev.append((tu, 1, "note_on", e.chan, note, e.data["vel"]))
        else:
            if (e.chan, note) in removed_on:
                removed_on.discard((e.chan, note))
                continue
            if opened.get((e.chan, note)):
                opened[(e.chan, note)] -= 1
                ev.append((tu, 0, "note_off", e.chan, note, 0))
    # A song that stops, or the end of the listening window, cuts what is left.
    stop = sched["from_stop"] if sid == sched["from"] else None
    close_all(int(round((stop if stop is not None else sched["length"]) / spu)))
    ev.sort(key=lambda x: (x[0], x[1]))

    events, last = [], 0
    for tu, _o, kind, ch, note, vel in ev:
        row = {"t": tu, "delta": tu - last, "type": kind, "channel": ch, "note": note}
        if kind == "note_on":
            row["vel"] = vel
        events.append(row)
        last = tu
    ir = dict(main, events=events, track=0,
              header=dict(main["header"], looping=False, loop_t=None),
              stats={"duration_ticks": int(sched["length"] / spu),
                     "note_on": sum(e["type"] == "note_on" for e in events),
                     "note_off": sum(e["type"] == "note_off" for e in events)})
    return ir, dict(entry, removed={})


def song_frames(lab, sid, sched):
    """Per-frame SID writes of `sid`, frame 0 being the start of the FROM song, as
    the Format B spec renders them, plus how its notes fared."""
    ir, entry = played_ir(lab, sid, sched)
    tl = mc.timeline(ir, entry, lab.tracks[sid]["ir"])
    # Patches come from the whole song, as on the cart: the curator derives them
    # from the notes it sees, and a captured window is only part of the song.
    whole = mc.timeline(mc.load_ir(lab.tracks[sid], 0), entry, lab.tracks[sid]["ir"])
    for v, va in tl["voice_assignments"].items():
        va["patches"].update(whole["voice_assignments"][v]["patches"])
    frames = int(sched["length"] * FRAME_HZ)
    side = {"frames": frames, "loop_frame": None, "timer_rate": 0, "steal_voice": 2}
    _ev, notes = mc.simulate(ir, entry)
    return formatb.render_timeline(tl, ir, side), mc.summarize(notes)


def _note_on(writes, v):
    return any(r == formatb.VOICE_BASE[v] + 4 and val & 1 for r, val in writes)


def _last_write(frames):
    for f in range(len(frames) - 1, -1, -1):
        if any(frames[f][v] for v in range(3)):
            return f
    return 0


def mix(a, b, bf, policy, tail=(), stall=None):
    """Merge two songs' frames.  bf: frame the new song starts.  tail: voice indexes
    the old song keeps.  stall: (frame, count), music frozen for a room load.
    -> (frames of [(reg, val)], report).  A voice changes hands only on a note-on of
    the new song, which writes all seven of the voice's registers, so a player needs
    no shadow of the muted song; the gate falls first so the envelope restarts."""
    n = len(a)
    ae = _last_write(a)
    shift = 0
    if policy == "sequential":
        shift = max(0, ae + 1 - bf)
        bf += shift
    owner = ["a", "a", "a"]
    locked_until = [ae if v in tail else -1 for v in range(3)]
    ctrl = [0, 0, 0]
    out = []
    lost = {"old_notes": 0, "new_notes": 0}
    handover = [None, None, None]

    def put(fo, reg, val):
        fo.append((reg, val))
        for v in range(3):
            if reg == formatb.VOICE_BASE[v] + 4:
                ctrl[v] = val

    for f in range(n):
        fo = []
        for r, val in a[f]["g"]:
            fo.append((r, val))
        for v in range(3):
            base = formatb.VOICE_BASE[v]
            nw = b[f - shift][v] if 0 <= f - shift < n else []
            if policy == "cut" and f == bf and owner[v] == "a":
                owner[v] = "stopped"
                if ctrl[v] & 1:
                    put(fo, base + 4, ctrl[v] & 0xFE)
            if f >= bf and owner[v] != "b" and _note_on(nw, v):
                if f > locked_until[v]:
                    if ctrl[v] & 1:
                        put(fo, base + 4, ctrl[v] & 0xFE)
                    owner[v] = "b"
                    handover[v] = f
                else:
                    lost["new_notes"] += 1
            if owner[v] == "a":
                for r, val in a[f][v]:
                    put(fo, r, val)
            else:
                if _note_on(a[f][v], v) and f <= ae:
                    lost["old_notes"] += 1
                if owner[v] == "b":
                    for r, val in nw:
                        put(fo, r, val)
        out.append(fo)
    if stall:
        at, count = stall
        out[at:at] = [[] for _ in range(count)]
    report = {"bf": bf, "ae": ae, "shift": shift, "handover": handover, **lost}
    return out, report


def fade_mix(a, b, bf, at, length, method):
    """Merge as steal does while frames `at`.. fade the old song out over `length` frames.
    b may be None: nothing follows.  -> (frames of [(reg, val)], report)."""
    if method not in ("master", "sustain", "release", "filter"):
        raise ValueError(f"fade method {method!r}")
    n, end = len(a), at + length
    first = None if b is None else _first_note(b, bf)
    if method == "master":
        # The volume comes back before the new song, so the old one must be gone by then.
        end = max(at, min(end, first - MASTER_RESTORE)) if first is not None else end
    release = release_nibble(length / FRAME_HZ)
    owner = ["a", "a", "a"]
    ctrl, ad, sr = [0, 0, 0], [0, 0, 0], [0, 0, 0]
    out, handover, notes_cut = [], [None, None, None], 0
    last_level, cutoff, routing, floor = 15, None, 0, 15

    def track(v, reg, val):
        off = reg - formatb.VOICE_BASE[v]
        if off == 4:
            ctrl[v] = val
        elif off == 5:
            ad[v] = val
        elif off == 6:
            sr[v] = val

    for f in range(n):
        fo = list(a[f]["g"])
        # Squared, to follow the original's fall in dB; the SID's levels are linear.
        # It runs to the script's end of the fade, whatever cuts it short.
        left = max(0.0, (at + length - f) / length)
        level = 15 if f < at else round(15 * left * left)

        def put(v, reg, val):
            fo.append((reg, val))
            track(v, reg, val)

        for v in range(3):
            base = formatb.VOICE_BASE[v]
            nw = b[f][v] if b is not None and f >= bf else []
            if owner[v] != "b" and _note_on(nw, v):
                if ctrl[v] & 1:
                    put(v, base + 4, ctrl[v] & 0xFE)
                owner[v], handover[v] = "b", f
            if owner[v] == "b":
                for r, val in nw:
                    put(v, r, val)
                continue
            if owner[v] == "gone":
                notes_cut += _note_on(a[f][v], v)
                continue
            w = a[f][v]
            if f < at:
                for r, val in w:
                    put(v, r, val)
            elif f >= end:
                # The fade is over: nothing of the old song may ring on.
                put(v, base + 6, sr[v] & 0xF0)      # release 0
                if ctrl[v] & 1:
                    put(v, base + 4, ctrl[v] & 0xFE)
                owner[v] = "gone"
            elif method == "release":
                put(v, base + 6, (sr[v] & 0xF0) | release)
                if ctrl[v] & 1:
                    put(v, base + 4, ctrl[v] & 0xFE)
                owner[v] = "gone"
                notes_cut += _note_on(w, v)
            elif method == "sustain":
                notes_cut += _fade_sustain(w, v, level, put, ctrl, ad, sr)
                if level != last_level or f == at:
                    if ctrl[v] & 1 and sr[v] >> 4 > level:
                        put(v, base + 5, (ad[v] & 0xF0) | min(ad[v] & 0x0F, FADE_DECAY))
                        put(v, base + 6, (level << 4) | (sr[v] & 0x0F))
            else:
                for r, val in w:
                    put(v, r, val)
        last_level = level

        if method == "master":
            if at <= f < end:
                fo.append((REG_MODE_VOL, level))
                floor = level
            elif end <= f <= end + MASTER_RESTORE:
                fo.append((REG_MODE_VOL, floor + (15 - floor) * (f - end) // MASTER_RESTORE))
        elif method == "filter" and at <= f <= end:
            mask = sum(1 << v for v in range(3) if owner[v] == "a") if f < end else 0
            if f == at:
                fo.append((REG_MODE_VOL, LOW_PASS | 15))
            if f == end:
                fo.append((REG_MODE_VOL, 15))
            if mask != routing:
                fo.append((REG_ROUTING, mask))
                routing = mask
            c = int(255 * (FILTER_FLOOR / 255) ** ((f - at) / length))
            if c != cutoff and f < end:
                fo.append((REG_CUTOFF_HI, c))
                cutoff = c
        out.append(fo)
    return out, {"handover": handover, "old_notes_lost": notes_cut, "end": end, "first": first}


def _fade_sustain(writes, v, level, put, ctrl, ad, sr):
    """The old song's writes on a voice under a sustain fade.  -> notes dropped."""
    base = formatb.VOICE_BASE[v]
    if _note_on(writes, v):
        vals = dict(writes)
        held = vals[base + 6] >> 4
        if not held and level < PLUCK_FLOOR:
            return 1
        retrigger = not (held and ctrl[v] & 1)
        for r, val in writes:
            if r == base + 4 and retrigger is False:
                val |= 1                     # same gate: no edge, so no attack
            if r == base + 5:
                val = (val & 0xF0) | min(val & 0x0F, FADE_DECAY)
            if r == base + 6:
                val = (min(val >> 4, level) << 4) | (val & 0x0F)
            put(v, r, val)
        return 0
    for r, val in writes:
        if r == base + 4 and not val & 1 and sr[v] >> 4:
            continue                         # tied on to the next note
        put(v, r, val)
    return 0


# --- register-dump PSID ---------------------------------------------------------

LOAD = 0x1000
_PLAYER_LEN = 0x40


def _player(data_addr):
    lo, hi = data_addr & 0xFF, data_addr >> 8
    code = bytes([
        0x4C, 0x06, 0x10,              # $1000 jmp init
        0x4C, 0x0F, 0x10,              # $1003 jmp play
        0xA9, lo, 0x85, 0xFB,          # init: ptr = data
        0xA9, hi, 0x85, 0xFC,
        0x60,
        0xA0, 0x00,                    # play: ldy #0
        0xB1, 0xFB,                    #   lda (ptr),y  count
        0xC9, 0xFF, 0xF0, 0x1D,        #   cmp #$ff / beq done
        0x85, 0xFD,                    #   sta cnt
        0xAA,                          #   tax  (sta leaves Z alone)
        0xF0, 0x0E,                    #   beq next
        0xC8, 0xB1, 0xFB, 0xAA,        # lp: iny, lda (ptr),y, tax
        0xC8, 0xB1, 0xFB,              #   iny, lda (ptr),y
        0x9D, 0x00, 0xD4,              #   sta $d400,x
        0xC6, 0xFD, 0xD0, 0xF2,        #   dec cnt / bne lp
        0x98, 0x38, 0x65, 0xFB,        # next: tya, sec, adc ptr
        0x85, 0xFB, 0x90, 0x02,        #   sta ptr / bcc +2
        0xE6, 0xFC,                    #   inc ptr+1
        0x60,                          # done: rts
    ])
    assert len(code) <= _PLAYER_LEN
    return code.ljust(_PLAYER_LEN, b"\xEA")


def write_psid(frames, path):
    body = bytearray()
    for fo in frames:
        if len(fo) > 120:
            raise ValueError("too many writes in a frame")
        body.append(len(fo))
        for r, val in fo:
            body += bytes((r, val))
    body.append(0xFF)
    if LOAD + _PLAYER_LEN + len(body) > 0xD000:
        raise ValueError(f"{len(body)} B of register writes do not fit a PSID")
    h = bytearray(0x7C)
    h[0:4] = b"PSID"
    struct.pack_into(">H", h, 0x04, 2)
    struct.pack_into(">H", h, 0x06, 0x7C)
    struct.pack_into(">H", h, 0x08, LOAD)
    struct.pack_into(">H", h, 0x0A, LOAD)
    struct.pack_into(">H", h, 0x0C, LOAD + 3)
    struct.pack_into(">H", h, 0x0E, 1)
    struct.pack_into(">H", h, 0x10, 1)
    h[0x16:0x16 + 10] = b"switch lab"
    struct.pack_into(">H", h, 0x76, 1 << 2)
    Path(path).write_bytes(bytes(h) + _player(LOAD + _PLAYER_LEN) + bytes(body))


def trim_wav(path, start, seconds):
    with wave.open(str(path), "rb") as w:
        rate, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        w.setpos(min(int(start * rate), w.getnframes()))
        pcm = w.readframes(int(seconds * rate))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(sw)
        w.setframerate(rate)
        w.writeframes(pcm)


PREROLL = 6.0
POSTROLL = 12.0


def _window(sched, stall_s=0.0):
    start = max(0.0, sched["door"] - PREROLL)
    last = sched["to_start"] if sched["to_start"] is not None else sched["armed"]
    return start, last + POSTROLL + stall_s - start


def _first_note(frames, bf):
    for f in range(bf, len(frames)):
        if any(_note_on(frames[f][v], v) for v in range(3)):
            return f
    return None


def fade_transition(lab, frm, to, door=12.0, method="master", seed=1, out_wav=None, chip=None):
    """A door whose script fades the old song, on one of FADE_METHODS.  -> report."""
    if method not in FADE_METHODS:
        raise ValueError(f"fade method {method!r}")
    s = schedule(lab, frm, to, door, 0.0, seed)
    if s["fade"] is None:
        raise ValueError(f"nothing fades {frm} at this door")
    at_s, length_s = s["fade"]
    a, _ = song_frames(lab, frm, s)
    b, bf = None, len(a)
    if s["to_start"] is not None:
        b, _ = song_frames(lab, to, s)
        bf = int(round(s["to_start"] * FRAME_HZ))
    at, fade_frames = int(round(at_s * FRAME_HZ)), int(round(length_s * FRAME_HZ))
    hold = 0
    if method in ("wait", "short"):
        if method == "short":
            fade_frames = min(fade_frames, SHORT_FADE)
        method = "master"
        if b is not None:
            hold = max(0, at + fade_frames + MASTER_RESTORE - _first_note(b, bf))
            b = [formatb.empty_frame() for _ in range(hold)] + b[:len(b) - hold]
            bf += hold
    merged, m = fade_mix(a, b, bf, at, fade_frames, method)
    start, length = _window(s, hold / FRAME_HZ)
    if out_wav:
        with tempfile.TemporaryDirectory() as tmp:
            sid = Path(tmp) / "fade.sid"
            write_psid(merged, sid)
            mc.render_sid(str(sid), str(out_wav), start + length, fast=True, model=chip)
        trim_wav(out_wav, start, length)
    first = None if m["first"] is None else m["first"] / FRAME_HZ
    return {"from": frm, "to": to, "policy": "fade", "method": method, "door": door, "armed": door,
            "hold": hold / FRAME_HZ,
            "ending": None, "turn": None, "to_start": s["to_start"], "first_new_note": first,
            "old_last_note": m["end"] / FRAME_HZ, "fade_at": at_s, "fade_length": length_s,
            "overlap": None if first is None else max(0.0, m["end"] / FRAME_HZ - first),
            "door_to_turn": None, "door_to_first_note": None if first is None else first - door,
            "handover": [None if h is None else h / FRAME_HZ for h in m["handover"]],
            "old_notes_lost": m["old_notes_lost"], "new_notes_lost": 0, "window_start": start,
            "window_length": length, "stall": 0.0, "unrouted": {"from": 0, "to": 0}}


def transition(lab, frm, to, door=12.0, policy="steal", tail=(2,), load_s=0.0,
               stall_s=0.0, seed=1, out_wav=None):
    """Mix one transition and, with out_wav, render it.  -> report in seconds."""
    if policy not in POLICIES:
        raise ValueError(f"policy {policy!r}")
    s = schedule(lab, frm, to, door, load_s, seed)
    if s["to_start"] is None:
        raise ValueError(f"{to} never starts after {frm}")
    a, a_stats = song_frames(lab, frm, s)
    b, b_stats = song_frames(lab, to, s)
    bf = int(round(s["to_start"] * FRAME_HZ))
    stall = (int(door * FRAME_HZ), int(stall_s * FRAME_HZ)) if stall_s else None
    merged, m = mix(a, b, bf, policy, tuple(tail) if policy == "tail" else (), stall)
    first = _first_note(b, int(round(s["to_start"] * FRAME_HZ)))
    if first is not None:
        first += m["shift"]
    start, length = _window(s, stall_s)

    def heard(t):
        """A time on the clock of what you hear: a stall pushes back all that follows."""
        return None if t is None else t + stall_s if t >= door else t
    turn = heard(s["turn"])
    new_note = None if first is None else heard(first / FRAME_HZ)
    rep = {"from": frm, "to": to, "policy": policy, "door": door,
           "armed": heard(s["armed"]) if load_s else door,
           "ending": s["ending"], "turn": turn,
           "to_start": heard(m["bf"] / FRAME_HZ),
           "first_new_note": new_note,
           "old_last_note": heard(m["ae"] / FRAME_HZ),
           "overlap": None if first is None else max(0.0, (m["ae"] - first) / FRAME_HZ),
           "door_to_turn": None if turn is None else turn - door,
           "door_to_first_note": None if new_note is None else new_note - door,
           "handover": [None if h is None else heard(h / FRAME_HZ) for h in m["handover"]],
           "old_notes_lost": m["old_notes"], "new_notes_lost": m["new_notes"],
           "window_start": start, "window_length": length, "stall": stall_s,
           "unrouted": {"from": a_stats.get("unrouted", 0), "to": b_stats.get("unrouted", 0)}}
    if out_wav:
        with tempfile.TemporaryDirectory() as tmp:
            sid = Path(tmp) / "lab.sid"
            write_psid(merged, sid)
            mc.render_sid(str(sid), str(out_wav), start + length, fast=True)
        trim_wav(out_wav, start, length)
    return rep


def reference(lab, frm, to, door=12.0, seed=1, out_wav=None):
    """The AdLib original of the same transition, same dice."""
    import opl_nuked
    s = schedule(lab, frm, to, door, 0.0, seed, chip=opl_nuked.Chip(44100))
    start, length = _window(s)
    a, b = int(start * 44100), int((start + length) * 44100)
    amr.write_wav(out_wav, s["pcm"][a:b])
    return {"from": frm, "to": to, "policy": "original", "door": door, "armed": door,
            "ending": s["ending"], "turn": s["turn"], "to_start": s["to_start"],
            "first_new_note": None, "old_last_note": s["from_stop"], "overlap": None,
            "fade_at": s["fade"][0] if s["fade"] else None,
            "fade_length": s["fade"][1] if s["fade"] else None,
            "door_to_turn": None if s["turn"] is None else s["turn"] - door,
            "door_to_first_note": None, "handover": [None, None, None],
            "old_notes_lost": 0, "new_notes_lost": 0, "window_start": start,
            "window_length": length, "stall": 0.0, "unrouted": {"from": 0, "to": 0}}


def player(lab, frm, to, door=12.0, tail=(), seed=1, out_wav=None):
    """The same door through the compiled songs and tools/audio/formatc.py Driver, whose SID
    writes the 6502 player matches exactly (tools/tests/test_fmtc_core.py).  The old
    song's tail voices are compiled into it, as on the cart."""
    import formatc
    key = (frm, to, tuple(tail), repr(lab.entry(frm)), repr(lab.entry(to)))
    cache = lab.__dict__.setdefault("_compiled", {})
    if key not in cache:
        cache[key] = formatc.compile_all(lab, (frm, to), {frm: tuple(tail)})
    d, frames = formatc.run_door(lab, cache[key], frm, to, door, seed, 24.0)
    event = lambda sid, kind: next((f / FRAME_HZ for f, s, k, _ in d.log
                                    if s == sid and k == kind and f >= door * FRAME_HZ), None)
    to_start = event(to, "started")
    turn = event(frm, "jump")
    old_end = event(frm, "stopped")
    start = max(0.0, door - PREROLL)
    length = to_start + POSTROLL - start
    with tempfile.TemporaryDirectory() as tmp:
        sid = Path(tmp) / "player.sid"
        write_psid(frames, sid)
        mc.render_sid(str(sid), str(out_wav), start + length, fast=True)
    trim_wav(out_wav, start, length)
    return {"from": frm, "to": to, "policy": "player", "door": door, "armed": door,
            "ending": None, "turn": turn, "to_start": to_start, "first_new_note": None,
            "old_last_note": old_end, "overlap": None,
            "door_to_turn": None if turn is None else turn - door, "door_to_first_note": None,
            "handover": [None, None, None], "old_notes_lost": 0, "new_notes_lost": 0,
            "window_start": start, "window_length": length, "stall": 0.0,
            "unrouted": {"from": 0, "to": 0}}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--from", dest="frm", type=int, required=True)
    ap.add_argument("--to", type=int, required=True)
    ap.add_argument("--door", type=float, default=12.0)
    ap.add_argument("--load", type=float, default=0.0)
    ap.add_argument("--stall", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--policy", default="steal", choices=POLICIES)
    ap.add_argument("--tail", default="V3", help="voices the old song keeps, for tail")
    ap.add_argument("--fade", choices=FADE_METHODS, help="the door's scripted fade, this way")
    ap.add_argument("--chip", choices=("6581", "8580"))
    ap.add_argument("-o", "--out")
    ap.add_argument("--reference", help="also write the AdLib original here")
    args = ap.parse_args()
    lab = Lab()
    tail = [VOICE_NAMES.index(v) for v in args.tail.split(",") if v]
    if args.fade:
        rep = fade_transition(lab, args.frm, args.to, args.door, args.fade, args.seed, args.out,
                              args.chip)
    else:
        rep = transition(lab, args.frm, args.to, args.door, args.policy, tail, args.load,
                         args.stall, args.seed, args.out)
    print(json.dumps(rep, indent=1))
    if args.reference:
        reference(lab, args.frm, args.to, args.door, args.seed, args.reference)


if __name__ == "__main__":
    main()
