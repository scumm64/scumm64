#!/usr/bin/env python3
"""What the game's scripts do to the music: every startSound / stopSound /
isSoundRunning and every soundKludge (iMUSE doCommand) call, with the
script and room it sits in, grouped into the batches a script flushes with
soundKludge(-1), and indexed by song.

Decoding is tools/convert/re/scumm_disasm.py's ScummV5Reader (offset-identical to
`descumm -5` over every MI2 script block; 2049 soundKludge calls, 772
flushes).  Operands that are
variables are resolved when the same script assigned the variable a literal
earlier in straight-line order -- a heuristic, flagged as `guess` in the
output, since a branch may have changed it.  Context text comes from
`descumm -5` when it is installed.

Output: tools/audio/imuse_player/cache/<game>/census.json (gitignored: it is
derived from the game data).

    python3 -m imuse_player.census                 # build + summary
    python3 -m imuse_player.census --song 113      # what scripts do to song 113
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

from .resources import DEFAULT_DIR, Game
from .scripts import all_scripts, room_names

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS / "convert" / "re"))
from scumm_disasm import ScummV5Reader  # noqa: E402

VAR_SOUNDRESULT = 56          # v5 (scumm/vars.cpp: VAR_SOUNDRESULT = 56)

CMD0 = {2: "nop", 3: "nop", 6: "set_master_volume", 7: "get_master_volume",
        8: "start", 9: "stop", 10: "stop_all", 11: "stop_all", 13: "status",
        16: "set_volchan", 17: "set_channel_volume", 18: "set_volchan_entry"}
CMD1 = {0: "get_param", 1: "set_priority", 2: "set_volume", 3: "set_pan",
        4: "set_transpose", 5: "set_detune", 6: "set_speed", 7: "jump",
        8: "scan", 9: "set_loop", 10: "clear_loop", 11: "part_onoff",
        12: "set_hook", 13: "fade_volume", 14: "enqueue_trigger",
        15: "enqueue_command", 16: "clear_queue", 19: "get_param",
        20: "set_hook", 21: "nop", 22: "part_volume", 23: "query_queue",
        24: "nop"}
HOOK_CLASS = {0: "jump", 1: "transpose", 2: "part_onoff", 3: "part_volume",
              4: "part_program", 5: "part_transpose"}
GET_PARAM = {0: "priority", 1: "volume", 2: "pan", 3: "transpose", 4: "detune",
             5: "speed", 6: "track", 7: "beat", 8: "tick", 9: "loop_counter",
             10: "loop_to_beat", 11: "loop_to_tick", 12: "loop_from_beat",
             13: "loop_from_tick", 14: "part_on", 15: "part_vol",
             17: "part_transpose", 18: "hook_jump", 19: "hook_transpose",
             20: "hook_part_onoff", 21: "hook_part_volume",
             22: "hook_part_program", 23: "hook_part_transpose"}


def command_name(a0):
    if a0 is None:
        return "?"
    a0 &= 0xFFFF
    param, cmd = a0 >> 8, a0 & 0xFF
    if param == 0:
        return CMD0.get(cmd, "cmd0_%d" % cmd)
    if param == 1:
        return CMD1.get(cmd, "cmd1_%d" % cmd)
    return "param%d_%d" % (param, cmd)


def describe(vals):
    """One-line meaning of a doCommand argument list (ints or None)."""
    a = list(vals) + [None] * 8
    name = command_name(a[0])
    s = lambda v: "?" if v is None else str(v)
    if name in ("start", "stop", "status"):
        return "%s(%s)" % (name, s(a[1]))
    if name == "set_hook":
        return "set_hook(song %s, %s=%s%s)" % (
            s(a[1]), HOOK_CLASS.get(a[2], "class%s" % s(a[2])), s(a[3]),
            "" if a[2] in (0, 1) else ", chan %s" % s(a[4]))
    if name in ("get_param",):
        return "get_param(song %s, %s%s)" % (
            s(a[1]), GET_PARAM.get(a[2], s(a[2])),
            ", chan %s" % s(a[3]) if a[2] is not None and a[2] >= 14 else "")
    if name == "enqueue_trigger":
        return "on song %s marker %s:" % (s(a[1]), s(a[2]))
    if name == "enqueue_command":
        if a[1] is not None and (a[1] & 0xFFFF) == 0xFFFF:
            return "  (end of trigger)"
        return "  then " + describe(a[1:8])
    if name == "fade_volume":
        return "fade_volume(song %s, to %s, over %s/60 s)" % (s(a[1]), s(a[2]), s(a[3]))
    if name in ("jump", "scan"):        # every field, zeros too: formatc.census_jumps reads them
        return "%s(song %s, track %s, beat %s, tick %s)" % (name, s(a[1]), s(a[2]), s(a[3]), s(a[4]))
    if name == "part_onoff":
        return "part_onoff(song %s, chan %s, %s)" % (s(a[1]), s(a[2]), s(a[3]))
    if name == "part_volume":
        return "part_volume(song %s, chan %s, %s)" % (s(a[1]), s(a[2]), s(a[3]))
    if name == "query_queue":
        return "query_queue(%s)" % {0: "trigger count", 1: "trigger type",
                                    2: "trigger sound"}.get(a[1], s(a[1]))
    args = [s(v) for v in a[1:8]]
    while args and args[-1] in ("?", "0"):
        args.pop()
    return "%s(%s)" % (name, ", ".join(args))


def _songs_of(vals):
    """Sound ids a doCommand argument list is about."""
    a = list(vals) + [None] * 8
    name = command_name(a[0])
    if name in ("set_master_volume", "get_master_volume", "stop_all", "clear_queue",
                "query_queue", "nop", "set_channel_volume", "set_volchan_entry", "?"):
        return []
    if name == "enqueue_command":
        return _songs_of(a[1:8])
    return [a[1]] if a[1] is not None else []


def _var_key(v):
    if not isinstance(v, dict):
        return None
    t = v.get("type")
    if t in ("global", "local", "bit"):
        return "%s:%d" % (t, v["id"])
    return None


def _var_name(v):
    t = v.get("type")
    if t == "global":
        return "Var[%d]" % v["id"]
    if t == "local":
        return "Local[%d]" % v["id"]
    if t == "bit":
        return "Bit[%d]" % v["id"]
    if t == "indexed":
        return "Var[%d + ...]" % v["base"]
    return t


def _value(v, consts):
    """(int or None, text, guessed)"""
    if not isinstance(v, dict):
        return None, "?", False
    if v.get("type") == "literal":
        val = v["value"]
        if val >= 0x8000:
            val -= 0x10000
        return val, str(val), False
    k = _var_key(v)
    if k in consts:
        return consts[k], "%s=%d" % (_var_name(v), consts[k]), True
    return None, _var_name(v), False


def _mentions_var(x, var_id):
    if isinstance(x, dict):
        if x.get("type") == "global" and x.get("id") == var_id:
            return True
        return any(_mentions_var(v, var_id) for v in x.values())
    if isinstance(x, list):
        return any(_mentions_var(v, var_id) for v in x)
    return False


def scan_script(script):
    ins = ScummV5Reader(script.code, version=5).disasm_all()
    consts = {}
    ops = []
    batch, batch_no = None, 0
    pending_result = None
    for i in ins:
        t = i.get("type")
        off = i["offset"]
        if t in ("start_sound", "start_music", "stop_sound", "stop_music", "is_sound_running"):
            val, txt, g = _value(i.get("sound", {}), consts)
            kind = {"start_sound": "start", "start_music": "start", "stop_sound": "stop",
                    "stop_music": "stop", "is_sound_running": "is_running"}[t]
            ops.append(dict(offset=off, kind=kind, sound=val, text="%s(%s)" % (kind, txt),
                            guess=g))
        elif t == "sound_kludge_4c":
            vals, texts, guessed = [], [], False
            for a in i.get("args", []):
                v, tx, g = _value(a, consts)
                vals.append(v)
                texts.append(tx)
                guessed |= g
            if vals and vals[0] == -1:
                if batch:
                    ops.append(batch)
                    pending_result = batch
                batch = None
                continue
            if batch is None:
                batch_no += 1
                batch = dict(offset=off, kind="kludge", batch=batch_no, commands=[],
                             result_reads=0)
            batch["commands"].append(dict(offset=off, args=vals, arg_text=texts,
                                          guess=guessed, text=describe(vals)))
        else:
            if pending_result is not None and _mentions_var(
                    {k: v for k, v in i.items() if k not in ("offset", "opcode", "length")},
                    VAR_SOUNDRESULT):
                pending_result["result_reads"] += 1
        # constant tracking (straight-line; any other write to a var drops it)
        if t == "move":
            k = _var_key(i.get("result"))
            v = i.get("value", {})
            if k:
                if isinstance(v, dict) and v.get("type") == "literal":
                    val = v["value"]
                    consts[k] = val - 0x10000 if val >= 0x8000 else val
                else:
                    consts.pop(k, None)
        elif "result" in i:
            k = _var_key(i.get("result"))
            if k:
                consts.pop(k, None)
        elif t in ("increment", "decrement"):
            consts.pop(_var_key(i.get("var")), None)
    if batch:
        batch["unflushed"] = True
        ops.append(batch)
    return ops


def _descumm(script):
    """descumm -5 over the script wrapped in a block header (SCRP, or LSCR +
    id byte), so its [offsets] equal ScummV5Reader's code offsets.  (-u, the
    headerless mode, mis-decodes the first instruction and shifts offsets.)"""
    exe = shutil.which("descumm") or ("/usr/games/descumm" if os.path.exists("/usr/games/descumm") else None)
    if not exe:
        return None
    if script.kind == "local":
        blk = b"LSCR" + (len(script.code) + 9).to_bytes(4, "big") + bytes((script.id & 0xFF,)) + script.code
    else:
        blk = b"SCRP" + (len(script.code) + 8).to_bytes(4, "big") + script.code
    with tempfile.NamedTemporaryFile(suffix=".bin") as f:
        f.write(blk)
        f.flush()
        r = subprocess.run([exe, "-5", "-o", f.name], capture_output=True,
                           text=True, errors="replace")
    return r.stdout or None


def cache_dir(game_dir):
    stem = sorted(Path(game_dir).glob("*.000"))[0].stem.lower()
    d = HERE / "cache" / stem
    d.mkdir(parents=True, exist_ok=True)
    return d


def build(game_dir=DEFAULT_DIR, with_text=True):
    g = Game(game_dir)
    names = room_names(g)
    scripts = []
    songs = defaultdict(lambda: defaultdict(list))
    for s in all_scripts(g):
        ops = scan_script(s)
        if not ops:
            continue
        sid = "%s@%d" % (s.name, s.room) if s.kind != "global" else s.name
        rec = dict(key=sid, kind=s.kind, room=s.room, room_name=names.get(s.room, ""),
                   name=s.name, ops=ops)
        if with_text:
            rec["descumm"] = _descumm(s)
        scripts.append(rec)
        for op in ops:
            if op["kind"] == "kludge":
                for c in op["commands"]:
                    for song in _songs_of(c["args"]):
                        songs[song][command_name(c["args"][0] if c["args"] else None)].append(
                            dict(script=sid, offset=c["offset"], text=c["text"]))
            elif op.get("sound") is not None:
                songs[op["sound"]][op["kind"]].append(dict(script=sid, offset=op["offset"],
                                                           text=op["text"]))
    out = dict(game_dir=str(game_dir), rooms={str(k): v for k, v in names.items()},
               scripts=scripts,
               songs={str(k): {kk: vv for kk, vv in v.items()} for k, v in sorted(songs.items())})
    path = cache_dir(game_dir) / "census.json"
    path.write_text(json.dumps(out, indent=1))
    return out, path


def load(game_dir=DEFAULT_DIR):
    path = cache_dir(game_dir) / "census.json"
    if not path.exists():
        return build(game_dir)[0]
    return json.loads(path.read_text())


def summary(c):
    n_k = sum(len(o["commands"]) for s in c["scripts"] for o in s["ops"] if o["kind"] == "kludge")
    n_b = sum(1 for s in c["scripts"] for o in s["ops"] if o["kind"] == "kludge")
    n_r = sum(o.get("result_reads", 0) for s in c["scripts"] for o in s["ops"] if o["kind"] == "kludge")
    n_ss = sum(1 for s in c["scripts"] for o in s["ops"] if o["kind"] != "kludge")
    unres = sum(1 for s in c["scripts"] for o in s["ops"] if o["kind"] == "kludge"
                for cm in o["commands"] if None in cm["args"])
    guess = sum(1 for s in c["scripts"] for o in s["ops"] if o["kind"] == "kludge"
                for cm in o["commands"] if cm["guess"])
    print("%d scripts touch sound: %d soundKludge commands in %d batches"
          ", %d VAR_SOUNDRESULT reads, %d start/stop/isRunning"
          % (len(c["scripts"]), n_k, n_b, n_r, n_ss))
    print("operands: %d commands have an unresolved variable, %d resolved by guess"
          % (unres, guess))
    by_name = defaultdict(int)
    for s in c["scripts"]:
        for o in s["ops"]:
            if o["kind"] == "kludge":
                for cm in o["commands"]:
                    by_name[command_name(cm["args"][0] if cm["args"] else None)] += 1
    print("commands:", ", ".join("%s %d" % kv for kv in sorted(by_name.items(), key=lambda x: -x[1])))
    print("%d songs referenced" % len(c["songs"]))


def song_report(c, song):
    refs = c["songs"].get(str(song))
    if not refs:
        print("no script references song %d" % song)
        return
    keys = {s["key"]: s for s in c["scripts"]}
    for kind, lst in sorted(refs.items()):
        print("%s (%d):" % (kind, len(lst)))
        for r in lst:
            s = keys[r["script"]]
            print("   %-24s room %3d %-10s @%04X  %s" % (r["script"], s["room"], s["room_name"],
                                                       r["offset"], r["text"]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--game-dir", default=DEFAULT_DIR)
    ap.add_argument("--song", type=int)
    ap.add_argument("--rebuild", action="store_true")
    a = ap.parse_args(argv)
    if a.rebuild or not (cache_dir(a.game_dir) / "census.json").exists():
        c, path = build(a.game_dir)
        print("wrote", path)
    else:
        c = load(a.game_dir)
    if a.song is not None:
        song_report(c, a.song)
    else:
        summary(c)


if __name__ == "__main__":
    sys.exit(main())
