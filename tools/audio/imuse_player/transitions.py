#!/usr/bin/env python3
"""Song-to-song transitions the game's scripts can perform.

Every script that touches sound is run through runner.run (fresh-game state:
flags 0) once per way it can be called:
  - each real call site (startScript / chainScript with literal arguments,
    found across all scripts), labelled with the caller;
  - each combination of the constants the script compares its arguments
    against (at most two arguments, capped), for scripts that branch on
    them -- MI2's SC_096 picks every Woodtick room's music from (from room,
    to room), so this yields room pairs no caller uses but the script
    handles;
  - plain scripts (room entry/exit, object verbs, local scripts) once, with
    no arguments.
A run becomes a recipe: its doCommand batches, the songs it starts (start or
an enqueued start) and the songs it acts on.  `between(f, t)` returns the
recipes that start t and act on f.

    python3 -m imuse_player.transitions 110 104
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import itertools
import sys
from collections import defaultdict

from . import census as census_mod
from .resources import DEFAULT_DIR, Game
from .runner import Program, run, s16
from .scripts import all_scripts, room_names

MAX_COMBOS = 200


def script_key(s):
    return s.name if s.kind == "global" else "%s@%d" % (s.name, s.room)


def call_sites(scripts):
    """global script id -> [dict(caller, room, args)] with literal args (None
    for a variable argument)."""
    out = defaultdict(list)
    for s in scripts:
        prog = Program(s.code, script_key(s))
        for i in prog.ins:
            if i.get("type") not in ("start_script", "chain_script"):
                continue
            sc = i.get("script", {})
            if sc.get("type") != "literal":
                continue
            args = [s16(a["value"]) if a.get("type") == "literal" else None
                    for a in i.get("args", [])]
            out[sc["value"]].append(dict(caller=script_key(s), room=s.room, args=args,
                                         offset=i["offset"]))
    return out


def _songs(cmds):
    starts, touches = set(), set()
    for c in cmds:
        if not c or c[0] is None:
            continue
        a0 = c[0] & 0xFFFF
        if a0 == 8 and len(c) > 1 and c[1] is not None:
            starts.add(c[1])
        if a0 == 271 and len(c) > 2 and c[1] == 8 and c[2] is not None:
            starts.add(c[2])
        for sid in census_mod._songs_of(c):
            if sid is not None:
                touches.add(sid)
    return starts, touches


class Transitions:
    def __init__(self, game, census, scripts=None):
        self.names = room_names(game)
        scripts = scripts or all_scripts(game)
        self.by_key = {script_key(s): s for s in scripts}
        self.calls = call_sites(scripts)
        self.programs = {}
        self.recipes = []
        for rec in census["scripts"]:
            self._index(rec["key"])

    def program(self, key):
        if key not in self.programs:
            s = self.by_key[key]
            self.programs[key] = Program(s.code, key)
        return self.programs[key]

    def callers(self, key):
        s = self.by_key[key]
        if s.kind != "global":
            return []
        return [dict(c, room_name=self.names.get(c["room"], "")) for c in self.calls.get(s.id, [])]

    def arg_sets(self, key):
        """[(args, source label)] to run the script with."""
        prog = self.program(key)
        sets, seen = [], set()
        for c in self.callers(key):
            t = tuple(c["args"])
            if t not in seen:
                seen.add(t)
                sets.append((t, "called by %s (room %d %s)" % (c["caller"], c["room"],
                                                              c["room_name"])))
        params = prog.params()
        if params and len(params) <= 2:
            n = max(int(p.split(":")[1]) for p in params) + 1
            pools = []
            for i in range(n):
                k = "local:%d" % i
                pools.append(prog.tested.get(k, [0]))
            combos = list(itertools.product(*pools))
            if len(combos) <= MAX_COMBOS:
                for t in combos:
                    if t not in seen:
                        seen.add(t)
                        sets.append((t, "script combination"))
        if not sets:
            sets.append(((), "as is"))
        return sets

    def _index(self, key):
        s = self.by_key[key]
        prog = self.program(key)
        seen = set()
        for args, source in self.arg_sets(key):
            r = run(prog, args)
            cmds = [c for b in r["batches"] for c in b["commands"]]
            if not cmds:
                continue
            sig = repr(cmds)
            if sig in seen:
                continue
            seen.add(sig)
            starts, touches = _songs(cmds)
            self.recipes.append(dict(
                script=key, room=s.room, room_name=self.names.get(s.room, ""),
                args=list(args), source=source, batches=[b["commands"] for b in r["batches"]],
                ranges=[b.get("ranges", {}) for b in r["batches"]],
                text=[census_mod.describe(c) for c in cmds], starts=sorted(starts),
                touches=sorted(touches),
                unresolved=any(v is None and str(ai) not in r["batches"][bi].get("ranges", {}).get(str(ci), {})
                               for bi, b in enumerate(r["batches"]) for ci, c in enumerate(b["commands"])
                               for ai, v in enumerate(c)),
                decisions=r["decisions"], ended=r["ended"]))

    def between(self, f, t):
        """(transitions from f to t, other recipes that start t)."""
        direct, other = [], []
        for r in self.recipes:
            if t not in r["starts"]:
                continue
            if f is not None and f != t and f in r["touches"]:
                direct.append(r)
            else:
                other.append(r)
        rank = lambda r: (r["source"] == "script combination", r["unresolved"], r["script"])
        return sorted(direct, key=rank), sorted(other, key=rank)

    def room_labels(self, census):
        """song -> rooms where it plays, best first.

        1. Non-global scripts that act on the song while it plays (start
           it, set its hooks/parts, jump it...).  Stops, fades and status
           checks are left out: a room fades the music it is leaving.
        2. Songs only a global script starts: the room argument a caller
           passes that is not the caller's own room (Woodtick's cartographer
           door, in room 7, calls SC_096(7, 8): 8 is where 104 plays).
        """
        playing_ops = {"start", "set_hook", "part_onoff", "part_volume", "jump",
                       "set_volume", "set_speed", "set_transpose", "scan", "set_loop",
                       "get_param", "set_priority", "set_pan"}
        cnt = defaultdict(lambda: defaultdict(int))
        for sid, kinds in census["songs"].items():
            for kind, refs in kinds.items():
                for ref in refs:
                    key = ref["script"]
                    s = self.by_key.get(key)
                    if not s or s.kind == "global":
                        continue
                    if kind == "enqueue_command":
                        if "then start(" not in ref["text"]:
                            continue
                    elif kind not in playing_ops:
                        continue
                    cnt[int(sid)][self.names.get(s.room, "")] += 1
        labels = {sid: [n for n, _ in sorted(c.items(), key=lambda x: -x[1]) if n]
                  for sid, c in cnt.items()}
        for r in self.recipes:
            if not r["source"].startswith("called by"):
                continue
            caller_room = int(r["source"].split("(room ")[1].split()[0])
            dest = [a for a in r["args"] if a is not None and a in self.names and a != caller_room]
            for sid in r["starts"]:
                if labels.get(sid):
                    continue
                for a in dest[:1]:
                    labels.setdefault("guess:%d" % sid, [])
                    if self.names[a] not in labels["guess:%d" % sid]:
                        labels["guess:%d" % sid].append(self.names[a])
        for k in [k for k in labels if isinstance(k, str)]:
            sid = int(k.split(":")[1])
            if not labels.get(sid):
                labels[sid] = [n + "?" for n in labels[k]]
            del labels[k]
        return labels


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    g = Game(DEFAULT_DIR)
    tr = Transitions(g, census_mod.load(DEFAULT_DIR))
    print("%d recipes from %d scripts" % (len(tr.recipes), len({r["script"] for r in tr.recipes})))
    if len(argv) >= 2:
        f, t = int(argv[0]), int(argv[1])
        direct, other = tr.between(f, t)
        print("game transitions %d -> %d: %d" % (f, t, len(direct)))
        for r in direct:
            print("  %s%s  [%s]" % (r["script"], tuple(r["args"]) if r["args"] else "", r["source"]))
            for line in r["text"]:
                print("      " + line)
        print("other recipes that start %d: %d" % (t, len(other)))


if __name__ == "__main__":
    sys.exit(main())
