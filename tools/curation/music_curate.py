#!/usr/bin/env python3
"""
SCUMM64 music-curation GUI — pick which AdLib channels the three SID voices
play, fix what the automatic downmix gets wrong, and hear it at once.

    python3 tools/curation/music_curate.py            # then open http://127.0.0.1:5065

Per track you get:
  - the ORIGINAL AdLib music (ScummVM's Player_AD on the Nuked OPL emulator,
    tools/audio/adlib_music_render.py), whole, soloed per channel, or restricted
    to the channels/notes you kept;
  - the SID result (curated downmix -> PSID -> sidplayfp), whole or per voice;
  - a channel table: which voices each channel may use and at what
    priority, plus waveform / octave / ADSR overrides;
  - a piano roll of every source note coloured by what happened to it
    (kept, shortened, cut, dropped, removed); click a note to remove it.

WRITE SCOPE — deliberately narrow.  This app writes exactly ONE file,
`data/<game>/music_curation.json` (schema: tools/audio/music_curation.py).  It never
touches the cart's tracks.json or the shipped PSIDs.  Audio renders go to
`data/<game>/music_previews/cache/` (gitignored).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import hashlib
import json
import sys
import threading
import traceback
from pathlib import Path

_TOOLS = TOOLS
sys.path.insert(0, str(_TOOLS))

from flask import Flask, jsonify, request, send_file, send_from_directory  # noqa: E402
from werkzeug.exceptions import HTTPException                              # noqa: E402

import adlib_clock                               # noqa: E402
import adlib_music_render as amr                 # noqa: E402
import imuse_ir                                  # noqa: E402
import music_curation as mc                      # noqa: E402
import opl_nuked                                 # noqa: E402
from game_paths import GamePaths, add_game_arg   # noqa: E402
import curate_games                              # noqa: E402

app = Flask(__name__, static_folder=None)
STATE = {}
curate_games.install(app, lambda: STATE["gp"].game if "gp" in STATE else None)
LOCK = threading.Lock()
LOOP_EXTRA_S = 8.0          # looping tracks: play past the seam


@app.errorhandler(Exception)
def _json_errors(e):
    code = getattr(e, "code", 500)
    if code == 500 and not isinstance(e, HTTPException):
        app.logger.exception("unhandled error")
        return jsonify({"error": f"{type(e).__name__}: {e}",
                        "traceback": traceback.format_exc()[-3000:]}), 500
    return jsonify({"error": getattr(e, "description", str(e))}), code


def base() -> Path:
    return STATE["gp"].base


def cache_dir() -> Path:
    d = base() / "music_previews" / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def track(sid: int):
    t = STATE["tracks"].get(sid)
    if not t:
        raise KeyError(f"no music track {sid}")
    return t


def ir_of(t, trk: int = 0):
    """The IR of one SMF track of an iMUSE song; everything else has track 0."""
    cache = t.setdefault("irdata", {})
    if trk not in cache:
        cache[trk] = mc.load_ir(t, trk)
    return cache[trk]


def trk_arg() -> int:
    return int(request.args.get("trk", 0))


def seconds_for(ir) -> float:
    extra = LOOP_EXTRA_S if ir["header"]["looping"] else 1.5
    return mc.track_seconds(ir, extra)


def auto_entry(sid, ir):
    p = mc.downmix_path(base())
    cfg = json.loads(p.read_text()).get(str(sid)) if p.exists() else None
    return mc.default_entry(ir, cfg)


@app.get("/")
def index():
    r = send_from_directory(_TOOLS / "curation", "music_curate_ui.html")
    r.headers["Cache-Control"] = "no-store, must-revalidate"
    return r


@app.get("/api/tracks")
def api_tracks():
    cur = mc.load_curation(base())["tracks"]
    rows = []
    for sid, t in STATE["tracks"].items():
        rows.append({"id": sid, "name": t["name"], "room": t["room"],
                     "dups": t["dups"], "curated": str(sid) in cur})
    return jsonify({"tracks": rows, "reference": STATE["reference"]})


def notes_payload(ir, entry):
    _ev, notes = mc.simulate(ir, entry)
    # A declared clock (Loom) changes tempo mid-track: place notes on it, as
    # the SID frames and the AdLib reference do.  The average rate
    # (sec_per_unit) drifted the roll up to 8 s off the audio on long songs.
    clk = adlib_clock.clock_of(ir)
    spu = mc.sec_per_unit(ir)

    def sec(t):
        return round(clk.sec(t) if clk is not None else t * spu, 4)
    return {"notes": [{"ch": n["ch"], "k": n["k"], "note": n["note"],
                       "t0": sec(n["t0"]), "t1": sec(n["t1"]),
                       "end": None if n["end"] is None else sec(n["end"]),
                       "status": n["status"], "voice": n["voice"]} for n in notes],
            "stats": mc.summarize(notes)}


@app.get("/api/track/<int:sid>")
def api_track(sid):
    t = track(sid)
    trk = trk_arg()
    ir = ir_of(t, trk)
    cur = mc.load_curation(base())["tracks"].get(str(sid))
    entry = mc.normalize(cur) if cur else auto_entry(sid, ir)
    info = mc.entry_channel_info(ir, entry)
    return jsonify({
        "id": sid, "name": t["name"], "room": t["room"], "dups": t["dups"],
        "looping": ir["header"]["looping"],
        "duration": round(mc.track_seconds(ir), 2),
        "true_duration": round(mc.true_seconds(ir), 2),
        "curated": cur is not None,
        "entry": entry,
        "auto_entry": auto_entry(sid, ir_of(t, 0)),
        "trk": trk,
        "unmodelled": ir.get("unmodelled", []),
        "smf_tracks": (imuse_ir.track_rows(imuse_ir.load_song(t["ad"], sid))
                       if t.get("format") == "imuse" else []),
        "channels": [info[c] for c in sorted(info)],
        **notes_payload(ir, entry),
    })


@app.post("/api/track/<int:sid>/simulate")
def api_simulate(sid):
    ir = ir_of(track(sid), trk_arg())
    return jsonify(notes_payload(ir, request.get_json()["entry"]))


def _key(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


@app.post("/api/track/<int:sid>/render")
def api_render(sid):
    """{what: 'sid'|'orig', entry, solo: [ch]|null, kept_only: bool,
        mute_voices: [1..3]} -> {url}"""
    req = request.get_json()
    t = track(sid)
    trk = int(req.get("trk", 0))
    ir = ir_of(t, trk)
    what = req.get("what", "sid")
    entry = mc.normalize(req.get("entry") or auto_entry(sid, ir_of(t, 0)))
    secs = seconds_for(ir)
    if what == "orig":
        if not STATE["reference"]:
            return jsonify({"error": "no AdLib reference: ScummVM source not "
                                     "found (set SCUMMVM_SRC)"}), 400
        mute, removed = set(), set()
        solo = req.get("solo")
        if solo:
            mute = set(range(16)) - {mc.base_channel(entry, int(c)) for c in solo}
        elif req.get("kept_only"):
            routed = {mc.base_channel(entry, c) for v in mc.VOICES for c in entry["voices"][v]}
            mute = set(range(16)) - routed
            removed = {(mc.base_channel(entry, c), k) for c, k in mc.removed_notes(entry, trk)}
        clock = ir.get("adlib_clock")            # Loom: adlib_clock.py
        key = _key("orig", sid, trk, sorted(mute), sorted(removed), secs, clock)
        wav = cache_dir() / f"{key}.wav"
        if not wav.exists():
            if t.get("format") == "imuse":
                song = imuse_ir.load_song(t["ad"], sid)
                pcm = imuse_ir.render_reference(song, secs, trk, mute, removed)
            else:
                data = Path(t["ad"]).read_bytes()
                pcm = amr.render(data, secs, mute=mute, removed=removed,
                                 loom=(clock == "loom"))
            amr.write_wav(wav, pcm)
    else:
        mutev = sorted(int(v) for v in req.get("mute_voices") or [])
        key = _key("sid", sid, trk, entry, mutev, secs, STATE["tool_stamp"],
                   ir.get("adlib_clock"))
        wav = cache_dir() / f"{key}.wav"
        if not wav.exists():
            psid = cache_dir() / f"{key}.sid"
            mc.build_psid(mc.timeline(ir, entry, t["ir"]), ir, str(psid))
            mc.render_sid(str(psid), str(wav), secs, mutev, fast=True)
    _prune_cache()
    return jsonify({"url": f"/audio/{wav.name}"})


CACHE_CAP_BYTES = 500 * 1024 * 1024


def _prune_cache():
    """Every audition writes a WAV; keep the cache under CACHE_CAP_BYTES by
    deleting the least recently written renders (they re-render on demand)."""
    files = sorted((p for p in cache_dir().iterdir() if p.is_file()),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    total = 0
    for p in files:
        total += p.stat().st_size
        if total > CACHE_CAP_BYTES:
            p.unlink(missing_ok=True)


@app.get("/switch")
def switch_page():
    r = send_from_directory(_TOOLS / "curation", "switch_lab_ui.html")
    r.headers["Cache-Control"] = "no-store, must-revalidate"
    return r


def lab():
    """The switch lab, loaded on first use: only MI2 has these songs."""
    if "lab" not in STATE:
        import switch_lab
        STATE["switch_lab"] = switch_lab
        STATE["lab"] = switch_lab.Lab(STATE["gp"].game)
    return STATE["lab"]


@app.post("/api/switch/render")
def api_switch_render():
    """{from, to, door, policy: 'original'|'player'|'fade'|switch_lab.POLICIES, tail:
    [0..2], load, stall, seed, method: switch_lab.FADE_METHODS, chip} -> {report, url}.  Renders are cached; a saved curation or a changed
    tool renders afresh."""
    q = request.get_json()
    frm, to = int(q["from"]), int(q["to"])
    door, seed = float(q.get("door", 12)), int(q.get("seed", 1))
    policy = q.get("policy", "steal")
    tail = [int(v) for v in q.get("tail", [2])]
    load_s, stall_s = float(q.get("load", 0)), float(q.get("stall", 0))
    method, chip = q.get("method"), q.get("chip")
    with LOCK:                 # the lab patches the engine's classes while it runs
        the_lab = lab()
        sl = STATE["switch_lab"]
        entries = None if policy == "original" else (the_lab.entry(frm),
                                                     the_lab.entry(to) if to else None)
        key = _key("switch", frm, to, door, seed, policy, tail, load_s, stall_s, entries,
                   method, chip,
                   (_TOOLS / "curation/switch_lab.py").stat().st_mtime)
        wav = cache_dir() / f"{key}.wav"
        meta = cache_dir() / f"{key}.json"
        if not (wav.exists() and meta.exists()):
            if policy == "original":
                rep = sl.reference(the_lab, frm, to, door, seed, wav)
            elif policy == "fade":
                rep = sl.fade_transition(the_lab, frm, to, door, method, seed, wav, chip)
            elif policy == "player":
                rep = sl.player(the_lab, frm, to, door, tail, seed, wav)
            else:
                rep = sl.transition(the_lab, frm, to, door, policy, tail, load_s, stall_s,
                                    seed, wav)
            meta.write_text(json.dumps(rep))
        rep = json.loads(meta.read_text())
    _prune_cache()
    return jsonify({"report": rep, "url": f"/audio/{wav.name}"})


@app.get("/audio/<name>")
def audio(name):
    p = cache_dir() / Path(name).name
    return send_file(p, mimetype="audio/wav", conditional=True)


@app.post("/api/track/<int:sid>/save")
def api_save(sid):
    track(sid)
    mc.save_entry(base(), sid, request.get_json()["entry"])
    return jsonify({"ok": True, "path": str(mc.curation_path(base(), write=True))})


@app.post("/api/track/<int:sid>/forget")
def api_forget(sid):
    track(sid)
    mc.save_entry(base(), sid, None)
    return jsonify({"ok": True})


def main():
    ap = argparse.ArgumentParser(description="SCUMM64 music curation GUI")
    add_game_arg(ap)
    ap.add_argument("--port", type=int, default=5065)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    curate_games.run_guarded(lambda: _start(args), args.game)


def _start(args):
    STATE["gp"] = GamePaths(args.game)
    STATE["tracks"] = {t["id"]: t for t in mc.list_tracks(STATE["gp"].base)}
    STATE["reference"] = opl_nuked.available()
    # re-render SID audio when the converter tools change
    STATE["tool_stamp"] = _key(*[(_TOOLS / f).stat().st_mtime for f in (
        "audio/music_curation.py", "audio/imuse_ir.py", "audio/formatb.py", "audio/adlib_pitch.py",
        "audio/sid/fmtb_psid.s", "../src/snd/fmtb_core.s",
        "audio/adlib_envelope.py", "audio/map_adlib_to_sid.py", "audio/sid/player.s")])
    print(f"  {len(STATE['tracks'])} music tracks; AdLib reference "
          f"{'on (Nuked OPL)' if STATE['reference'] else 'OFF (ScummVM source not found)'}")
    print(f"  curation -> {mc.curation_path(STATE['gp'].base, write=True)}")
    print(f"\n  open  http://{args.host}:{args.port}\n")
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
