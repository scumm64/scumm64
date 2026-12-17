#!/usr/bin/env python3
"""Wrap a Format B track in a PSID whose player is the cart driver's
Format B core (tools/audio/sid/fmtb_psid.s + src/snd/fmtb_core.s).

    python3 tools/audio/sid/build_fmtb_psid.py TRACK.fmtb OUT.sid [--name NAME]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
SND = os.path.join(os.path.dirname(TOOLS), "src", "snd")
sys.path.insert(0, TOOLS)
from generate_sid_tune import write_psid  # noqa: E402

LOAD = 0x1000


def build(track: bytes, out_sid: str, name: str = "MI64 Format B") -> int:
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "fmtb_track.s"), "w") as f:
            f.write(".segment \"RODATA\"\nFMTB_TRACK:\n")
            for i in range(0, len(track), 16):
                f.write("        .byte " + ",".join(f"${b:02X}" for b in track[i:i + 16]) + "\n")
        obj, binp = os.path.join(d, "p.o"), os.path.join(d, "p.bin")
        subprocess.run(["ca65", "-t", "none", "-I", d, "-I", SND, "-I", HERE,
                        "-o", obj, os.path.join(HERE, "fmtb_psid.s")],
                       check=True, capture_output=True, text=True)
        subprocess.run(["ld65", "-C", os.path.join(HERE, "streamplayer.cfg"),
                        "-o", binp, obj], check=True, capture_output=True, text=True)
        body = open(binp, "rb").read()
    return write_psid(out_sid, body, LOAD, LOAD, LOAD + 3, name)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("track")
    ap.add_argument("out")
    ap.add_argument("--name", default="MI64 Format B")
    a = ap.parse_args()
    n = build(open(a.track, "rb").read(), a.out, a.name)
    print(f"{a.out}: {n} bytes")


if __name__ == "__main__":
    main()
