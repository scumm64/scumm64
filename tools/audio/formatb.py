#!/usr/bin/env python3
"""Format B — note/instrument SID music format (host side, step 1).

The byte grammar is below.  This tool is PC-only: it
encodes a downmix voice timeline (``sid_voice_timeline`` IR, from
tools/audio/downmix_to_sid_voices.py) into Format B, decodes it again with a
Python reference player, and proves the result register-exact.

Three renderings of one track, all as per-frame, per-voice ordered SID
writes:

  spec    render_timeline(ir)          — what the IR MEANS (the Format B spec)
  decode  decode_track(encode_track()) — what a Format B player produces
  legacy  render_timeline(legacy=True) — the session-1 tools/audio/sid/player.s,
                                         quirks included

Checks:
  1. decode == spec, over one full pass plus a second pass from the loop
     point for looping tracks (so the loop seam is covered).
  2. legacy == the pipeline PSID run under sid2stream's 6502 emulator
     (raw writes, per voice).  This proves the spec renderer understands
     the pipeline, so Format B loses nothing against today's Format A.

Usage:
  python3 tools/audio/formatb.py IR.json --sidecar TRACK.sid.json [--psid TRACK.sid]
                           [-o OUT.fmtb] [--no-calls] [--stats-json F]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import json
import os
import sys

sys.path.insert(0, str(TOOLS))
from adlib_pitch import event_sid_note  # noqa: E402
from generate_sid_tune import (build_freq_tables, build_patches,  # noqa: E402
                               music_tick_hz, music_tick_to_frame,
                               VOICE_TO_INDEX)

VOICES = ("V1", "V2", "V3")
VOICE_BASE = (0x00, 0x07, 0x0E)
REG_VOLUME = 0x18

# ---- Byte grammar (per-voice stream) ----------------------------------------
NOTE_MAX = 0x7F          # $00-$7F  NOTE n: note-on, freq-table index n
OFF_BASE = 0x80          # $80-$BF  OFF + WAIT k (k = 0..63): gate off
OFF_WAIT_MAX = 0x3F      #          (waveform kept), then idle k frames
WAIT_BASE = 0xBF         # $C0-$EF  WAIT k (k = 1..48)
WAIT_SHORT_MAX = 0x30
INST_BASE = 0xF0         # $F0-$F7  INST i (0..7): select instrument
INST_SHORT_MAX = 0x07
OP_INST = 0xF8           # $F8 i    INST i (0..255)
OP_LWAIT = 0xF9          # $F9 n    WAIT n frames (1..255)
OP_CALL = 0xFA           # $FA lo hi len  replay len bytes at lo/hi, return
OP_ARP2 = 0xFB           # $FB a n      NOTE n, arpeggio n,a
OP_ARP3 = 0xFC           # $FC a b n    NOTE n, arpeggio n,a,b
#                          $FD-$FE  reserved
OP_END = 0xFF            # $FF      end of voice (loop, or stop)
INST_MAX = 0xFF

# Instrument modulation: bits 1-2 of the instrument's waveform byte (never
# written to the chip).  The player derives the LFO phase from the voice's WAIT
# counter, so it needs no state -- and the encoder must keep every wait of a
# modulated note congruent: one remainder, then whole periods (mod_waits).
MOD_VIB = 0x02           # triangle-ish vibrato, 8 frames, +-freq/256 (7 cents)
MOD_PWM = 0x04           # pulse width sweep $200-$B00, 96 frames
MOD_BITS = MOD_VIB | MOD_PWM
MOD_PERIOD = 96          # a multiple of the vibrato's 8
CALL_COST = 4
CALL_MAX_LEN = 255

# Header: flags, timer_rate(2), n_inst, 3x start(2), 3x loop(2), then
# n_inst x 5 instrument bytes (waveform, AD, SR, PW lo, PW hi).
HEADER_FIXED = 1 + 2 + 1 + 6 + 6
INST_BYTES = 5


class FormatBError(Exception):
    pass


# --------------------------------------------------------------------------
# Timeline -> events per frame
# --------------------------------------------------------------------------

def load_track(ir_path, sidecar_path):
    with open(ir_path) as f:
        ir = json.load(f)
    with open(sidecar_path) as f:
        side = json.load(f)
    src_path = ir["metadata"]["source_ir"]
    if not os.path.exists(src_path):
        # IR metadata predates the data/<game-id>/ move.
        from game_paths import GamePaths
        src_path = os.path.join(str(GamePaths().base),
                                src_path.split("/", 1)[1])
    with open(src_path) as f:
        src = json.load(f)
    return ir, side, src


PRE = "pre"


def inst_key(e):
    """What selects a note's instrument: its channel, or (channel, sustain)
    where the curation lets velocity set the sustain level."""
    c = e.get("channel", 0) & 15
    return (c, e["sustain"]) if "sustain" in e else c


def mod_waits(n):
    """Split a wait of n frames for a modulated note: remainder, then periods."""
    out = []
    while n > 0:
        k = (n - 1) % MOD_PERIOD + 1
        out.append(k)
        n -= k
    return out


def instruments(ir):
    """Source channel -> instrument bytes, via the pipeline's own patch
    mapping (generate_sid_tune.build_patches), so Format B plays exactly
    what the pipeline PSID plays."""
    wf, ad, sr, pwl, pwh = build_patches(ir, 16)
    mods, soft = {}, set()
    for vinfo in ir["voice_assignments"].values():
        for c, p in vinfo.get("patches", {}).items():
            mods[int(c)] = ((MOD_VIB if p.get("vibrato") else 0)
                            | (MOD_PWM if p.get("pwm_sweep") else 0))
            if p.get("soft_start"):
                soft.add(int(c))
    used = sorted({inst_key(e) for e in ir["events"] if e["type"] == "note_on"},
                  key=lambda k: k if isinstance(k, tuple) else (k, -1))
    table = []
    for k in used:
        c, sus = k if isinstance(k, tuple) else (k, None)
        table.append((wf[c] | mods.get(c, 0), ad[c],
                      sr[c] if sus is None else sus << 4 | sr[c] & 15,
                      pwl[c], pwh[c]))
    # soft start: a silent twin (no waveform) that hides the attack's $FF peak
    for k in list(used):
        c = k[0] if isinstance(k, tuple) else k
        if c in soft:
            used.append((PRE, k))
            table.append((0,) + table[used.index(k)][1:])
    # Dedupe identical patches; channel -> instrument index.
    uniq, ch2inst = [], {}
    for c, row in zip(used, table):
        if row not in uniq:
            uniq.append(row)
        ch2inst[c] = uniq.index(row)
    if len(uniq) > INST_MAX + 1:
        raise FormatBError(f"{len(uniq)} instruments > {INST_MAX + 1}")
    return uniq, ch2inst


def frame_events(ir, src, frames, loop_frame=None, restart=True):
    """[(frame, voice_idx, kind, note, channel, arp)] in frame order (IR
    order within a frame), frames clipped to [0, frames).  restart: apply
    hard_restart() (everything but the legacy session-1 check)."""
    hz = music_tick_hz(src["header"]["ticks"])
    # A declared Player_AD clock (Loom: tempo events, adlib_clock.py) places
    # events itself; the default keeps the constant-rate placement.
    import adlib_clock
    clk = adlib_clock.clock_of(src)
    out = []
    dropped = 0
    for e in ir["events"]:
        if e["type"] not in ("note_on", "note_off"):
            continue
        fr = clk.frame(e["t"]) if clk is not None else music_tick_to_frame(e["t"], hz)
        if fr >= frames:
            dropped += 1
            continue
        out.append((fr, VOICE_TO_INDEX[e["voice"]], e["type"],
                    (event_sid_note(e) if e["type"] == "note_on" else 0) & 0x7F,
                    inst_key(e) if e["type"] == "note_on" else e.get("channel", 0) & 15,
                    tuple(e.get("arp") or ()) if e["type"] == "note_on" else ()))
    if restart:
        out = hard_restart(out, ir, frames, loop_frame)
        out = expand_soft(out, instruments(ir)[1], frames)
    return out, dropped


def expand_soft(evs, ch2inst, frames):
    """Soft-start notes get a first frame with the gate on but no waveform:
    attack 0 / decay 0 runs to $FF and down to the sustain level unheard."""
    if not any(isinstance(k, tuple) and k[0] == PRE for k in ch2inst):
        return evs
    out = []
    for i, e in enumerate(evs):
        fr, v, kind, note, key, arp = e
        if kind == "note_on" and not arp and (PRE, key) in ch2inst:
            nxt = next((x[0] for x in evs[i + 1:] if x[1] == v), frames)
            if nxt > fr + 1 and fr + 1 < frames:
                out.append((fr, v, kind, note, (PRE, key), arp))
                out.append((fr + 1, v, kind, note, key, arp))
                continue
        out.append(e)
    return sorted(out, key=lambda e: e[0])


# --------------------------------------------------------------------------
# Hard restart: never retrigger a voice whose envelope may sit at $FF
# --------------------------------------------------------------------------

RATE_PERIOD = (9, 32, 63, 95, 149, 220, 267, 313, 392, 977, 1954, 3126,
               3907, 11720, 19532, 31251)
FRAME_CYCLES = 19656
ADSR_BUG = 32767          # worst rate-counter wrap when a period shrinks
DELIVERY_SLACK = 10000    # driver frames land at raster A or B: ~half a frame


def hard_restart(evs, ir, frames, loop_frame=None):
    """Move gate-offs earlier so every retrigger follows a release step.

    The SID's attack step increments the envelope; at $FF that wraps it to
    $00 and the chip freezes it there until the next gate-on (reSID-fp:
    "verified by sampling ENV3").  A voice retriggered at $FF -- sustain 15,
    or still at its attack peak -- with no release step in between (OFF and
    NOTE in one frame, or an OFF too recent for a slow release) sounds for
    the ADSR-bug delay and then goes SILENT for the whole note: every other
    note of SO_103's organ.  tools/audio/sid_envelope.py finds them.

    Fix (the classic C64 "hard restart"): the previous note's OFF moves to
    g frames before the NOTE, g = frames for one release step in the worst
    case (ADSR-bug wrap + delivery jitter), never earlier than one frame
    after that note's own NOTE.  Only when the envelope may be at $FF when
    the gate drops; a decayed note keeps its full length."""
    table, ch2inst = instruments(ir)

    def adsr(ch):
        _, ad, sr, _, _ = table[ch2inst[ch]]
        return ad >> 4, ad & 15, sr >> 4, sr & 15

    def gap_needed(a, d, r):
        w = RATE_PERIOD[r]
        if max(RATE_PERIOD[a], RATE_PERIOD[d]) > RATE_PERIOD[r]:
            w += ADSR_BUG
        return max(1, -(-(w + DELIVERY_SLACK) // FRAME_CYCLES))

    def peak_until(a, d, s):
        """Frames after gate-on during which the envelope may be $FF."""
        if s == 15:
            return None                       # forever
        cyc = 255 * RATE_PERIOD[a] + ADSR_BUG + RATE_PERIOD[d] + DELIVERY_SLACK
        return -(-cyc // FRAME_CYCLES)

    out = collapse_same_frame(evs)
    drop = set()
    for v in range(3):
        idx = [i for i, e in enumerate(out) if e[1] == v]
        # (on_index, off_index or None) per note, in order
        notes, cur = [], None
        for i in idx:
            if out[i][2] == "note_on":
                if cur is not None:
                    notes.append((cur, None))
                cur = i
            elif cur is not None:
                notes.append((cur, i))
                cur = None
        if cur is not None:
            notes.append((cur, None))
        pairs = [(p, q, False) for p, q in zip(notes, notes[1:])]
        if loop_frame is not None and notes:
            after = [n for n in notes if out[n[0]][0] >= loop_frame]
            if after:
                pairs.append((notes[-1], after[0], True))
        for (on_i, off_i), (nxt_i, _), wrap in pairs:
            on_fr, ch = out[on_i][0], out[on_i][4]
            nxt_fr = out[nxt_i][0]
            end = frames + (nxt_fr - loop_frame) if wrap else nxt_fr  # seam
            off_fr = out[off_i][0] if off_i is not None else frames
            a, d, s, r = adsr(ch)
            pk = peak_until(a, d, s)
            if pk is not None and off_fr - on_fr >= pk:
                continue                    # decayed below $FF before the OFF
            g = gap_needed(a, d, r)
            if end - off_fr >= g:
                continue
            want = max(on_fr + 1, end - g)
            if end - want < g:
                # no room for the gap (a note of a frame or two): play the
                # next note legato -- no OFF, so the NOTE only retunes
                if off_i is not None and not wrap:
                    drop.add(off_i)
                continue
            if want >= frames:
                continue                    # the seam gap lies past the end
            if want >= off_fr and off_i is not None:
                continue
            rec = (want, v, "note_off", 0, ch, ())
            if off_i is None:
                out.append(rec)
            else:
                out[off_i] = rec
    out = [e for i, e in enumerate(out) if i not in drop]
    # stable: within a frame, IR order is kept
    return sorted(out, key=lambda e: e[0])


def collapse_same_frame(evs):
    """Several NOTEs of one voice in one frame (a rolled chord quantised to
    50 Hz) are register writes microseconds apart: only the last is heard,
    and the OFF/NOTE pairs in between retrigger the envelope for nothing.
    Keep a leading OFF (it ends the previous note), the last NOTE and
    anything after it."""
    by = {}
    for i, e in enumerate(evs):
        by.setdefault((e[0], e[1]), []).append(i)
    drop = set()
    for ids in by.values():
        ons = [i for i in ids if evs[i][2] == "note_on"]
        if len(ons) < 2:
            continue
        lead = ids[0] if evs[ids[0]][2] == "note_off" else None
        for i in ids:
            if i < ons[-1] and i != lead:
                drop.add(i)
    return [e for i, e in enumerate(evs) if i not in drop]


# --------------------------------------------------------------------------
# Rendering: the spec and the legacy player
# --------------------------------------------------------------------------

class VoiceWriter:
    """Register semantics shared by the spec renderer and the decoder —
    one definition of what NOTE / OFF write."""

    def __init__(self, freq_lo, freq_hi, inst_table):
        self.flo, self.fhi, self.inst = freq_lo, freq_hi, inst_table
        self.wf = [0, 0, 0]
        self.arp = [[], [], []]   # chord notes, head first; [] = none
        self.note = [0, 0, 0]

    def note_on(self, v, note, inst, arp=()):
        wf, ad, sr, pwl, pwh = self.inst[inst]
        b = VOICE_BASE[v]
        self.wf[v] = wf
        self.arp[v] = [note, *arp] if arp else []
        self.note[v] = note
        return [(b + 0, self.flo[note]), (b + 1, self.fhi[note]),
                (b + 2, pwl), (b + 3, pwh), (b + 5, ad), (b + 6, sr),
                (b + 4, wf & 0xF0 | 1)]

    def note_off(self, v):
        return [(VOICE_BASE[v] + 4, self.wf[v] & 0xF0)]

    def mod_step(self, v, wait):
        """Vibrato / pulse sweep on a frame with no NOTE; wait = the voice's
        wait counter (1..MOD_PERIOD) during this frame."""
        if self.arp[v] or not self.wf[v] & MOD_BITS:
            return []
        b, out = VOICE_BASE[v], []
        if self.wf[v] & MOD_VIB:
            f = self.flo[self.note[v]] | self.fhi[self.note[v]] << 8
            d = self.fhi[self.note[v]]
            p = wait & 7
            d = 0 if p & 3 == 0 else d >> 1 if p & 1 else d
            f += -d if p & 4 else d
            out += [(b + 0, f & 0xFF), (b + 1, f >> 8)]
        if self.wf[v] & MOD_PWM:
            t3 = 3 * min(wait, MOD_PERIOD - wait)
            out += [(b + 2, t3 << 4 & 0xFF), (b + 3, (t3 >> 4) + 2)]
        return out

    def arp_step(self, v):
        """On a frame with no NOTE: rotate the chord one place and retune
        to the new head (freq lo, freq hi).  The 6502 core rotates its
        note/arpa/arpb bytes the same way."""
        a = self.arp[v]
        if not a:
            return []
        a.append(a.pop(0))
        b = VOICE_BASE[v]
        return [(b + 0, self.flo[a[0]]), (b + 1, self.fhi[a[0]])]


def empty_frame():
    return {"g": [], 0: [], 1: [], 2: []}


def render_timeline(ir, src, side, passes=1, legacy=False):
    """Per-frame dict {voice: [(reg,val)], 'g': [...]}.

    spec: frame f applies every event whose frame is f, per voice in IR
    order; frame 0 also sets volume $0F.  Looping tracks continue from
    loop_frame for `passes` > 1 with voice state carried over.

    legacy: tools/audio/sid/player.s — init clears $D418..$D400 then sets $0F;
    play() increments its frame counter BEFORE matching, so output frame
    k plays IR frame k+1 and IR-frame-0 events are skipped."""
    frames = side["frames"]
    loop = side.get("loop_frame")
    flo, fhi = build_freq_tables()
    table, ch2inst = instruments(ir)
    # legacy output frame k plays IR frame k+1, so it reaches one past.
    evs, _ = frame_events(ir, src, frames + 1 if legacy else frames,
                          loop, restart=not legacy)
    by_frame = collections.defaultdict(list)
    for ev in evs:
        by_frame[ev[0]].append(ev)
    w = VoiceWriter(flo, fhi, table)

    # a voice's waits end at its own events, at the loop point and at the end
    ends = [sorted({e[0] for e in evs if e[1] == v} | {frames}
                   | ({loop} if loop is not None else set())) for v in range(3)]

    schedule = list(range(frames))
    for _ in range(passes - 1):
        if loop is None:
            break
        schedule += list(range(loop, frames))

    out = []
    for k, fr in enumerate(schedule):
        fo = empty_frame()
        if k == 0:
            if legacy:
                for r in range(0x18, -1, -1):
                    fo[r // 7 if r < 21 else "g"].append((r, 0))
            fo["g"].append((REG_VOLUME, 0x0F))
        src_fr = fr + 1 if legacy else fr
        noted = set()
        for (_, v, kind, note, ch, arp) in by_frame.get(src_fr, ()):
            if kind == "note_on":
                fo[v] += w.note_on(v, note, ch2inst[ch], arp)
                noted.add(v)
            else:
                fo[v] += w.note_off(v)
        for v in range(3):
            if v not in noted:
                fo[v] += w.arp_step(v)
                if not legacy:
                    end = next(x for x in ends[v] if x > fr)
                    fo[v] += w.mod_step(v, mod_waits(end - fr)[0])
        out.append(fo)
    return out


def split_raw(per_frame_writes):
    """sid2stream raw writes -> the same per-voice frame dicts."""
    out = []
    for writes in per_frame_writes:
        fo = empty_frame()
        for reg, val in writes:
            fo[reg // 7 if reg < 21 else "g"].append((reg, val))
        out.append(fo)
    return out


# --------------------------------------------------------------------------
# Encoder
# --------------------------------------------------------------------------

def wait_bytes(n):
    out = []
    while n > 0:
        if n <= WAIT_SHORT_MAX:
            out.append(bytes([WAIT_BASE + n]))
            n = 0
        else:
            k = min(n, 255)
            out.append(bytes([OP_LWAIT, k]))
            n -= k
    return out


def inst_bytes(i):
    return bytes([INST_BASE + i]) if i <= INST_SHORT_MAX else \
        bytes([OP_INST, i])


def voice_records(ir, src, side, v, inst_map=None, seams=(), seam_recs=None):
    """Flat record list for voice v: [(bytes, state_before)], plus the
    record index where the loop point starts (or None).

    state = (current instrument, current waveform, arpeggio) — everything
    the decoder carries between records, so equal state + equal bytes
    means equal writes (the CALL safety rule).  arpeggio is the chord in
    its current rotation; a record processed in frame F after a chord
    NOTE in frame f0 sees max(0, F-f0-1) rotations.  After the loop seam
    the rotation carried from the previous pass is unknown ('?') until
    the next NOTE.

    Format C: inst_map = (table, channel -> index) shared by a song's tracks.
    seams = frames a jump can enter; the stream splits there and seam_recs maps
    each to its record.  An entry knows nothing of what played before, so instrument
    and waveform are unknown and any chord is gone: the player clears it on entry."""
    frames = side["frames"]
    loop = side.get("loop_frame")
    table, ch2inst = inst_map or instruments(ir)
    evs, _ = frame_events(ir, src, frames, loop)
    mine = [e for e in evs if e[1] == v]

    recs = []
    cur = 0           # frame the stream is positioned at
    inst = None       # instrument register (None = unknown)
    wf = 0
    loop_rec = 0 if loop == 0 else None
    pend_off = False  # an OFF waiting to absorb the wait that follows it
    chord, chord_fr = [], 0
    # rotation across the seam only matters on a voice that has chords
    has_chords = any(e[5] for e in mine)
    arp_unknown = loop == 0 and has_chords

    def arp_state():
        if arp_unknown:
            return "?"
        if not chord:
            return ()
        r = max(0, cur - chord_fr - 1) % len(chord)
        return tuple(chord[r:] + chord[:r])

    def emit(b):
        recs.append((b, (inst, wf, arp_state())))

    def plain_to(fr):
        nonlocal cur, pend_off
        if (wf or 0) & MOD_BITS:     # None: unknown (a Format C entry)
            waits = mod_waits(fr - cur)
            if pend_off:
                k = waits[0] if waits and waits[0] <= OFF_WAIT_MAX else 0
                emit(bytes([OFF_BASE + k]))
                waits = waits[1:] if k else waits
                cur += k
                pend_off = False
            for k in waits:
                for b in wait_bytes(k):
                    emit(b)
            cur = fr
            return
        if pend_off:
            k = min(fr - cur, OFF_WAIT_MAX)
            emit(bytes([OFF_BASE + k]))
            cur += k
            pend_off = False
        for b in wait_bytes(fr - cur):
            emit(b)
        cur = fr

    todo_seams = sorted(set(seams))

    def wait_to(fr):
        nonlocal loop_rec, inst, arp_unknown, wf, chord
        while todo_seams and todo_seams[0] <= fr:
            s = todo_seams.pop(0)
            plain_to(s)
            seam_recs[s] = len(recs)
            inst, wf, chord, arp_unknown = None, None, [], False
        if loop_rec is None and loop is not None and cur < loop <= fr:
            plain_to(loop)
            loop_rec = len(recs)
            # The loop re-enters with the END-of-track instrument, so the
            # first note after the seam must set its own.
            inst = None
            arp_unknown = has_chords
        plain_to(fr)

    for (fr, _, kind, note, ch, arp) in mine:
        wait_to(fr)
        if kind == "note_on":
            want = ch2inst[ch]
            if want != inst:
                emit(inst_bytes(want))
                inst = want
            if len(arp) == 1:
                emit(bytes([OP_ARP2, arp[0], note]))
            elif len(arp) == 2:
                emit(bytes([OP_ARP3, arp[0], arp[1], note]))
            elif not arp:
                emit(bytes([note]))
            else:
                raise FormatBError(f"voice {v}: chord of {len(arp) + 1} notes (max 3)")
            chord = [note, *arp] if arp else []
            chord_fr, arp_unknown = fr, False
            wf = table[want][0]
        else:
            pend_off = True
    wait_to(frames)
    if loop is not None and loop_rec is None:
        loop_rec = len(recs)     # loop at the very end: an empty tail
    emit(bytes([OP_END]))
    return recs, loop_rec


def compress(voices, use_calls=True):
    """Replace record runs with CALLs into literal runs elsewhere in the
    track (any voice — writes are voice-relative).  Greedy, longest match.

    Rules: source and replaced runs are whole records; equal entering
    state; the source run stays literal (no nesting); a replaced run never
    straddles a voice's loop record; END is never inside a run.
    Returns per-voice output items:
      ('lit', rec_idx) | ('call', src_voice, src_start, n, dest_start)
    """
    # Global position list across voices.
    flat = []          # (v, idx, bytes, state)
    for v, (recs, _) in enumerate(voices):
        for i, (b, st) in enumerate(recs):
            flat.append((v, i, b, st))
    literal_src = set()     # (v, idx) records that are CALL sources
    replaced = set()        # (v, idx) records turned into a CALL
    plan = {v: [] for v in range(len(voices))}
    if not use_calls:
        for v, (recs, _) in enumerate(voices):
            plan[v] = [("lit", i) for i in range(len(recs))]
        return plan

    index = collections.defaultdict(list)   # first-record key -> positions
    for p, (v, i, b, st) in enumerate(flat):
        index[(b, st)].append(p)

    def run_ok(p, n):
        v = flat[p][0]
        seam = voices[v][1]         # the loop record, or a set of them (Format C)
        seams = seam if isinstance(seam, set) else {seam}
        for q in range(p, p + n):
            if q >= len(flat) or flat[q][0] != v:
                return False
            if flat[q][2][0] == OP_END:
                return False
            if q > p and flat[q][1] in seams:
                return False
        return True

    for v, (recs, _seam) in enumerate(voices):
        i = 0
        base = next(p for p, f in enumerate(flat) if f[0] == v)
        while i < len(recs):
            p = base + i
            best_n, best_src, best_len = 0, None, 0
            for s in index[(flat[p][2], flat[p][3])]:
                if s == p:
                    continue
                n, blen = 0, 0
                while True:
                    a, b = s + n, p + n
                    if a >= len(flat) or b >= len(flat):
                        break
                    if flat[a][0] != flat[s][0] or flat[b][0] != v:
                        break
                    if flat[a][2] != flat[b][2]:
                        break
                    # No overlap between source and replaced run.
                    if s <= b < s + n + 1 or p <= a < p + n + 1:
                        break
                    if (flat[a][0], flat[a][1]) in replaced:
                        break
                    if blen + len(flat[a][2]) > CALL_MAX_LEN:
                        break
                    if not run_ok(p, n + 1) or not run_ok(s, n + 1):
                        break
                    blen += len(flat[a][2])
                    n += 1
                if blen > best_len:
                    best_n, best_src, best_len = n, s, blen
            # Only if it saves bytes, and the run's records are not
            # themselves sources already (they must stay literal).
            if (best_len > CALL_COST and not any(
                    (v, i + k) in literal_src for k in range(best_n))):
                sv, si = flat[best_src][0], flat[best_src][1]
                plan[v].append(("call", sv, si, best_n, i))
                for k in range(best_n):
                    replaced.add((v, i + k))
                    literal_src.add((sv, si + k))
                i += best_n
            else:
                plan[v].append(("lit", i))
                i += 1
    return plan


def encode_track(ir, src, side, use_calls=True):
    """-> (bytes, info).  Layout: header, instrument table, V1, V2, V3.
    Addresses in CALL/start/loop are offsets from track start (the cart
    packer relocates them to $8000/$A000-based addresses in one bank)."""
    table, _ = instruments(ir)
    voices = [voice_records(ir, src, side, v) for v in range(3)]
    plan = compress(voices, use_calls)

    hdr_len = HEADER_FIXED + INST_BYTES * len(table)
    # Pass 1: offsets of every literal record.
    rec_off = {}
    starts, loops = [], []
    off = hdr_len
    for v in range(3):
        recs, loop_rec = voices[v]
        starts.append(off)
        loop_off = None
        for item in plan[v]:
            if item[0] == "lit":
                if item[1] == loop_rec:
                    loop_off = off
                rec_off[(v, item[1])] = off
                off += len(recs[item[1]][0])
            else:
                # A replaced run may START at the loop record (never
                # straddle it — compress/run_ok); the seam is then the CALL.
                if item[4] == loop_rec:
                    loop_off = off
                off += CALL_COST
        if loop_rec is not None and loop_off is None:
            raise FormatBError(f"voice {v}: loop seam not addressable")
        loops.append(loop_off)
    # Pass 2: emit.
    body = bytearray()
    for v in range(3):
        recs, _ = voices[v]
        for item in plan[v]:
            if item[0] == "lit":
                body += recs[item[1]][0]
            else:
                _, sv, si, n, _ = item
                src_off = rec_off[(sv, si)]
                ln = sum(len(voices[sv][0][si + k][0]) for k in range(n))
                body += bytes([OP_CALL, src_off & 0xFF, src_off >> 8, ln])
    flags = 0x01 if side.get("loop_frame") is not None else 0
    flags |= (side.get("steal_voice", 2) & 3) << 4
    rate = int(round(side.get("timer_rate", 0) * 256))
    hdr = bytearray([flags, rate & 0xFF, rate >> 8, len(table)])
    for s in starts:
        hdr += bytes([s & 0xFF, s >> 8])
    for lo in loops:
        lo = 0xFFFF if lo is None else lo
        hdr += bytes([lo & 0xFF, lo >> 8])
    for row in table:
        hdr += bytes(row)
    assert len(hdr) == hdr_len
    data = bytes(hdr + body)
    n_calls = sum(1 for v in range(3) for it in plan[v] if it[0] == "call")
    return data, {"header": hdr_len, "body": len(body), "calls": n_calls,
                  "instruments": len(table)}


# --------------------------------------------------------------------------
# Reference decoder (the spec for the 6502 driver)
# --------------------------------------------------------------------------

def decode_track(data, n_frames):
    flags, n_inst = data[0], data[3]
    looping = bool(flags & 1)
    starts = [data[4 + 2 * v] | data[5 + 2 * v] << 8 for v in range(3)]
    loops = [data[10 + 2 * v] | data[11 + 2 * v] << 8 for v in range(3)]
    table = [tuple(data[HEADER_FIXED + INST_BYTES * i:
                        HEADER_FIXED + INST_BYTES * (i + 1)])
             for i in range(n_inst)]
    flo, fhi = build_freq_tables()
    w = VoiceWriter(flo, fhi, table)

    st = [{"ptr": starts[v], "ret": None, "left": 0, "wait": 1,
           "inst": None, "done": False} for v in range(3)]

    def fetch(s):
        if s["ret"] is not None and s["left"] == 0:
            s["ptr"], s["ret"] = s["ret"], None
        b = data[s["ptr"]]
        s["ptr"] += 1
        if s["ret"] is not None:
            s["left"] -= 1
        return b

    out = []
    for k in range(n_frames):
        fo = empty_frame()
        if k == 0:
            fo["g"].append((REG_VOLUME, 0x0F))
        for v in range(3):
            s = st[v]
            if s["done"]:
                continue
            s["wait"] -= 1
            noted = False
            while s["wait"] <= 0:
                b = fetch(s)
                if b <= NOTE_MAX or b in (OP_ARP2, OP_ARP3):
                    arp = ()
                    if b == OP_ARP2:
                        arp = (fetch(s),)
                    elif b == OP_ARP3:
                        arp = (fetch(s), fetch(s))
                    if arp:
                        b = fetch(s)
                    if s["inst"] is None:
                        raise FormatBError(f"voice {v}: NOTE before INST")
                    fo[v] += w.note_on(v, b, s["inst"], arp)
                    noted = True
                elif b <= OFF_BASE + OFF_WAIT_MAX:
                    fo[v] += w.note_off(v)
                    if b > OFF_BASE:
                        s["wait"] = b - OFF_BASE
                        break
                elif b <= WAIT_BASE + WAIT_SHORT_MAX:
                    s["wait"] = b - WAIT_BASE
                    break
                elif b <= INST_BASE + INST_SHORT_MAX:
                    s["inst"] = b - INST_BASE
                elif b == OP_INST:
                    s["inst"] = fetch(s)
                elif b == OP_LWAIT:
                    s["wait"] = fetch(s)
                    break
                elif b == OP_CALL:
                    if s["ret"] is not None:
                        raise FormatBError("nested CALL")
                    lo, hi, ln = fetch(s), fetch(s), fetch(s)
                    s["ret"], s["ptr"], s["left"] = s["ptr"], lo | hi << 8, ln
                elif b == OP_END:
                    if looping:
                        s["ptr"], s["ret"] = loops[v], None
                        continue
                    s["done"] = True
                    break
                else:
                    raise FormatBError(f"voice {v}: bad byte ${b:02X}")
            if not s["done"] and not noted:
                fo[v] += w.arp_step(v)
                fo[v] += w.mod_step(v, s["wait"])
        out.append(fo)
    return out


# --------------------------------------------------------------------------
# Comparison + driver
# --------------------------------------------------------------------------

def first_diff(a, b, keys=(0, 1, 2, "g")):
    n = max(len(a), len(b))
    for k in range(n):
        fa = a[k] if k < len(a) else None
        fb = b[k] if k < len(b) else None
        if fa is None or fb is None:
            return k, "length", None, None
        for key in keys:
            if fa[key] != fb[key]:
                return k, key, fa[key], fb[key]
    return None


def psid_raw(psid_path, frames):
    from sid2stream import Capture, parse_psid
    with open(psid_path, "rb") as f:
        psid = parse_psid(f.read())
    return Capture(psid).run(frames)


def player_check(data, n_frames, tmpdir=None):
    """Run the cart driver's 6502 Format B core (host PSID wrapper,
    tools/audio/sid/fmtb_psid.s) on `data` under py65 and compare its SID writes
    with decode_track().  -> first_diff tuple or None."""
    import tempfile
    sys.path.insert(0, os.path.join(str(TOOLS), "audio/sid"))
    from build_fmtb_psid import build
    with tempfile.TemporaryDirectory(dir=tmpdir) as d:
        sid = os.path.join(d, "t.sid")
        build(data, sid)
        got = split_raw(psid_raw(sid, n_frames))
    return first_diff(decode_track(data, n_frames), got)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("ir")
    ap.add_argument("--sidecar", required=True)
    ap.add_argument("--psid", help="pipeline PSID for the legacy check")
    ap.add_argument("-o", "--out")
    ap.add_argument("--no-calls", action="store_true")
    ap.add_argument("--stats-json")
    ap.add_argument("--player", action="store_true",
                    help="also run the 6502 Format B player (py65) and "
                         "require its writes == decode")
    args = ap.parse_args()

    ir, side, src = load_track(args.ir, args.sidecar)
    frames = side["frames"]
    passes = 2 if side.get("loop_frame") is not None else 1
    ok = True
    stats = {"ir": args.ir, "frames": frames,
             "loop_frame": side.get("loop_frame")}

    _, dropped = frame_events(ir, src, frames)
    if dropped:
        print(f"note: {dropped} event(s) at or past frame {frames} dropped")

    spec = render_timeline(ir, src, side, passes=passes)
    n_out = len(spec)
    for calls in ([False] if args.no_calls else [False, True]):
        data, info = encode_track(ir, src, side, use_calls=calls)
        dec = decode_track(data, n_out)
        d = first_diff(spec, dec)
        tag = "calls" if calls else "flat"
        stats[tag] = dict(info, total=len(data), exact=d is None)
        print(f"{tag:5s}: {len(data):6d} B  (header+inst {info['header']}, "
              f"body {info['body']}, {info['calls']} CALLs)  "
              f"decode==spec over {n_out} frames: "
              f"{'PASS' if d is None else 'FAIL'}")
        if d is not None:
            ok = False
            print(f"   first diff at frame {d[0]} voice {d[1]}:\n"
                  f"   spec   {d[2]}\n   decode {d[3]}")
        if args.player and (calls or args.no_calls):
            pd = player_check(data, n_out)
            stats["player_exact"] = pd is None
            print(f"6502 player == decode over {n_out} frames: "
                  f"{'PASS' if pd is None else 'FAIL'}")
            if pd is not None:
                ok = False
                print(f"   first diff at frame {pd[0]} voice {pd[1]}:\n"
                      f"   decode {pd[2]}\n   6502   {pd[3]}")
        if args.out and (calls or args.no_calls):
            with open(args.out, "wb") as f:
                f.write(data)

    if args.psid:
        legacy = render_timeline(ir, src, side, legacy=True)
        cap = split_raw(psid_raw(args.psid, frames))
        d = first_diff(legacy, cap)
        stats["legacy_exact"] = d is None
        print(f"legacy render == pipeline PSID (6502, raw writes): "
              f"{'PASS' if d is None else 'FAIL'}")
        if d is not None:
            ok = False
            print(f"   first diff at frame {d[0]} voice {d[1]}:\n"
                  f"   legacy {d[2]}\n   psid   {d[3]}")

    if args.stats_json:
        with open(args.stats_json, "w") as f:
            json.dump(stats, f, indent=2)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
