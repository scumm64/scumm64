#!/usr/bin/env python3
"""Per-cart global-script pruning: ship only the global scripts a cart can run.

Every cart used to carry the WHOLE game's global-script blob (MI1: 170
scripts, ~121 KB, 8 EF banks), though a cart that holds part of the game
can only ever start the scripts its own rooms lead to.  For a cart that opts
in (game.json carts[].gscript_prune = true) this tool computes that set and
repacks those scripts, byte for byte, out of the canonical blob into
build/<game>/<cart>.gscripts.{bin,json}, which build_crt.py then packs
instead of the canonical one.

The canonical blob and its index.json are NOT touched: the room converter
decides OP_START_GLOBAL by membership in index.json (a room's scripts.json is
built once for every cart), and the corpus audits plus build_crt's
persist-allowlist / class-24 scans read the full blob so their tables (which
shape the cart-handoff save) stay identical on every cart.

A script left out is safe at runtime: its index entry has bank 0, which the
VM treats as "not present" (start/chain do nothing, getScriptRunning is 0).

Reachability, from the original SCUMM bytecode (tools/lib/scumm_reader.py):
  roots    the boot script (SC_001), game.json input_script_fallback, every
           room on the cart (all of its entry/exit/local/object scripts), and
           every script number written into an engine hook variable
           (game.json gscript_prune.hook_vars: VAR_ENTRY_SCRIPT..
           VAR_CUTSCENE_END_SCRIPT), by boot_vars or by any script.  A cart
           with orphan object scripts (carts[].orphan_scripts) also roots
           each orphan item's verb handlers: the items carried in from
           another cart, packed without their home room.
  edges    startScript/chainScript with a literal number; with a global
           variable, every literal any script ever moves into it; with a
           Local[n], every literal passed as argument n at the callee's call
           sites.  loadRoom / loadRoomWithEgo / putActorInRoom lead to a
           room, which is followed only if the cart packs it (pseudo-rooms
           resolve to their host through pseudorooms.json).
Then a safety closure over the CONVERTED bytecode: every literal
START_GLOBAL / CHAIN_GLOBAL in the cart's room scripts.json and in the kept
global scripts is kept too (patch appends, replacement bodies and adopted
scripts are only visible there), until nothing new turns up.

A cart may also list carts[].gscript_cut: scripts it never runs in play
although the graph reaches them (another part's content that the cart's rooms
host, e.g. MI1 cart 1's part-4 LeChuck fight).  They are removed from the
roots and the graph and filtered from the bytecode closure, so whatever only
they lead to is dropped with them.

Unresolved variable starts (a variable no script writes a literal into) are
reported; they cannot name a pruned script only if the variable never holds
a global-script number, so the tool fails on them unless listed in
gscript_prune.unresolved_ok with a note.

    python3 tools/build/prune_gscripts.py --cart cart1            # write + report
    python3 tools/build/prune_gscripts.py --cart cart1 --report   # report only
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import importlib.util
import json
import sys
from pathlib import Path

HERE = TOOLS
sys.path.insert(0, str(HERE))

import scumm_reader  # noqa: E402
from game_paths import GamePaths  # noqa: E402

LOCAL_SCRIPT_BASE = 200      # v3-v5: script numbers >= 200 are room-local


def _lit(o):
    return o.get('value') if isinstance(o, dict) and o.get('type') == 'literal' else None


def _node(kind, key):
    """('S', n) global script, ('O', (room, obj)) one object's verb
    handlers, ('R', room) the room's other scripts.  A room reaches its own
    objects' handlers (scumm_graph adds R -> O), so the reach of a cart's
    rooms is unchanged; an orphan item's handlers are reachable on their
    own, as roots, without their home room (compute)."""
    if kind == 'SC':
        return ('S', key[0])
    if kind == 'OC':
        return ('O', (key[0], key[1]))
    return ('R', key[0])


def scumm_graph():
    """Edges of the SCUMM-bytecode script/room graph plus the facts the
    variable starts need: literal writes per global, literal args per
    (callee, arg index), and the variable start sites themselves."""
    edges = collections.defaultdict(set)
    writes = collections.defaultdict(set)        # global id -> {literal}
    args = collections.defaultdict(set)          # (callee, n) -> {literal}
    var_starts = []                              # (node, operand)
    for kind, key, insts in scumm_reader.iter_all_scripts():
        src = _node(kind, key)
        if src[0] == 'O':
            edges[('R', key[0])].add(src)
        for ins in insts:
            t = ins.get('type')
            if t in ('start_script', 'chain_script'):
                n = _lit(ins['script'])
                if n is None:
                    var_starts.append((src, ins['script']))
                    continue
                if n < LOCAL_SCRIPT_BASE:
                    edges[src].add(('S', n))
                for i, a in enumerate(ins.get('args') or []):
                    if _lit(a) is not None:
                        args[(n, i)].add(_lit(a))
            elif t in ('load_room', 'load_room_with_ego', 'put_actor_in_room'):
                r = _lit(ins.get('room'))
                if r:
                    edges[src].add(('R', r))
            elif t == 'move':
                res, val = ins.get('result'), _lit(ins.get('value'))
                if isinstance(res, dict) and res.get('type') == 'global' \
                        and val is not None:
                    writes[res['id']].add(val)
    return edges, writes, args, var_starts


def _disassembler():
    spec = importlib.util.spec_from_file_location(
        'disasm_mi64', str(HERE / 'convert/disasm_mi64.py'))
    dis = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dis)
    return dis


def converted_starts(dis, data, starts, collision_sizes=None):
    """Literal START_GLOBAL / CHAIN_GLOBAL targets in converted MI64 bytecode,
    walked from each declared start with the disassembler's opcode walker
    (same strategy as build_crt._scan_converted)."""
    out = set()
    d = dis.Disassembler(list(data), [], collision_sizes or {})
    bounds = sorted(set(s for s in starts if s < len(data))) + [len(data)]
    for i, start in enumerate(bounds[:-1]):
        off, end = start, bounds[i + 1]
        while off < end:
            try:
                name, _a, size, _n = d.decode_one(off)
            except Exception:
                break
            if name in ('START_GLOBAL', 'CHAIN_GLOBAL') and size == 2:
                out.add(data[off + 1])
            off += size
    return out


def _slice(blob, first_bank, entry):
    base = (entry['bank'] - first_bank) * 0x4000 + entry['offset']
    return blob[base:base + entry['size']]


def compute(gp, cart_id):
    m = gp.manifest()
    cart = gp.cart(cart_id)
    cfg = m.get('gscript_prune') or {}
    rooms = {r['scumm_id'] for r in cart['rooms']}
    cut = {('S', n) for n in cart.get('gscript_cut', [])}
    host = {}
    if gp.pseudorooms.exists():
        for h, aliases in json.load(open(gp.pseudorooms)).items():
            for a in aliases:
                host[a] = int(h)

    edges, writes, args, var_starts = scumm_graph()

    hook_vars = cfg.get('hook_vars', [])
    roots = {('S', 1)}
    if m.get('input_script_fallback'):
        roots.add(('S', m['input_script_fallback']))
    for bv in (m.get('boot_vars') or {}).get('vars', []):
        if bv['var'] in hook_vars and 0 < bv['value'] < LOCAL_SCRIPT_BASE:
            roots.add(('S', bv['value']))
    for v in hook_vars:
        roots |= {('S', n) for n in writes.get(v, ()) if 0 < n < LOCAL_SCRIPT_BASE}
    roots |= {('R', r) for r in rooms}
    # Orphan object scripts (carts[].orphan_scripts): the handlers of items
    # carried in from another cart, packed without their home room
    # (build_orphan_scripts.py).  Each is a root of its own.
    orphan_sj = None
    if cart.get('orphan_scripts'):
        import build_orphan_scripts as bos
        orphans = bos.find_orphans(gp, rooms, bos.scan_ownable_objects(),
                                   bos.build_id_map(gp, cart_id))
        roots |= {('O', (home, sid)) for sid, _mid, home, _p in orphans}
        orphan_sj = gp.base / 'orphan' / cart_id / 'scripts.json'
    roots -= cut

    unresolved = []
    for src, op in var_starts:
        if op.get('type') == 'global':
            vals = writes.get(op['id'], set())
        elif op.get('type') == 'local' and src[0] == 'S':
            vals = args.get((src[1], op['id']), set())
        else:
            vals = set()
        if not vals:
            unresolved.append((src, op))
        edges[src] |= {('S', n) for n in vals if 0 < n < LOCAL_SCRIPT_BASE}

    ok = {f"{u['node']}:{u['operand']}" for u in cfg.get('unresolved_ok', [])}

    def bfs(start):
        seen, work = set(), list(start)
        while work:
            n = work.pop()
            if n[0] == 'R':
                n = ('R', host.get(n[1], n[1]))
                if n[1] not in rooms:
                    continue
            if n in seen or n in cut:
                continue
            seen.add(n)
            work.extend(edges.get(n, ()))
        return seen

    reach = bfs(roots)
    bad = [(s, o) for s, o in unresolved if s in reach
           and f"{s[0]}{s[1]}:{o.get('type')}[{o.get('id')}]" not in ok]

    # Safety closure over the converted bytecode.
    gs_dir = gp.global_scripts_dir
    base = cart.get('global_blob', 'global_scripts')
    idx_name = 'index.json' if base == 'global_scripts' else \
        'index_' + base[len('global_scripts_'):] + '.json'
    index = {int(k): v for k, v in json.load(open(gs_dir / idx_name)).items()}
    blob = (gs_dir / f'{base}.bin').read_bytes()
    first = m['gscript_first_bank']
    dis = _disassembler()
    room_starts = set()
    for r in cart['rooms']:
        sj_path = gp.rooms / r['dir'] / 'scripts.json'
        if not sj_path.exists():
            continue
        sj = json.load(open(sj_path))
        st = [sj['entry_script'], sj['exit_script']]
        st += [o['offset'] for o in sj.get('object_scripts', [])]
        st += [o['offset'] for o in sj.get('local_scripts', [])]
        room_starts |= converted_starts(dis, sj['bytecode'], st,
                                        sj.get('_collision_sizes'))
    if orphan_sj is not None and orphan_sj.exists():
        sj = json.load(open(orphan_sj))
        room_starts |= converted_starts(
            dis, sj['bytecode'], [o['offset'] for o in sj.get('object_scripts', [])],
            sj.get('_collision_sizes'))
    keep = {n for k, n in reach if k == 'S' and n in index}
    cut_ids = {n for _, n in cut}
    from_bytecode = set()
    work = [n for n in room_starts if n in index and n not in cut_ids]
    for n in sorted(keep):
        e = index[n]
        work += [t for t in converted_starts(
            dis, _slice(blob, first, e)[:e['bytecode_size']], [0])
            if t in index and t not in cut_ids]
    while work:
        n = work.pop()
        if n in keep:
            continue
        keep.add(n)
        from_bytecode.add(n)
        e = index[n]
        work += [t for t in converted_starts(
            dis, _slice(blob, first, e)[:e['bytecode_size']], [0])
            if t in index and t not in cut_ids]
    return dict(cart=cart, index=index, blob=blob, first=first, keep=keep,
                from_bytecode=from_bytecode, unresolved=unresolved, bad=bad)


def repack(r):
    import build_global_scripts as bgs
    normal, oversized = [], []
    for n in sorted(r['keep']):
        e = r['index'][n]
        full = bytes(_slice(r['blob'], r['first'], e))
        msg_off = e['bytecode_size']
        if e['size'] > bgs.CHIP_SIZE:
            oversized.append((n, full, msg_off, e['messages'], e['bytecode_size']))
        else:
            normal.append((n, full, msg_off, e['messages'], e['bytecode_size'],
                           e['size']))
    banks, index = bgs.pack_entries(normal, oversized)
    banks[0][0:bgs.INDEX_SIZE] = bgs.build_index_table(index)
    out = bytearray()
    for b in banks:
        out += b
    # Every kept script must come out byte-identical at its new home.
    for n, e in index.items():
        assert _slice(out, r['first'], e) == _slice(r['blob'], r['first'], r['index'][n]), n
    return bytes(out), index


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cart', required=True)
    ap.add_argument('--report', action='store_true',
                    help='print the kept/dropped sets; write nothing')
    a = ap.parse_args()
    gp = GamePaths()
    r = compute(gp, a.cart)
    idx = r['index']
    dropped = sorted(set(idx) - r['keep'])
    kb = sum(idx[n]['size'] for n in r['keep'])
    db = sum(idx[n]['size'] for n in dropped)
    print(f"prune_gscripts: {a.cart}: keep {len(r['keep'])} scripts ({kb} B), "
          f"drop {len(dropped)} ({db} B)")
    if r['from_bytecode']:
        print(f"  kept only via converted bytecode: {sorted(r['from_bytecode'])}")
    if a.report:
        print(f"  dropped: {dropped}")
        for s, o in r['unresolved']:
            print(f"  unresolved variable start: {s[0]}{s[1]} {o}")
    if r['bad']:
        for s, o in r['bad']:
            print(f"  !! reachable {s[0]}{s[1]} starts a script through "
                  f"{o.get('type')}[{o.get('id')}], which no script writes a "
                  "literal into", file=sys.stderr)
        sys.exit("prune_gscripts: unresolved variable starts on this cart; list "
                 "them in game.json gscript_prune.unresolved_ok once checked")
    if a.report:
        return 0
    data, index = repack(r)
    bin_path, idx_path = gp.cart_gscripts(a.cart)
    bin_path.parent.mkdir(parents=True, exist_ok=True)
    bin_path.write_bytes(data)
    with open(idx_path, 'w') as f:
        json.dump(index, f, indent=2, sort_keys=True)
    full = len(r['blob'])
    print(f"  {bin_path}: {len(data)} B ({len(data) // 8192} images) "
          f"vs {full} B canonical ({full // 8192} images)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
