#!/usr/bin/env python3
"""Render a listening preview of every unique AdLib music track.

For each music resource (AD.dmp with the $80 music flag) of the active game:
  parse -> adlib_sound IR      (tools/audio/parse_adlib_sound.py)
  downmix -> voice timeline    (tools/audio/music_curation.py: the saved
                                curation, else the curator's starting entry)
  Format B PSID                (the cart driver's 6502 player, host-wrapped:
                                tools/audio/sid/build_fmtb_psid.py)
  WAV + MP3                    (sidplayfp, lame)

Tracks with identical event streams are rendered once.  Looping tracks run
one pass plus up to 15 s more so the loop seam is audible.

Output goes to data/<game>/music_previews/ (gitignored), deliberately NOT
under data/<game>/sid/: the Makefile's music dependency globs sid/*/*.sid.

    python3 tools/audio/render_music_previews.py [--only 101,110] [--before]

--before also renders the PSIDs currently in data/<game>/sid/ (the
pre-pitch-fix pipeline output) as before_*.mp3 for A/B listening.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys

HERE = str(TOOLS)
sys.path.insert(0, HERE)
from game_paths import GamePaths  # noqa: E402
import music_curation as mc  # noqa: E402
from pathlib import Path

TAIL_ONCE_S = 1.5
LOOP_EXTRA_MAX_S = 15.0


def run(cmd, quiet=True):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stdout + r.stderr)
        raise SystemExit(f"failed: {' '.join(cmd)}")
    return r.stdout + r.stderr


def room_names(unpacked):
    p = os.path.join(unpacked, "roomnames.xml")
    if not os.path.exists(p):
        return {}
    x = open(p).read()
    return {int(a): b for a, b in
            re.findall(r"<id>(\d+)</id>\s*<name>([^<]*)</name>", x)}


def duration_s(ir):
    """True Player_AD length: each nonzero delta d waits max(d>>1, 1)
    player ticks of 256 / (472 * ticks) s (player_ad.cpp updateMusic)."""
    ticks = sum(0 if e["delta"] == 0 else max(e["delta"] >> 1, 1)
                for e in ir["events"])
    return ticks * 256 / (472 * ir["header"]["ticks"])


def to_mp3(wav, mp3):
    run(["lame", "--quiet", "-V", "2", wav, mp3])


def sid_render(sid, wav, seconds):
    run(["sidplayfp", "-q", "-vp", f"-t{seconds:.0f}", f"-w{wav}", sid])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--only", default="", help="comma list of sound ids")
    ap.add_argument("--before", action="store_true")
    ap.add_argument("--keep-wav", action="store_true")
    args = ap.parse_args()
    only = {int(s) for s in args.only.split(",") if s.strip()}

    gp = GamePaths()
    data = str(gp.base)
    unpacked = os.path.join(data, "unpacked")
    out = os.path.join(data, "music_previews")
    work = os.path.join(out, "work")
    os.makedirs(work, exist_ok=True)
    names = room_names(unpacked)
    _dm = mc.downmix_path(Path(data))
    dmap = json.loads(_dm.read_text()) if _dm.exists() else {}
    curation = mc.load_curation(Path(data))["tracks"]

    seen = {}
    rows = []
    for ad in sorted(glob.glob(os.path.join(unpacked, "*/LE/LF_*/SO_*/AD.dmp"))):
        with open(ad, "rb") as f:
            raw = f.read()
        if len(raw) < 9 or raw[8] != 0x80:
            continue
        lf = re.search(r"LF_(\d+)", ad).group(1)
        so = int(re.search(r"SO_(\d+)", ad).group(1))
        room = int(lf)
        digest = hashlib.sha1(raw[6:]).hexdigest()
        if digest in seen:
            seen[digest]["dups"].append(so)
            continue
        row = {"id": so, "room": room, "name": names.get(room, "?"),
               "dups": []}
        seen[digest] = row
        rows.append(row)

    rows.sort(key=lambda r: r["id"])
    for r in rows:
        if only and r["id"] not in only:
            continue
        so, lf = r["id"], f"LF_{r['room']:03d}"
        ad = glob.glob(os.path.join(unpacked, f"*/LE/{lf}/SO_{so:03d}/AD.dmp"))[0]
        ir_path = os.path.join(data, "ir", "sounds", lf, f"SO_{so:03d}.json")
        os.makedirs(os.path.dirname(ir_path), exist_ok=True)
        run([sys.executable, os.path.join(HERE, "audio/parse_adlib_sound.py"),
             ad, "--out", ir_path, "--quiet"])
        with open(ir_path) as f:
            ir = json.load(f)

        # One model for every track: the saved curation when there is one, else
        # the curator's starting entry (music_downmix.json pinned variants
        # translated, otherwise automatic routing) -- so a preview is what
        # the curator plays and what the cart's Format B player plays.
        curated = curation.get(str(so))
        entry = curated or mc.default_entry(ir, dmap.get(str(so)))
        variant = "curated" if curated else "auto"
        tl = os.path.join(data, "ir", "sid_downmix", lf,
                          f"SO_{so:03d}__{variant}.json")
        tld = mc.timeline(ir, entry, ir_path)
        with open(tl, "w") as f:
            json.dump(tld, f, indent=2)
        pitch = tld["metadata"]["pitch"]

        base = f"SO_{so:03d}_{r['name']}"
        sid = os.path.join(work, base + ".sid")
        fmtb_bytes = mc.build_psid(tld, ir, sid)

        dur = mc.track_seconds(ir)      # the player's clock (raw ticks)
        loop = ir["header"]["looping"]
        secs = dur + (min(dur, LOOP_EXTRA_MAX_S) if loop else TAIL_ONCE_S)
        wav = os.path.join(work, base + ".wav")
        sid_render(sid, wav, max(secs, 2) + 0.5)
        to_mp3(wav, os.path.join(out, base + ".mp3"))
        if not args.keep_wav:
            os.remove(wav)

        r.update(variant=variant, loop=loop, seconds=round(dur, 1),
                 rendered_s=round(secs, 1), pitch=pitch,
                 curated=bool(curated), format_b_bytes=fmtb_bytes)
        print(f"SO_{so:03d} {r['name']:<10} {variant:<8} {fmtb_bytes:5d} B "
              f"{'loop' if loop else 'once'} {dur:5.1f}s  "
              f"shift {pitch['shift_vs_1to1']}", flush=True)

        if args.before:
            old = sorted(glob.glob(os.path.join(data, "sid", lf, f"SO_{so:03d}__*.sid")))
            for o in old:
                tag = os.path.basename(o)[:-4].split("__", 1)[1]
                w = os.path.join(work, f"before_{base}__{tag}.wav")
                sid_render(o, w, max(secs, 2) + 0.5)
                to_mp3(w, os.path.join(out, f"before_{base}__{tag}.mp3"))
                if not args.keep_wav:
                    os.remove(w)

    with open(os.path.join(out, "index.json"), "w") as f:
        json.dump(rows, f, indent=2)
    print(f"// {len(rows)} unique tracks -> {out}")


if __name__ == "__main__":
    main()
