#!/usr/bin/env python3
"""Convert every room's scripts from data/<game>/convert.json (plan_vanilla_and_recipes.md M4).

Replaces the per-room shell functions of regenerate_scripts.sh: the per-room
converter arguments are data (convert.json), and the post-conversion steps
are data-side scripts (data/<game>/post_patches/*.py), run in order.

For each room, in file order:
  python3 tools/convert/convert_scripts.py data/<game>/unpacked/<src> <args>
      [--class-bit-map-file data/<game>/class_bit_map.json]
      [--obj-defs data/<game>/object_defs.json   where args name --obj-defs]
      --output data/<game>/rooms/<output>
  then each post step: python3 data/<game>/post_patches/<run> [args...]
  ("{output}" in an arg is the room's scripts.json path); with SCUMM64_VANILLA=1
  only the steps tagged "port" run
  (cwd = repo root, the paths the steps were written against).

  python3 tools/convert/regenerate_room_scripts.py --game mi1-ega          # every room
  python3 tools/convert/regenerate_room_scripts.py --game mi1-ega 34 35    # some rooms
  python3 tools/convert/regenerate_room_scripts.py --game mi1-ega --list
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = ROOT


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("--list", action="store_true")
    ap.add_argument("rooms", nargs="*", help="room numbers (default: all, in convert.json order)")
    args = ap.parse_args()
    gdir = ROOT / "data" / args.game
    cfg = json.loads((gdir / "convert.json").read_text())
    rooms = cfg["rooms"]
    if args.list:
        for r in rooms:
            print(f"{r['room']}  {r['title']}  {' '.join(r['args'])}"
                  + (f"  post: {[p['run'] for p in r.get('post', [])]}" if r.get("post") else ""))
        return
    if args.rooms:
        want = {int(x) for x in args.rooms}
        known = {int(r["room"]) for r in rooms}
        missing = sorted(want - known)
        if missing:
            sys.exit(f"no recipe for room(s) {missing} in {gdir / 'convert.json'}")
        rooms = [r for r in rooms if int(r["room"]) in want]
    env = dict(os.environ, SCUMM64_GAME=args.game)
    # A vanilla build runs only the port post steps (plan_vanilla_and_recipes.md M4).
    vanilla = os.environ.get("SCUMM64_VANILLA", os.environ.get("MI64_VANILLA")) == "1"
    cbm = gdir / "class_bit_map.json"
    jobs = max(1, int(os.environ.get("REGEN_JOBS") or (os.cpu_count() or 2) // 2))
    print(f"Regenerating {len(rooms)} room script(s) for {args.game}, {jobs} at a time...", flush=True)

    def one(r):
        """Convert one room and run its post steps, in order; returns
        (output, error or None).  Rooms are independent: each writes only its
        own scripts.json."""
        log = [f"=== {r['title']} ==="]
        cmd = [sys.executable, "tools/convert/convert_scripts.py"]
        if cbm.exists():
            cmd += ["--class-bit-map-file", str(cbm.relative_to(ROOT))]
        cmd.append(str((gdir / "unpacked" / r["src"]).relative_to(ROOT)))
        for a in r["args"]:
            cmd.append(a)
            if a == "--obj-defs":
                cmd.append(str((gdir / "object_defs.json").relative_to(ROOT)))
        cmd += ["--output", str((gdir / "rooms" / r["output"]).relative_to(ROOT))]
        res = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
        log.append((res.stdout + res.stderr).rstrip("\n"))
        if res.returncode:
            return "\n".join(log), f"room {r['room']}: convert_scripts.py failed"
        for step in r.get("post", []):
            if vanilla and step.get("tag", "port") != "port":
                log.append(f"  (vanilla: skipping {step['tag']} step {step['run']})")
                continue
            out_rel = str((gdir / "rooms" / r["output"]).relative_to(ROOT))
            pc = [sys.executable, str((gdir / "post_patches" / step["run"]).relative_to(ROOT))]
            pc += [a.replace("{output}", out_rel) for a in step.get("args", [])]
            res = subprocess.run(pc, cwd=ROOT, env=env, capture_output=True, text=True)
            log.append((res.stdout + res.stderr).rstrip("\n"))
            if res.returncode:
                return "\n".join(log), f"room {r['room']}: post step {step['run']} failed"
        return "\n".join(x for x in log if x), None

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(one, rooms))      # printed in convert.json order
    for out, err in results:
        print(out, flush=True)
        if err:
            sys.exit(err)
    print("\nDone. Now rebuild: cd src && make")


if __name__ == "__main__":
    main()
