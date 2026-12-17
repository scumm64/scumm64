#!/usr/bin/env python3
"""Extract SCUMM pseudo-room (metaroom) aliases from the original scripts.

SCUMM's `pseudoRoom` opcode (0xCC, defined in script_v5.cpp and inherited by
v4) declares that one or more *pseudo-rooms* — room numbers with the high bit
set (>= 0x80) that have no room resource of their own — resolve to a real host
room. The original engine runs these at boot (in SC_001) to populate
`_resourceMapper[128]`; thereafter `startScene(room)` for any `room >= 0x80`
loads `_resourceMapper[room & 0x7F]` instead (ScummVM room.cpp:166-169).

MI1's forest (room 58) is the canonical case: SC_001 declares pseudo-rooms
201..220 -> room 58, so the maze navigation `loadRoomWithEgo(obj, 218, ...)`
keeps showing the forest image while the script logic tracks the maze node.

SCUMM64 has no runtime `_resourceMapper`; instead build_crt.py clones the host
room's room_table entry for each alias (expand_room_aliases), and the script
converter's known_room_ids() accepts the alias so it emits LDROOM instead of
dropping the load. Both consume the map this tool writes. Deriving it from the
pseudoRoom opcode (rather than hand-listing it in a room.json) keeps the alias
table reproducible and game-agnostic: it scales to any v4/v5 title that uses
pseudoRoom (MI2, Fate of Atlantis, Loom) with no per-game edits.

Output (data/pseudorooms.json): {"<host_room>": [alias, alias, ...], ...},
host and alias as decimal ints (alias is the full >=0x80 value the scripts
load, e.g. 218 — NOT 218 & 0x7F). Hosts/aliases sorted for stable diffs.

Usage:
  python3 tools/unpack/extract_pseudorooms.py data/unpacked/DISK01 data/unpacked/DISK02 \
      data/unpacked/DISK03 data/unpacked/DISK04 [-o data/pseudorooms.json]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS / 'convert/re'))
from scumm_reader import make_reader  # noqa: E402
from build_global_scripts import find_global_scripts  # noqa: E402


def extract_pseudorooms(data_dirs):
    """Scan the global (boot) scripts for pseudoRoom opcodes and return the
    {host_room: sorted[alias_ids]} map. Aliases are the full >=0x80 room
    numbers the engine maps (matching ScummVM's `if (j >= 0x80)` filter)."""
    scripts = find_global_scripts(data_dirs)
    host_to_aliases = defaultdict(set)
    for script_num in sorted(scripts):
        # The .dmp's 6-byte block header is not bytecode (the reader used to
        # resync past it in MI1/MI2's SC_001; Zak's SC_002 stayed desynced).
        data = scripts[script_num].read_bytes()[6:]
        try:
            insts = make_reader(data).disasm_all()
        except Exception as e:
            print(f"  Warning: SC_{script_num:03d} disasm failed: {e}",
                  file=sys.stderr)
            continue
        for inst in insts:
            if inst.get('type') != 'pseudo_room':
                continue
            host = inst.get('base')
            if not isinstance(host, int):
                # Defensive: pseudoRoom's host is a plain byte (fetchScriptByte),
                # so this should always be an int. Skip anything exotic.
                continue
            for m in inst.get('mappings', []):
                alias = m.get('value')
                if isinstance(alias, int) and alias >= 0x80:
                    host_to_aliases[host].add(alias)
    return {host: sorted(aliases) for host, aliases in host_to_aliases.items()}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('data_dirs', nargs='+',
                    help='SCUMM data directories (e.g. data/unpacked/DISK01 ...)')
    ap.add_argument('-o', '--output', default=None,  # data/<game>/pseudorooms.json
                    help='Output JSON (default: data/pseudorooms.json)')
    args = ap.parse_args()
    if args.output is None:
        sys.path.insert(0, str(TOOLS))
        from game_paths import GamePaths
        args.output = str(GamePaths().base / 'pseudorooms.json')

    mapping = extract_pseudorooms(args.data_dirs)
    # JSON object keys must be strings; keep them sorted numerically for stable diffs.
    out = {str(h): mapping[h] for h in sorted(mapping)}
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, 'w') as f:
        json.dump(out, f, indent=2)
        f.write('\n')

    if not out:
        print(f"No pseudoRoom opcodes found -> {args.output} (empty)")
    else:
        for h, aliases in out.items():
            print(f"  host room {h}: {len(aliases)} pseudo-rooms "
                  f"{aliases[0]}..{aliases[-1]}")
        print(f"Wrote {args.output}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
