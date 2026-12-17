"""Constant local arrays (plan_loom_ega_v3.md M2.9b, option (a)).

SCUMM scripts build small lookup tables in their locals:

    setVarRange(Local[4], 6, [250, 274, 266, 262, 281, 292]);
    ...
    Local[2] = Local[4 + Local[0]];

When such an array is filled by ONE literal setVarRange that always runs
before anything reads it, and nothing else ever writes it, its contents are
a compile-time constant.  The converter then drops the fill and turns every
`Local[b + i]` read into OP_LDTAB (an inline table: no storage at all —
neither VM-slot locals nor a Local[7+] frame, of which the VM has few).  Everything else keeps the general OP_LDL/STL_INDEXED path.

The analysis is per script, over the reader's instruction list, and it is
deliberately conservative: any doubt keeps the array on the general path.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

from typing import Dict, List, Tuple

from scumm2mi64.opcodes import LDTAB_MAX

_LOCAL_ARRAY_LO, _LOCAL_ARRAY_HI = 0x4000, 0x8000


def _literals(values) -> List[int]:
    out = []
    for v in values or []:
        if isinstance(v, dict):
            if v.get('type') != 'literal' or not isinstance(v.get('value'), int):
                return None
            v = v['value']
        if not isinstance(v, int):
            return None
        out.append(v & 0xFFFF)
    return out


def _walk(o, fn):
    if isinstance(o, dict):
        fn(o)
        for v in o.values():
            _walk(v, fn)
    elif isinstance(o, list):
        for v in o:
            _walk(v, fn)


def _is_local_fill(ins) -> bool:
    res = ins.get('result')
    return (ins.get('type') == 'set_var_range' and isinstance(res, dict)
            and res.get('type') == 'local' and isinstance(ins.get('count'), int))


def constant_local_arrays(insts) -> Dict[int, Tuple[int, List[int]]]:
    """{base: (fill_offset, values)} for every constant local array.

    Conditions, all required:
      * exactly one setVarRange writes Local[base..base+n) (no other fill
        overlaps the span), with all-literal values, 1 <= n <= LDTAB_MAX;
      * it sits in the script's straight-line prefix: no instruction before
        it branches, jumps or stops, so it runs before anything after it on
        every path (re-running it via a backward jump rewrites the same
        constants, which is harmless);
      * no read of Local[base + i] comes before it;
      * nothing else touches Local[base..base+n): no direct reference (read
        or write) and no indexed STORE into the script's locals at all;
      * no other local-array base falls inside the span (aliased views).
    """
    fills = [(k, ins) for k, ins in enumerate(insts) if _is_local_fill(ins)]
    if not fills:
        return {}

    bases = {}                          # base -> first instruction index
    indexed_store = False
    direct = {}                         # local id -> instruction indices

    for k, ins in enumerate(insts):
        res = ins.get('result')
        if (isinstance(res, dict) and res.get('type') == 'indexed'
                and isinstance(res.get('base'), int)
                and _LOCAL_ARRAY_LO <= res['base'] < _LOCAL_ARRAY_HI):
            indexed_store = True

        def note(o, k=k, ins=ins):
            b = o.get('base')
            if (o.get('type') == 'indexed' and isinstance(b, int)
                    and _LOCAL_ARRAY_LO <= b < _LOCAL_ARRAY_HI):
                bases.setdefault(b - _LOCAL_ARRAY_LO, k)
            elif (o.get('type') == 'local' and isinstance(o.get('id'), int)
                  and not (_is_local_fill(ins) and o is ins.get('result'))):
                direct.setdefault(o['id'], []).append(k)
        _walk(ins, note)

    if indexed_store or not bases:
        return {}

    out = {}
    for base, first_read in bases.items():
        mine = [(k, ins) for k, ins in fills
                if ins['result']['id'] == base]
        if len(mine) != 1:
            continue
        k, ins = mine[0]
        n = ins['count']
        span = range(base, base + n)
        vals = _literals(ins.get('values'))
        if vals is None or not 1 <= n <= LDTAB_MAX or len(vals) < n:
            continue
        if any(f is not ins and (f['result']['id'] < span.stop and
                                 f['result']['id'] + f['count'] > span.start)
               for _k, f in fills):
            continue
        if any(isinstance(p.get('target'), int)
               or p.get('type') in ('stop', 'jump') for p in insts[:k]):
            continue
        if first_read < k:
            continue
        if any(i in direct for i in span):
            continue
        if any(b != base and b in span for b in bases):
            continue
        out[base] = (ins['offset'], vals[:n])
    return out
