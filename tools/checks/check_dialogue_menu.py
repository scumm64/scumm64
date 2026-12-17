#!/usr/bin/env python3
"""List the dialogue-menu opcodes (DIALOGUE_BEGIN/ADD/ADD_DYN/WAIT/END) in a
game's converted scripts.

game.json dialect "dialogue_menu": false compiles the engine's choice menu
out (GAME_DIALOGUE_MENU 0: the option renderer, the choice/page commits and
their input branches, src/game/ui_core.c, handle_input.s).  A script that then
opened a menu would wait forever for a choice nobody can make, so
gen_game_limits.py runs this check and refuses the flag when any of these
opcodes is in the corpus.

Corpus: every room and orphan scripts.json (decoded from each script start:
entry, exit, local and object scripts) and every global-script blob
(global_scripts*.bin + its index*.json).  The decode runs on to each script's
STOP, so code past an unconditional JMP is covered too.

    python3 tools/checks/check_dialogue_menu.py --game loom-ega     # exit 1 if found
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, str(TOOLS))
from disasm_mi64 import Disassembler  # noqa: E402

MENU_OPS = {0xB0, 0xB1, 0xB2, 0xB3, 0xB4}   # disasm_mi64.OPCODES DIALOGUE_*


def _walk(code, dis, starts, label, hits):
    seen = set()
    for s in sorted(set(starts)):
        pc = s
        while 0 <= pc < len(code) and pc not in seen:
            seen.add(pc)
            try:
                nm, _h, sz, _x = dis.decode_one(pc)
            except Exception:                                    # noqa: BLE001
                break
            if sz <= 0:
                break
            if code[pc] in MENU_OPS and nm.startswith("DIALOGUE"):
                hits.append(f"{label} +{pc}: {nm}")
            if nm == "STOP":
                break
            pc += sz


def scan(root):
    """(hits, n_sources) for data/<game> at `root`."""
    hits, n = [], 0
    for p in (sorted(glob.glob(os.path.join(root, "rooms", "*", "scripts.json")))
              + sorted(glob.glob(os.path.join(root, "orphan", "**", "scripts.json"),
                                 recursive=True))):
        try:
            d = json.load(open(p))
        except Exception:                                        # noqa: BLE001
            continue
        code = d.get("bytecode")
        if isinstance(code, str):
            code = json.loads(code)
        if not code:
            continue
        starts = [d[k] for k in ("entry_script", "exit_script")
                  if isinstance(d.get(k), int)]
        for key in ("object_scripts", "local_scripts"):
            starts += [e["offset"] for e in (d.get(key) or [])
                       if isinstance(e, dict) and isinstance(e.get("offset"), int)]
        dis = Disassembler(code, d.get("messages") or [], d.get("_collision_sizes") or {})
        _walk(code, dis, starts, os.path.relpath(p, root), hits)
        n += 1
    gdir = os.path.join(root, "global_scripts")
    for idx_p in sorted(glob.glob(os.path.join(gdir, "index*.json"))):
        bin_p = os.path.join(gdir, "global_scripts"
                             + os.path.basename(idx_p)[len("index"):-len(".json")] + ".bin")
        if not os.path.exists(bin_p):
            continue
        idx = json.load(open(idx_p))
        blob = open(bin_p, "rb").read()
        banks = [e["bank"] for e in idx.values()
                 if isinstance(e, dict) and isinstance(e.get("bank"), int)]
        if not banks:
            continue
        base = min(banks)
        for num, e in idx.items():
            if not (isinstance(e, dict) and all(isinstance(e.get(k), int)
                                                for k in ("bank", "offset", "bytecode_size"))):
                continue
            fo = (e["bank"] - base) * 0x4000 + e["offset"]
            code = list(blob[fo:fo + e["bytecode_size"]])
            _walk(code, Disassembler(code, [], {}), [0],
                  f"{os.path.basename(idx_p)} SC_{num}", hits)
            n += 1
    return hits, n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    a = ap.parse_args()
    root = os.path.join(str(ROOT),
                        "data", a.game)
    hits, n = scan(root)
    print(f"{a.game}: {n} script sources, {len(hits)} dialogue-menu opcode(s)")
    for h in hits[:40]:
        print("  " + h)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
