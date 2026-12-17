#!/usr/bin/env python3
"""Song-switch checks without a browser (needs the game files).

For every ordered pair of MI2's Woodtick-area songs (101 street, 103 bar,
104 cartographer, 110 laundry, 111 woodshop, 152 inn), with FROM playing:
  - the suggested composer default must start TO and end FROM;
  - every game transition recipe for the pair (SC_096 with its random
    arguments rolled, as the game does) must do the same;
and the 110 -> 104 default must be exactly the batch SC_096(14, 8) sends.

    python3 -m imuse_player.test_switching
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import random
import sys

from . import census
from . import switching as sw
from .imuse import Renderer
from .render import song_loader
from .resources import Game
from .transitions import Transitions

WOODTICK = (101, 103, 104, 110, 111, 152)
EXACT = {(110, 104): [[270, 110, 0], [271, 268, 110, 0, 1], [271, -1], [270, 110, 1],
                      [271, 9, 104], [271, 8, 104], [271, -1]]}


class _Null:
    def write(self, r, v):
        pass

    def generate(self, n):
        import numpy as np
        return np.zeros((n, 2), dtype="int16")


class _Engine:
    def __init__(self, load, sid, seconds=3.0):
        self.load = load
        self.r = Renderer(load, chip=_Null())
        self.r.imuse.start_sound(sid)
        for _ in range(int(seconds * 250)):
            self.r.step()


def roll(recipe):
    out = []
    for b, rg in zip(recipe["batches"], recipe["ranges"]):
        b = [list(c) for c in b]
        for ci, r in rg.items():
            for ai, (lo, hi) in r.items():
                b[int(ci)][int(ai)] = random.randint(lo, hi)
        out.append(b)
    return out


def main():
    random.seed(1)
    g = Game()
    load = song_loader(g)
    tr = Transitions(g, census.load())
    fails = 0
    for f in WOODTICK:
        for t in WOODTICK:
            if f == t:
                continue
            eng = _Engine(load, f)
            F = sw.song_meta(load(f), f)
            o, v = sw.suggest(eng, F, t)
            cmds = sw.compose(F, t, o)
            ok = v is not None and v["ok"] and v["from_stop"] is not None
            if (f, t) in EXACT:
                ok = ok and cmds == EXACT[(f, t)]
            print("%s  %d -> %d  default %-40s %s" % ("PASS" if ok else "FAIL", f, t,
                  "%s/%s/%s" % (o["when"], o["end"], o["start"]), sw.verdict_text(v, f, t) if v else ""))
            fails += not ok
            for r in tr.between(f, t)[0]:
                for _ in range(3):                 # a few random rolls
                    # the script runs on a copy of the engine, as the GUI's
                    # "go" runs it live: status checks get real answers
                    v = sw.simulate_script(eng, tr.program(r["script"]), r["args"], f, t)
                    ok = v["ok"] and v["from_stop"] is not None
                    fails += not ok
                    if not ok:
                        print("FAIL      game %s%s: %s" % (r["script"], tuple(r["args"]),
                                                       sw.verdict_text(v, f, t)))
                print("PASS      game %s%s (3 random rolls)" % (r["script"], tuple(r["args"]))
                      if ok else "")
    print("ALL PASS" if not fails else "%d FAILED" % fails)
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
