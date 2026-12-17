#!/usr/bin/env python3
"""Round-trip verification of the SID stream player.

    source .sid ──sid2stream──▶ S.sidstream ──build_stream_player──▶ P.sid
                                                                       │
    S.frames  ◀──────────── compare ◀──────────── sid2stream(P.sid) ──┘

The stream player embeds the SHARED cart stream core, so a register-
exact match here validates (a) sid2stream's capture/serialization and
(b) the exact 6502 inner loop that ships on the cart. Also renders
both .sids to WAV via sidplayfp for ear validation.

Usage:
    python3 tools/audio/sid/roundtrip_check.py data/sid/LF_010/SO_110__....sid \
        --frames 4675 [--loop-frame 0] [--wav-seconds 30] [--keep]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)


def run(cmd):
    print("  $ " + " ".join(cmd))
    subprocess.run(cmd, check=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("sid")
    ap.add_argument("--frames", type=int, required=True)
    ap.add_argument("--song", type=int, default=None,
                    help="subsong number (1-based) for multi-tune PSIDs")
    ap.add_argument("--loop-frame", type=int, default=None)
    ap.add_argument("--wav-seconds", type=int, default=0,
                    help="also render both tunes to WAV for this long")
    ap.add_argument("--workdir", default=os.path.join(HERE, "build",
                                                      "roundtrip"))
    args = ap.parse_args()

    wd = args.workdir
    os.makedirs(wd, exist_ok=True)
    base = os.path.splitext(os.path.basename(args.sid))[0]

    stream = os.path.join(wd, base + ".sidstream")
    dump_a = os.path.join(wd, base + ".frames_a.json")
    dump_b = os.path.join(wd, base + ".frames_b.json")
    player_sid = os.path.join(wd, base + ".player.sid")
    stream_b = os.path.join(wd, base + ".recapture.sidstream")

    print("[1/4] capture source tune")
    cmd = [sys.executable, os.path.join(TOOLS, "audio/sid2stream.py"), args.sid,
           "--frames", str(args.frames), "-o", stream,
           "--dump-frames", dump_a,
           "--stats-json", os.path.join(wd, base + ".stats.json")]
    if args.song is not None:
        cmd += ["--song", str(args.song)]
    if args.loop_frame is not None:
        cmd += ["--loop-frame", str(args.loop_frame)]
    else:
        cmd += ["--no-loop"]
    run(cmd)

    print("[2/4] build stream player around the capture")
    run([sys.executable, os.path.join(HERE, "build_stream_player.py"),
         stream, "-o", player_sid])

    print("[3/4] re-capture the stream player")
    run([sys.executable, os.path.join(TOOLS, "audio/sid2stream.py"), player_sid,
         "--frames", str(args.frames), "-o", stream_b,
         "--no-capture-init", "--no-loop", "--dump-frames", dump_b])

    print("[4/4] compare per-frame register writes")
    with open(dump_a) as f:
        fa = json.load(f)
    with open(dump_b) as f:
        fb = json.load(f)
    bad = 0
    first_bad = None
    for i, (a, b) in enumerate(zip(fa, fb)):
        if a != b:
            bad += 1
            if first_bad is None:
                first_bad = (i, a, b)
    if len(fa) != len(fb):
        print(f"FAIL: frame count mismatch {len(fa)} vs {len(fb)}")
        return 1
    if bad:
        i, a, b = first_bad
        print(f"FAIL: {bad}/{len(fa)} frames differ; first at frame {i}:")
        print(f"  source: {a}")
        print(f"  player: {b}")
        return 1
    total = sum(len(a) for a in fa)
    print(f"PASS: {len(fa)} frames, {total} register writes — "
          "player reproduces the source register-exactly")

    if args.wav_seconds:
        for tag, sid in (("source", args.sid), ("player", player_sid)):
            wav = os.path.join(wd, f"{base}.{tag}.wav")
            print(f"  rendering {wav}")
            cmd = ["sidplayfp", f"-w{wav}", f"-t{args.wav_seconds}", "-q"]
            if tag == "source" and args.song is not None:
                cmd.append(f"-o{args.song}")   # player .sid is single-tune
            subprocess.run(cmd + [sid],
                           check=True,
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        print(f"  WAVs in {wd} — listen to A/B them")
    return 0


if __name__ == "__main__":
    sys.exit(main())
