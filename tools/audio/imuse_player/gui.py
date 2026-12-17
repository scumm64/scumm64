#!/usr/bin/env python3
"""iMUSE player GUI: listen to every song of a v5 SCUMM game, live, and poke
its interactive music the way the game's scripts do.

    python3 -m imuse_player.gui            # then open http://127.0.0.1:5066

Audio is pulled, not pushed: the page asks /api/pull for the next block of
samples, the server advances the emulator (iMUSE -> AdLib driver -> Nuked
OPL) by exactly that many samples, and the page queues them in Web Audio
about 0.3 s ahead.  The browser's playback clock therefore drives the
emulator: no drift, no background thread, and pausing the stream freezes the
music where it is.  Every control goes through IMuse.do_command (the
doCommand codes the scripts use), so what you hear is what that command
does in-game.

Song labels come from the script census (rooms whose scripts start the song)
plus the few names ScummVM's MI2 workarounds give (imuse.cpp comments).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import struct
import sys
import threading
from pathlib import Path

from flask import Flask, Response, jsonify, request, send_file

from . import census as census_mod
from . import runner as runner_mod
from . import smf
from . import switching as sw
from .imuse import TICKS_PER_BEAT, Renderer
from .render import song_loader
from .resources import DEFAULT_DIR, Game
from .transitions import Transitions

HERE = Path(__file__).resolve().parent

# Names ScummVM's iMUSE source gives MI2 songs (imuse.cpp workaround comments).
KNOWN_NAMES = {"monkey2": {100: "Captain Dread's map", 101: "Woodtick",
                           107: "Map of Scabb Island", 113: "Guard Kiosk / Mardi Grass",
                           115: "Map of Booty Island", 118: "Ville de la Booty",
                           183: "Rapp's ashes flourishes"}}

app = Flask(__name__)


class Session:
    def __init__(self, game_dir):
        self.game_dir = game_dir
        self.game = Game(game_dir)
        self.stem = sorted(Path(game_dir).glob("*.000"))[0].stem.lower()
        self.load = song_loader(self.game)
        self.census = census_mod.load(game_dir)
        self.trans = Transitions(self.game, self.census)
        self.labels = self.trans.room_labels(self.census)
        self.lock = threading.Lock()
        self.rate = 44100
        self.reset()

    def reset(self):
        self.r = Renderer(self.load, self.rate)
        self.pending = None           # leftover int16 frames from the last callback
        self.log_pos = 0
        self.frames = 0

    # -- audio + state
    def pull(self, frames):
        import numpy as np
        out = []
        have = 0
        if self.pending is not None:
            out.append(self.pending)
            have = len(self.pending)
            self.pending = None
        while have < frames:
            chunk = self.r.step()
            out.append(chunk)
            have += len(chunk)
        pcm = np.concatenate(out) if out else np.zeros((0, 2), dtype=np.int16)
        if len(pcm) > frames:
            self.pending = pcm[frames:]
            pcm = pcm[:frames]
        self.frames += len(pcm)
        return pcm

    def state(self):
        im = self.r.imuse
        players = []
        for p in im.players:
            if not p.active:
                continue
            tr, beat, tick = p.position()
            h = p.hook
            hooks = {}
            if h.jump[0] or h.jump[1]:
                hooks["jump"] = list(h.jump)
            if h.transpose:
                hooks["transpose"] = h.transpose
            for name, arr in (("part_onoff", h.part_onoff), ("part_volume", h.part_volume),
                              ("part_program", h.part_program),
                              ("part_transpose", h.part_transpose)):
                nz = {c: v for c, v in enumerate(arr) if v}
                if nz:
                    hooks[name] = nz
            parts = sorted(({"chan": q.chan, "on": q.on, "vol": q.vol, "pri": q.pri_eff,
                             "transpose": q.transpose, "has_mc": q.mc is not None,
                             "instr": q._instr_valid()} for q in p.parts),
                           key=lambda x: x["chan"])
            players.append(dict(id=p.id, track=tr, beat=beat, tick=tick, speed=p.speed,
                                volume=p.volume, priority=p.priority,
                                transpose=p.transpose, detune=p.detune,
                                loop=p.loop_counter, fading=p.is_fading_out(),
                                loop_to=[p.loop_to_beat, p.loop_to_tick],
                                loop_from=[p.loop_from_beat, p.loop_from_tick],
                                faders=[dict(param=f.param, state=f.state, left=f.cntdwn)
                                        for f in p.faders if f.param],
                                hooks=hooks, parts=parts))
        voices = []
        for v in self.r.driver.voices:
            owner = None
            if v.part:
                for p in im.players:
                    for q in p.parts:
                        if q.mc is v.part:
                            owner = (p.id, q.chan)
            voices.append(dict(on=bool(v.part), note=v.note if v.part else None,
                               song=owner[0] if owner else None,
                               chan=owner[1] if owner else None))
        events = im.event_log[self.log_pos:]
        self.log_pos = len(im.event_log)
        if len(im.event_log) > 5000:            # keep the log bounded
            del im.event_log[:4000]
            self.log_pos -= 4000
        return dict(time=self.frames / self.rate, players=players, voices=voices,
                    queue=im.pending_queue(), trigger_count=im.trigger_count,
                    sound_result=im.sound_result,
                    events=[dict(t=round(t / 250, 2), sound=s, kind=k,
                                 data={kk: (vv if not isinstance(vv, (list, tuple)) else list(vv))
                                       for kk, vv in d.items()}) for t, s, k, d in events],
                    warnings=im.warnings[-5:])

    # -- song metadata
    def song_list(self):
        names = KNOWN_NAMES.get(self.stem, {})
        rooms_by_script = {s["key"]: s["room_name"] for s in self.census["scripts"]}
        out = []
        for sid, s in sorted(self.game.sounds.items()):
            if not s.adl:
                continue
            song = self.load(sid)
            f = smf.summarize(song)
            interactive = bool(set(f["jump"]) - {0} or set(f["part"]) - {0}
                               or f["other"] or f["markers"])
            refs = self.census["songs"].get(str(sid), {})
            rooms = self.labels.get(sid, [])
            if not rooms:                    # only global scripts: say which
                rooms = sorted({r["script"] for lst in refs.values() for r in lst
                                if r["script"].startswith("SC_")})[:2]
                rooms = ["via " + r for r in rooms]
            beats = max((t[-1].tick for t in song.tracks if t), default=0) // TICKS_PER_BEAT
            out.append(dict(id=sid, name=names.get(sid, ""), rooms=rooms[:4],
                            tracks=len(song.tracks), beats=beats, interactive=interactive,
                            refs=sum(len(v) for v in refs.values())))
        return out

    def song_detail(self, sid):
        song = self.load(sid)
        tracks = []
        for ti, tr in enumerate(song.tracks):
            evs = []
            for e in tr:
                k = e.kind
                if k == "hook_jump":
                    evs.append(dict(tick=e.tick, kind="jump", hook=e.data["hook"],
                                    to=[e.data["track"], e.data["beat"], e.data["tick"]]))
                elif k.startswith("hook_"):
                    evs.append(dict(tick=e.tick, kind=k[5:], hook=e.data["hook"], chan=e.chan,
                                    value=e.data.get("value")))
                elif k == "marker":
                    evs.append(dict(tick=e.tick, kind="marker", ids=e.data["ids"]))
                elif k in ("loop", "loop_end"):
                    evs.append(dict(tick=e.tick, kind=k, **e.data))
            chans = sorted({e.chan for e in tr if e.kind == "note_on"})
            tracks.append(dict(index=ti, length=tr[-1].tick if tr else 0, events=evs,
                               chans=chans))
        return dict(id=sid, mdhd=song.mdhd, ticks_per_beat=TICKS_PER_BEAT,
                    tracks=tracks, scripts=self.song_scripts(sid),
                    controls=self.script_controls(sid))

    def script_controls(self, sid):
        """What the game's scripts do to this song's hooks and loop:
        [dict(cmd, args, script, offset)] for set_hook / set_loop /
        clear_loop, from the census (straight-line operand values)."""
        out = []
        for s in self.census["scripts"]:
            for op in s["ops"]:
                if op["kind"] != "kludge":
                    continue
                for c in op["commands"]:
                    a = c["args"]
                    if a and a[0] == 271:          # an enqueued command
                        a = a[1:]
                    if len(a) < 2 or a[1] != sid:
                        continue
                    name = census_mod.command_name(a[0])
                    if name in ("set_hook", "set_loop", "clear_loop"):
                        out.append(dict(cmd=name, args=a, script=s["key"],
                                        room_name=s["room_name"], offset=c["offset"]))
        return out

    def song_scripts(self, sid):
        """Script operations that concern song `sid`, per script, as runnable
        actions: a kludge batch (its commands, flushed together) or a plain
        start/stop."""
        out = []
        for s in self.census["scripts"]:
            acts = []
            for op in s["ops"]:
                if op["kind"] == "kludge":
                    if any(sid in census_mod._songs_of(c["args"]) for c in op["commands"]):
                        acts.append(dict(kind="batch", offset=op["offset"],
                                         result_reads=op["result_reads"],
                                         commands=[dict(args=c["args"], arg_text=c["arg_text"],
                                                        text=c["text"], guess=c["guess"],
                                                        offset=c["offset"])
                                                   for c in op["commands"]]))
                elif op.get("sound") == sid:
                    acts.append(dict(kind=op["kind"], offset=op["offset"], text=op["text"]))
            if acts:
                out.append(dict(key=s["key"], room=s["room"], room_name=s["room_name"],
                                actions=acts))
        return out

    def song_meta(self, sid):
        song = self.load(sid)
        return sw.song_meta(song, sid) if song is not None else None

    def _roll(self, recipe):
        """Batches with random arguments rolled (as the game would)."""
        import random
        out = []
        for b, rg in zip(recipe["batches"], recipe.get("ranges", [{}] * len(recipe["batches"]))):
            b = [list(c) for c in b]
            for ci, r in rg.items():
                for ai, (lo, hi) in r.items():
                    b[int(ci)][int(ai)] = random.randint(lo, hi)
            out.append(b)
        return out

    def switch(self, f, t):
        direct, other = self.trans.between(f, t)
        F = self.song_meta(f) if f is not None else None
        slim = lambda r: {k: r[k] for k in ("script", "room", "room_name", "args", "source",
                                              "batches", "ranges", "text", "unresolved",
                                              "starts", "touches")}
        out = dict(frm=F, to=self.song_meta(t), direct=[slim(r) for r in direct],
                   other=[slim(r) for r in other[:12]], other_total=len(other))
        playing = F is not None and self.r.imuse.find_player(f) is not None
        for r in out["direct"]:
            # run the script itself on a copy of the engine: its status checks
            # get real answers, so the batches shown are the ones it would send
            if playing:
                v = sw.simulate_script(self, self.trans.program(r["script"]), r["args"], f, t)
                r["batches"], r["ranges"] = v["batches"], [{} for _ in v["batches"]]
                r["verdict"] = sw.verdict_text(v, f, t) + " (one random roll)" * any(
                    rg for rg in self.trans_ranges(r))
        o, v = sw.suggest(self, F, t)        # simulations lock only to clone
        out["suggest"] = {k: o[k] for k in ("when", "end", "start")}
        out["suggest_verdict"] = sw.verdict_text(v, f, t) if v else ""
        out["from_playing"] = playing
        return out

    def trans_ranges(self, r):
        for x in self.trans.recipes:
            if x["script"] == r["script"] and x["args"] == r["args"]:
                return x["ranges"]
        return []

    def compose(self, f, t, options):
        F = self.song_meta(f) if f is not None else None
        cmds = sw.compose(F, t, options)
        if F is None or self.r.imuse.find_player(f) is not None:
            verdict = sw.verdict_text(sw.simulate(self, [cmds], f, t), f, t)
        else:
            verdict = "%d is not playing: its markers never come" % f
        return dict(commands=cmds, verdict=verdict)

    def runner_info(self, key):
        prog = self.trans.program(key)
        rooms = self.trans.names
        params = []
        for k in prog.params():
            vals = prog.tested[k]
            hint = all(v in rooms or v in (-1, 0) for v in vals) and sum(v in rooms for v in vals) >= 2
            params.append(dict(key=k, name=runner_mod.var_name(k), values=vals,
                               labels={str(v): rooms[v] for v in vals if hint and v in rooms}))
        return dict(key=key, params=params,
                    state=[dict(key=k, name=runner_mod.var_name(k)) for k in prog.state_vars()],
                    callers=self.trans.callers(key))

    def run_script(self, key, args, state, choices, live):
        prog = self.trans.program(key)
        im = self.r.imuse
        execute = is_running = None
        if live:
            def execute(batch):
                for c in batch:
                    im.sound_kludge(*[0 if v is None else int(v) for v in c])
                return im.sound_kludge(-1) or []
            is_running = lambda s: im.sound_status(s)
        r = runner_mod.run(prog, args, state, choices, execute, is_running)
        for b in r["batches"]:
            b["text"] = [census_mod.describe(c) for c in b["commands"]]
        return r

    def script_text(self, key):
        for s in self.census["scripts"]:
            if s["key"] == key:
                return s.get("descumm") or ""
        return ""


S = None


@app.get("/")
def index():
    return send_file(HERE / "gui.html")


@app.get("/api/songs")
def api_songs():
    return jsonify(game=S.stem, songs=S.song_list())


@app.get("/api/song/<int:sid>")
def api_song(sid):
    return jsonify(S.song_detail(sid))


@app.get("/api/script/<path:key>")
def api_script(key):
    return jsonify(key=key, text=S.script_text(key))


@app.get("/api/switch")
def api_switch():
    f = request.args.get("from")
    return jsonify(S.switch(int(f) if f not in (None, "", "none") else None,
                            int(request.args["to"])))


@app.post("/api/compose")
def api_compose():
    """{"from": id|null, "to": id, "options": {...}} -> commands + verdict
    (switching.compose, checked by simulation on a copy of the engine)."""
    b = request.get_json(force=True)
    f = b.get("from")
    return jsonify(S.compose(None if f in (None, "", "none") else int(f), int(b["to"]),
                             b.get("options", {})))


@app.post("/api/simulate")
def api_simulate():
    b = request.get_json(force=True)
    f = b.get("from")
    f = None if f in (None, "", "none") else int(f)
    v = sw.simulate(S, b["batches"], f, int(b["to"]))
    return jsonify(dict(v, text=sw.verdict_text(v, f, int(b["to"]))))


@app.get("/api/runner/<path:key>")
def api_runner(key):
    return jsonify(S.runner_info(key))


@app.post("/api/run")
def api_run():
    """{"key": script, "args": [...], "state": {"bit:259": 1}, "choices":
    {"588": true}, "live": bool} -> the batches the script sends (and, when
    live, sends them to the engine with real query results)."""
    b = request.get_json(force=True)
    args = [None if v in (None, "") else int(v) for v in b.get("args", [])]
    state = {k: (None if v in (None, "") else int(v)) for k, v in b.get("state", {}).items()}
    choices = {int(k): bool(v) for k, v in b.get("choices", {}).items()}
    with S.lock:
        r = S.run_script(b["key"], args, state, choices, bool(b.get("live")))
    return jsonify(r)


@app.get("/api/pull")
def api_pull():
    frames = max(256, min(16384, int(request.args.get("frames", 4096))))
    with S.lock:
        pcm = S.pull(frames)
        st = json.dumps(S.state()).encode()
    body = struct.pack("<I", len(st)) + st + pcm.tobytes()
    return Response(body, mimetype="application/octet-stream",
                    headers={"Cache-Control": "no-store"})


@app.post("/api/cmd")
def api_cmd():
    """{"kludge": [[a0, a1, ...], ...]}  -> queued and flushed as one batch;
    {"reset": true} -> fresh engine."""
    body = request.get_json(force=True)
    with S.lock:
        if body.get("reset"):
            S.reset()
            return jsonify(ok=True, results=[])
        im = S.r.imuse
        for args in body.get("kludge", []):
            im.sound_kludge(*[int(v) for v in args])
        results = im.sound_kludge(-1) or []
    return jsonify(ok=True, results=results, sound_result=S.r.imuse.sound_result)


def main(argv=None):
    global S
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--game-dir", default=DEFAULT_DIR)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5066)
    a = ap.parse_args(argv)
    S = Session(a.game_dir)
    print("\n  open  http://%s:%d\n" % (a.host, a.port))
    app.run(host=a.host, port=a.port, debug=False, threaded=True)


if __name__ == "__main__":
    sys.exit(main())
