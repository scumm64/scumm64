#!/usr/bin/env python3
"""MI2's SC_1 boot handshakes, as source (docs/plans/plan_mi2_hub_carts.md 7.1, 9).

patches.json global_script_appends carries them as MI64 bytecode token lists
(build_global_scripts.py _apply_appends); this file is where they are written
with labels.  After an edit here:

    python3 tools/games/mi2_handshakes.py --write     # rewrite the three entries
    python3 tools/games/mi2_handshakes.py --check     # patches.json matches (exit 1 if not)

Mailbox (game.json limits): Var[95] request, Var[96] result (255 = pending),
Var[97] the trip's destination.  Requests (saveload.s): $60|slot state-only
load, $C0|slot probe, $20|slot delete, $10/$11 boot menu (answers 0 after a
load, 9 for New game).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json
import os
import sys

REQ, RES, DEST = 95, 96, 97
def LDI(v): return [0x10, v & 0xFF, (v >> 8) & 0xFF]
def STG(v): return [0x15, v]
def LDG(v): return [0x0A, v]
def LDL(v): return [0x0B, v]
EQ, NE, LT, ADD = [0x20], [0x21], [0x22], [0x1B]
YIELD, STOP, CURSOR_OFF = [0x80], [0xA0], [0x68]
def JZ(l): return [0x03, ('L', l)]
def JNZ(l): return [0x04, ('L', l)]
def JMP(l): return [0x18, ('L', l)]
def DELAY(n): return [0x2E, n & 0xFF, n >> 8]
def START(n): return [0x2B, n]
def STOPSC(n): return [0x62, n]
def PRINT(k): return [0x50, {'msg': k}, 0xAE, 0x01]   # + WAIT_MESSAGE
LDROOM82 = [0x30, 82, 255, 255, 255, 255]

def request(code, wait_label):
    """res = 255; req = code; wait until res != 255."""
    return LDI(255) + STG(RES) + LDI(code) + STG(REQ) + \
        [('D', wait_label)] + YIELD + LDG(RES) + LDI(255) + EQ + JNZ(wait_label)

def asm(items):
    labels, size = {}, 0
    for it in items:
        if isinstance(it, tuple) and it[0] == 'D':
            labels[it[1]] = size
        elif isinstance(it, tuple) and it[0] == 'L':
            size += 2
        elif isinstance(it, dict) and ('after_anchor' in it):
            size += 2
        else:
            size += 1
    out = []
    for it in items:
        if isinstance(it, tuple) and it[0] == 'D':
            continue
        if isinstance(it, tuple) and it[0] == 'L':
            out.append({'jr': labels[it[1]]})
        else:
            out.append(it)
    return out

def D(l): return [('D', l)]

# The trip's arrival, shared by every island: delete the travel slot, back on
# the map, resume SC_97 with the destination.
def arrival(slot):
    return CURSOR_OFF + request(0x20 | slot, 'w_del') + LDROOM82 + \
        LDG(DEST) + STG(20) + LDI(0) + STG(21) + LDI(0) + STG(DEST) + \
        STOPSC(97) + START(97) + STOP

# After a boot-menu load: the saved room is pending; restart what SC_16(2)
# restarts after the map (inventory SC_9, hover/sentence loop SC_22).
RESUMED = START(9) + START(22) + STOP

def menu(code, new_game_label=None):
    body = D('menu') + request(code, 'w_menu')
    if new_game_label:
        body += LDG(RES) + LDI(9) + EQ + JNZ(new_game_label)   # SAVE_NEW_GAME
    body += LDG(RES) + JNZ('menu') + RESUMED                     # only ERR_BUSY
    return body

def island():
    """Phatt / Booty: slot 9 trip, else the load menu (no New game)."""
    return asm(
        D('try') + request(0x69, 'w_load') +
        LDG(RES) + JZ('arrived') +
        LDG(RES) + LDI(1) + EQ + JZ('menu') +            # 1 = no device: wait
        PRINT(0) + DELAY(150) + JMP('try') +
        menu(0x10) +
        D('arrived') + arrival(9))

def scabb():
    """Scabb: probe slot 0 (retry 'no device' ~4 s), trip -> resume; no drive
    -> new game; drive but no trip -> the load menu with New game."""
    return asm(
        D('probe') + request(0xC0, 'w_probe') +
        LDG(RES) + LDI(1) + EQ + JZ('found') +
        LDG(DEST) + LDI(4) + LT + JZ('new') +
        LDG(DEST) + LDI(1) + ADD + STG(DEST) + DELAY(60) + JMP('probe') +
        D('found') + LDG(RES) + JNZ('menu0') +
        request(0x60, 'w_load') + LDG(RES) + JNZ('new') +
        arrival(0) +
        D('menu0') + LDI(0) + STG(DEST) +
        menu(0x11, 'new') +
        D('new') + LDI(0) + STG(DEST) + LDL(0) + LDI(0) + NE + [0x18, {'after_anchor': 1}])

# The Part 2 -> Part 3 seam (docs/plans/plan_mi2_hub_carts.md 10.2): Var[97] says
# where a travel save is going.  The islands' map objects are 13..15 (SC_97's
# prologue compares them); FINALE is none of them, so Phatt or Booty booted
# with this save re-save it and ask for another cartridge, as for any trip
# that is not theirs.
FINALE = 99
SEAM_SLOT = 9

def not_carried_drops():
    """setOwnerOf(item, 0) on Scabb for every object_cart_plan.not_carried
    item, just before the travel save: the Finale gives those ids to its own
    objects, so a sign (515) still in the inventory would arrive as one of
    them.  The map pieces are listed too; Wally has already taken them, so
    their drop does nothing.  Ids are Scabb's (part1)."""
    data = os.path.join(ROOT, 'data', 'mi2-dos')
    plan = json.load(open(os.path.join(data, 'game.json')))['limits']['object_cart_plan']
    defs = json.load(open(os.path.join(data, 'object_defs.json')))
    by = {x.get('scumm_id', x['id']): x for x in defs}
    out = []
    for sid in plan.get('not_carried', ()):
        x = by[sid]
        rid = (x.get('id_by_cart') or {}).get('part1', x['id'])
        assert 0 < rid < 256, (sid, rid)
        out += [0x32, rid, 0]                       # SETOWN obj owner
    return out

