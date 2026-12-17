#!/usr/bin/env python3
"""Rebuild a game's derived data from inputs + decisions, in the one order
that works (docs/archive/plan_vanilla_and_recipes.md M1 item 3).

The steps and their order live in data/<game>/provenance.json "rebuild"
(each with the reason it sits where it does); a game without one gets
DEFAULT_STEPS (rooms, scripts, sound effects).  `make GAME=<game> derived`
runs this; tools/checks/verify_repro.py runs the same steps in a scratch worktree.
After it, `make GAME=<game> [CART=...]` builds the carts.

  python3 tools/build/rebuild_derived.py --game mi1-ega            # every step
  python3 tools/build/rebuild_derived.py --game mi1-ega --list
  python3 tools/build/rebuild_derived.py --game mi1-ega --from rebake
  python3 tools/build/rebuild_derived.py --game mi1-ega --only sfx

Each step's output goes to build/<game>/derived_logs/<step>.log.  Stops at
the first failing step (exit 2) and prints the log's tail.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = ROOT


# What every game needs; a game whose derived data takes more (MI1, Loom)
# lists its own steps in provenance.json "rebuild".  Steps run from the
# repository root with SCUMM64_GAME set (step_env).
DEFAULT_STEPS = [
    {"name": "rooms",
     "_why": "room views, masks, walkboxes, objects and object images; the "
             "scripts step reads the room dirs",
     "run": "bash tools/build/regenerate_rooms.sh"},
    {"name": "scripts",
     "_why": "global scripts, then every room's scripts, then object_defs.json, "
             "which make needs",
     "run": "bash tools/build/regenerate_scripts.sh"},
    {"name": "sfx",
     "_why": "the sound effects, rendered from the original sound resources",
     "run": "python3 tools/audio/render_sfx_stream.py --emit-all "
            "data/$SCUMM64_GAME/unpacked --out-dir data/$SCUMM64_GAME/sid/sfx"},
]


def load_steps(tree, game):
    if not (tree / "data" / game / "game.json").exists():
        sys.exit(f"no game {game!r}: data/{game}/game.json is missing")
    prov = tree / "data" / game / "provenance.json"
    if not prov.exists():
        return DEFAULT_STEPS
    return json.loads(prov.read_text()).get("rebuild") or DEFAULT_STEPS


def step_env(tree, game):
    env = dict(os.environ, SCUMM64_GAME=game,
               PATH=f"{tree / 'tools' / 'node_modules' / '.bin'}:{os.environ['PATH']}")
    env.pop("SCUMM64_CART", None)
    return env


def run_steps(tree, game, steps, logs, echo=print):
    """Run steps in tree; returns [{name, exit, seconds}], stopping at a failure."""
    logs.mkdir(parents=True, exist_ok=True)
    env = step_env(tree, game)
    # The recipe stack this derived data is built for, in the Makefile's
    # RECIPE_STACK form; make refuses to build carts for another stack from it
    # (plan M6).  Removed while the steps run, written when all succeed.
    stamp = Path(tree) / "data" / game / ".derived_stack"
    stamp.unlink(missing_ok=True)
    done = []
    for step in steps:
        log = logs / f"step_{step['name']}.log"
        t0 = time.time()
        with open(log, "w") as f:
            r = subprocess.run(step["run"], shell=True, cwd=tree, env=env, stdout=f,
                               stderr=subprocess.STDOUT, executable="/bin/bash")
        dt = time.time() - t0
        done.append({"name": step["name"], "exit": r.returncode, "seconds": round(dt)})
        echo(f"  step {step['name']}: exit {r.returncode} ({dt:.0f} s)")
        if r.returncode != 0:
            break
    else:
        stamp.write_text(recipe_stack(env, tree) + "\n")
    return done


def recipe_stack(env=None, tree=ROOT):
    """'VANILLA=0 RECIPES=reference WITHOUT=' — the Makefile's RECIPE_STACK."""
    import os
    env = env if env is not None else os.environ
    van = "1" if env.get("SCUMM64_VANILLA") == "1" else "0"
    rec = " ".join((env.get("SCUMM64_RECIPES") or "reference").split())
    wo = " ".join((env.get("SCUMM64_WITHOUT") or "").split())
    out = f"VANILLA={van} RECIPES={rec} WITHOUT={wo}"
    # The input, when the unpacker recorded it (plan M8; the Makefile reads
    # the same field, so a tree unpacked before M8 keeps its old string).
    import json
    from game_paths import GamePaths
    # Read from the tree being built (verify_repro's worktree is not ROOT).
    rep = GamePaths(env.get("SCUMM64_GAME") or None, root=tree).unpacked / "unpack_report.json"
    iid = json.loads(rep.read_text()).get("input_id") if rep.exists() else None
    return out + (f" INPUT={iid}" if iid else "")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("--list", action="store_true", help="list the steps and why")
    ap.add_argument("--from", dest="start", metavar="STEP", help="start at this step")
    ap.add_argument("--only", metavar="STEP", help="run just this step")
    args = ap.parse_args()
    steps = load_steps(ROOT, args.game)
    names = [s["name"] for s in steps]
    if args.list:
        for s in steps:
            print(f"{s['name']}: {s['run'][:100]}")
            if s.get("_why"):
                print(f"    why here: {s['_why']}")
        return
    for opt in (args.start, args.only):
        if opt and opt not in names:
            sys.exit(f"no step {opt!r}; steps: {', '.join(names)}")
    if args.only:
        steps = [s for s in steps if s["name"] == args.only]
    elif args.start:
        steps = steps[names.index(args.start):]
    logs = ROOT / "build" / args.game / "derived_logs"
    print(f"rebuild_derived: {args.game}, {len(steps)} step(s), logs in {logs}", flush=True)
    done = run_steps(ROOT, args.game, steps, logs, echo=lambda m: print(m, flush=True))
    if done and done[-1]["exit"] != 0:
        log = logs / f"step_{done[-1]['name']}.log"
        tail = log.read_text(errors="replace").splitlines()[-15:]
        print(f"\nstep {done[-1]['name']} FAILED; last lines of {log}:")
        print("\n".join("    " + t for t in tail))
        sys.exit(2)


if __name__ == "__main__":
    main()
