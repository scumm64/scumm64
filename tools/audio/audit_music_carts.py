#!/usr/bin/env python3
"""Which music does each cart need?  Derived from the scripts, not guessed.

A SCUMM startSound(id) may run in any room: the id is a global resource
number.  MI1 never names a music id inline -- SC_001 loads Var[75..97] with
the ids for the installed sound card and every start is startSound(Var[N])
-- so a track's HOME room (the LFL that stores it, gen_snd_tracks.py's
default cart rule) is not the room that plays it.  The fortune teller's
theme (115, room 29) is started by room 65's entry script and by the
pass-out cutscene SC_105 (room 14's pot), both cart-2 rooms.

For every start_sound in the corpus (tools/lib/scumm_reader.iter_all_scripts):
  literal id            -> that id
  Var[N]                -> every music id some script moves into Var[N]
and the ROOMS the start can run in:
  room script / object handler -> that room
  global script                -> the rooms of its callers, recursively
                                  (start_script / chain_script sites)
A cart needs the track if any of those rooms is in its game.json rooms[].
Then compare with what gen_snd_tracks.py would ship (home room + identical
copies, or the entry's "carts") and print what each cart is missing.

    python3 tools/audio/audit_music_carts.py            # $SCUMM64_GAME, default mi1-ega
    python3 tools/audio/audit_music_carts.py --game loom-ega
Exit 1 when a cart lacks a track its scripts start.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

HERE = str(TOOLS)
sys.path.insert(0, HERE)

import music_curation as mc              # noqa: E402
from game_paths import GamePaths         # noqa: E402
from scumm_reader import iter_all_scripts  # noqa: E402


def var_key(v):
    if isinstance(v, dict) and v.get("type") in ("global", "local", "bit"):
        return (v["type"], v["id"])
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default=None)
    ap.add_argument("--manifest", default=None,
                    help="sid/tracks.json (default: the game's)")
    ap.add_argument("--include-silent", action="store_true",
                    help='also audit carts with "audio": false (a game whose '
                         'audio is not switched on yet: Loom before M8)')
    args = ap.parse_args()
    if args.game:
        os.environ["SCUMM64_GAME"] = os.environ["MI64_GAME"] = args.game
    gp = GamePaths()
    base = Path(gp.base)
    manifest = Path(args.manifest) if args.manifest else base / "sid" / "tracks.json"
    mf = json.loads(manifest.read_text()) if manifest.exists() else {"tracks": []}
    carts = [c for c in gp.manifest().get("carts", [])
             if c.get("audio", True) or args.include_silent]
    # game data, not tool knowledge: scripts whose starts/calls do not count
    # (MI1: SC_004 is the developers' debug key handler, with shortcuts into
    # the credits and the fights)
    ignore = {int(k): v for k, v in mf.get("audit_ignore_scripts", {}).items()}
    cart_rooms = {c["id"]: {r["scumm_id"] for r in c["rooms"]} for c in carts}

    tracks = mc.list_tracks(base)
    canon = {}                         # any music id -> listed (canonical) id
    home = defaultdict(set)            # canonical id -> rooms holding a copy
    for t in tracks:
        canon[t["id"]] = t["id"]
        home[t["id"]].add(t["room"])
        for d, room in t["dup_rooms"].items():
            canon[int(d)] = t["id"]
            home[t["id"]].add(room)
    music_ids = set(canon)

    # ---- scan ------------------------------------------------------------
    var_values = defaultdict(lambda: defaultdict(set))  # Var -> id -> {scope}
    starts = []                        # (scope, sound operand, script id)
    callers = defaultdict(set)         # global script -> {scope that starts it}
    # Calls with their argument lists, to resolve a sound passed in as a
    # parameter (Loom: startScript(39, [25]) -> SC_39 startSound(Local[0])).
    # Key: ("SC", n) for a global, ("LS", room, n) for a room-local script.
    call_args = defaultdict(list)      # callee key -> [(caller scope, args)]
    for kind, key, insts in iter_all_scripts():
        scope = ("SC", key[0]) if kind == "SC" else ("ROOM", key[0])
        if kind == "SC" and key[0] in ignore:
            continue
        me = None                      # this script's own callee key
        if kind == "SC":
            me = ("SC", key[0])
        elif kind == "ROOM" and str(key[1]).startswith("LS_"):
            me = ("LS", key[0], int(str(key[1])[3:]))
        for ins in insts:
            t = ins.get("type")
            if t == "move":
                k = var_key(ins.get("result"))
                v = ins.get("value")
                if (k and k[0] == "global" and isinstance(v, dict)
                        and v.get("type") == "literal"):
                    var_values[k][v["value"]].add(scope)
            elif t in ("start_sound", "start_music"):
                starts.append((scope, ins.get("sound"), me))
            elif t in ("start_script", "chain_script"):
                s = ins.get("script")
                if isinstance(s, dict) and s.get("type") == "literal":
                    callers[s["value"]].add(scope)
                    n = s["value"]
                    ck = ("LS", scope[1], n) if n >= 200 and scope[0] == "ROOM" \
                        else ("SC", n)
                    call_args[ck].append((scope, ins.get("args") or []))

    def rooms_of(scope, depth=0, seen=None):
        """Rooms a scope can run in: its own room, or its callers' rooms."""
        seen = seen or set()
        if scope in seen or depth > 6:
            return set()
        seen.add(scope)
        if scope[0] == "ROOM":
            return {scope[1]}
        out = set()
        for c in callers.get(scope[1], ()):
            out |= rooms_of(c, depth + 1, seen)
        return out

    def scope_name(scope):
        return f"SC_{scope[1]:03d}" if scope[0] == "SC" else f"room {scope[1]}"

    need = defaultdict(lambda: defaultdict(set))   # cart -> id -> {evidence}
    unresolved = set()
    def add_need(rooms, ids, evidence):
        for cid, rs in cart_rooms.items():
            if rooms & rs:
                for i in ids:
                    need[cid][canon[i]].add(f"{evidence} in rooms {sorted(rooms & rs)}")

    for scope, snd, me in starts:
        where = scope_name(scope)
        srcs = {}
        if isinstance(snd, dict) and snd.get("type") == "literal":
            ids = {snd["value"]}
            how = f"startSound({snd['value']})"
        else:
            k = var_key(snd)
            how = (f"startSound({snd.get('type', '?')}[{snd.get('id', '?')}])"
                   if isinstance(snd, dict) else "startSound(?)")
            if isinstance(snd, dict) and snd.get("type") == "local" and me:
                # A parameter: follow the callers' argument lists.  Each
                # literal argument is a start in the CALLER's rooms; a
                # non-literal argument stays unresolved.
                idx = snd.get("id")
                found = False
                for cscope, cargs in call_args.get(me, ()):
                    a = cargs[idx] if idx < len(cargs) else None
                    if isinstance(a, dict) and a.get("type") == "literal":
                        if a["value"] in music_ids:
                            found = True
                            add_need(rooms_of(cscope), {a["value"]},
                                     f"{scope_name(cscope)} -> {where} "
                                     f"{how} = {a['value']}")
                    else:
                        unresolved.add((scope_name(cscope), f"-> {where} {how}",
                                        "non-literal argument"))
                if not found and not call_args.get(me):
                    unresolved.add((where, how, "parameter, no caller found"))
                continue
            if not k or k[0] != "global":
                unresolved.add((where, how, "parameter"))
                continue
            srcs = var_values.get(k, {})
            # A music variable (MI1: Var[75..97]) only ever receives sound
            # ids -- the AdLib ids and the other sound card's 150+ aliases.
            # A variable that also takes small literals (a counter, a verb
            # id, a coordinate) is scratch; its music-looking values are
            # coincidence (MI1 Var[100] = 101 is a verb-colour loop bound).
            mixed = sorted(v for v in srcs if v not in music_ids and v < 150)
            if mixed:
                unresolved.add((where, how,
                                f"scratch variable (also = {mixed[:6]}), ignored"))
                continue
            ids = set(srcs)
        ids = {i for i in ids if i in music_ids}
        if not ids:
            continue
        rooms = rooms_of(scope)
        if not rooms:
            unresolved.add((where, how, f"no room caller -> {sorted(ids)}"))
            continue
        for cid, rs in cart_rooms.items():
            if rooms & rs:
                for i in ids:
                    via = ""
                    if srcs:
                        via = " (" + ", ".join(
                            f"{i} <- {'/'.join(sorted(scope_name(x) for x in srcs[i]))}"
                            for i in [i]) + ")"
                    need[cid][canon[i]].add(
                        f"{where} {how}{via} in rooms {sorted(rooms & rs)}")

    # ---- what the generator ships -----------------------------------------
    listed = {t["id"]: t for t in mf.get("tracks", [])}
    ships = {}
    for cid, rs in cart_rooms.items():
        ships[cid] = {i for i, t in listed.items()
                      if (cid in t["carts"] if "carts" in t
                          else bool(home[i] & rs))}

    rc = 0
    for cid in cart_rooms:
        needed = set(need[cid])
        missing = sorted(needed - ships[cid])
        unlisted = sorted(i for i in needed if i not in listed)
        extra = sorted(ships[cid] - needed)
        print(f"{cid}: needs {sorted(needed)}; ships {sorted(ships[cid])}")
        for i in sorted(needed):
            for ev in sorted(need[cid][i]):
                print(f"    {i:3d}  {ev}")
        if extra:
            print(f"  extra (shipped, no start found on this cart): {extra}")
        if missing:
            rc = 1
            print(f"  MISSING: {missing}"
                  + (f"  (not in {manifest.name}: {unlisted})" if unlisted else "")
                  + "  -> add \"carts\" to those entries (or list them)")
    for where, how, why in sorted(unresolved):
        print(f"unresolved: {where} {how}: {why}")
    for n, why in sorted(ignore.items()):
        print(f"ignored: SC_{n:03d}: {why}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