def seam():
    """Scabb, SC_050's first bytes: the crate has left the swamp and Part III
    begins on the Finale cart.  Save to slot 9 (verify with a probe), say so,
    ask for the Finale cartridge, and wait there.  SC_050 takes no args and
    starts with loadRoom(67), so the Finale runs it whole from the start."""
    return asm(
        CURSOR_OFF + not_carried_drops() + LDI(FINALE) + STG(DEST) +
        D('save') + request(0x80 | SEAM_SLOT, 'w_save') +
        LDG(RES) + JZ('verify') +
        PRINT(0) + DELAY(150) + JMP('save') +
        D('verify') + request(0xC0 | SEAM_SLOT, 'w_probe') +
        LDG(RES) + JNZ('save') +
        [0x40] + PRINT(1) + PRINT(2) +                       # cutscene: no verbs
        D('halt') + DELAY(30) + JMP('halt'))

def cl24_clears():
    """Reset the class-24 bits island objects lent to Finale ones (plan 5.1:
    the store is indexed by object, 174 objects share 152 bits, and the
    Finale-only objects wrap onto bits of island objects the player never
    returns to).  Island scripts set and clear class 24 on those (the stick,
    the monocle, the shakey bucket...), and the store records every change, so
    each Finale object here would arrive with an island object's value.

    setState(obj, $FE/$FF) records class 24 set/clear (vm_fetch.s ->
    conv_untouch.s -> conv_class24.s); recording each Finale object's OWN
    starting value (DOBJ class data, bit 23; dobj.xml <id> is object + 1) is
    the same as forgetting the lent one.  The id is the Finale's (id_by_cart),
    else the object's own.  From object_defs.json and dobj.xml, so it follows
    the object plan."""
    import re
    data = os.path.join(ROOT, 'data', 'mi2-dos')
    defs = json.load(open(os.path.join(data, 'object_defs.json')))
    cls = {int(i) - 1: int(c, 16) for i, c in re.findall(
        r'<id>(\d+)</id>.*?<class-data>(0x[0-9a-fA-F]+)</class-data>',
        open(os.path.join(data, 'unpacked', 'dobj.xml')).read(), re.S)}
    def carts(x): return set(x.get('id_by_cart') or ['ALL'])
    def on_finale(x): return bool(carts(x) & {'finale', 'ALL'})
    by_bit = {}
    for x in defs:
        if 'cl24' in x:
            by_bit.setdefault(x['cl24'], []).append(x)
    out = []
    for xs in sorted(by_bit.values(), key=lambda v: v[0]['cl24']):
        if all(on_finale(y) for y in xs):
            continue
        for x in xs:
            if not on_finale(x):
                continue
            rid = (x.get('id_by_cart') or {}).get('finale', x['id'])
            scumm = x.get('scumm_id', x['id'])
            starts = (cls.get(scumm, 0) >> 23) & 1
            out += [0x07, rid & 0xFF, rid >> 8, 0xFE if starts else 0xFF]
    return out

