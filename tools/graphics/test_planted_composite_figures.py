#!/usr/bin/env python3
"""Byte-identity harness for the planted composite bake.

The planted composite bake (bake_animations) runs each figure through
retropixels, which is not reproducible byte-for-byte across environments — so a
sidecar git-diff is not a clean gate.  But the ONLY thing the mirror untangle
changes is the FIGURE `composite_layers` produces; everything downstream
(quantize, diff, sidecar) is a pure function of that figure.  So the honest gate
is: enumerate every planted composite (entry -> cycle -> frame) exactly as
bake_animations does, and hash the composite_layers figure grid.

`--capture FILE` writes the current baseline; `--check FILE` re-enumerates and
reports every (entry, cycle, frame) whose figure changed.  Run --capture BEFORE
editing composite_layers / the config, then --check after: an empty diff means
the baked planted output is byte-identical (the refactor-preserving gate); a
non-empty diff is exactly the set that must be live-verified (the unify step).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import hashlib
import json
import sys
from pathlib import Path

_TOOLS = TOOLS
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import gen_actor_patches as gap                               # noqa: E402
from game_paths import GamePaths, add_game_arg                # noqa: E402


def _fig_hash(fig):
    if fig is None:
        return 'none'
    h = hashlib.sha1()
    h.update(f'{fig.w}x{fig.h}@{fig.ox},{fig.oy}|'.encode())
    for row in fig.grid:
        h.update(bytes((v + 1) & 0xFF for v in row))
    return h.hexdigest()[:16]


def _cycles_of(entry):
    """The cycle dict bake_animations builds for an entry (chore_map / cycles /
    legacy), mirrored here so the harness enumerates exactly what bakes."""
    cm = entry.get('chore_map')
    if cm is not None:
        base = cm['base_obj_id']
        cycles = {}
        for entry_ch in cm['chores']:
            if isinstance(entry_ch, dict):
                ch = int(entry_ch['chore'])
                if 'anim' in entry_ch:
                    layers = [int(entry_ch['anim'])]
                    step = int(entry_ch.get('frame', 0))
                else:
                    layers = entry_ch.get('layers', [ch])
                    step = None
            else:
                ch = int(entry_ch)
                layers, step = [ch], None
            cycles[f'chore{ch}'] = {'layers': layers, 'frames': 1, 'step': step}
        idle = entry.get('idle')
        if idle is not None:
            cycles['idle'] = {'layers': idle.get('layers'), 'poses': idle.get('poses'),
                              'frames': idle['frames'], 'step': None}
        return cycles
    cycles = entry.get('cycles')
    if cycles is None:
        cycles = {'anim': {k: entry[k] for k in ('layers', 'frames')}}
    return cycles


def enumerate_figures(game=None):
    """(entry_tag, cycle, frame) -> figure hash, for every planted composite."""
    cfg = json.loads(Path(GamePaths(game).actor_animations).read_text())
    out = {}
    for entry in cfg.get('animations', []):
        co = entry['costume']
        room = entry['room']
        co_path = gap.find_costume(f"CO_{co:03d}")
        if co_path is None:
            continue
        c = gap.load_costume(co_path)
        mirror = bool(entry.get('mirror', False))
        tag = f"r{room}_CO{co:03d}"
        if 'sequences' in entry:
            import planted_sequences as ps
            for sq in ps.resolve_sequences(entry, c):
                for k, spec in enumerate(sq['specs']):
                    # v2 keys mirror the legacy ones ('idle' for the rest, so
                    # a converted idle-only entry hashes under its old key)
                    cname = 'idle' if sq['name'] == 'rest' else f"chore{sq['name']}"
                    out[f'{tag}/{cname}/{k}'] = _fig_hash(ps.frame_figure(c, spec, mirror))
            continue
        for cname, cyc in _cycles_of(entry).items():
            if cyc.get('unbaked'):
                continue
            nfr = cyc['frames']
            mc = cyc.get('meat_crop')
            poses = [gap.anim_frames.parse_fid(p) for p in cyc['poses']] \
                if cyc.get('poses') is not None else None
            for k in range(nfr):
                if mc is not None:
                    fig = gap.render_meat_crop(c, int(mc['anim']),
                                               int(mc['steps'][k]), mirror)
                elif poses is not None:
                    fig = gap.composite_layers(c, poses[k][0], k, nfr, mirror,
                                               explicit_step=poses[k][1])
                else:
                    fig = gap.composite_layers(c, cyc['layers'], k, nfr, mirror,
                                               explicit_step=cyc.get('step'))
                out[f'{tag}/{cname}/{k}'] = _fig_hash(fig)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[1])
    add_game_arg(ap)
    ap.add_argument('--capture', metavar='FILE', help='write baseline hashes')
    ap.add_argument('--check', metavar='FILE', help='compare against a baseline')
    args = ap.parse_args()
    figs = enumerate_figures(args.game)
    if args.capture:
        Path(args.capture).write_text(json.dumps(figs, indent=1, sort_keys=True))
        print(f'captured {len(figs)} planted composite figures -> {args.capture}')
        return 0
    if args.check:
        base = json.loads(Path(args.check).read_text())
        keys = sorted(set(base) | set(figs))
        diffs = [k for k in keys if base.get(k) != figs.get(k)]
        for k in diffs:
            print(f'  CHANGED {k}: {base.get(k)} -> {figs.get(k)}')
        print(f'{len(figs)} figures, {len(diffs)} changed')
        return 1 if diffs else 0
    for k in sorted(figs):
        print(f'{k}: {figs[k]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
