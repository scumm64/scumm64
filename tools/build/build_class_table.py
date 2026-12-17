#!/usr/bin/env python3
"""Build object class data table for SCUMM64 runtime classOfIs.

Reads SCUMM DOBJ (Directory of Objects) XML and produces a flat binary
table indexed by object ID.  Each entry is 4 bytes (32 class bits, LE).

Output: data/class_table.bin  ((NUM_OBJECTS + POOL_ROWS) * 4 bytes)

The table is packed into the name bank by build_name_bank.py so the
game-side classOfIs helper can bank-switch and read it at runtime.

Bits 24-29 are reserved for synthetic high classes that SCUMM v5 sets at
runtime (USE_WITH, USE_ON, pickupable, GIVE_TO, person, generic
interactable). The runtime evaluator reads bit_index = (cls & 0x7F) - 1,
so SCUMM 129..136 references — after the converter remaps them to SCUMM64
153..158 (= 25..30 with polarity bit) — land on these synthetic bits.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

NUM_OBJECTS = 1000   # compact block: one row per SCUMM/SCUMM64 id 1..1000

# Pool block.  gen_object_defs_wholegame gives every non-stateful object an id
# of POOL_BASE + scumm_id, which is far outside the compact block — so before
# this block existed, classOfIs on ANY pool object indexed off the end of the
# table and read whatever the name bank happened to hold there (zero padding,
# in practice), i.e. "no classes at all".  That silently disabled script 2's
# class branches for every pool object: the map screens' edge exits are class
# 10 ("walk to the click point"), and reading 0 sent the ego to the object's
# (0,0) walk point instead.  Rows live at NUM_OBJECTS + (id - POOL_BASE).
#
# POOL_ROWS is a power of two so the runtime bound check is one hi-byte test
# (see eval_classofis in src/rom/romcall_asm.s).  256 covers the whole pool id
# space gen_object_defs_wholegame can emit (scumm ids below MAX_OBJECTS).
# Keep in sync with CLASS_ROWS_COMPACT / CLASS_POOL_* in game_limits.inc,
# which tools/build/gen_game_limits.py emits from these very constants.
from scumm2mi64 import game_config
from scumm2mi64.util import POOL_BASE   # single source of truth (= 40000)
POOL_ROWS = 256
TOTAL_ROWS = NUM_OBJECTS + POOL_ROWS


def row_index(mi64_id):
    """Table row for a SCUMM64 object id, or None if the id has no row."""
    if 1 <= mi64_id <= NUM_OBJECTS:
        return mi64_id - 1
    delta = mi64_id - POOL_BASE
    if 0 <= delta < POOL_ROWS:
        return NUM_OBJECTS + delta
    return None

# Synthetic class assignments. Keep in sync with CLASS_REMAP in
# tools/convert/scumm2mi64/util.py — both ends must agree on the bit layout.
SYN_USE_WITH      = 25  # SCUMM 129 (1|0x80) → SCUMM64 25
SYN_USE_ON        = 26  # SCUMM 130 (2|0x80) → SCUMM64 26
SYN_PICKUPABLE    = 27  # SCUMM 131 (3|0x80) → SCUMM64 27
SYN_GIVE_TO       = 28  # SCUMM 132 (4|0x80) → SCUMM64 28
SYN_PERSON        = 29  # SCUMM 133 (5|0x80) → SCUMM64 29
SYN_INTERACTABLE  = 30  # SCUMM 136 (8|0x80) → SCUMM64 30


def synthesize_high_classes(table, obj_defs):
    """Set SCUMM64 classes 25..30 on each object.

    Classes 25..28 are PROMOTED FROM THE REAL DOBJ DATA (SCUMM classes 1..4,
    already written into bits 0..3 of the row by the caller), not invented.
    person items get class 29, and every listed object gets class 30 (generic
    interactable) — the broad-stroke fallback that lets SC_002's "I can't pick
    that up" / "I don't see anything special" defaults fire for objects with no
    handler for the clicked verb.

    SCUMM classes 1..4 are the SENTENCE PREPOSITION tier, and they are the one
    part of this table the game reads back as data rather than as a predicate.
    SC_022 defines them as verbs:

        VerbOps(129,"in")  VerbOps(130,"with")  VerbOps(131,"on")  VerbOps(132,"to")

    SC_004 does `startScript(8,[objA]); Var[110] = Var[105]`, and SC_008 walks
    classes 129..131 over objA storing the first match in Var[105].  So class 1
    means "Use <this> needs the preposition *in*", class 2 "*with*", class 3
    "*on*", class 4 "*to*" (GIVE forces 132 itself).  No class at all means
    "Use <this>" is a COMPLETE SENTENCE that commits immediately.

    This used to read `if 'pickupable' in flags: set 25..28`, which handed the
    preposition tier to every carryable item.  The necklace of ghost
    invisibility (SCUMM 312, real class data: class 6 and nothing else) was the
    casualty: "Use necklace" went to "Use necklace on navigator with ..." and
    waited forever for a second object, so its verb-8 handler — which is the
    same 0x01AF handler Pick up uses, i.e. the one that actually puts the thing
    on — was unreachable.  Game-wide the invention added class 1 to 109 objects
    that do not have it (only 6 really do), class 4 to 115 (zero really have
    it), and still MISSED 16 genuine class-2 objects, because scenery you use
    something *on* — glowing crate, sturdy stump, cannon, barrel — is not
    flagged pickupable.  The misnaming in CLASS_REMAP is what invited the bug:
    SCUMM class 3 is "needs the preposition *on*", not "pickupable".

    person (29) and interactable (30) stay flag-driven on purpose.  Both curated
    sets are supersets of the DOBJ truth (0 lost in a whole-game diff), class 29
    is audited separately by tools/checks/audit_person_classes.py, and class 30 has no
    DOBJ counterpart at all — it is a SCUMM64 invention for SC_002's defaults.

    Class 30 is currently READ BY NOTHING: the converter no longer remaps
    SCUMM class 8 (136) onto it — class 8 is real DOBJ data and SC_002 needs
    the real bit (see CLASS_REMAP in scumm2mi64/util.py).  Still set so the
    table layout is unchanged; drop it with the next class-table cleanup.
    """
    counts = {b: 0 for b in (SYN_USE_WITH, SYN_USE_ON, SYN_PICKUPABLE,
                             SYN_GIVE_TO, SYN_PERSON, SYN_INTERACTABLE)}
    for entry in obj_defs:
        mi64_id = entry.get('id')
        if mi64_id is None:
            continue
        row = row_index(mi64_id)
        if row is None:
            continue
        offset = row * 4
        cd = struct.unpack_from('<I', table, offset)[0]
        flags = set(entry.get('flags') or [])

        # Every entry in object_defs.json represents an interactable game
        # object. Setting class 30 unconditionally is the broadest stroke —
        # narrower per-verb gating could come later from a bundle scan.
        cd |= (1 << (SYN_INTERACTABLE - 1))
        counts[SYN_INTERACTABLE] += 1

        # Preposition tier: promote the object's REAL SCUMM classes 1..4
        # (bits 0..3, straight from dobj.xml) onto the synthetic bits the
        # converter's CLASS_REMAP sends 129..132 to.
        for scumm_cls, syn_cls in ((1, SYN_USE_WITH), (2, SYN_USE_ON),
                                   (3, SYN_PICKUPABLE), (4, SYN_GIVE_TO)):
            if cd & (1 << (scumm_cls - 1)):
                cd |= (1 << (syn_cls - 1))
                counts[syn_cls] += 1

        if 'person' in flags:
            cd |= (1 << (SYN_PERSON - 1))
            counts[SYN_PERSON] += 1

        struct.pack_into('<I', table, offset, cd)
    return counts


# Flag -> synthetic class, shared by object_defs entries and actor rows.
SYN_BY_FLAG = {
    'person': (SYN_PERSON,),
    'pickupable': (SYN_USE_WITH, SYN_USE_ON, SYN_PICKUPABLE, SYN_GIVE_TO),
    'interactable': (SYN_INTERACTABLE,),
}


def apply_actor_classes(table, actor_obj_map):
    """Set synthetic classes on ACTOR rows declared by actor_obj_map.json.

    SCUMM sets an actor's classes at runtime — `setClass(2, [133])` in room
    021's entry script marks the monkey class 5 (person) — and SCUMM64 has no
    runtime write path for the synthetic 25..30 tier, so the converter logs
    the setClass and drops it.  These are set unconditionally on room entry
    and never cleared, so a STATIC row is equivalent.

    The home is the actor_obj_map row, which already declares that actor's
    object identity; add "flags" alongside "obj_id", using object_defs.json's
    own flag names.  Deliberately NOT object_defs.json: every entry there with
    id < MAX_OBJECTS feeds compute_save_map_hash (tools/build/gen_game_limits.py),
    so adding one rejects every existing savegame with ERR_FORMAT.

    Returns {class: count}.
    """
    counts = {}
    for room, rows in sorted(actor_obj_map.items(), key=lambda kv: int(kv[0])):
        for entry in rows:
            flags = entry.get('flags') or []
            if not flags:
                continue
            obj_id = entry['obj_id']
            row = row_index(obj_id)
            if row is None:
                print(f"  actor classes: room {room} obj {obj_id} has no table "
                      f"row, skipped")
                continue
            offset = row * 4
            cd = struct.unpack_from('<I', table, offset)[0]
            for flag in flags:
                classes = SYN_BY_FLAG.get(flag)
                if classes is None:
                    print(f"  actor classes: room {room} obj {obj_id}: unknown "
                          f"flag {flag!r}, skipped")
                    continue
                for cls in classes:
                    cd |= (1 << (cls - 1))
                    counts[cls] = counts.get(cls, 0) + 1
            struct.pack_into('<I', table, offset, cd)
            print(f"  actor classes: room {room} actor "
                  f"{entry.get('actor_id')} -> obj {obj_id} += {flags}")
    return counts


def apply_script_actor_classes(table, num_actors=16):
    """Set, on each ACTOR row, the classes the game's scripts give that actor
    with a literal setClass (game.json "actor_classes_from_scripts").

    SCUMM keeps actor classes at run time: MI2's costume-shop entry does
    `setClass(9, [133, 141])` (class 5 person, class 13), and the hover
    script SC_22 then asks `classOfIs(actor, [133])` before it accepts the
    shopkeeper as the target of Give, `[141]` for Talk to.  SCUMM64 has no
    runtime class store for actors (the converter drops the setClass; the
    per-actor byte holds classes 20..22 only), so the classes go into the
    static row, as apply_actor_classes does for actor_obj_map rows.  Union per
    actor id over every script: an id reused for another character gets them
    too, a divergence from SCUMM's per-room setting.  Only set (0x80) bytes;
    clears and classes 0 and 20..22 are left out.  Needs an id space where
    actors 1..num_actors-1 own their rows (MI2: no object id below 20).

    Returns {actor: sorted classes}.
    """
    import scumm_reader
    got = {}
    for kind, key, insts in scumm_reader.iter_all_scripts():
        for ins in insts:
            if ins.get('type') != 'set_class':
                continue
            o = ins.get('obj') or {}
            a = o.get('value') if o.get('type') == 'literal' else None
            if not isinstance(a, int) or not 1 <= a < num_actors:
                continue
            for c in ins.get('classes') or []:
                v = c.get('value') if c.get('type') == 'literal' else None
                if not isinstance(v, int) or not v & 0x80:
                    continue
                cls = v & 0x7F
                if cls in (0, 20, 21, 22) or cls > 32:
                    continue
                got.setdefault(a, set()).add(cls)
    for a, classes in sorted(got.items()):
        row = row_index(a)
        if row is None:
            continue
        cd = struct.unpack_from('<I', table, row * 4)[0]
        for cls in classes:
            cd |= 1 << (cls - 1)
        struct.pack_into('<I', table, row * 4, cd)
        print(f"  actor classes from scripts: actor {a} += {sorted(classes)}")
    return {a: sorted(c) for a, c in got.items()}


def main():
    parser = argparse.ArgumentParser(description='Build class data table from SCUMM DOBJ')
    parser.add_argument('dobj_xml', help='Path to dobj.xml (e.g., data/unpacked/dobj.xml)')
    parser.add_argument('--output', '-o', default=None,  # data/<game>/class_table.bin
                        help='Output binary file (default: data/class_table.bin)')
    parser.add_argument('--obj-defs', default=None,
                        help='Path to object_defs.json. When supplied, synthesizes '
                             'SCUMM64 classes 25..30 for SCUMM v5 high classes 129..136 '
                             '(USE_WITH/USE_ON/pickupable/GIVE_TO/person/interactable). '
                             'Required for SCUMM-faithful sentence dispatch.')
    parser.add_argument('--set-class', action='append', type=str, metavar='OBJ:CLASS',
                        help='Add a class to an object, e.g. --set-class 637:5 '
                             '(can repeat). Used for classes set at runtime by the '
                             'original SCUMM engine that are missing from the DOBJ.')
    parser.add_argument('--actor-obj-map', default=None,
                        help='Path to actor_obj_map.json.  Rows carrying "flags" '
                             'set the same synthetic classes on the actor id as '
                             'an object_defs entry would — the static stand-in for '
                             'SCUMM setClass() on an actor, which SCUMM64 has no '
                             'runtime write path for.')
    parser.add_argument('--cart', default=None,
                        help='cart id — resolve per-cart object ids (3c)')
    args = parser.parse_args()
    if args.output is None:
        from game_paths import GamePaths
        args.output = str(GamePaths().base / 'class_table.bin')

    tree = ET.parse(args.dobj_xml)
    root = tree.getroot()

    entries = root.findall('object-entry')
    print(f"DOBJ entries: {len(entries)}")

    # Build flat table: 4 bytes per object (LE u32). DOBJ class-data is
    # SCUMM-id-indexed; the runtime queries by SCUMM64 id, so we must remap.
    # Remapped objects (e.g. scumm 331 meat → mi64 20) are placed at their
    # SCUMM64 slot; non-remapped objects keep their SCUMM-id slot. When a
    # SCUMM id collides with a slot claimed by a remapped object, drop it
    # — SCUMM64 never references those objects under that id.
    table = bytearray(TOTAL_ROWS * 4)
    nonzero = 0

    scumm_to_mi64 = {}
    obj_defs = None
    if args.obj_defs:
        with open(args.obj_defs) as f:
            obj_defs = json.load(f)
        from game_paths import apply_cart_ids  # 3c per-cart id resolution
        obj_defs = apply_cart_ids(obj_defs, args.cart)
        for entry in obj_defs:
            sid = entry.get('scumm_id', entry.get('id'))
            mid = entry.get('id')
            if sid is not None and mid is not None:
                scumm_to_mi64[sid] = mid

    # SCUMM64 slots claimed by any remapped obj_defs entry.
    mi64_claimed = set(scumm_to_mi64.values())

    # Index DOBJ entries by SCUMM id for ordered placement.
    #
    # OFF-BY-ONE CORRECTION: the dobj.xml extractor 1-indexed a 0-based array
    # (its first entry is <id>1>, but that holds the data for SCUMM object 0).
    # So dobj.xml <id>N> actually carries the class data for SCUMM object N-1.
    # Verified against the real EGA 000.lfl global-object block
    # (the file ScummVM's ScummEngine_v4::readGlobalObjects parses): for all
    # 1000 objects, dobj.xml[N].class == 000.lfl[N-1].class (100% match).
    # Without this -1, object 893 (cake) reads object 892's class and loses
    # class 6 (file-inside), object 418 (prisoner) loses class 6, object 637
    # loses class 5 (the old --set-class 637:5 band-aid was this same bug),
    # etc. — 367 objects had the wrong static class.
    dobj_data = {}
    for entry in entries:
        sid = int(entry.find('id').text) - 1
        if sid < 1:
            continue
        cd_text = entry.find('class-data').text
        cd = int(cd_text, 16) if cd_text.startswith('0x') else int(cd_text)
        # v5's Untouchable is class 32 (bit 31); SCUMM64 keeps it as class 24, as the
        # reader does for scripts (scumm_disasm._untouchable_v5).
        # A real class 24 moves to class 17 first (scumm_disasm.V5_REAL_CLASS24:
        # MI2's parrots test it on the crackers).
        if game_config.scumm_version() >= 5:
            real24 = (cd >> 23) & 1
            cd = (cd & ~((1 << 23) | (1 << 31))) | (((cd >> 31) & 1) << 23)
            cd |= real24 << 16
        dobj_data[sid] = cd

    for scumm_obj_id, cd in dobj_data.items():
        # Past NUM_OBJECTS only when the object maps to an id with a row: MI2
        # has ~1160 objects, and every one above 1000 (Dinky Island's, e.g. the
        # crackers 1059/1060 the parrots test) had no static classes at all.
        if scumm_obj_id < 1 or (scumm_obj_id > NUM_OBJECTS
                                and scumm_obj_id not in scumm_to_mi64):
            continue

        if scumm_obj_id in scumm_to_mi64:
            mi64_id = scumm_to_mi64[scumm_obj_id]
        else:
            # No remap — would land at identity slot. If that slot is
            # already claimed by a remapped obj, drop this entry: SCUMM64
            # has no way to reference it under this SCUMM id (e.g. low
            # actor placeholders 1..32).
            if scumm_obj_id in mi64_claimed:
                continue
            mi64_id = scumm_obj_id

        row = row_index(mi64_id)
        if row is None:
            continue

        offset = row * 4
        struct.pack_into('<I', table, offset, cd)
        if cd:
            nonzero += 1

    # Synthesize high classes from object_defs.json flags -- only for a game
    # whose scripts are remapped onto them (patches.json synthetic_class_remap,
    # MI1).  A v5 game without that remap keeps its REAL classes 25..30, which
    # its scripts test: MI2's SC_082 drops every item of class 27 at Part IV,
    # and the synthetic 27 (promoted from class 3) marked the shovel, so it was
    # lost on Dinky Island.
    from scumm2mi64.util import CLASS_REMAP
    synth = not (game_config.scumm_version() >= 5 and not CLASS_REMAP)
    if obj_defs is not None and not synth:
        print("Synthetic classes 25..30: skipped (v5, no synthetic_class_remap)")
    if obj_defs is not None and synth:
        syn_counts = synthesize_high_classes(table, obj_defs)
        print(f"Synthesized high classes from {len(obj_defs)} obj-defs entries:")
        for cls, count in sorted(syn_counts.items()):
            label = {SYN_USE_WITH: 'USE_WITH', SYN_USE_ON: 'USE_ON',
                     SYN_PICKUPABLE: 'pickupable', SYN_GIVE_TO: 'GIVE_TO',
                     SYN_PERSON: 'person', SYN_INTERACTABLE: 'interactable'}[cls]
            print(f"  class {cls:2d} ({label:13}): {count} objects")

    # Actor rows (actor_obj_map.json "flags") — see apply_actor_classes.
    if args.actor_obj_map:
        with open(args.actor_obj_map) as f:
            actor_map = json.load(f)
        act_counts = apply_actor_classes(table, actor_map)
        if act_counts:
            print("Synthesized actor classes: "
                  + ", ".join(f"class {c} x{n}" for c, n in sorted(act_counts.items())))

    # Actor rows from the scripts' own setClass (game.json flag; MI2).
    from game_paths import GamePaths as _GP
    if _GP().manifest().get('actor_classes_from_scripts'):
        # actors own the rows below the first object id (Zak's is 14)
        _base = int(_GP().manifest().get('limits', {}).get('compact_id_base', 20))
        apply_script_actor_classes(table, min(16, _base))

    # Apply --set-class patches (add classes missing from DOBJ), plus the
    # port profile's static_object_classes (patches.json): a class a script
    # grants once and never takes back, through a variable object the
    # class-bit allocator cannot key (MI2 Jojo: LS_223's
    # setClass(VAR_ME, [130]) on pickup), and that matters only after the
    # grant.  Baked into the ROM row instead of a runtime bit.
    set_class = list(args.set_class or [])
    for obj, classes in (game_config.section_opt('static_object_classes')
                         or {}).items():
        if obj.startswith('_'):
            continue
        set_class += [f"{obj}:{c}" for c in classes]
    if set_class:
        for patch in set_class:
            parts = patch.split(':')
            if len(parts) == 2:
                p_obj = int(parts[0])
                p_cls = int(parts[1])
                if 1 <= p_obj <= NUM_OBJECTS and 1 <= p_cls <= 32:
                    # --set-class uses SCUMM ids historically; remap if obj-defs known.
                    p_obj_mi64 = scumm_to_mi64.get(p_obj, p_obj)
                    p_row = row_index(p_obj_mi64)
                    if p_row is None:
                        print(f"  --set-class {patch}: obj {p_obj}→{p_obj_mi64} has no table row, skipped")
                        continue
                    offset = p_row * 4
                    cd = struct.unpack_from('<I', table, offset)[0]
                    cd |= (1 << (p_cls - 1))
                    struct.pack_into('<I', table, offset, cd)
                    print(f"  Patched: obj {p_obj}→{p_obj_mi64} += class {p_cls} → 0x{cd:08X}")

    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'wb') as f:
        f.write(table)

    print(f"Objects with DOBJ class data: {nonzero}/{TOTAL_ROWS} rows "
          f"({NUM_OBJECTS} compact + {POOL_ROWS} pool)")
    print(f"Table size: {len(table)} bytes")
    print(f"Written: {output_path}")

    # Summary of class usage
    class_counts = {}
    for i in range(TOTAL_ROWS):
        cd = struct.unpack_from('<I', table, i * 4)[0]
        for bit in range(32):
            if cd & (1 << bit):
                cls = bit + 1
                class_counts[cls] = class_counts.get(cls, 0) + 1
    if class_counts:
        print(f"\nClass usage (post-synthesis):")
        for cls in sorted(class_counts):
            print(f"  class {cls:2d}: {class_counts[cls]:3d} objects")


if __name__ == '__main__':
    sys.exit(main() or 0)