def shared_state_resets():
    """Reset obj_state for every Finale object whose compact id an island-only
    object also uses.  The seam's state-only load copies the whole obj_state
    table from the island save, so such a Finale object arrived with that
    island object's {state, owner}: room 85's barrel (id 47) as already open
    (state 65), the two crackers (ids 125/126) in the inventory.
    Each gets its own DOBJ starting state and owner (dobj.xml <id> is object
    + 1, and its <owner>/<state> are swapped).  Carried items keep their own
    ids (object_cart_plan.carried_into), so they are never in this list."""
    import re
    data = os.path.join(ROOT, 'data', 'mi2-dos')
    defs = json.load(open(os.path.join(data, 'object_defs.json')))
    dobj = {int(i) - 1: (int(o), int(st)) for i, o, st in re.findall(
        r'<id>(\d+)</id>\s*<owner>(\d+)</owner>\s*<state>(\d+)</state>',
        open(os.path.join(data, 'unpacked', 'dobj.xml')).read())}
    islands = ('part1', 'phatt', 'booty')
    island_ids = set()
    for x in defs:
        bc = x.get('id_by_cart')
        if bc and 'finale' not in bc:
            island_ids |= {v for c, v in bc.items() if c in islands}
    out = []
    for x in defs:
        bc = x.get('id_by_cart') or {}
        fid = bc.get('finale')
        if fid is None or fid not in island_ids:
            continue
        st, ow = dobj.get(x.get('scumm_id', x['id']), (0, 15))
        assert 0 < fid < 256, (x, fid)
        out += [0x07, fid & 0xFF, fid >> 8, st & 0x0F,      # SETSTATE id state
                0x32, fid, ow]                              # SETOWN id owner
    return out

def finale():
    """Finale (docs/plans/plan_mi2_hub_carts.md 10.2): the seam's travel save in
    slot 9.  Loaded and bound here (Var[97] = FINALE): delete it, clear the
    class-24 bits island objects lent to Finale ones, then play SC_050 (the
    Part III card, the crate's arrival at LeChuck's).  A save meant for an
    island, 'no device' and the rest as on Phatt/Booty; the menu loads F5
    saves made on this cart.  A boot parameter (the developers' warp codes,
    tools/emulator/boot_warp.py: 997 Dinky beach, 993 room 87, ...) falls back into
    SC_1 like Scabb's new game, so Part 4 can be reached directly."""
    return asm(
        LDL(0) + LDI(0) + NE + JZ('try') +
        LDL(0) + LDI(0) + NE + [0x18, {'after_anchor': 1}] +
        D('try') + request(0x60 | SEAM_SLOT, 'w_load') +
        LDG(RES) + JZ('loaded') +
        LDG(RES) + LDI(1) + EQ + JZ('menu') +            # 1 = no device: wait
        PRINT(0) + DELAY(150) + JMP('try') +
        D('loaded') + LDG(DEST) + LDI(FINALE) + EQ + JZ('menu') +
        CURSOR_OFF + request(0x20 | SEAM_SLOT, 'w_del') +
        LDI(0) + STG(DEST) + cl24_clears() + shared_state_resets() +
        START(9) + START(22) + START(50) + STOP +
        menu(0x10))


ROOT = str(ROOT)
PATCHES = os.path.join(ROOT, 'data', 'mi2-dos', 'patches.json')
ENTRIES = {'Phatt cart: SC_1 handshake': island,
           'Booty cart: SC_1 handshake': island,
           'Scabb cart: SC_1 handshake': scabb,
           'Finale cart: SC_1 handshake': finale,
           'Scabb cart: SC_050 Part III seam': seam}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ('--write', '--check'):
        sys.exit(__doc__)
    lines = open(PATCHES).read().split('\n')
    stale = []
    for desc, fn in ENTRIES.items():
        hits = [i for i, l in enumerate(lines) if f'"desc": "{desc}"' in l]
        assert len(hits) == 1, desc
        i = hits[0]
        comma = lines[i].rstrip().endswith(',')
        e = json.loads(lines[i].strip().rstrip(','))
        code = fn()
        if e['code'] != code:
            stale.append(desc)
            e['code'] = code
            lines[i] = '    ' + json.dumps(e, ensure_ascii=False) + (',' if comma else '')
    if sys.argv[1] == '--check':
        for d in stale:
            print(f'stale: {d}')
        sys.exit(1 if stale else 0)
    open(PATCHES, 'w').write('\n'.join(lines))
    print(f'rewrote {len(stale)} entr{"y" if len(stale) == 1 else "ies"}')


if __name__ == '__main__':
    main()
