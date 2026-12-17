#!/usr/bin/env python3
"""Build the per-cart ORPHAN OBJECT-SCRIPT bundle.

Why this exists
---------------
MI1's sentence dispatcher (SC_002) runs **objA's** verb script and nobody
else's:

    [016C]  Global[0] = getVerbEntrypoint(objA, verb)
    [0173]  cond_zero Global[0] -> 515      ; miss -> walk, then chainScript(3)
    [039D]  startObject(objA, verb, [objB, verb])

"Use <inventory item> with <scene object>" therefore only reaches the scene
object because the ITEM's own OC re-issues the sentence with the operands
swapped:

    if (Local[0]) doSentence(verb, Local[0], Var[7] /* VAR_ME */)

Every MI1 inventory item carries that idiom.  The engine resolves an
out-of-room object script by asking `obj_get_initial_room(obj)` for its home
room and then `lookup_room_bank(room)` for that room's bundle
(`vm_queries.s svc_getverb`, `obj_class.s try_cross_room_verb`).  On a
SPLIT cart the item's home room is not packed, `lookup_room_bank` answers 0,
SC_002 takes the miss path, and the player gets SC_003's
"That doesn't seem to work." for every carried item from the other cart —
including two of the eight voodoo-recipe ingredients on cart 2.

The fix is data, not engine: pack the verb handlers of every object that can
be in the inventory but whose home room is off-cart into one small
scripts-only bundle, and point the room table at it for each of those donor
rooms.  Nothing in the engine changes — the cross-room scan
(`vm_rom.c vm_cross_room_verb_impl`) reads the bundle straight from ROM and
never loads it into the RAM bundle buffer, so a bundle with no view, no
objects and no walkboxes is a perfectly good target.

All donor rooms share ONE bundle: the object handlers are re-converted from
their OC.dmp here, so `adjust_jump_offsets` / `adjust_message_ids` renumber
everything into a single coherent message table.  build_crt.py then emits one
room-table entry per donor room, all pointing at that bundle's bank, so the
message-source latch (`XROOM_SRC` = the object's home room) resolves too.

Output (under data/<game>/orphan/<cart>/):
    scripts.json   — combined shim, disassemblable with tools/convert/disasm_mi64.py
    orphan.bundle  — the scripts-only SCUMM64 bundle build_crt.py packs
    orphan.json    — {"cart", "rooms": [donor room ids], "objects": [...]}

Usage:
    python3 tools/build/build_orphan_scripts.py --cart cart2
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / 'convert/re'))

from game_paths import GamePaths, apply_cart_ids  # noqa: E402
from scumm2mi64 import ScriptConverter, adjust_message_ids  # noqa: E402
from scumm2mi64.oc import convert_oc_binary  # noqa: E402

# Objects with an id at or above this have no runtime state slot and can never
# be owned, so the cross-room probe in vm_queries.s never asks about them
# (`cmp #MAX_OBJECTS / bcs @nf`).  Keep in sync with src/game/objects.h.
MAX_OBJECTS = 236


def _literal(ref):
    if isinstance(ref, int):
        return ref
    if isinstance(ref, dict) and ref.get('type') == 'literal':
        return ref.get('value')
    return None


def scan_ownable_objects():
    """SCUMM ids of every object whose OWNERSHIP any script changes.

    That is the engine-agnostic definition of "can be in the inventory":
    pickupObject(obj) puts it there, and setOwnerOf(obj, N) moves it between
    owners (including SC_119's seam strip, `setOwnerOf(obj, 0)` — an object
    has to be ownable to be un-owned).  Deriving it from the scripts beats a
    hand-written list and beats scumm_scan.json's `pickupable`, which is keyed
    on a PickUp (0x0B) verb and therefore misses every item you are GIVEN —
    the breath mints among them.
    """
    from scumm2mi64.script_scan import iter_all_scripts
    own = set()

    def walk(o):
        if isinstance(o, dict):
            t = o.get('type')
            if t in ('pickup_object', 'pickup_object2', 'set_owner'):
                v = _literal(o.get('obj'))
                if v:
                    own.add(v)
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for _kind, _key, insts in iter_all_scripts():
        for inst in insts:
            walk(inst)
    return own


def find_orphans(gp, cart_rooms, ownable, id_map):
    """[(scumm_id, mi64_id, home_room, oc_path)] for this cart, sorted by id.

    An orphan is an ownable object with verb handlers whose home room is not
    packed on this cart.  Same OC ships on several disks; first one wins.
    """
    orphans = []
    seen = set()
    for oc_path in sorted(gp.unpacked.glob('DISK*/LE/LF_*/RO/objects/*/OC.dmp')):
        name = oc_path.parent.name
        try:
            scumm_id = int(name.split('_')[0])
        except ValueError:
            continue
        if scumm_id in seen or scumm_id not in ownable:
            continue
        m = re.search(r'LF_(\d+)', str(oc_path))
        if not m:
            continue
        home_room = int(m.group(1))
        data = oc_path.read_bytes()
        if len(data) < 19 or data[4:6] != b'OC':
            continue
        # Verb table: 3-byte entries up to the name offset, 0 terminates.
        name_off = data[18]
        ptr, has_verb = 19, False
        while ptr < name_off and ptr < len(data) - 2:
            if data[ptr] == 0:
                break
            has_verb = True
            ptr += 3
        if not has_verb:
            continue
        seen.add(scumm_id)
        mi64_id = id_map.get(scumm_id, scumm_id)
        if mi64_id >= MAX_OBJECTS:
            continue          # pool id — unreachable by the cross-room probe
        if home_room in cart_rooms:
            continue          # its own room is on this cart; nothing to do
        orphans.append((scumm_id, mi64_id, home_room, oc_path))
    return orphans


def build_id_map(gp, cart):
    """Same two-pass id map convert_scripts.py builds (identity defaults first,
    explicit `scumm_id` remaps second so the latter wins)."""
    with open(gp.object_defs) as f:
        obj_defs = apply_cart_ids(json.load(f), cart)
    id_map = {}
    for entry in obj_defs:
        if 'scumm_id' not in entry:
            id_map[entry['id']] = entry['id']
    for entry in obj_defs:
        if 'scumm_id' in entry:
            id_map[entry['scumm_id']] = entry['id']
    return id_map


def pack_group(group, outdir, cart, args):
    """One scripts-only bundle for already-converted handlers."""
    result = {
        'version': '1.0',
        'type': 'orphan_object_scripts',
        'cart': cart,
        'entry_script': None,
        'exit_script': None,
        'object_scripts': [],
        'bytecode': [],
        'messages': [],
        '_disasm': [],
        '_collision_sizes': {},
    }

    converted = []
    for (scumm_id, mi64_id, home_room, oc_path), handlers in group:
        if handlers is None:
            print(f"  WARNING: obj {mi64_id} (SCUMM {scumm_id}) failed to convert")
            continue
        for handler in handlers:
            bc = handler['bytecode']
            if len(bc) <= 1:
                continue
            offset = len(result['bytecode'])
            conv = ScriptConverter()
            conv.bytecode = list(bc)
            conv.fixups = handler.get('fixups', [])
            conv.colliding_opcode_sizes = dict(handler.get('colliding_opcode_sizes', {}))
            conv.adjust_jump_offsets(offset)
            adjust_message_ids(conv.bytecode, len(result['messages']),
                               conv.colliding_opcode_sizes)
            result['bytecode'].extend(conv.bytecode)
            for pos, size in conv.colliding_opcode_sizes.items():
                result['_collision_sizes'][str(pos + offset)] = size
            result['messages'].extend(handler['messages'])
            for line in handler['disasm']:
                m = re.match(r'\[\s*(\d+)\] (.*)', line)
                if m:
                    result['_disasm'].append(f"[{int(m.group(1)) + offset:3d}] {m.group(2)}")
            for _scumm_verb, mi64_verb in handler['verbs']:
                result['object_scripts'].append({
                    'obj_id': mi64_id, 'verb': mi64_verb, 'offset': offset})
        converted.append({'scumm_id': scumm_id, 'mi64_id': mi64_id,
                          'home_room': home_room})
        if args.verbose:
            print(f"  obj {mi64_id:3d} (SCUMM {scumm_id:4d}, room {home_room:3d}) "
                  f"-> {len(result['bytecode'])} B cumulative")

    if not result['object_scripts']:
        print("  nothing to pack — no orphan handlers on this cart")

    # The cross-room scan matches an entry on (obj_lo, obj_hi, verb) — a
    # duplicate (obj, verb) would shadow the later one silently.
    keys = [(e['obj_id'], e['verb']) for e in result['object_scripts']]
    assert len(keys) == len(set(keys)), \
        f"duplicate (obj, verb) in the orphan table: " \
        f"{sorted({k for k in keys if keys.count(k) > 1})}"
    # 8-bit count field in the bundle header (byte 30).
    assert len(result['object_scripts']) <= 255, \
        (f"{len(result['object_scripts'])} orphan verb handlers exceeds the "
         f"bundle header's 8-bit obj_scripts_count")

    (outdir / 'scripts.json').write_text(json.dumps(result, indent=4))

    # --- bundle -------------------------------------------------------------
    # A scripts-only bundle: no views, no objects, no walkboxes, no names.
    # room_id 0 is deliberate — this bundle answers for many donor rooms, and
    # nothing reads header byte 5 on the cross-room path.
    import build_room
    metadata = build_room.RoomMetadata(room_id=0, name=f'orphan-{cart}',
                                       width=160, height=144, flags=0)
    scripts_data = build_room.load_scripts_json(outdir)
    bundle = build_room.build_mi64_bundle(
        metadata, objects_data=b'', walkboxes_data=b'',
        scripts_data=scripts_data, scale_data=None, objects=[])
    (outdir / 'orphan.bundle').write_bytes(bundle)

    donor_rooms = sorted({o['home_room'] for o in converted})
    print(f"  {len(result['object_scripts'])} verb handler(s), "
          f"{len(result['bytecode'])} B bytecode, "
          f"{len(result['messages'])} message(s)")
    print(f"Wrote {outdir/'orphan.bundle'} ({len(bundle)} bytes) "
          f"for donor rooms {donor_rooms}")
    return donor_rooms, converted, len(bundle)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--cart', default=None,
                    help='cart id from game.json carts[] (default: the base cart)')
    ap.add_argument('--x-scale', type=float, default=0.5)
    ap.add_argument('--y-scale', type=float, default=1.0)
    ap.add_argument('-o', '--outdir', type=Path, default=None)
    ap.add_argument('-v', '--verbose', action='store_true')
    args = ap.parse_args()

    gp = GamePaths()
    manifest = gp.manifest()
    carts = {c['id']: c for c in manifest.get('carts', [])}
    cart = args.cart or manifest.get('carts', [{}])[0].get('id')
    if cart not in carts:
        print(f"build_orphan_scripts: unknown cart {cart!r} "
              f"(have {sorted(carts)})", file=sys.stderr)
        return 1
    cart_rooms = {r['scumm_id'] for r in carts[cart]['rooms']}

    outdir = args.outdir or (gp.base / "orphan" / cart)
    outdir.mkdir(parents=True, exist_ok=True)

    # Only a cart the player can ENTER CARRYING someone else's objects needs
    # this — in practice the cart(s) continued from a save-game handoff.  The
    # first cart starts a new game with an empty inventory, so its orphan set
    # (every ownable object from the later parts) is dead weight, and on
    # mi1-ega it cost cart 1 its last wholly-free bank.  Which carts continue
    # is a property of the game's layout, so it lives in the manifest.
    if not carts[cart].get('orphan_scripts'):
        print(f"Orphan object scripts: {cart} does not opt in "
              f"(game.json carts[].orphan_scripts) — writing an empty bundle")
        (outdir / 'orphan.bundle').write_bytes(b'')
        (outdir / 'orphan.json').write_text(json.dumps(
            {'cart': cart, 'rooms': [], 'objects': [], 'bundle_size': 0,
             'note': 'cart does not set orphan_scripts in game.json'}, indent=4))
        return 0

    id_map = build_id_map(gp, cart)
    ownable = scan_ownable_objects()
    # Items the ego only ever gets through a variable (Zak's pawn shop:
    # pickupObject(Var[55])) are invisible to the literal scan above;
    # patches.json stateful_pins.carried names them, exactly as
    # gen_object_defs_wholegame.py makes them pickupable.
    ownable |= set(json.loads(gp.patches.read_text())
                   .get('stateful_pins', {}).get('carried', []))
    orphans = find_orphans(gp, cart_rooms, ownable, id_map)

    print(f"Orphan object scripts for {cart}: {len(orphans)} object(s), "
          f"donor rooms {sorted({r[2] for r in orphans})}")

    # --- converter context, mirroring the per-room recipes ------------------
    class_bit_map = {}
    if gp.class_bit_map.exists():
        from scumm2mi64.class_alloc import load_map
        class_bit_map, _seeds = load_map(gp.class_bit_map)
    global_script_set = set()
    if gp.global_index.exists():
        with open(gp.global_index) as f:
            global_script_set = {int(k) for k in json.load(f).keys()}

    # One handler per (object, verb), and the bundle header counts them in a byte.
    # A hub cart can carry more than that (MI2's Phatt: 352), so donor rooms split
    # into several bundles, whole rooms at a time: a room table entry names one.
    def convert(oc_path, mi64_id, scumm_id):
        # script_offsets / local_prologue_counts are empty on purpose: an
        # orphan handler that called a room-local LS would be referencing code
        # that is not on this cart either.  None of MI1's do (verified by
        # disassembling all of them — they only doSentence, print, animate and
        # startScript a GLOBAL); the assert below keeps that honest.
        return convert_oc_binary(
            oc_path, mi64_id, scumm_id,
            x_scale=args.x_scale, y_scale=args.y_scale,
            id_map=id_map, script_offsets={},
            class_bit_map=class_bit_map, rooms_dir=gp.rooms,
            global_script_set=global_script_set,
            local_prologue_counts={},
            # Every orphan IS an inventory item, by construction.  With an
            # empty script_offsets this is already a no-op (is_local can never
            # be True), but state it so the invariant is visible.
            oc_portable=True)

    done = [(o, convert(o[3], o[1], o[0])) for o in orphans]
    # game.json limits.orphan_bundle_max: also split by size, so each bundle
    # fits a free 8 KB ROMH half instead of needing a whole free bank (MI2's
    # Finale: the island items carried into Part III came to 13.5 KB and no
    # bank had both halves free).  An estimate: bytecode plus
    # messages plus the per-entry table; build_crt checks the real size.
    max_bytes = gp.manifest().get('limits', {}).get('orphan_bundle_max')

    def est(hs):
        return sum(len(h['bytecode']) + sum(len(m) + 1 for m in h['messages'])
                   + 5 * len(h['verbs']) for h in (hs or []) if len(h['bytecode']) > 1)
    groups, count, nbytes = [[]], 0, 64
    for room in sorted({o[2] for o in orphans}):
        here = [d for d in done if d[0][2] == room]
        n = sum(len(h['verbs']) for _, hs in here for h in (hs or []) if len(h['bytecode']) > 1)
        b = sum(est(hs) for _, hs in here)
        if count and (count + n > 255 or (max_bytes and nbytes + b > max_bytes)):
            groups.append([])
            count, nbytes = 0, 64
        groups[-1].extend(here)
        count += n
        nbytes += b

    extras = []
    for gi, group in enumerate(groups):
        group.sort(key=lambda d: orphans.index(d[0]))   # original order within a bundle
        gdir = outdir if gi == 0 else outdir / f'b{gi + 1}'
        gdir.mkdir(parents=True, exist_ok=True)
        rooms, objects, size = pack_group(group, gdir, cart, args)
        if gi == 0:
            first = (rooms, objects, size)
        else:
            extras.append({'dir': gdir.name, 'rooms': rooms, 'objects': objects,
                           'bundle_size': size})

    meta = {'cart': cart, 'rooms': first[0], 'objects': first[1], 'bundle_size': first[2]}
    if extras:
        meta['extra_bundles'] = extras
    (outdir / 'orphan.json').write_text(json.dumps(meta, indent=4))
    return 0


if __name__ == '__main__':
    sys.exit(main())
