#!/usr/bin/env python3
"""Render an iMUSE song to WAV through the ported driver chain
(iMUSE -> AdLib driver -> Nuked OPL), optionally setting hooks or starting
and stopping sounds at given times.

    python3 -m imuse_player.render 101 woodtick.wav --seconds 60
    python3 -m imuse_player.render 106 out.wav --hook 0:jump=3
    python3 -m imuse_player.render 117 out.wav --hook 20:part=1:4 --seconds 40

--hook T:CLASS=VALUE[:CHAN] sets a hook T seconds after the start (0 = right
after startSound, which clears the hooks).  CLASS is jump, transpose, part,
volume, program or ptranspose (HookDatas::set classes 0-5); CHAN 16 = all.
--start T:ID / --stop T:ID start or stop another sound at T seconds.
--cmd T:A0,A1,... queues a soundKludge command at T seconds; all --cmd at the
same T are flushed together (soundKludge(-1)), as a script would.  A0 is
param << 8 | cmd, e.g. 268 = 1/12 set hook, 270 = 1/14 enqueue trigger,
271 = 1/15 enqueue command, 269 = 1/13 volume fade, 8 = start, 9 = stop.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import collections
import argparse
import sys
import wave

from .imuse import Renderer
from .resources import DEFAULT_DIR, Game
from .smf import parse_song

HOOK_CLASSES = {"jump": 0, "transpose": 1, "part": 2, "volume": 3,
                "program": 4, "ptranspose": 5}


def song_loader(game):
    cache = {}

    def load(sid):
        if sid not in cache:
            s = game.sounds.get(sid)
            cache[sid] = parse_song(s.adl, sid) if s and s.adl else None
        return cache[sid]
    load.cache = cache                   # switching.clone shares parsed songs
    return load


def write_wav(path, samples, rate):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())


def parse_hook(spec, sound):
    t, rest = spec.split(":", 1)
    cls, val = rest.split("=", 1)
    chan = 0
    if ":" in val:
        val, chan = val.split(":")
    cls_n, val_n, chan_n = HOOK_CLASSES[cls], int(val), int(chan)

    def act(im):
        p = im.find_player(sound)
        if p:
            p.hook.set(cls_n, val_n, chan_n)
            im.log_event(sound, "set_hook", cls=cls, value=val_n, chan=chan_n)
    return float(t), act


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("sound", type=int)
    ap.add_argument("out")
    ap.add_argument("--game-dir", default=DEFAULT_DIR)
    ap.add_argument("--seconds", type=float, default=90)
    ap.add_argument("--rate", type=int, default=44100)
    ap.add_argument("--hook", action="append", default=[])
    ap.add_argument("--start", action="append", default=[])
    ap.add_argument("--stop", action="append", default=[])
    ap.add_argument("--cmd", action="append", default=[])
    ap.add_argument("--log", action="store_true", help="print jumps/markers/stops")
    a = ap.parse_args(argv)

    r = Renderer(song_loader(Game(a.game_dir)), a.rate)
    if not r.imuse.start_sound(a.sound):
        sys.exit("sound %d has no ADL data" % a.sound)
    acts = [parse_hook(h, a.sound) for h in a.hook]
    for spec in a.start:
        t, sid = spec.split(":")
        acts.append((float(t), lambda im, s=int(sid): im.start_sound(s)))
    for spec in a.stop:
        t, sid = spec.split(":")
        acts.append((float(t), lambda im, s=int(sid): im.stop_sound(s)))
    batches = collections.OrderedDict()
    for spec in a.cmd:
        t, items = spec.split(":", 1)
        batches.setdefault(float(t), []).append([int(v) for v in items.split(",")])

    def run_batch(cmds):
        def act(im):
            for c in cmds:
                im.sound_kludge(*c)
            im.sound_kludge(-1)
        return act
    acts += [(t, run_batch(c)) for t, c in batches.items()]
    pcm = r.render(a.seconds, acts)
    write_wav(a.out, pcm, a.rate)
    peak = int(abs(pcm.astype("int32")).max()) if len(pcm) else 0
    print("%s: %.1f s, peak %d" % (a.out, len(pcm) / a.rate, peak))
    if r.driver.oob_reads:
        print("note: %d out-of-range volume-table reads (emulated as 0)" % r.driver.oob_reads)
    for w in r.imuse.warnings[:10]:
        print("warning:", w)
    if a.log:
        for tick, sid, kind, kw in r.imuse.event_log:
            print("%7.2f s  sound %d  %s %s" % (tick / 250, sid, kind,
                                                 " ".join("%s=%s" % x for x in kw.items())))


if __name__ == "__main__":
    sys.exit(main())
