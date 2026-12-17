#!/usr/bin/env python3
"""Nuked OPL3 (cycle-accurate OPL2/OPL3 emulator) for host-side reference
renders of the ORIGINAL AdLib music.

Not vendored: the core is extracted from a local ScummVM checkout
(audio/softsynth/opl/nuked.{h,cpp}, GPL, by Alexey Khokholov) and compiled
once into tools/audio/sid/build/libnukedopl.so (gitignored).  Set SCUMMVM_SRC if
the checkout is not at ~/scummvm.  Everything that uses this degrades to
"no reference audio" when it is unavailable — call available() first.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import ctypes
import os
import re
import subprocess
from pathlib import Path

import numpy as np

HERE = TOOLS
BUILD = HERE / "audio/sid" / "build"
LIB = BUILD / "libnukedopl.so"
OPL_RATE = 49716

_SHIM = r'''
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
%(header)s
%(core)s
extern "C" {
opl3_chip *nk_new(uint32_t rate) {
    opl3_chip *c = (opl3_chip *)calloc(1, sizeof(opl3_chip));
    OPL3_Reset(c, rate);
    return c;
}
void nk_free(opl3_chip *c) { free(c); }
void nk_write(opl3_chip *c, uint16_t reg, uint8_t v) { OPL3_WriteReg(c, reg, v); }
void nk_generate(opl3_chip *c, int16_t *buf, uint32_t n) { OPL3_GenerateStream(c, buf, n); }
}
'''


def _src_dir():
    root = Path(os.environ.get("SCUMMVM_SRC", Path.home() / "scummvm"))
    return root / "audio" / "softsynth" / "opl"


def build(force=False):
    if LIB.exists() and not force:
        return LIB
    d = _src_dir()
    h = (d / "nuked.h").read_text().splitlines()
    c = (d / "nuked.cpp").read_text().splitlines()
    # header: from the first #define after the includes to the class
    h0 = next(i for i, l in enumerate(h) if l.startswith("#define OPL_WRITEBUF_SIZE"))
    h1 = next(i for i, l in enumerate(h) if l.startswith("class OPL"))
    hdr = [l for l in h[h0:h1] if not re.match(r"\s*namespace (OPL|NUKED) \{", l)]
    hdr.insert(0, "#define OPL_ENABLE_STEREOEXT 0")
    c0 = next(i for i, l in enumerate(c) if l.startswith("namespace NUKED {")) + 1
    c1 = next(i for i, l in enumerate(c) if l.startswith("OPL::OPL("))
    core = c[c0:c1]
    BUILD.mkdir(parents=True, exist_ok=True)
    src = BUILD / "nukedopl_shim.cpp"
    src.write_text(_SHIM % {"header": "\n".join(hdr), "core": "\n".join(core)})
    subprocess.run(["g++", "-O2", "-shared", "-fPIC", "-o", str(LIB), str(src)],
                   check=True, capture_output=True, text=True)
    return LIB


_lib = None


def _load():
    global _lib
    if _lib is None:
        lib = ctypes.CDLL(str(build()))
        lib.nk_new.restype = ctypes.c_void_p
        lib.nk_new.argtypes = [ctypes.c_uint32]
        lib.nk_free.argtypes = [ctypes.c_void_p]
        lib.nk_write.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint8]
        lib.nk_generate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
        _lib = lib
    return _lib


def available():
    try:
        _load()
        return True
    except Exception:
        return False


class Chip:
    def __init__(self, rate=44100):
        self.lib = _load()
        self.rate = rate
        self.c = self.lib.nk_new(rate)

    def write(self, reg, val):
        self.lib.nk_write(self.c, reg, val & 0xFF)

    def generate(self, n):
        """n stereo frames -> int16 array shape (n, 2)."""
        buf = np.zeros((n, 2), dtype=np.int16)
        if n:
            self.lib.nk_generate(self.c, buf.ctypes.data, n)
        return buf

    def __del__(self):
        try:
            self.lib.nk_free(self.c)
        except Exception:
            pass
