#!/usr/bin/env python3
"""Write the zx02 test corpus: 48 files, the same bytes on every platform and
Python version (a SHA-256 counter stream, no random module).

Shaped like what the build compresses (a few hundred bytes to ~10 KB): noise,
runs, repeats of earlier chunks at short and long distances, and a small
alphabet, mixed per file.  build.sh --check compresses each one and compares
the result with expected.sha256.

  python3 tools/third_party/zx02_build/corpus.py OUT_DIR
"""
import hashlib
import sys
from pathlib import Path


class Stream:
    def __init__(self, seed):
        self.seed, self.n, self.buf = seed, 0, b""

    def bytes(self, k):
        while len(self.buf) < k:
            self.buf += hashlib.sha256(f"{self.seed}:{self.n}".encode()).digest()
            self.n += 1
        out, self.buf = self.buf[:k], self.buf[k:]
        return out

    def num(self, lo, hi):
        return lo + int.from_bytes(self.bytes(4), "little") % (hi - lo + 1)


def make(i):
    s = Stream(i)
    size = 200 + (i % 12) * 850
    out = bytearray()
    while len(out) < size:
        kind = s.num(0, 4)
        if kind == 0:                                   # noise
            out += s.bytes(s.num(1, 40))
        elif kind == 1:                                 # a run of one byte
            out += s.bytes(1) * s.num(2, 300)
        elif kind == 2 and out:                         # a near repeat
            d = s.num(1, min(len(out), 64))
            for _ in range(s.num(2, 60)):
                out.append(out[-d])
        elif kind == 3 and out:                         # a far repeat
            d = s.num(1, len(out))
            for _ in range(s.num(2, 200)):
                out.append(out[-d])
        else:                                           # a small alphabet
            out += bytes(b % 4 for b in s.bytes(s.num(4, 80)))
    return bytes(out[:size])


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    for i in range(48):
        (out / f"{i:02d}.bin").write_bytes(make(i))


if __name__ == "__main__":
    main()
