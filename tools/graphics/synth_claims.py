"""Which object ids in a room's .objimg sidecar the curation claims.

A sidecar holds two kinds of record.  The room's own objects and their state
images come from gen_object_patches (a state image's id is the object id |
(state-1) << 12, so it can be any size).  Everything else was baked from the
curation: actor_config static poses (`synthetic_obj_id`, one id each) and
actor_animations planted rows (a span from `base_obj_id`).  These ids are
the ones the curation stands behind; a record that is neither an object
bake output nor claimed here is an orphan of an older row.

Shared by curate.py (allocating free ids) and rebake_room_images.py (orphan
warning).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json


def entry_obj_span(e):
    """The object ids a planted v2 entry owns: what resolve_sequences gives it
    when the entry resolves without its costume, else an upper bound.  Counting
    `steps` alone undercounts: a `group` (Loom room 19's fires: 4 frames, no
    steps of its own) counted 1, so ids 2137-2139 looked free and went to
    room 20's cable row; a glide has `frames`, a group_walk
    up to `max_frames`."""
    import planted_sequences as ps
    base = int(e['base_obj_id'])
    try:
        seqs = ps.resolve_sequences(e)
        return set(range(base, max([base] + [s['obj'] + s['frames'] for s in seqs])))
    except Exception:
        pass
    n = 0
    for sq in e['sequences'].values():
        if sq.get('as_rest') or 'as' in sq:
            continue
        steps = len(sq.get('poses') or sq.get('steps') or [0])
        if 'group' in sq:
            steps = max([len(m.get('steps') or [0])
                         for m in sq['group'].get('members') or []] or [1])
        elif 'group_walk' in sq:
            steps = int(sq['group_walk'].get('max_frames', 64))
        elif 'blank' in sq:
            steps = int(sq.get('frames', 1))
        if 'glide' in sq:
            steps = max(steps, int(sq['glide'].get('frames', 1)))
        n += steps
    return set(range(base, base + n))


def entry_ids(e):
    """Every id one actor_animations entry claims (v2 sequences, or the
    older chore_map / cycles / idle frame blocks)."""
    if 'sequences' in e:
        return entry_obj_span(e)
    ids = set()
    for blk in ([e.get('chore_map')] + list((e.get('cycles') or {}).values())
                + [e.get('idle')]):
        if isinstance(blk, dict) and blk.get('base_obj_id') is not None:
            b = int(blk['base_obj_id'])
            ids.update(range(b, b + int(blk.get('frames', 32) or 32)))
    return ids


def claimed_ids(gp, room=None):
    """Ids claimed by static poses and planted rows: of one room, or of every
    room when `room` is None.  A missing or unreadable file claims nothing."""
    used = set()
    try:
        cfg = json.loads(gp.actor_config.read_text())
        for r, rd in (cfg.get('rooms') or {}).items():
            if room is not None and int(r) != int(room):
                continue
            for a in (rd.get('actors') or {}).values():
                if a.get('synthetic_obj_id') is not None:
                    used.add(int(a['synthetic_obj_id']))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        entries = json.loads(gp.actor_animations.read_text()).get('animations', [])
    except (OSError, ValueError, AttributeError):
        entries = []
    for e in entries:
        if room is not None and int(e.get('room', -1)) != int(room):
            continue
        try:
            used |= entry_ids(e)
        except (KeyError, TypeError, ValueError):
            pass
    return used
