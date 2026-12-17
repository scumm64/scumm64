#!/usr/bin/env python3
"""Whole-game placement of a game's SCUMM globals and bit variables.

A game with more globals than the 256-entry table holds (MI2: 323) needs one
map that is right for every cart at once: carts swap at will, and every value
has to survive the swap in the same place.  This tool computes that map from
the original bytecode and writes data/<game>/global_map.json, which overrides
the matching patches.json sections (game_config) and game.json global_space
keys (GamePaths.global_space).  The file is committed: a slot that moved
silently would invalidate savegames, so regenerate on purpose and look at the
diff.  Design and numbers: docs/plans/plan_mi2_hub_carts.md section 5.6.

    SCUMM64_GAME=mi2-dos python3 tools/convert/gen_global_map.py          # write
    SCUMM64_GAME=mi2-dos python3 tools/convert/gen_global_map.py --check  # up to date?

Inputs are patches.json "global_map" (hand-audited facts a scan cannot see) and
the game's scripts.  What it does:

- Bits: every used bit (literal, or inside a declared indexed run) keeps its
  order and the unused ones are squeezed out, so indexed runs stay contiguous.
  With "bits_identity" (v3 games whose scripts read a bit word as a number:
  Zak) bits stay where ScummVM's v3 puts them, Bit[n] = bit n&15 of
  Var[n>>4]: the words holding used bits are the window, the rest of its
  span are holes, and class_bits are the hand-placed game.json slots.
  A bit array's extent must be declared: the holes this replaced were lent to
  variables because a scan of literal bits cannot see Bit[407+n].
- Arrays: declared blocks leave the table for RAM the VM can read, first fit
  over patches.json "ram_regions", and literal accesses to their members follow
  (util.lower_array_literals).  The last region is MAIN's; gen_game_limits
  reserves what is used of it.
- Scalars: a global < 256 keeps its number unless a role or the bit window
  needs the slot; the rest get free slots in id order.  Never-written globals
  share one slot that stays 0, never-read ones share a sink.
- Overflow: if the table is still short by more than the "spare_slots" margin,
  the least-referenced scalars that only room code touches move to RAM as
  one-word arrays.  Bigger per access, but the table stops being a hard limit;
  the RAM regions are.

The tool refuses a map that does not fit, or a variable that reaches a text
escape from inside an array (text escapes name a table slot).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402
import scumm_reader  # noqa: E402
from scumm_reader import _survey_disasm, dmp_bytes, oc_handlers, reachable  # noqa: E402

TABLE_SLOTS = 256
BIT_WORD = 16
READ_MODIFY = {'add', 'subtract', 'multiply', 'divide'}
TEXT_OPS = {'print', 'print_ego', 'verb_ops', 'set_object_name', 'string_ops'}
# Scripts' text escapes: FF 04 int, 05 verb name, 06 object name, then a var id.
VAR_ESCAPE = re.compile(rb'\xff[\x04-\x06](.)(.)', re.S)
MAX_VAR = 1024          # past this, an operand is reader noise, not a global


def corpus(unpacked, cfg):
    """(tag, insts, bytes) of every live script: reachable code, minus the
    scripts and offset ranges the config declares dead."""
    dead = set(cfg.get('dead_scripts', []))
    skip = {int(k): v for k, v in cfg.get('dead_ranges', {}).items()}
    out = []
    for sc in sorted(unpacked.glob('DISK*/LE/LF_*/SC_*.dmp')):
        num = int(sc.stem.split('_')[1])
        if num in dead:
            continue
        data = dmp_bytes(sc)[6:]
        insts = _survey_disasm(data)
        if num in skip:
            lo, hi = skip[num]
            insts = [i for i in insts if not lo <= i['offset'] < hi]
        else:
            insts = reachable(insts)
        out.append((f'SC_{num}', insts, data))
    for f in sorted(unpacked.glob('DISK*/LE/LF_*/RO/scripts/*.dmp')):
        data = dmp_bytes(f)
        data = data[6 if data[4:6] in (b'EN', b'EX') else 7:]
        room = int(f.parts[-4].split('_')[1])
        out.append((f'R{room}.{f.stem}', reachable(_survey_disasm(data)), data))
    for oc in sorted(unpacked.glob('DISK*/LE/LF_*/RO/objects/*/OC.dmp')):
        room = int(oc.parts[-5].split('_')[1])
        for off, body in oc_handlers(dmp_bytes(oc)):
            out.append((f'OC{room}.{oc.parent.name}@{off:x}',
                        reachable(_survey_disasm(body)), body))
    return out


def scan(scripts, print_actor_not_escape=False):
    """Reads, writes, indexed bases, literal bits and text-escape vars."""
    reads, writes, bits, escapes = {}, {}, set(), {}
    var_bases, bit_bases = {}, {}
    refs = {}

    def touch(table, g, tag):
        if 0 <= g < MAX_VAR:
            table.setdefault(g, set()).add(tag)
            refs[g] = refs.get(g, 0) + 1

    def walk(o, tag):
        if isinstance(o, dict):
            t, i = o.get('type'), o.get('id')
            if t == 'global' and isinstance(i, int):
                touch(reads, i, tag)
            elif t == 'bit' and isinstance(i, int):
                bits.add(i)
            elif t == 'indexed' and isinstance(o.get('base'), int):
                b = o['base']
                if b >= 0x8000:
                    bit_bases.setdefault(b - 0x8000, set()).add(tag)
                elif b < 0x4000:
                    var_bases.setdefault(b, set()).add(tag)
            for v in o.values():
                walk(v, tag)
        elif isinstance(o, list):
            for v in o:
                walk(v, tag)

    for tag, insts, data in scripts:
        for ins in insts:
            for key, val in ins.items():
                if (key == 'result' and isinstance(val, dict)
                        and val.get('type') == 'global'):
                    touch(writes, val['id'], tag)
                    if ins['type'] in READ_MODIFY:
                        touch(reads, val['id'], tag)
                elif (key == 'var' and ins['type'] in ('increment', 'decrement')
                      and isinstance(val, dict) and val.get('type') == 'global'):
                    touch(writes, val['id'], tag)
                    touch(reads, val['id'], tag)
                else:
                    walk(val, tag)
            res = ins.get('result')
            if (ins['type'] == 'set_var_range' and isinstance(res, dict)
                    and res.get('type') == 'global'):
                for g in range(res['id'], res['id'] + ins['count']):
                    touch(writes, g, tag)
            if ins['type'] in TEXT_OPS:
                raw = data[ins['offset']:ins['offset'] + ins['length']]
                if (print_actor_not_escape and ins['type'] == 'print'
                        and not raw[0] & 0x80):
                    # The literal actor byte is no text: print(255, [Center(),
                    # Pos(Local...)]) is 14 FF 04 C0 00, which the escape
                    # pattern reads as getInt(Var[192]) (Indy4 room 71 LS_206).
                    # Opt-in (global_map.print_actor_not_escape): MI2's and
                    # Zak's committed maps were computed with these false
                    # escapes, and a moved slot would invalidate their saves.
                    raw = raw[2:]
                for m in VAR_ESCAPE.finditer(raw):
                    g = m.group(1)[0] | m.group(2)[0] << 8
                    if g < MAX_VAR:
                        touch(reads, g, tag)
                        touch(escapes, g, tag)
    return reads, writes, bits, escapes, var_bases, bit_bases, refs


def compute(gp, cfg):
    gs = gp.manifest(raw=True)['global_space']
    scripts = corpus(gp.unpacked, cfg)
    reads, writes, bits, escapes, var_bases, bit_bases, refs = scan(
        scripts, bool(cfg.get('print_actor_not_escape')))
    problems = []

    # ---- bits: squeeze the unused ones out, keep the order ----
    used_bits = set(bits)
    declared = {int(k): v for k, v in cfg['bit_arrays'].items()}
    for base in sorted(bit_bases):
        if base not in declared:
            problems.append(f"Bit[{base}+i] has no declared extent "
                            f"({sorted(bit_bases[base])[:3]})")
    for base, n in declared.items():
        used_bits.update(range(base, base + n))
    # bits_identity (v3 games whose scripts alias bits and words: Zak's SC_167
    # sets Var[175] bit by bit, then copies the whole word): Bit[n] stays bit
    # n&15 of Var[n>>4], ScummVM's v3 layout (bit_vars.base 0).  The words
    # that hold used bits are the window; the others in its span are holes.
    bits_identity = bool(cfg.get('bits_identity'))
    if bits_identity:
        if gs['bit_vars']['base'] != 0:
            problems.append('bits_identity needs global_space.bit_vars.base 0')
        bit_remap = {}
        bit_word_set = {b // BIT_WORD for b in used_bits}
        bit_words = len(bit_word_set)
    else:
        bit_remap = {b: i for i, b in enumerate(sorted(used_bits))}
        bit_words = -(-len(bit_remap) // BIT_WORD)

    # ---- arrays: each block contiguous, first-fit into the RAM regions ----
    regions = [{'addr': int(r['addr'], 16), 'bytes': r['bytes'], 'used': 0}
               for r in cfg['ram_regions']]

    def place(words):
        for r in regions:
            if r['used'] + words * 2 <= r['bytes']:
                at = r['addr'] + r['used']
                r['used'] += words * 2
                return at
        problems.append(f'RAM regions full: no room for {words} words')
        return regions[-1]['addr']

    array_map, members = {}, {}
    for block in sorted(cfg['ram_arrays'], key=lambda b: (-b['words'], b['start'])):
        start, n = block['start'], block['words']
        addr = place(n)
        for g in range(start, start + n):
            if g in members:
                problems.append(f"Var[{g}] in two ram_arrays")
            members[g] = start
            if g in escapes:
                problems.append(f"Var[{g}] is in a RAM array but reaches a "
                                f"text escape ({sorted(escapes[g])[:3]})")
        for base in sorted({start, *block.get('bases', [])}):
            if not start <= base < start + n:
                problems.append(f"base {base} outside its block {start}+{n}")
            array_map[base] = addr + (base - start) * 2

    table_arrays = {int(k): v for k, v in cfg['table_arrays'].items()}
    in_table_array = set()
    for base, n in table_arrays.items():
        in_table_array.update(range(base, base + n))
    for base in sorted(var_bases):
        if base not in array_map and base not in in_table_array:
            if base not in cfg.get('unmapped_bases', []):
                problems.append(f"Var[{base}+i] is in no array "
                                f"({sorted(var_bases[base])[:3]})")

    # ---- roles: every slot the engine or converter owns ----
    if bits_identity:
        window = range(min(bit_word_set), max(bit_word_set) + 1)
        window_lo = window.start
        holes = sorted(set(window) - bit_word_set)
        class_bits = list(gs['class_bits'])     # hand-placed in game.json
        roles = set(bit_word_set) | set(class_bits)
    else:
        window_lo = gs['bit_vars']['base']
        window = range(window_lo, window_lo + bit_words)
        holes = []
        class_bits = [window.stop + i for i in range(len(gs['class_bits']))]
        roles = set(window) | set(class_bits)
    roles |= set(gs['conv_scratch']) | set(range(*gs['arg_staging']))
    roles |= set(gs.get('arg_overflow', []))
    roles |= set(gs.get('int_scratch', []))
    for r in ('script_args_flag', 'dialogue_slot', 'print_capture',
              'cursor_state', 'userput', 'verb_mailbox', 'talk_actor',
              'sound_result', 'string_choice'):
        if gs.get(r) is not None:
            roles.add(gs[r])
    roles |= set(gs['mouse_mirror'])
    roles |= set(cfg.get('reserved_slots', []))
    # A pin's target slot is the pinned global's, exclusively: a game global
    # that natively sits there must move (Zak pins Var[22] onto 161).
    roles |= {v for k, v in cfg.get('pinned', {}).items() if int(k) != v}

    # ---- scalars ----
    pinned = {int(k): v for k, v in cfg.get('pinned', {}).items()}
    sinks = set(cfg.get('sink_vars', []))
    zeros = set(cfg.get('zero_vars', []))
    dropped = set(cfg.get('dropped_vars', []))
    engine_lo = cfg['engine_var_limit']
    all_vars = set(reads) | set(writes)
    # Roles that ARE the game's own variable (VAR_CURSORSTATE, the clicked-verb
    # variable): game.json accepted_overlaps.
    overlaps = {s for k, v in gs.get('accepted_overlaps', {}).items()
                if not k.startswith('_') for s in v}
    remap = {}
    identity, need_slot, zero_vars, sink_vars = [], [], [], []
    for g in sorted(all_vars):
        if g in members or g in dropped:
            continue
        if g in pinned:
            remap[g] = pinned[g]
        elif g in sinks:
            sink_vars.append(g)
        elif g in zeros:
            zero_vars.append(g)
        elif (g in in_table_array or g < engine_lo or g in overlaps
              or (bits_identity and g in bit_word_set)):
            identity.append(g)
        elif g not in writes:
            zero_vars.append(g)
        elif g not in reads:
            sink_vars.append(g)
        elif g < TABLE_SLOTS and g not in roles:
            identity.append(g)
        else:
            need_slot.append(g)
    # A pin applies even to an id the game never uses: port code written as
    # SCUMM source (a patches.json scumm_hex replacement) names an engine
    # slot through it (Zak's cart seams: Var[400..402] -> the save mailbox).
    for g, v in pinned.items():
        remap.setdefault(g, v)
    taken = roles | set(identity) | in_table_array | set(pinned.values())
    for g in identity:
        if bits_identity and g in bit_word_set:
            continue        # a bit word is the game's own data (aliasing)
        if g in roles and g not in overlaps:
            problems.append(f"Var[{g}] stays in place but a role owns it")
    # Below first_free_slot: engine vars a script scan can't see, except the
    # ones audited as untouched (low_free_slots).
    low = cfg.get('first_free_slot', 0)
    free = [s for s in [*cfg.get('low_free_slots', []),
                        *range(low, TABLE_SLOTS)] if s not in taken]
    wanted = len(need_slot) + bool(zero_vars) + bool(sink_vars)
    # ---- overflow: rarely-used room scalars leave for the RAM block ----
    overflow = []
    short = wanted + cfg.get('spare_slots', 0) - len(free)
    if short > 0:
        def room_only(g):
            return all(t[0] in 'RO' for t in
                       reads.get(g, set()) | writes.get(g, set()))
        # "overflow_any": global-script scalars may overflow too (Zak: the
        # table is short by more than its room-only scalars); costs bytes in
        # the global-script banks, so the room-only rule stays the default.
        any_ok = bool(cfg.get('overflow_any'))
        # "keep_in_table": globals the scripts use as an opcode operand the
        # converter can only read from a table slot (actor ids, sound ids:
        # Zak's Var[277], 301, 302, 305); never overflow candidates.
        keep = set(cfg.get('keep_in_table', ()))
        pool = sorted((g for g in need_slot
                       if (any_ok or room_only(g)) and g not in escapes
                       and g not in keep),
                      key=lambda g: (refs.get(g, 0), g))
        overflow = sorted(pool[:short])
        for g in overflow:
            members[g] = g
            array_map[g] = place(1)
        need_slot = [g for g in need_slot if g not in set(overflow)]
        wanted -= len(overflow)
        # Still short with overflow_any: rarely used globals that keep their
        # own slot (not an engine var, array member, bit word, text escape or
        # pin) leave for RAM too, and their slots take the escapes.
        short = wanted + cfg.get('spare_slots', 0) - len(free)
        if any_ok and short > 0:
            bit_words_now = bit_word_set if bits_identity else set()
            cands = sorted((g for g in identity
                            if g >= engine_lo and g not in in_table_array
                            and g not in bit_words_now and g not in escapes
                            and g not in overlaps and g not in pinned
                            and g not in keep),
                           key=lambda g: (refs.get(g, 0), g))[:short]
            for g in cands:
                identity.remove(g)
                members[g] = g
                array_map[g] = place(1)
                free.append(g)
            overflow = sorted(overflow + cands)
    if wanted > len(free):
        problems.append(f"does not fit: {wanted} scalars for {len(free)} "
                        f"free slots")
    else:
        slots = iter(free)
        for g in need_slot:
            remap[g] = next(slots)
        if zero_vars:
            zero = next(slots)
            remap.update({g: zero for g in zero_vars})
        if sink_vars:
            sink = next(slots)
            remap.update({g: sink for g in sink_vars})
    # A remap entry is only needed when the slot differs from the id.
    remap = {g: s for g, s in remap.items() if g != s}
    spare = len(free) - wanted

    report = {
        'table_slots': TABLE_SLOTS,
        'roles': len(roles), 'bit_words': bit_words,
        'identity': len(identity), 'moved': len(need_slot),
        'zero_vars': len(zero_vars), 'sink_vars': len(sink_vars),
        'dropped_vars': len(dropped & all_vars),
        'array_members': len(members), 'overflow_scalars': len(overflow),
        'array_bytes': sum(r['used'] for r in regions),
        'table_array_words': len(in_table_array), 'spare_slots': spare,
    }
    data = {
        '_comment': 'GENERATED by tools/convert/gen_global_map.py; do not hand-edit. '
                    'Slots are saved state: regenerate on purpose.',
        'report': report,
        'global_remap': {str(k): v for k, v in sorted(remap.items())},
        'indexed_array_map': {str(k): f'0x{v:04X}'
                              for k, v in sorted(array_map.items())},
        'array_members': {str(k): v for k, v in sorted(members.items())},
        'ram_regions': [{'addr': f"0x{r['addr']:04X}", 'bytes': r['used']}
                        for r in regions if r['used']],
        'bit_remap': {str(k): v for k, v in sorted(bit_remap.items())},
        'bit_vars': ({'base': 0, 'window': [window.start, window.stop],
                      'holes': holes} if bits_identity else
                     {'base': window_lo, 'window': [window.start, window.stop]}),
        'class_bits': class_bits,
        'class_alloc_game_max_bit': (max(used_bits) if bits_identity
                                     else len(bit_remap) - 1),
    }
    return data, problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--check', action='store_true',
                    help='fail if global_map.json differs from a fresh run')
    args = ap.parse_args()
    gp = GamePaths()
    cfg = json.loads(gp.patches.read_text()).get('global_map')
    if not cfg:
        sys.exit(f'gen_global_map: {gp.game} declares no patches.json '
                 '"global_map" section')
    data, problems = compute(gp, cfg)
    for p in problems:
        print(f'  PROBLEM: {p}', file=sys.stderr)
    print('  ' + ', '.join(f'{k} {v}' for k, v in data['report'].items()))
    if problems:
        sys.exit(f'gen_global_map: {len(problems)} problem(s)')
    path = gp.base / 'global_map.json'
    text = json.dumps(data, indent=1) + '\n'
    if args.check:
        if not path.exists() or path.read_text() != text:
            sys.exit(f'gen_global_map: {path} is stale')
        print(f'  {path} is up to date')
        return
    path.write_text(text)
    print(f'  wrote {path}')


if __name__ == '__main__':
    main()
