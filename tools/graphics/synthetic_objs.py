#!/usr/bin/env python3
"""Who owns each SYNTHETIC object-image record (obj_id >= 1000) in a room.

Synthetic records are baked into a room's .objimg sidecar by
tools/graphics/gen_actor_patches.py (planted actors and their animation frames).  Three
data files may reference one:

  * actor_animations.json  — every frame of every chore/idle/cycle, plus the
                             presence object an entry's frame 0 lives on
  * actor_config.json      — a bitmap actor's static pose (synthetic_obj_id)
  * actor_obj_map.json     — objects the engine's presence hook drives

A record none of them references is an ORPHAN: leftover of a bake at another
base id.  It still costs cart bytes and an OG index entry (5 B each, and the
cart-1 index is the ceiling for planted frames), and nothing ever draws it.
MI1 had 53 of them before the first purge.

    python3 tools/graphics/synthetic_objs.py            # report orphans per room
    python3 tools/graphics/synthetic_objs.py --purge    # drop them from the sidecars
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
import gen_object_patches as gop  # noqa: E402
from game_paths import GamePaths  # noqa: E402

SYNTHETIC_BASE = 1000      # build_crt.SYNTHETIC_OBJIMG_BASE


def _load(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def referenced_ids(gp, room):
    """Synthetic obj ids the data files reference in `room`."""
    ids = set()
    for e in _load(gp.actor_animations, {}).get('animations', []):
        if int(e.get('room', -1)) != room:
            continue
        if e.get('presence_obj'):
            ids.add(int(e['presence_obj']))
        if 'sequences' in e:
            import planted_sequences as ps
            # through the costume, as the baker does (it decides which
            # frames are left out, so which ids the entry owns)
            import gen_actor_patches as gap
            co_path = gap.find_costume(f"CO_{int(e['costume']):03d}")
            seqs = ps.resolve_sequences(e, gap.load_costume(co_path))
            ids.update(ps.frame_objs(e, seqs).values())
            continue
        cm = e.get('chore_map')
        if cm:
            for ch in cm.get('chores', []):
                c = ch['chore'] if isinstance(ch, dict) else ch
                ids.add(int(cm['base_obj_id']) + int(c))
        for blk in [e.get('idle')] + list((e.get('cycles') or {}).values()):
            if blk and blk.get('base_obj_id') is not None:
                b = int(blk['base_obj_id'])
                ids.update(range(b, b + int(blk.get('frames', 1))))
    acfg = _load(gp.actor_config, {}).get('rooms', {})
    for ae in (acfg.get(str(room), {}).get('actors') or {}).values():
        if ae.get('synthetic_obj_id') is not None:
            ids.add(int(ae['synthetic_obj_id']))
    for ent in gp.actor_obj_map().get(str(room), []):
        if ent.get('obj_id') is not None:
            ids.add(int(ent['obj_id']))
    return ids


def room_orphans(gp, objimg_path):
    """(room, [orphan records]) for one .objimg sidecar."""
    room, recs = gop.parse_sidecar(Path(objimg_path).read_bytes())
    refs = referenced_ids(gp, room)
    return room, [r for r in recs
                  if r['obj_id'] >= SYNTHETIC_BASE and r['obj_id'] not in refs]


def all_orphans(gp):
    """{objimg path: (room, [orphan records])} for every room that has any."""
    out = {}
    for p in sorted(Path(gp.rooms).glob('*/*.objimg')):
        room, orph = room_orphans(gp, p)
        if orph:
            out[p] = (room, orph)
    return out


def purge(gp, objimg_path):
    """Drop a sidecar's orphan records in place; returns the ids dropped."""
    data = Path(objimg_path).read_bytes()
    room, recs = gop.parse_sidecar(data)
    refs = referenced_ids(gp, room)
    keep = [r for r in recs
            if r['obj_id'] < SYNTHETIC_BASE or r['obj_id'] in refs]
    dropped = sorted(r['obj_id'] for r in recs if r not in keep)
    if dropped:
        sidecar = gop.build_sidecar(room, keep)
        gop.verify_sidecar(room, keep, sidecar)
        Path(objimg_path).write_bytes(sidecar)
    return dropped


def main():
    import argparse
    from game_paths import add_game_arg
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    add_game_arg(ap)
    ap.add_argument('--purge', action='store_true',
                    help='drop the orphan records from their sidecars')
    args = ap.parse_args()
    gp = GamePaths(args.game)
    orph = all_orphans(gp)
    for p, (room, recs) in orph.items():
        b = sum(len(r['cells']) * 22 for r in recs)
        print(f"room {room} ({p.parent.name}): {len(recs)} orphan synthetic "
              f"record(s), {b} B: {sorted(r['obj_id'] for r in recs)}")
        if args.purge:
            print(f"  purged {len(purge(gp, p))}")
    if not orph:
        print("no orphan synthetic records")


if __name__ == '__main__':
    main()
