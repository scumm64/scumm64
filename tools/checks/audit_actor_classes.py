#!/usr/bin/env python3
"""Inventory every actor-class site: setClass 0/20/21/22 and actorOps 18-21.

SCUMM v3/v4 setClass on an ACTOR
(object id < num_actors) carries ScummVM's Actor::classChanged side effect:
class 21 -> _forceClip (AlwaysClip), class 22 -> _ignoreBoxes, and class 20
(NeverClip) is read from _classData at draw time.  actorOps 18/19 set
_forceClip, 20/21 set _ignoreBoxes.  The ENGINE is the reader of all of them.

For every such site this reports the target kind (literal actor / variable)
and what the converter of the given revision does with it, so the A1/A2 diff
can be walked site by site:

  bit        literal (actor, cls) has a class_bit_map bit (today: only 22)
  clear-all  setClass(actor, [0])
  actor-cls  OP_ACTOR_CLASS (plan A1+; var-class rows too)
  dropped    no storage path

Also lists every classOfIs that TESTS 20/21/22 (a script reader besides the
engine; such a pair must keep its classOfIs answer).

    SCUMM64_GAME=mi1-ega python3 tools/checks/audit_actor_classes.py [--sites]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import sys
from collections import Counter
from pathlib import Path

_TOOLS = TOOLS
sys.path.insert(0, str(_TOOLS))

from game_paths import GamePaths  # noqa: E402
from scumm2mi64 import game_config  # noqa: E402
from scumm2mi64.script_scan import iter_all_scripts, _literal  # noqa: E402

ACTOR_CLASSES = (20, 21, 22)
ACTOROPS_CLIPBOX = {18: 'NeverZClip', 19: 'AlwaysZClip',
                    20: 'IgnoreBoxes', 21: 'FollowBoxes'}


def _label(kind, key):
    return f"{kind}:{':'.join(str(k) for k in key)}"


def _target(ref, oc_self):
    v = _literal(ref)
    if v is not None:
        return 'lit', v
    if isinstance(ref, dict):
        if ref.get('type') == 'global' and oc_self is not None and ref.get('id') == 0:
            return 'lit', oc_self          # VAR_ME (unused for actors)
        if ref.get('type') == 'global':
            return 'var', f"Var[{ref.get('id')}]"
        if ref.get('type') == 'local':
            return 'var', f"Local[{ref.get('id')}]"
    return 'var', str(ref)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sites', action='store_true', help='print every site')
    cli = ap.parse_args()

    gp = GamePaths()
    num_actors = game_config.num_actors()
    try:
        from scumm2mi64.class_alloc import load_map
        cbm, _ = load_map(gp.class_bit_map)
    except Exception:  # noqa: BLE001
        cbm = {}
    try:   # the converter of this revision routes actor classes (A1+)
        from scumm2mi64.util import is_actor_class_byte as use_op
    except ImportError:
        use_op = None

    sites = []          # (label, what, target_kind, target, cls, verdict)
    tests = []
    for kind, key, insts in iter_all_scripts():
        label = _label(kind, key)
        oc_self = key[1] if kind == 'OC' else None
        for inst in insts:
            t = inst.get('type')
            if t == 'set_class':
                tk, tv = _target(inst.get('obj', {}), oc_self)
                if tk == 'lit' and tv >= num_actors:
                    continue
                for cref in inst.get('classes', []):
                    c = _literal(cref)
                    if c is None:
                        sites.append((label, 'setClass', tk, tv, 'var-class',
                                      'actor-cls' if use_op else 'dropped'))
                        continue
                    base = c & 0x7F
                    if c != 0 and base not in ACTOR_CLASSES:
                        continue
                    if use_op and use_op(c):
                        verdict = 'actor-cls'
                    elif c == 0:
                        verdict = 'clear-all' if tk == 'lit' else 'dropped'
                    elif tk == 'lit' and (tv, base) in cbm:
                        verdict = 'bit'
                    else:
                        verdict = 'dropped'
                    sign = '' if c == 0 else ('+' if c & 0x80 else '-')
                    sites.append((label, 'setClass', tk, tv,
                                  f"{sign}{base}", verdict))
            elif t == 'class_of_is':
                tk, tv = _target(inst.get('obj', {}), oc_self)
                for cref in inst.get('classes', []):
                    c = _literal(cref)
                    if c is not None and (c & 0x7F) in ACTOR_CLASSES and \
                            (tk == 'var' or tv < num_actors):
                        tests.append((label, tk, tv, c & 0x7F))
            elif t == 'actor_ops':
                tk, tv = _target(inst.get('actor', {}), oc_self)
                for op in inst.get('ops', []):
                    sub = op.get('sub', -1) & 0x1F
                    if sub == 8 or sub in ACTOROPS_CLIPBOX:
                        name = ACTOROPS_CLIPBOX.get(sub, 'Init')
                        if sub == 19:
                            vv = _literal(op.get('val', {}))
                            name += f"({vv if vv is not None else 'var'})"
                        verdict = ('actor-cls' if use_op and sub == 8 else
                                   ('init' if sub == 8 else 'dropped'))
                        if sub == 8 and not use_op:
                            continue     # Init: listed only once A1 lands
                        sites.append((label, 'actorOps', tk, tv, name, verdict))

    print(f"game {gp.game}: num_actors {num_actors}, "
          f"OP_ACTOR_CLASS {'on' if use_op else 'off'}")
    by = Counter((s[1], s[2], s[5]) for s in sites)
    for (what, tk, verdict), n in sorted(by.items()):
        print(f"  {what:9s} {tk:3s} {verdict:10s} {n:4d}")
    cls_by = Counter((s[1], s[4]) for s in sites)
    print("  by class/sub-op: " + ', '.join(
        f"{w} {c} x{n}" for (w, c), n in sorted(cls_by.items())))
    print(f"  classOfIs tests of 20/21/22 on an actor or variable: {len(tests)}")
    for t in tests:
        print(f"    {t[0]}  {t[1]} {t[2]} class {t[3]}")
    if cli.sites:
        for s in sorted(sites):
            print(f"  {s[0]:28s} {s[1]:9s} {s[2]} {str(s[3]):10s} "
                  f"{s[4]:16s} {s[5]}")


if __name__ == '__main__':
    main()
