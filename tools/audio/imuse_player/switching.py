#!/usr/bin/env python3
"""Switching between songs: a composer, a simulator that checks a switch
before it is made, and a default picked by trying candidates.

compose(meta_from, to, options) -> doCommand list.  options:
  when   "now" | "m:<id>"            act now, or when FROM plays marker <id>
  end    "play" | "cut" | "fade:<s>" | "hook:<id>" | "jump:<track>"
         what FROM does: keep playing, stop, fade out over <s> s, arm its
         jump hook <id> (only fires where the song has that hook *later*),
         or jump to <track> -- an ending track -- entered at its first
         note, on the trigger marker's phase within the beat so the rhythm
         carries on (MI2's Woodtick songs: endings start 4.400, marker 1 at
         5.000; SC_096 jumps 101 to (k, 4, 400) from marker 0 at x.400)
  start  "with" | "m:<id>"           start TO at that moment, or when FROM
                                     later plays marker <id>
  to_hook "none" | "j:<id>" | "p:<id>:<c,c>"  arm a hook on TO once started

simulate(engine, batches, frm, to): deep-copies the live engine (sharing
the parsed songs, no OPL chip), applies the batches, runs it silently and
reports when TO starts and FROM stops.  ~25 ms per 20 s of music.

suggest(engine, meta_from, to): tries candidates in order of grace and
returns the first that works -- (1) at a marker, end FROM through its own
hooks, then through a jump to an ending track, start TO at a later marker;
(2) at a marker, cut and start; (3) crossfade now; (4) hard cut.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import copy

from .adlib_driver import OPL_CALLBACK_HZ
from . import smf

TPB = 480


def song_meta(song, sid):
    f = smf.summarize(song)
    tracks = []
    for ti, tr in enumerate(song.tracks):
        notes = [e.tick for e in tr if e.kind == "note_on"]
        mk = [e for e in tr if e.kind == "marker"]
        first = min([t for t in (notes[:1] + [m.tick for m in mk[:1]])] or [0])
        tracks.append(dict(index=ti, first=first, end=tr[-1].tick if tr else 0,
                           markers=sorted({i for m in mk for i in m.data["ids"]})))
    phase = {}
    for tr in song.tracks:
        for e in tr:
            if e.kind == "marker":
                for i in e.data["ids"]:
                    phase.setdefault(i, e.tick % TPB)
    return dict(id=sid, markers=sorted(f["markers"]),
                jump_hooks=sorted(h for h in f["jump"] if h),
                part_hooks={str(h): sorted(c) for h, c in f["part"].items() if h},
                tracks=tracks, marker_phase={str(k): v for k, v in phase.items()},
                endings=[t["index"] for t in tracks if t["index"] > 0 and t["markers"]])


def jump_target(meta, track, when):
    """(beat, tick) to enter `track` so that its first note lands in time."""
    first = meta["tracks"][track]["first"]
    phase = meta["marker_phase"].get(when[2:], 0) if when.startswith("m:") else 0
    b = (first - phase) // TPB
    if b < 0:
        return 1, first
    return b + 1, phase


def compose(F, T, o):
    """F: meta of the FROM song (or None), T: TO song id, o: options."""
    o = dict(dict(when="now", end="play", start="with", to_hook="none"), **o)
    end, start = [], [[9, T], [8, T]]
    if F is not None:
        f = F["id"]
        e = o["end"]
        if e == "cut":
            end.append([9, f])
        elif e.startswith("fade:"):
            end.append([269, f, 0, round(float(e[5:]) * 60)])
        elif e.startswith("hook:"):
            end.append([268, f, 0, int(e[5:])])
        elif e.startswith("jump:"):
            k = int(e[5:])
            beat, tick = jump_target(F, k, o["when"])
            end.append([263, f, k, beat, tick])
    h = o["to_hook"]
    if h.startswith("j:"):
        start.append([268, T, 0, int(h[2:])])
    elif h.startswith("p:"):
        _, hid, chans = h.split(":")
        start += [[268, T, 2, int(hid), int(c)] for c in chans.split(",")]
    q = lambda c: [271] + c
    out = []
    if F is None or o["when"] == "now":
        out += end
        if o["start"] == "with" or F is None:
            out += start
    else:
        out += [[270, F["id"], int(o["when"][2:])]] + [q(c) for c in end]
        if o["start"] == "with":
            out += [q(c) for c in start]
        out.append([271, -1])
    if F is not None and o["start"].startswith("m:"):
        out += [[270, F["id"], int(o["start"][2:])]] + [q(c) for c in start] + [[271, -1]]
    return out


def clone(engine):
    """Copy of the live driver + iMUSE without the OPL chip, sharing the
    parsed songs (immutable) and starting with empty logs."""
    r = engine.r
    im = r.imuse
    memo = {id(r.chip): None, id(im.event_log): [], id(im.marker_log): [],
            id(im.warnings): []}
    for song in getattr(engine.load, "cache", {}).values():
        if song is not None:
            memo[id(song)] = song
            memo[id(song.tracks)] = song.tracks
    lock = getattr(engine, "lock", None)
    if lock is not None:
        with lock:                        # only the copy needs the live engine
            drv = copy.deepcopy(r.driver, memo)
    else:
        drv = copy.deepcopy(r.driver, memo)
    return drv, drv.timer_proc.__self__


def simulate(engine, batches, frm, to, seconds=30):
    """Run `batches` on a copy of the engine.  Returns dict(ok, to_start,
    from_stop, events, pending): seconds from now (None = not within the
    window).  ok = TO started and, if FROM was playing and is meant to end,
    FROM stopped."""
    drv, im = clone(engine)
    was_playing = frm is not None and im.find_player(frm) is not None
    for b in batches:
        for c in b:
            im.sound_kludge(*[0 if v is None else v for v in c])
        im.sound_kludge(-1)
    return _advance(drv, im, was_playing, frm, to, seconds)


def simulate_script(engine, prog, args, frm, to, seconds=30):
    """Run a script (runner.run, live mode) on a copy of the engine, so its
    status checks get real answers and its random values are rolled, then
    let the music play on.  Returns the simulate() dict plus `batches`, the
    commands the script actually sent."""
    from .runner import run
    drv, im = clone(engine)
    was_playing = frm is not None and im.find_player(frm) is not None

    def execute(batch):
        for c in batch:
            im.sound_kludge(*[0 if v is None else v for v in c])
        return im.sound_kludge(-1) or []
    r = run(prog, args, execute=execute, is_running=im.sound_status)
    v = _advance(drv, im, was_playing, frm, to, seconds)
    v["batches"] = [b["commands"] for b in r["batches"]]
    return v


def _advance(drv, im, was_playing, frm, to, seconds):
    t_to = 0.0 if im.find_player(to) and (frm is None or im.find_player(frm) is None or True) else None
    if t_to is not None and not any(e[2] == "started" and e[1] == to for e in im.event_log):
        t_to = None                         # it was already playing: not a start
    t_from = None if was_playing and im.find_player(frm) else (0.0 if was_playing else None)
    n = int(seconds * OPL_CALLBACK_HZ)
    for k in range(1, n + 1):
        drv.onTimer()
        if t_to is None and any(e[2] == "started" and e[1] == to for e in im.event_log):
            t_to = k / OPL_CALLBACK_HZ
        if was_playing and t_from is None and im.find_player(frm) is None:
            t_from = k / OPL_CALLBACK_HZ
        if t_to is not None and (not was_playing or t_from is not None):
            break
    events = [dict(t=round(t / OPL_CALLBACK_HZ, 2), sound=s, kind=kd)
              for t, s, kd, _ in im.event_log if kd in ("trigger_fired", "jump", "started", "stopped")]
    return dict(ok=t_to is not None and im.find_player(to) is not None,
                to_start=t_to, from_stop=t_from, events=events[:40],
                pending=im.pending_queue())


def verdict_text(v, frm, to):
    if not v["ok"]:
        if v["to_start"] is None:
            p = v["pending"][0] if v["pending"] else None
            why = " (still waiting for song %d to play marker %d)" % (p[1], p[2]) \
                if p and p[0] == "trigger" else ""
            return "✗ %d never starts within 30 s%s" % (to, why)
        return "✗ %d starts but stops again" % to
    s = "✓ %d starts in %.1f s" % (to, v["to_start"])
    if frm is not None:
        if v["from_stop"] is None:
            s += ", %d keeps playing" % frm
        else:
            d = v["from_stop"] - v["to_start"]
            s += ", %d ends %s" % (frm, "with it" if abs(d) < 0.05 else
                                   "%.1f s %s" % (abs(d), "later" if d > 0 else "earlier"))
    return s


def candidates(F, T):
    """Composer options in order of preference."""
    if F is None:
        return [dict(when="now", end="play", start="with")]
    out = []
    marks = F["markers"]
    for m in marks:
        starts = ["m:%d" % x for x in marks if x != m] + ["m:%d" % m, "with"]
        for end in ["hook:%d" % h for h in F["jump_hooks"]] + ["jump:%d" % k for k in F["endings"]]:
            out += [dict(when="m:%d" % m, end=end, start=s, tier=1) for s in starts]
    out += [dict(when="m:%d" % m, end="cut", start="with", tier=2) for m in marks]
    out.append(dict(when="now", end="fade:2", start="with", tier=3))
    out.append(dict(when="now", end="cut", start="with", tier=4))
    return out


def suggest(engine, F, T, seconds=1.5):
    """First candidate whose simulation works (TO starts, FROM ends).  The
    graceful tier-1 search gets about `seconds` of wall time; the simple
    fallbacks are always tried after it."""
    import time
    if F is None or engine.r.imuse.find_player(F["id"]) is None:
        o = dict(when="now", end="cut" if F else "play", start="with", tier=4)
        return o, None
    t0 = time.time()
    for o in candidates(F, T):
        if o["tier"] == 1 and time.time() - t0 > seconds:
            continue
        v = simulate(engine, [compose(F, T, o)], F["id"], T, seconds=20)
        if v["ok"] and v["from_stop"] is not None:
            return o, v
    o = dict(when="now", end="cut", start="with", tier=4)
    return o, simulate(engine, [compose(F, T, o)], F["id"], T)
