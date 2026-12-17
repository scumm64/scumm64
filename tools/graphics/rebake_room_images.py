#!/usr/bin/env python3
"""Re-bake every image SCUMM64 draws ON a room's background, in the one order
that keeps them all — after the background art or its conversion changed.

A room's .objimg sidecar holds whole C64 cells (figure + the background
around it, and the background that erases it), quantized from the original
BM.ppm through the room-view pipeline.  Nothing in `make` regenerates them, so
a changed background leaves every baked image carrying the old one.  Five
bakers write them; the order matters because the first REPLACES the sidecar
and the rest MERGE into it:

  1. room objects     gen_object_patches.py --room N   (fresh sidecar of the
                      room's own objects and their state images; every
                      record of the old sidecar that this bake does not
                      produce is kept for steps 2-4)
  2. ambient loops    rebake_anim_frames.py --room N   (full cell sets for
                      looping object animations: bar fire, pot, candles)
  3. static poses     gen_actor_patches.py --from-config --room N
                      (bitmap actors in actor_config.json)
  4. planted figures  gen_actor_patches.py --animations --only N:A
                      (actor_animations.json; after 3, a planted entry
                      supersedes its actor's static pose)
  5. colour variants  gen_room_color_variants.py   (.objimg.alias<N> files of
                      pseudo-rooms whose host room is re-baked)

Every baker quantizes with the room's own conversion settings
(gen_object_patches.room_quant_settings: colorspace, palette, forced
background).

Without --apply nothing is written: the plan, each room's settings and any
uncommitted sidecar are listed.  With --apply every sidecar it may touch is
backed up first (build/<game>/rebake_backup_<time>/), and a room whose sidecar has uncommitted changes is refused
unless --force (those are someone's work in progress).

    python3 tools/graphics/rebake_room_images.py                  # plan, every room
    python3 tools/graphics/rebake_room_images.py --room 83        # plan, one room
    python3 tools/graphics/rebake_room_images.py --room 83 --apply
    python3 tools/graphics/rebake_room_images.py --apply --jobs 4

Rooms are baked in parallel (--jobs, default half the CPU cores): each room's
five steps run in order in their own processes and write only that room's
sidecar; the colour variants, which span rooms, run last on their own.  The
result does not depend on --jobs.

Which records step 1 replaces is decided by what gen_object_patches
produces, not by id: a state image's id is obj | (state-1) << 12, and MI2's
own objects run past 1000, so no id threshold separates objects from baked
figures.  A kept record that no actor_animations row or actor_config static
pose claims (synth_claims.py) is an orphan of an older curation: it is
reported (ORPHAN lines and a summary), never dropped.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))

import gen_object_patches as gop  # noqa: E402
import synth_claims  # noqa: E402
from game_paths import GamePaths  # noqa: E402


def room_sidecars(gp):
    """{room id: .objimg path} for every room that has one."""
    out = {}
    for p in sorted(gp.rooms.glob("room_*/*.objimg")):
        try:
            out[int(p.parent.name.split("_")[1])] = p
        except (IndexError, ValueError):
            continue
    return out


def planted_pairs(gp, rooms):
    """{room: [actor, ...]} of the actor_animations entries in `rooms`."""
    out = {}
    try:
        entries = json.loads(gp.actor_animations.read_text()).get("animations", [])
    except (OSError, ValueError):
        return out
    for e in entries:
        r = int(e["room"])
        if r in rooms:
            a = int(e["actor"])
            if a not in out.setdefault(r, []):
                out[r].append(a)
    return out


def config_rooms(gp):
    """Rooms with a static bitmap pose (gen_actor_patches.bake_from_config)."""
    try:
        cfg = json.loads(gp.actor_config.read_text())
    except (OSError, ValueError):
        return set()
    return {int(r) for r, rd in cfg.get("rooms", {}).items()
            if any(e.get("width_forced") for e in (rd.get("actors") or {}).values())}


def alias_hosts(gp):
    try:
        return {int(h) for h in json.loads(gp.pseudorooms.read_text())}
    except (OSError, ValueError, AttributeError):
        return set()


def uncommitted(paths):
    """The paths git reports as modified (staged or not)."""
    if not paths:
        return set()
    r = subprocess.run(["git", "status", "--porcelain", "--"] + [str(p) for p in paths],
                       capture_output=True, text=True, cwd=str(TOOLS.parent))
    dirty = set()
    for line in r.stdout.splitlines():
        dirty.add((TOOLS.parent / line[3:].strip()).resolve())
    return dirty


class BakeError(Exception):
    pass


def run(cmd, env, log=None):
    """Run one baker.  With `log` (a list) its output is collected there, so
    rooms baked in parallel print as whole blocks; without, it streams."""
    line = "  $ " + " ".join(str(c) for c in cmd)
    full = [sys.executable] + [str(c) for c in cmd]
    if log is None:
        print(line)
        r = subprocess.run(full, env=env, cwd=str(TOOLS.parent))
    else:
        log.append(line)
        r = subprocess.run(full, env=env, cwd=str(TOOLS.parent),
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log.append(r.stdout.rstrip("\n"))
    if r.returncode != 0:
        raise BakeError(f"failed ({r.returncode}): {' '.join(str(c) for c in cmd)}")


def bake_room(r, sidecar, statics, planted, claimed, env):
    """Steps 1-4 for one room, in order.  Returns (room, log lines, orphan ids)."""
    log = [f"\n=== room {r} ==="]
    try:
        fresh_ids = bake_objects(r, sidecar, env, log)
        run([TOOLS / "graphics/rebake_anim_frames.py", "--room", r], env, log)
        if r in statics:
            run([TOOLS / "graphics/gen_actor_patches.py", "--from-config", "--room", r], env, log)
        for a in planted.get(r, []):
            run([TOOLS / "graphics/gen_actor_patches.py", "--animations", "--only", f"{r}:{a}"], env, log)
    except BakeError as e:
        log.append(f"  {e}")
        raise BakeError("\n".join(log)) from None
    _rb, final = gop.parse_sidecar(sidecar.read_bytes())
    orphans = sorted({rec["obj_id"] for rec in final} - fresh_ids - claimed)
    if orphans:
        log.append(f"  ORPHAN room {r}: {orphans} kept from the old sidecar; no object, "
                   f"planted row or static pose produces them")
    return r, log, orphans


def bake_objects(room, sidecar, env, log=None):
    """Step 1: every record the object bake produces (objects and state
    images, whatever their ids) afresh; the old sidecar's other records kept
    for steps 2-4.  Returns the ids the object bake produced."""
    room_b, old = gop.parse_sidecar(sidecar.read_bytes())
    with tempfile.TemporaryDirectory() as td:
        run([TOOLS / "graphics/gen_object_patches.py", "--room", room, "--out", td], env, log)
        _rb, fresh = gop.parse_sidecar((Path(td) / f"room{room}.objimg").read_bytes())
    fresh_ids = {r["obj_id"] for r in fresh}
    records = fresh + [r for r in old if r["obj_id"] not in fresh_ids]
    blob = gop.build_sidecar(room_b, records)
    gop.verify_sidecar(room_b, records, blob)
    sidecar.write_bytes(blob)
    return fresh_ids


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--room", type=int, action="append",
                    help="only this room (repeatable); default every room")
    ap.add_argument("--apply", action="store_true",
                    help="run the bakers (default: only show the plan)")
    ap.add_argument("--force", action="store_true",
                    help="also re-bake rooms whose sidecar has uncommitted changes")
    ap.add_argument("--jobs", "-j", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                    help="rooms baked at once (default: half the CPU cores, here %(default)s)")
    args = ap.parse_args()

    gp = GamePaths()
    sidecars = room_sidecars(gp)
    rooms = sorted(args.room) if args.room else sorted(sidecars)
    missing = [r for r in rooms if r not in sidecars]
    if missing:
        raise SystemExit(f"no .objimg sidecar for room(s) {missing}")
    planted = planted_pairs(gp, set(rooms))
    statics = config_rooms(gp) & set(rooms)
    hosts = alias_hosts(gp) & set(rooms)
    dirty = uncommitted([sidecars[r] for r in rooms])

    print(f"{gp.game}: {len(rooms)} room(s)")
    for r in rooms:
        ro = gop.find_room_dir(r)
        w = gop.ega_indices_from_ppm(ro / "BM.ppm")[1] if ro and (ro / "BM.ppm").exists() else 0
        cs, bg, pal = gop.room_quant_settings(r, w)
        steps = ["objects", "ambient loops"] + (["static poses"] if r in statics else []) \
            + ([f"planted {r}:{a}" for a in planted.get(r, [])]) \
            + (["colour variants"] if r in hosts else [])
        print(f"  room {r:3d}  colorspace {cs or 'default'}, palette "
              f"{pal or 'pepto'}, background "
              f"{bg if bg is not None else 'png2prg'}: {', '.join(steps)}"
              + ("   [UNCOMMITTED sidecar]" if sidecars[r].resolve() in dirty else ""))
    if not args.apply:
        print("\nplan only — nothing written (--apply runs it)")
        return 0
    blocked = [r for r in rooms if sidecars[r].resolve() in dirty]
    if blocked and not args.force:
        raise SystemExit(f"room(s) {blocked} have uncommitted sidecar changes — "
                         f"commit or set them aside, or pass --force")

    env = dict(os.environ, SCUMM64_GAME=gp.game)
    env["PATH"] = env.get("PATH", "") + os.pathsep + str(TOOLS / "node_modules" / ".bin")
    backup = gp.root / "build" / gp.game / f"rebake_backup_{time.strftime('%Y%m%d_%H%M%S')}"
    backup.mkdir(parents=True)
    for r in rooms:
        for p in sidecars[r].parent.glob("*.objimg*"):
            shutil.copy2(p, backup / p.name)
    print(f"\nbacked up the sidecars to {backup}")

    jobs = max(1, min(args.jobs, len(rooms)))
    print(f"baking {len(rooms)} room(s), {jobs} at a time")
    t0 = time.time()
    failed, orphans = [], {}
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futs = {pool.submit(bake_room, r, sidecars[r], statics, planted,
                            synth_claims.claimed_ids(gp, r), env): r for r in rooms}
        for i, f in enumerate(as_completed(futs), 1):
            try:
                _r, log, orph = f.result()
                if orph:
                    orphans[_r] = orph
                print("\n".join(log))
            except BakeError as e:
                print(str(e))
                failed.append(futs[f])
            print(f"  [{i}/{len(rooms)} rooms, {time.time() - t0:.0f} s]", flush=True)
    if failed:
        raise SystemExit(f"bake failed for room(s) {sorted(failed)}; the other rooms are "
                         f"baked.  To undo: copy {backup}/* back into each room dir.")
    if hosts:
        print("\n=== colour variants ===")
        run([TOOLS / "graphics/gen_room_color_variants.py"], env)

    if orphans:
        print(f"\nORPHANS in {len(orphans)} room(s): records no object, planted row or "
              f"static pose produces (left in place; an empty-tree bake would not have them):")
        for r in sorted(orphans):
            print(f"  room {r}: {orphans[r]}")
    print(f"\ndone: {len(rooms)} room(s).  Review `git diff --stat {gp.rooms}` and "
          f"rebuild the carts.  To undo: copy {backup}/* back into each room dir.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
