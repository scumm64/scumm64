"""Runtime overlay for the sentence-preposition class tier (SCUMM classes 1-4).

SCUMM classes 1..4 are the sentence PREPOSITION tier — SC_022 defines them as
verbs (129 "in", 130 "with", 131 "on", 132 "to") and SC_008 walks them over
objA so SC_004 can decide whether "Use <obj>" is a complete sentence or needs a
second object.  SCUMM64's CLASS_REMAP sends 129..132 to SCUMM64 classes 25..28, which
build_class_table.py promotes from the real DOBJ data into class_table.bin.

That table is ROM at runtime, and the tier is MUTABLE for a handful of objects
(the galley's red-herring ingredients, the ghost captain's compass, the
spyglass-turned-lens, the cake-turned-file, the rubber chicken).  This module
computes the small side table that lets those grants exist:

  * WHICH objects the game ever setClass's on bases 1..4 with a literal id
    (whole-game scan — globals, room scripts, OC verb handlers).
  * A deterministic SLOT for each, and each object's STATIC tier bits.

Storage is a 4-bit DELTA per slot, XORed against the static bits at read time
(`live = static XOR delta`).  The inverted encoding is the same trick
MUG_DYN_CLASS uses: all-zero means "exactly what the static table says", so the
overlay boots correct with no seed pass, and a savegame written before the
overlay existed loads with today's behaviour instead of a scrambled tier.

The deltas live in whole SCUMM globals (patches.json "preposition_overlay" →
"globals"), i.e. inside the save vector — so a grant survives a room change AND
a save, which is what ScummVM's persistent _classData[] does.  Rooms 14 and 72
clear the tier in their own EX scripts; nothing needs to reseed on room entry.

Consumers:
  * ls.py / oc.py       — setClass writes (util.emit_prep_class_write)
  * gen_game_limits.py  — the engine's id table + storage address, so
                          eval_classofis can answer classOfIs for the tier
Regenerate with:

    cd tools/convert && python3 -m scumm2mi64.prep_overlay
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

_ROOT = ROOT
if str(_ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'tools'))
from game_paths import GamePaths  # noqa: E402

# The tier itself: SCUMM class numbers the sentence builder reads back as data.
# Fixed by the dialect (SC_022's VerbOps(129..132)), not by any one game.
PREP_CLASSES = (1, 2, 3, 4)

# Nibble per slot → four slots per 16-bit global.
SLOTS_PER_GLOBAL = 4


def is_prep_class(base_class: int) -> bool:
    return base_class in PREP_CLASSES


def _static_masks(dobj_xml: Path) -> Dict[int, int]:
    """{scumm_obj_id: 4-bit mask of static classes 1..4}.

    Same off-by-one correction as build_class_table.py / class_alloc.py:
    dobj.xml's <id>N</id> holds object N-1's class data."""
    out: Dict[int, int] = {}
    root = ET.parse(dobj_xml).getroot()
    for entry in root.findall('object-entry'):
        sid = int(entry.find('id').text) - 1
        if sid < 1:
            continue
        cd_text = entry.find('class-data').text
        cd = int(cd_text, 16) if cd_text.startswith('0x') else int(cd_text)
        out[sid] = cd & 0x0F
    return out


def compute(unpacked_dir: Optional[Path] = None,
            dobj_xml: Optional[Path] = None,
            obj_defs_path: Optional[Path] = None,
            globals_: Optional[List[int]] = None) -> Dict:
    """Scan, resolve and assign slots. Returns the dict write_map() serializes."""
    gp = GamePaths()
    if globals_ is None:
        from scumm2mi64 import game_config as _game_config
        globals_ = list(_game_config.section('preposition_overlay')['globals'])

    from scumm2mi64.script_scan import scan_class_usage
    usage = scan_class_usage(unpacked_dir)

    defs = json.loads(Path(obj_defs_path or gp.object_defs).read_text())
    scumm_to_mi64 = {e['scumm_id']: e for e in defs if 'scumm_id' in e}
    statics = _static_masks(dobj_xml or gp.dobj_xml)

    # Every object the game setClass'es on the tier with a LITERAL id.  A
    # variable-object setClass has no slot (same limitation the class-bit tier
    # has) and keeps its existing DROPPED warning in the converters.
    wanted = set()
    for (obj, base), info in usage.items():
        if obj is None or not is_prep_class(base) or not info['set']:
            continue
        wanted.add(obj)

    slots, skipped = [], []
    for scumm_id in sorted(wanted):
        entry = scumm_to_mi64.get(scumm_id)
        if entry is None or entry.get('id') is None:
            # No compact id: a pool object, or — for global scripts — a ghost
            # from script_scan's SC header off-by-one (docs/finding_script_
            # scan_sc_header_offby1.md), which invents ids like 3852.  Neither
            # can carry a slot; the id table the engine scans is one byte wide.
            skipped.append((scumm_id, 'no object_defs entry'))
            continue
        mi64_id = entry['id']
        if not (1 <= mi64_id <= 255):
            skipped.append((scumm_id, f'mi64 id {mi64_id} outside 1..255'))
            continue
        slots.append({
            'slot': len(slots),
            'scumm': scumm_id,
            'mi64': mi64_id,
            'name': entry.get('name', ''),
            'static_mask': statics.get(scumm_id, 0),
        })

    capacity = len(globals_) * SLOTS_PER_GLOBAL
    if len(slots) > capacity:
        raise RuntimeError(
            f"prep_overlay: {len(slots)} objects use the preposition tier but "
            f"the claimed globals {globals_} only hold {capacity} slots "
            f"(4 per global). Claim another global in patches.json "
            f"\"preposition_overlay\".globals and in global_registry's "
            f"PREP_OVERLAY claim — do NOT drop a slot.")

    return {'globals': globals_, 'slots': slots, 'skipped': skipped}


def write_map(result: Dict, out_path: Path) -> None:
    payload = {
        '_comment': 'GENERATED by scumm2mi64.prep_overlay — do not hand-edit. '
                    'Runtime delta storage for the sentence-preposition class '
                    'tier (SCUMM classes 1-4).',
        'globals': result['globals'],
        'slots': result['slots'],
    }
    out_path.write_text(json.dumps(payload, indent=1) + '\n')


def load_map(path) -> Dict:
    """Load a generated map → {'globals': [...], 'by_scumm': {id: slot-dict},
    'slots': [...]} (empty-but-valid when the file is absent)."""
    p = Path(path)
    if not p.exists():
        return {'globals': [], 'slots': [], 'by_scumm': {}}
    d = json.loads(p.read_text())
    slots = d.get('slots', [])
    return {
        'globals': d.get('globals', []),
        'slots': slots,
        'by_scumm': {s['scumm']: s for s in slots},
    }


def bit_position(slot: int, base_class: int) -> int:
    """Bit index within the slot's 16-bit global for (slot, class).

    Layout: nibble per slot, two slots per BYTE, two bytes per global — so the
    byte order matches the engine's flat `PREP_OVERLAY_ADDR + (slot >> 1)`
    view of the Var[] cells (lo byte first, as the VM stores globals)."""
    byte_in_var = (slot >> 1) & 1
    return byte_in_var * 8 + (slot & 1) * 4 + (base_class - 1)


def global_index(globals_: List[int], slot: int) -> int:
    return globals_[slot // SLOTS_PER_GLOBAL]


if __name__ == '__main__':
    gp = GamePaths()
    res = compute()
    out = gp.prep_overlay
    write_map(res, out)
    cap = len(res['globals']) * SLOTS_PER_GLOBAL
    print(f"prep_overlay: {len(res['slots'])}/{cap} slots "
          f"in Global{res['globals']} → {out}")
    for s in res['slots']:
        static = ','.join(str(c) for c in PREP_CLASSES
                          if s['static_mask'] >> (c - 1) & 1) or '-'
        print(f"  slot {s['slot']}: scumm {s['scumm']:4} → mi64 "
              f"{s['mi64']:3}  {s['name']:24} static classes {static}")
    for sid, why in res['skipped']:
        print(f"  SKIPPED scumm {sid}: {why}")
