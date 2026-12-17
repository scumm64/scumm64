"""
"Backgrounds" tab of the curation GUI (tools/curation/curate.py): curate how each
room's original art is converted to a C64 multicolour bitmap.

Every knob is a field of data/<game>/bg_curation.json (tools/graphics/bg_curation.py).
Preview runs the real pipeline — RoomColor bake, adjustments/pins,
retropixels, then png2prg with build_room's background rules — and decodes
what the cart will show.  Save writes, for that room:

  data/<game>/bg_curation.json            the curation itself
  rooms/room_NNN_*/view.png               regenerated with the new settings
  rooms/room_NNN_*/room.json "bgcolor"    the $D021 policy build_room reads
  rooms/room_NNN_*/*.objimg*              re-baked (tools/graphics/rebake_room_images.py),
                                          so objects/poses match the new view

after which `make` rebuilds the room bundle (it depends on view.png and
room.json) and the cart.  Nothing else is written.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from flask import Blueprint, jsonify, request
from PIL import Image

_TOOLS = TOOLS
for p in (_TOOLS, _TOOLS / "convert/re"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

bp = Blueprint("bg", __name__)
CTX = {"game": None}
_CACHE = {}          # (room, view mtime, bgcolor, palette) -> encoded current
_JOBS = {}
_LOCK = threading.Lock()   # one conversion/bake at a time: they share files


def init(game):
    """Called by curate.py once the game is known.  gen_object_patches and
    friends read their game from $SCUMM64_GAME at import."""
    CTX["game"] = game
    os.environ["SCUMM64_GAME"] = os.environ["MI64_GAME"] = game
    nm = str(_TOOLS / "node_modules" / ".bin")
    if nm not in os.environ.get("PATH", ""):
        os.environ["PATH"] = nm + os.pathsep + os.environ.get("PATH", "")


def _bc():
    import bg_curation
    return bg_curation


def _png_url(img):
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


def _room_json(d):
    p = d / "room.json"
    return json.loads(p.read_text()) if p.exists() else {}


def _source_width(room):
    bm, _ = _bc().find_source(room, CTX["game"])
    return Image.open(bm).size[0] if bm else 0


@bp.get("/api/bg/meta")
def api_meta():
    bc = _bc()
    from decode_object_image import EGA_PALETTE
    from game_paths import GamePaths
    gp = GamePaths(CTX["game"])
    return jsonify({
        "game": CTX["game"],
        "file": str(bc.curation_path(CTX["game"]).relative_to(gp.root)),
        "dimensions": bc.DIMENSIONS,
        "neutral": bc.NEUTRAL,
        "c64_palettes": bc.C64_PALETTES,
        "c64_names": bc.C64_NAMES,
        "ega_palette": [list(c) for c in EGA_PALETTE[:16]],
        "ega_source": gp.manifest().get("graphics", "ega") == "ega",
        "defaults": bc.load(CTX["game"]).get("defaults", {}),
    })


@bp.get("/api/bg/rooms")
def api_rooms():
    bc = _bc()
    from game_paths import GamePaths
    from room_color_bake import bake_config
    gp = GamePaths(CTX["game"])
    data = bc.load(CTX["game"])
    legacy = bc.legacy_lists(CTX["game"])
    out = []
    for d in sorted(gp.rooms.glob("room_*")):
        if not d.is_dir() or not d.name[5:8].isdigit():
            continue
        r = int(d.name[5:8])
        bm, _ = bc.find_source(r, CTX["game"])
        rj = _room_json(d)
        w = Image.open(bm).size[0] if bm else 0
        out.append({
            "room": r, "dir": d.name, "label": d.name[9:].replace("_", " "),
            "src_w": w, "wide": w > 320, "has_source": bm is not None,
            "has_view": (d / "view.png").exists(),
            "entry": data["rooms"].get(str(r), {}),
            "legacy": legacy.get(r, {}),
            "settings": bc.room_settings(r, CTX["game"], data),
            "room_json_bg": rj.get("bgcolor"),
            "fullscreen": bool(rj.get("fullscreen")),
            "room_color_bake": bake_config(r),
            "sidecars": sorted(p.name for p in d.glob("*.objimg*")),
        })
    return jsonify({"rooms": out})


def _same_pixels(a, b):
    import numpy as np
    x = np.asarray(Image.open(a).convert("RGB"))
    y = np.asarray(Image.open(b).convert("RGB"))
    return x.shape == y.shape and bool((x == y).all())


def _encode_current(room, d, disp):
    bc = _bc()
    view = d / "view.png"
    bg = _room_json(d).get("bgcolor")
    key = (room, view.stat().st_mtime_ns, json.dumps(bg))
    hit = _CACHE.get(key)
    if hit is None:
        arr, stored, repaired, err = bc.encode_preview(view, bg, _source_width(room) > 320)
        hit = _CACHE[key] = (arr, stored, repaired, err)
    return hit


@bp.post("/api/bg/preview")
def api_preview():
    bc = _bc()
    b = request.get_json(force=True)
    room = int(b["room"])
    disp = b.get("display_palette") or "colodore"
    try:
        s = bc.normalize(b.get("settings") or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    d = bc.room_dir(room, CTX["game"])
    if d is None:
        return jsonify({"error": f"no room dir for room {room}"}), 404
    wide = _source_width(room) > 320
    res = {"room": room, "wide": wide}
    t0 = time.time()
    src = bc.source_indices(room, CTX["game"])
    if src is not None:
        res["ega"] = _png_url(bc.render_ega(src))
    cur = None
    if (d / "view.png").exists():
        cur, cbg, crep, cerr = _encode_current(room, d, disp)
        if cur is not None:
            res["current"] = _png_url(bc.render_indices(cur, disp))
            res["current_bg"] = cbg
            res["current_repaired"] = crep
            res["current_mapping"] = bc.colour_mapping(src, cur)
        res["current_error"] = cerr
    with tempfile.TemporaryDirectory() as td:
        vp = Path(td) / "view.png"
        try:
            bc.convert_view(room, s, vp, CTX["game"])
        except subprocess.CalledProcessError as e:
            return jsonify({"error": f"retropixels failed: {e}"}), 500
        res["raw"] = _png_url(Image.open(vp).convert("RGB"))
        arr, stored, repaired, err = bc.encode_preview(vp, s["bgcolor"], wide)
    res["error"] = err
    if arr is not None:
        res["proposed"] = _png_url(bc.render_indices(arr, disp))
        res["proposed_bg"] = stored
        res["repaired"] = repaired
        res["mapping"] = bc.colour_mapping(src, arr)
        res["changed_cells"] = bc.changed_cells(cur, arr)
        res["cells_total"] = int(((arr.shape[0] + 7) // 8) * ((arr.shape[1] + 3) // 4))
    res["ms"] = int((time.time() - t0) * 1000)
    return jsonify(res)


def _run_job(job, room, rebake, force):
    log = job["log"]
    env = dict(os.environ, SCUMM64_GAME=CTX["game"], PYTHONUNBUFFERED="1")
    try:
        if rebake:
            cmd = [sys.executable, str(_TOOLS / "graphics/rebake_room_images.py"),
                   "--room", str(room), "--apply"] + (["--force"] if force else [])
            log.append("$ " + " ".join(cmd[1:]))
            p = subprocess.Popen(cmd, cwd=str(_TOOLS.parent), env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in p.stdout:
                if "punycode" in line or "trace-deprecation" in line:
                    continue
                log.append(line.rstrip())
            p.wait()
            if p.returncode != 0:
                job["state"] = "failed"
                log.append(f"rebake exited {p.returncode}")
                return
        job["state"] = "done"
        log.append("done — now rebuild the cart:  make -C src GAME=" + CTX["game"])
    except Exception as e:  # noqa: BLE001
        job["state"] = "failed"
        log.append(f"{type(e).__name__}: {e}")
    finally:
        _LOCK.release()


@bp.post("/api/bg/save")
def api_save():
    """Write bg_curation.json, regenerate view.png + room.json bgcolor, then
    (in a background job) re-bake the room's images."""
    bc = _bc()
    b = request.get_json(force=True)
    room = int(b["room"])
    try:
        s = bc.normalize(b.get("settings") or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    d = bc.room_dir(room, CTX["game"])
    if d is None:
        return jsonify({"error": f"no room dir for room {room}"}), 404
    if not _LOCK.acquire(blocking=False):
        return jsonify({"error": "another save / bake is still running"}), 409
    released = False
    try:
        log = []
        before_settings = bc.room_settings(room, CTX["game"])
        try:
            entry = bc.set_room(room, s, CTX["game"], note=b.get("note"))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        log.append(f"bg_curation.json room {room}: {json.dumps(entry) if entry else '(no entry — defaults)'}")
        # Re-read through the file, so the view is made from exactly what was saved.
        s2 = bc.room_settings(room, CTX["game"])
        tmp = d / "view.png.tmp.png"
        bc.convert_view(room, s2, tmp, CTX["game"])
        view = d / "view.png"
        # ImageMagick stamps the PNG with the time: keep the old file when the
        # pixels match, so a no-op save leaves no diff and no rebuild.
        if view.exists() and _same_pixels(tmp, view):
            tmp.unlink()
            log.append(f"{d.name}/view.png unchanged (same pixels)")
            view_changed = False
        else:
            tmp.replace(view)
            log.append(f"wrote {d.name}/view.png")
            view_changed = True
        rjp = d / "room.json"
        rj = _room_json(d)
        before = rj.get("bgcolor", "(absent)")
        if s2["bgcolor"] is None:
            rj.pop("bgcolor", None)
        else:
            rj["bgcolor"] = s2["bgcolor"]
        rj_changed = rj.get("bgcolor", "(absent)") != before
        if rj_changed:
            rjp.write_text(json.dumps(rj, indent=2))
            log.append(f"room.json bgcolor {before} -> {rj.get('bgcolor', '(absent)')}")
        _CACHE.clear()
        if not (view_changed or rj_changed or s2 != before_settings):
            log.append("conversion unchanged — nothing to re-bake")
            log.append("done")
            return jsonify({"state": "done", "log": log})
        rebake = bool(b.get("rebake", True)) and any(d.glob("*.objimg"))
        if not rebake:
            log.append("no object images to re-bake" if not any(d.glob("*.objimg"))
                       else "re-bake skipped (sidecars now stale against the new view!)")
            log.append("done — now rebuild the cart:  make -C src GAME=" + CTX["game"])
            return jsonify({"state": "done", "log": log})
        job = {"id": uuid.uuid4().hex[:8], "state": "running", "log": log}
        _JOBS[job["id"]] = job
        threading.Thread(target=_run_job, args=(job, room, True, bool(b.get("force"))),
                         daemon=True).start()
        released = True          # the job thread releases the lock
        return jsonify({"job": job["id"], "state": "running", "log": log})
    finally:
        if not released:
            _LOCK.release()


@bp.get("/api/bg/job/<jid>")
def api_job(jid):
    job = _JOBS.get(jid)
    if job is None:
        return jsonify({"error": "no such job"}), 404
    return jsonify({"state": job["state"], "log": job["log"]})


@bp.get("/api/bg/rebake_plan")
def api_rebake_plan():
    room = int(request.args["room"])
    env = dict(os.environ, SCUMM64_GAME=CTX["game"])
    r = subprocess.run([sys.executable, str(_TOOLS / "graphics/rebake_room_images.py"), "--room", str(room)],
                       cwd=str(_TOOLS.parent), env=env, capture_output=True, text=True)
    text = (r.stdout + r.stderr).strip()
    return jsonify({"ok": r.returncode == 0, "text": text,
                    "uncommitted": "UNCOMMITTED" in text})
