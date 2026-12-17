"""Auto-allocating class-bit pre-pass.

SCUMM classOfIs/setClass operate on a per-object class bitfield. SCUMM64 splits
that field across tiers: a read-only static table baked
from DOBJ, a synthetic tier for object_defs-derived classes, and RUNTIME BITS
for classes that scripts mutate AND test. The runtime tier used to be a
hand-written --class-bit-map ("331.6:36.1"), which silently dropped any
unmapped mutable class — the drugged-meat bug, and ~12 more like it found by
a whole-game scan.

This module replaces the hand-written map:

  1. SCAN   — script_scan.scan_class_usage() over every .dmp (globals, room
              scripts, OC verb handlers — the IR tree is NOT sufficient).
  2. CLASSIFY — a (obj, base_class) pair needs a runtime bit iff some script
              sets it AND some script tests it, EXCEPT:
                * synthetic-base pairs (CLASS_REMAP bases, e.g. class 6):
                  these resolve through the synthetic tier today; flipping
                  them to bits wholesale changes ~24 pairs' semantics at
                  once, so they stay on the synthetic tier unless explicitly
                  pinned (meat 331.6, cake 893.6) and are listed in the
                  report for case-by-case promotion.
                  NOTE: bases 1..4 (the sentence-PREPOSITION tier) are also
                  deferred here and that is now the FINAL answer, not a
                  to-do — they have their own runtime storage in
                  scumm2mi64.prep_overlay, which the ENGINE reads inside
                  eval_classofis.  A packed Var bit could never serve them:
                  SC_008 queries the tier through a VARIABLE object, which
                  has no literal (obj, class) key to look a bit up by.
  3. ALLOCATE — deterministic (sorted pairs), from virtual Bit[] indices the
              game never uses: 576..591 (Global[176], the class-bit window)
              first, then 575 down to 563 (above MI1's max real bit 562,
              verified by BOTH the .dmp scan and the decompiled corpus).
              Manual pins keep their shipped positions. Overflow raises.
  4. SEED   — a pair whose DOBJ static class starts SET must have its bit
              seeded at boot (VM globals boot to 0). Seeds are derived from
              dobj.xml (same off-by-one correction as build_class_table.py)
              and injected into the boot script by build_global_scripts.py.

Output: data/class_bit_map.json — consumed by convert_scripts.py and
build_global_scripts.py via --class-bit-map-file. Regenerate with:

    cd tools/convert && python3 -m scumm2mi64.class_alloc

The emitted (var_idx, bit_num) pairs are lowered by the existing
opcodes.bit_to_packed/emit_bit_* path; allocation never strays outside the
globals claimed by global_registry (BIT_POOL tail + CLASS_BIT_GLOBALS).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from scumm2mi64.opcodes import CLASS_BIT_GLOBALS, _BIT_GLOBAL_BASE
from scumm2mi64.util import CLASS_REMAP

_ROOT = ROOT
import sys as _sys
_sys.path.insert(0, str(_ROOT / 'tools'))
from game_paths import GamePaths  # noqa: E402
_GP = GamePaths()

# Manual pins (game-specific (obj, class) → frozen (var, bit) positions the
# shipped bytecode already uses) come from the per-game patch config —
# data/<game-id>/patches.json "class_pins" — NOT from this file. They were
# once hardcoded here (and before that passed by regenerate_scripts.sh as
# --class-bit-map strings); keeping them in the config keeps this allocator
# game-agnostic.
_DEFAULT_PATCHES = _GP.patches


def load_pins(patches_path: Optional[Path] = None
              ) -> Dict[Tuple[int, int], Tuple[int, int]]:
    """Load {(obj, class): (var, bit)} pins from the per-game patch config."""
    path = patches_path or _DEFAULT_PATCHES
    if not path.exists():
        raise SystemExit(
            f"class_alloc: patch config not found: {path}\n"
            "Pins are REQUIRED — without them the allocator re-derives bit "
            "positions and silently diverges from the shipped bytecode. "
            "Pass --patches or restore the per-game patches.json.")
    with open(path) as f:
        cfg = json.load(f)
    pins: Dict[Tuple[int, int], Tuple[int, int]] = {}
    for p in cfg.get('class_pins', []):
        pins[(p['obj'], p['class'])] = (p['var'], p['bit'])
    return pins

# Synthetic-tier base classes (CLASS_REMAP keys are the 0x80|N byte forms).
_SYNTHETIC_BASES = frozenset(k & 0x7F for k in CLASS_REMAP)

# MI1's real Bit[] usage tops out at 562 (verified by the .dmp
# scan AND src/deprecated/decompiled — both witnesses agree). Allocation
# order: 576..591 = Global[176] (the dedicated class-bit window), then
# 575 down to _FIRST_FREE_BIT inside the Bit-pool tail, then _EXTRA_GAPS.
# Both constants are per-game data → patches.json "class_alloc"
# (MI1: game_max_bit 562; gaps recomputed 2026-06 from the two witnesses).
from scumm2mi64 import game_config as _game_config
_ca_cfg = _game_config.section('class_alloc')
_GAME_MAX_BIT = _ca_cfg['game_max_bit']
_FIRST_FREE_BIT = _GAME_MAX_BIT + 1
# Bit indices are relative to the bit-var base (Bit[n] -> Var[base + n>>4]),
# so the class-bit globals and the window end translate to bit numbers via
# the game's global_space (MI1: Global[176] -> 576..591, tail from 575).
from scumm2mi64.global_space import BIT_WINDOW as _BIT_WINDOW
_WINDOW_BITS = [b for g in CLASS_BIT_GLOBALS
                for b in range(16 * (g - _BIT_GLOBAL_BASE),
                               16 * (g - _BIT_GLOBAL_BASE) + 16)]
_TAIL_BITS = list(range(16 * (_BIT_WINDOW.stop - _BIT_GLOBAL_BASE) - 1,
                        _FIRST_FREE_BIT - 1, -1))
# Gap indices below the tail, free in BOTH witnesses (.dmp scan ∩ decompiled
# corpus, descending — recompute the intersection before extending; the two
# witnesses DISAGREE on e.g. 550/555, so single-witness gaps are not safe).
_EXTRA_GAPS = _ca_cfg['extra_gaps']
# Optional per-game rule: a SET-only pair counts as tested when its class is
# also tested through a VARIABLE object anywhere (script_scan.
# scan_var_tested_classes) — such a test can name the object, and the
# variable-object read path (util.classofis_bit_override) only sees classes
# that HAVE a runtime bit.  {"enabled": bool, "exclude_classes": [...]}.
_VTP = _ca_cfg['var_tested_promote']
_ALLOC_ORDER = _WINDOW_BITS + _TAIL_BITS + _EXTRA_GAPS
# Bits the allocator must not hand out: positions a retired pair held, kept
# empty so every other pair keeps its bit (patches.json class_alloc
# "retired_bits").
_RETIRED_BITS = frozenset(_ca_cfg.get('retired_bits', ()))


def _bit_to_pair(n: int) -> Tuple[int, int]:
    return (n // 16, n % 16)


def _load_dobj_static(dobj_xml: Path) -> Dict[int, int]:
    """{scumm_obj_id: class_data_u32} with the extractor off-by-one corrected
    (dobj.xml <id>N</id> holds object N-1's data — see build_class_table.py)."""
    out: Dict[int, int] = {}
    root = ET.parse(dobj_xml).getroot()
    for entry in root.findall('object-entry'):
        sid = int(entry.find('id').text) - 1
        if sid < 1:
            continue
        cd_text = entry.find('class-data').text
        out[sid] = int(cd_text, 16) if cd_text.startswith('0x') else int(cd_text)
    return out


def compute(unpacked_dir: Optional[Path] = None,
            dobj_xml: Optional[Path] = None,
            pins: Optional[Dict[Tuple[int, int], Tuple[int, int]]] = None
            ) -> Dict:
    """Run scan+classify+allocate+seed. Returns the result dict that
    write_map() serializes (see that function for the JSON shape).
    pins default to load_pins() (the per-game patch config)."""
    if pins is None:
        pins = load_pins()
    from scumm2mi64.script_scan import scan_class_usage
    usage = scan_class_usage(unpacked_dir)
    unresolved = usage.pop((None, None), None)

    from scumm2mi64 import game_config as _game_config
    num_actors = _game_config.num_actors()

    var_tested = set()
    if _VTP.get('enabled'):
        from scumm2mi64.script_scan import scan_var_tested_classes
        var_tested = (set(scan_var_tested_classes(unpacked_dir))
                      - set(_VTP.get('exclude_classes', [])))

    required: List[Tuple[int, int]] = []
    deferred_synthetic: List[Tuple[int, int]] = []
    from scumm2mi64.util import is_actor_class_byte
    for (obj, base), info in sorted(usage.items()):
        if info['set'] and not info['tested'] and base in var_tested:
            info = dict(info, tested=True)
        # Actor classes (20 NeverClip / 21 AlwaysClip / 22 IgnoreBoxes on an
        # object id < num_actors) are the ENGINE's per-actor state
        # VM_ACTOR_CLASS, written and tested through OP_ACTOR_CLASS
        # (docs/architecture.md, "Actor placement snap and the IgnoreBoxes
        # class") — never a class bit.
        if (obj is not None and obj < num_actors
                and is_actor_class_byte(0x80 | base)):
            continue
        if not (info['set'] and info['tested']):
            continue
        if (obj, base) in pins:
            continue
        if base in _SYNTHETIC_BASES:
            deferred_synthetic.append((obj, base))
        else:
            required.append((obj, base))

    used_bits = {v * 16 + b for v, b in pins.values()} | _RETIRED_BITS
    cursor = 0
    alloc: Dict[Tuple[int, int], Tuple[int, int]] = dict(pins)
    for pair in required:                      # already sorted — deterministic
        while cursor < len(_ALLOC_ORDER) and _ALLOC_ORDER[cursor] in used_bits:
            cursor += 1
        if cursor >= len(_ALLOC_ORDER):
            raise RuntimeError(
                f"class_alloc: bit pool exhausted ({len(_ALLOC_ORDER)} slots) "
                f"at pair {pair}; remaining: "
                f"{required[required.index(pair):]}. Extend _ALLOC_ORDER from "
                f"the verified-free gap list (script_scan + decompiled corpus "
                f"cross-check) before adding slots.")
        n = _ALLOC_ORDER[cursor]
        used_bits.add(n)
        alloc[pair] = _bit_to_pair(n)

    # Boot seeds: any allocated pair whose DOBJ static class starts SET.
    dobj = _load_dobj_static(dobj_xml or _GP.dobj_xml)
    seeds = []
    for (obj, base), (v, b) in sorted(alloc.items()):
        if dobj.get(obj, 0) >> (base - 1) & 1:
            seeds.append([v, b, 1])

    return {
        'map': alloc,
        'boot_seeds': seeds,
        'deferred_synthetic': deferred_synthetic,
        'unresolved_sites': sorted(unresolved['where']) if unresolved else [],
    }


def write_map(result: Dict, out_path: Path) -> None:
    payload = {
        '_comment': 'GENERATED by scumm2mi64.class_alloc — do not hand-edit. '
                    'Runtime storage bits for mutable object classes; '
                    'consumed via --class-bit-map-file.',
        'map': {f"{o}.{c}": list(vb) for (o, c), vb in sorted(result['map'].items())},
        'boot_seeds': result['boot_seeds'],
        'deferred_synthetic': [list(p) for p in result['deferred_synthetic']],
    }
    out_path.write_text(json.dumps(payload, indent=1) + '\n')


def load_map(path) -> Tuple[Dict[Tuple[int, int], Tuple[int, int]], List]:
    """Load a generated map file → (class_bit_map dict keyed by
    (obj, base_class), boot_seeds list)."""
    d = json.loads(Path(path).read_text())
    cbm = {}
    for k, vb in d['map'].items():
        o, c = k.split('.')
        cbm[(int(o), int(c))] = (vb[0], vb[1])
    return cbm, d.get('boot_seeds', [])


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(
        description='Allocate runtime class-storage bits (game facts come '
                    'from the per-game patch config)')
    parser.add_argument('--patches', type=Path, default=None,
                        help=f'Per-game patch config with "class_pins" '
                             f'(default: {_DEFAULT_PATCHES})')
    cli = parser.parse_args()
    pins = load_pins(cli.patches)
    res = compute(pins=pins)
    out = _GP.class_bit_map
    write_map(res, out)
    print(f"class_bit_map: {len(res['map'])} pairs "
          f"({len(pins)} pinned), {len(res['boot_seeds'])} boot seeds "
          f"→ {out}")
    for (o, c), (v, b) in sorted(res['map'].items()):
        n = v * 16 + b
        g = _BIT_GLOBAL_BASE + n // 16
        pin = ' (pin)' if (o, c) in pins else ''
        print(f"  obj {o} class {c} → {v}.{b}  [Global[{g}] bit {n % 16}]{pin}")
    if res['deferred_synthetic']:
        print(f"DEFERRED (synthetic-tier, set+tested — audit candidates, "
              f"bases 1-4 are SERVED by "
              f"scumm2mi64.prep_overlay, not pending):")
        print('  ' + ', '.join(f"{o}.{c}" for o, c in res['deferred_synthetic']))
    if res['unresolved_sites']:
        print(f"UNRESOLVED setClass/classOfIs sites (var obj/class — runtime "
              f"fallback): {len(res['unresolved_sites'])}")
