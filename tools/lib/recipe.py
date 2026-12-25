#!/usr/bin/env python3
"""The recipe resolver's command line (docs/archive/plan_vanilla_and_recipes.md M6).

The resolution itself lives in game_paths.py (GamePaths.recipe_dirs,
recipe_file, manifest, actor_obj_map, without), so every converter gets the
same merged view; this tool reports on it.

  python3 tools/lib/recipe.py stack            # the active stack and its files
  python3 tools/lib/recipe.py items            # every curation item, and what it spans
  python3 tools/lib/recipe.py items room25-cannibals
  python3 tools/lib/recipe.py check            # per-entry outcome against the input

The stack comes from the environment, as in a build: SCUMM64_RECIPES (default
"reference"), SCUMM64_VANILLA=1, SCUMM64_WITHOUT (or `make RECIPES=… VANILLA=1
WITHOUT=…`).

check reports each content-keyed entry (the port profile's patches.json
source patches, then each recipe's) as
  applies         its key matches the input;
  not applicable  the input does not have the resource it edits, or the
                  entry's "applies_to" leaves this input out;
  stale           the resource is there but no longer matches (an error).
The input is the one unpacked/ was made from (unpack_report.json, matched
against game.json extract.inputs).
Only source_patches carry a content key today (find_hex + count, or
expect_hex for a whole-file replacement); the other recipe files are not
checked yet (M7/M8).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import collections
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths, add_game_arg  # noqa: E402


def _load(p, default=None):
    return json.loads(Path(p).read_text()) if Path(p).exists() else default


def item_spans(gp):
    """{slug: Counter(file -> entries)} over the active stack (WITHOUT ignored:
    this is what the items ARE)."""
    spans = collections.defaultdict(collections.Counter)
    for rd in gp.recipe_dirs():
        for e in (_load(rd / "source_patches.json", {}) or {}).get("source_patches", []):
            if e.get("item"):
                spans[e["item"]][f"{rd.name}/source_patches.json"] += 1
        for e in (_load(rd / "actor_animations.json", {}) or {}).get("animations", []):
            if e.get("item"):
                spans[e["item"]][f"{rd.name}/actor_animations.json"] += 1
        for room, rows in (_load(rd / "actor_obj_map.json", {}) or {}).items():
            if room.startswith("_"):
                continue
            for e in rows:
                if e.get("_item") and e["_item"] != "editorial":
                    spans[e["_item"]][f"{rd.name}/actor_obj_map.json"] += 1
    return spans


def cmd_stack(gp):
    dirs = gp.recipe_dirs()
    print(f"game {gp.game}: " + (" <- ".join(d.name for d in dirs) if dirs
                                 else "vanilla (no recipes)"))
    gone = sorted(gp.without())
    if gone:
        print(f"without: {', '.join(gone)}")
    for d in dirs:
        man = _load(d / "recipe.json", {}) or {}
        print(f"\n{d.name}: {man.get('title', '(no recipe.json)')}"
              f"  applies_to {man.get('applies_to', '?')}")
        for f in sorted(p.name for p in d.iterdir() if p.is_file()):
            print(f"  {f}")


def cmd_items(gp, only):
    spans = item_spans(gp)
    whys = {}
    for rd in gp.recipe_dirs():
        whys.update((_load(rd / "items.json", {}) or {}).get("items", {}))
    gone = gp.without()
    for slug in sorted(set(spans) | set(whys)):
        if only and slug not in only:
            continue
        files = ", ".join(f"{f} x{n}" for f, n in sorted(spans[slug].items())) or "(no entries)"
        mark = "  [left out: WITHOUT]" if slug in gone else ""
        print(f"{slug}{mark}\n    {files}")
        if only and whys.get(slug, {}).get("_why"):
            print(f"    why: {whys[slug]['_why']}")
    unknown = sorted(set(only or []) - set(spans) - set(whys))
    if unknown:
        sys.exit(f"recipe: no such item(s): {', '.join(unknown)}")


def cmd_check(gp):
    """Apply, per file, the port patches and then each recipe entry in order,
    as the build does, and classify every recipe entry by its content key at
    that point."""
    import source_patches as sp
    iid = gp.input_id()
    print(f"input: {iid or 'unknown'} ({gp.unpacked})")
    port_all = [e for e in (_load(gp.patches, {}) or {}).get("source_patches", [])
                if e.get("tag", "port") == "port"]
    port = [e for e in port_all if sp.applies(e, iid)]
    counts = collections.Counter()
    # The port profile's own entries first (they are applied in every build),
    # chained per file like the build: a later entry may match bytes an
    # earlier one wrote (Loom's SC_106).
    port_state = {}                 # path -> bytes after the entries applied so far
    for i, e in enumerate(port_all):
        hits = list(gp.unpacked.glob(f"DISK*/LE/{e['file']}"))
        if not sp.applies(e, iid):
            outcome = "not applicable"
        elif not hits:
            outcome = "stale"           # the build stops on a dead pattern
        else:
            try:
                new = {h: sp._apply(port_state.get(h, h.read_bytes()), e, e["file"])
                       for h in hits}
                port_state.update(new)
                outcome = "applies"
            except SystemExit:
                outcome = "stale"
        counts[outcome] += 1
        if outcome != "applies":
            print(f"  {outcome:15s} patches.json (port) #{i} {e['file']}"
                  + (f" (applies_to {', '.join(e['applies_to'])})" if e.get("applies_to") else ""))
    for rd in gp.recipe_dirs():
        rj = _load(rd / "recipe.json", {}) or {}
        if iid and rj.get("applies_to") and iid not in rj["applies_to"]:
            print(f"  note: recipe {rd.name} was authored for {', '.join(rj['applies_to'])}; "
                  f"its entries are tried on {iid} one by one")
        ents = (_load(rd / "source_patches.json", {}) or {}).get("source_patches", [])
        state = {}                  # file -> bytes after what applied so far
        for i, e in enumerate(ents):
            f = e["file"]
            if f not in state:
                hits = list(gp.unpacked.glob(f"DISK*/LE/{f}"))
                data = hits[0].read_bytes() if hits else None
                for pe in (pe for pe in port if pe["file"] == f and data is not None):
                    data = sp._apply(data, pe, f)
                state[f] = data
            if not sp.applies(e, iid) or state[f] is None:
                outcome = "not applicable"
            else:
                try:
                    state[f] = sp._apply(state[f], e, f)
                    outcome = "applies"
                except SystemExit:
                    outcome = "stale"
            counts[outcome] += 1
            if outcome != "applies":
                print(f"  {outcome:15s} {rd.name}/source_patches.json #{i} "
                      f"{f} ({e.get('item') or e.get('tag')})")
    print(f"source_patches: {dict(counts) or 'none'}")
    if counts.get("stale"):
        sys.exit(1)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_game_arg(ap)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stack")
    it = sub.add_parser("items")
    it.add_argument("slug", nargs="*")
    sub.add_parser("check")
    args = ap.parse_args()
    gp = GamePaths(getattr(args, "game", None))
    if args.cmd == "stack":
        cmd_stack(gp)
    elif args.cmd == "items":
        cmd_items(gp, set(args.slug))
    else:
        cmd_check(gp)


if __name__ == "__main__":
    main()
