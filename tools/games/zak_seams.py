#!/usr/bin/env python3
"""Zak FM-Towns cart seams, as source (docs/plans/plan_zak_fmtowns_v3.md "Cart seams").

The rule: MI2-style per-script seams that keep the
game's vignettes -- the seam is placed where a crossing has nothing left to
play, or where what it plays has already played.

Written in ORIGINAL SCUMM v3 bytes (patches.json `scumm_hex` replacements and
same-length `source_patches`), so the converter treats them like the game's
own code.  The save mailbox is plain globals (game.json limits):

    Var[400] request (slot 80)   $80|slot save, $60|slot state-only load,
                       $C0|slot probe, $20|slot delete (limits.save_delete)
    Var[402] result  (slot 87)   255 pending, 0 ok, 1 no drive, 2 no file, ...
    Var[401] (slot 84) the travel save's destination cart (CART_IDS)

Pieces:
  * SC_030 (dead in the game: never started) becomes the seam, one variant
    per cart: startScript(30, [obj, room]) does loadRoomWithEgo(obj, room)
    when this cart carries the room; otherwise it saves the trip to slot 9
    (Var[314]/[315] = obj/room, Var[84] = the destination cart), verifies
    it, and asks for the other cartridge.
  * Call sites: same-length source patches, loadRoomWithEgo(Var[314],
    Var[315],-1,-1) -> startScript(30,[Var[314],Var[315]]) (9 bytes each).
  * SC_002 boots: `sanfran` keeps the intro and probes for a returning
    trip after the setup block; `world`/`mars` run the setup + SC_007's
    quiet path (verbs, actors, kids), then load the trip and replay the
    door exit.

    python3 tools/games/zak_seams.py --write    # rewrite the entries in patches.json/game.json
    python3 tools/games/zak_seams.py --check    # exit 1 if they differ
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402

GAME = 'zak-towns'
# SCUMM ids pinned onto the engine slots (patches.json global_map.pinned):
# Var[400] -> slot 80 (request), Var[401] -> 84 (destination), Var[402] -> 87 (result)
REQ, RES, DEST = 400, 402, 401
SLOT = 9
SEAM = 30
VAR_RESULT = 0
CART_IDS = {'sanfran': 1, 'world': 2, 'mars': 3}
CART_NAMES = {'sanfran': 'San Francisco', 'world': 'World', 'mars': 'Mars'}
# Boot-blob flags (Makefile --blob global_scripts_<x>boot -> "<x>_boot").
BOOT_FLAG = {'world': 'world_boot', 'mars': 'mars_boot'}
OTHER_BOOTS = ['viewer_boot', 'world_boot', 'mars_boot']

# The seam sites.  Each loads `room` with ego at a door; `dests` are the room
# ids the variables can hold there (rooms 8/9 EN: the airport aliases' exits).
DOOR_SITES = [
    {'file': 'LF_008/RO/objects/0191_door/OC.dmp', 'vars': (314, 315),
     'dests': [133, 168, 12, 3],
     'desc': 'airport door, host 8 (London 141 -> 133, Mexico 142 -> 168, '
             'Seattle 144 -> 12, San Francisco 145 -> 3)'},
    {'file': 'LF_009/RO/objects/0218_outside/OC.dmp', 'vars': (314, 315),
     'dests': [20, 170, 17, 175],
     'desc': 'airport exit, host 9 (Cairo 146 -> 20, Kinshasa 147 -> 170, '
             'Katmandu 148 -> 17, Lima 149 -> 175)'},
    # Guards: exits whose target is a variable naming a room
    # only some carts carry.  They stay in their region when the kid arrived
    # on the region's cart (the switch and teleport seams make sure of it);
    # if anything else lands a kid on the wrong cart, they make a trip
    # instead of a refused load.  A door ends its handler: nothing is lost.
    {'file': 'LF_014/RO/objects/0297_door/OC.dmp', 'vars': (56, 57),
     'dests': [13, 166, 197],
     'desc': "room 14's door (Seattle 129 -> 13, Mexico 130 -> 166, Mars 192 -> 197)"},
    {'file': 'LF_021/RO/objects/0396_*/OC.dmp', 'vars': (56, 57),
     'dests': [20, 184],
     'desc': "room 21's desert (Egypt 135 -> Cairo 20, Mars 183 -> 184)"},
    {'file': 'LF_023/RO/objects/0403_*/OC.dmp', 'vars': (314, 315),
     'dests': [135, 139, 140, 183, 207, 210, 211, 216],
     'desc': "room 23's doorway 403 (the pyramid hosts, Egypt and Mars sides)"},
    {'file': 'LF_023/RO/objects/0408_*/OC.dmp', 'vars': (324, 325),
     'dests': [152, 155, 186, 219, 220],
     'desc': "room 23's doorway 408 (the pyramid hosts, Egypt and Mars sides)"},
]
DOOR_DESTS = sorted({r for s in DOOR_SITES for r in s['dests']})


def lrwe_vars_bytes(a, b):
    return bytes([0xE4, a & 0xFF, a >> 8, b & 0xFF, b >> 8, 0xFF, 0xFF, 0xFF, 0xFF])


def start_seam_bytes(a, b):
    return bytes([0x0A, 30, 0x81, a & 0xFF, a >> 8, 0x81, b & 0xFF, b >> 8, 0xFF])

SC2_SETUP = (0x011, 0x122)      # SC_002's var tables + PseudoRoom ops (viewer stub)
SC2_SKIP = (0x4D0, 0x4DF)       # the skip path's ActorOps(1,...) + setVarRange(Var[219])


# --------------------------------------------------------------------------
# A tiny SCUMM v3 assembler (ScummVM script_v5.cpp encodings; v3 shares them)
# --------------------------------------------------------------------------
def w(v):
    return [v & 0xFF, (v >> 8) & 0xFF]


def L(n):
    return 0x4000 | n           # Local[n] as a var word


class Asm:
    def __init__(self):
        self.items = []

    def raw(self, b):
        self.items += list(b)
        return self

    def label(self, name):
        self.items.append(('D', name))
        return self

    def _jump(self, op_bytes, label):
        self.items += op_bytes
        self.items.append(('J', label))

    def set(self, var, val):                       # Var = literal
        self.items += [0x1A] + w(var) + w(val)

    def setv(self, var, src):                      # Var = Var
        self.items += [0x9A] + w(var) + w(src)

    def jne(self, var, val, label):                # if (var != val) goto
        self._jump([0x48] + w(var) + w(val), label)

    def jeq(self, var, val, label):                # if (var == val) goto
        self._jump([0x08] + w(var) + w(val), label)

    def goto(self, label):
        self._jump([0x18], label)

    def brk(self):
        self.items.append(0x80)

    def delay(self, n):
        self.items += [0x2E, n & 0xFF, (n >> 8) & 0xFF, (n >> 16) & 0xFF]

    def start(self, script, args=()):
        b = [0x0A, script]
        for kind, v in args:
            b += ([0x01] if kind == 'lit' else [0x81]) + w(v)
        self.items += b + [0xFF]

    def script_running(self, script):              # VAR_RESULT = isScriptRunning
        self.items += [0x68] + w(VAR_RESULT) + [script]

    def lrwe_vars(self, objvar, roomvar):          # loadRoomWithEgo(var, var, -1, -1)
        self.items += [0xE4] + w(objvar) + w(roomvar) + [0xFF] * 4

    def print_sys(self, text):                     # print(255,[Text(..)]); WaitForMessage
        self.items += [0x14, 0xFF, 0x0F] + list(text.encode('ascii')) + [0x00]
        self.items += [0xAE, 0x02]

    def cursor(self, sub):                         # cursorCommand: 2 off, 4 userput off
        self.items += [0x2C, sub]

    def stop(self):
        self.items.append(0xA0)

    def request(self, code, wait):
        """res = 255; req = code; wait until res != 255."""
        self.set(RES, 255)
        self.set(REQ, code)
        self.label(wait)
        self.brk()
        self.jeq(RES, 255, wait)

    def halt(self, name):
        self.label(name)
        self.brk()
        self.goto(name)

    def prompt_forever(self, name, text):
        """Keep `text` on screen until the power goes off: a printed line
        clears after its normal reading time, so print it again."""
        self.label(name)
        self.print_sys(text)
        self.goto(name)

    def bytes(self):
        pos, labels = 0, {}
        for it in self.items:
            if isinstance(it, tuple) and it[0] == 'D':
                labels[it[1]] = pos
            elif isinstance(it, tuple):
                pos += 2
            else:
                pos += 1
        out, pos = [], 0
        for it in self.items:
            if isinstance(it, tuple) and it[0] == 'D':
                continue
            if isinstance(it, tuple):
                rel = labels[it[1]] - (pos + 2)
                out += w(rel & 0xFFFF)
                pos += 2
            else:
                out.append(it)
                pos += 1
        return bytes(out)


# --------------------------------------------------------------------------
def cart_rooms(gp):
    plan = gp.manifest()['limits']['object_cart_plan']['carts']
    pseudo = json.loads((gp.base / 'pseudorooms.json').read_text())
    host = {al: int(h) for h, als in pseudo.items() if not h.startswith('_')
            for al in als}
    return {c: set(v) for c, v in plan.items()}, (lambda r: host.get(r, r))


def home_cart(room, carts, resolve):
    """The cart a destination belongs to: the one that carries it (the first
    in CART_IDS order when several do)."""
    h = resolve(room)
    for c in CART_IDS:
        if h in carts[c]:
            return c
    raise SystemExit(f'room {room} (host {h}) is on no cart')


SAVE_MSGS = ['Please put a formatted save disk in drive 8.',
             'Your game has been saved.']


def seam_script(cart, carts, resolve):
    """SC_030 for one cart.  Two modes:
      startScript(30, [obj, room])          a door: loadRoomWithEgo(obj, room)
                                            here, or a trip when the room is
                                            on another cart;
      startScript(30, [0, script, cart])    a script tail (the parachute):
                                            always a trip; the destination
                                            cart's handshake starts
                                            `script` with [1] to resume it.
    The trip record: Var[314] = obj (0 = script mode), Var[315] = room or
    script, DEST = the cart."""
    a = Asm()
    # Teleport mode (one arg, Local[1] = 0): SC_165's arrival load.
    a.jne(L(1), 0, 'two_args')
    for dest, rs in sorted(teleport_off(cart, carts, resolve).items()):
        for r in rs:
            a.jeq(L(0), r, f'tp_{dest}')
    a.lrwe_vars(134, 247)                          # here: SC_165's own line
    a.stop()
    for dest in sorted(teleport_off(cart, carts, resolve)):
        a.label(f'tp_{dest}')
        a.raw([0x62, TELEPORT])                    # stopScript(165): the departure played
        # SC_165's cutscene([1]) (0x0192) outlives the stopped script; the
        # trip save ($90|slot, limits.trip_save_in_cutscene) is allowed in it.
        a.set(L(0), 0)
        a.set(L(1), TELEPORT)
        a.set(L(2), CART_IDS[dest])
        a.goto('script')
    a.label('two_args')
    a.jeq(L(0), 0, 'script')
    off = {}
    for r in DOOR_DESTS:
        if resolve(r) not in carts[cart]:
            off.setdefault(home_cart(r, carts, resolve), []).append(r)
    for dest, rooms in sorted(off.items()):
        for r in rooms:
            a.jeq(L(1), r, f'to_{dest}')
    a.lrwe_vars(L(0), L(1))                        # on this cart: the original line
    a.stop()
    for dest in sorted(off):
        a.label(f'to_{dest}')
        a.set(DEST, CART_IDS[dest])
        a.goto('trip')
    a.label('script')
    a.setv(DEST, L(2))
    a.label('trip')
    a.setv(314, L(0))
    a.setv(315, L(1))
    a.cursor(2)
    a.cursor(4)
    a.label('save')
    a.request(0x90 | SLOT, 'w_save')               # a TRIP save: allowed in a cutscene
    a.jeq(RES, 7, 'busy')                          #   (limits.trip_save_in_cutscene)
    a.jne(RES, 0, 'disk')
    a.request(0xC0 | SLOT, 'w_probe')              # verify the write
    a.jeq(RES, 0, 'saved')
    a.label('disk')
    a.print_sys(SAVE_MSGS[0])
    a.delay(150)
    a.goto('save')
    a.label('busy')
    a.delay(10)
    a.goto('save')
    a.label('saved')
    a.print_sys(SAVE_MSGS[1])
    for dest in CART_IDS:
        if dest == cart:
            continue
        a.jne(DEST, CART_IDS[dest], f'np_{dest}')
        a.prompt_forever(f'ask_{dest}',
                         f'Insert the {CART_NAMES[dest]} cartridge, then '
                         f'switch your C64 off and on.')
        a.label(f'np_{dest}')
    a.halt('wait')
    return a.bytes()


def quiet_setup(a, skip, tag='w7'):
    """What a new game sets up before play, without the intro: the skip
    path's ActorOps + setVarRange, then SC_007's quiet path (Local[0] != 0:
    verbs, costumes, names, the kids; no opening speech).  Run BEFORE the
    state-only load, which then overwrites its new-game state."""
    a.raw(skip)
    a.start(7, [('lit', 1)])
    a.label(tag)
    a.brk()
    a.script_running(7)
    a.jne(VAR_RESULT, 0, tag)


def handshake(cart, a, none_label, prepare=None):
    """Probe slot 9; a trip for this cart: state-only load, delete, replay
    the door exit.  A trip for another cart: ask for it.  No trip, or no
    drive after a few tries: goto none_label.  `prepare(a)` runs once a trip
    file is found, before the load (sanfran: its setup is otherwise the
    intro's)."""
    a.set(L(6), 0)
    a.label('probe')
    a.request(0xC0 | SLOT, 'w_probe')
    a.jne(RES, 1, 'found')                         # 1 = no device (drive waking)
    a.jeq(L(6), 4, none_label)
    a.raw([0x46] + w(L(6)))                        # Local[6]++ (SC_002 has Local[0..6])
    a.delay(60)
    a.goto('probe')
    a.label('found')
    a.jne(RES, 0, none_label)                      # no file / not a save
    if prepare:
        prepare(a)
    a.request(0x60 | SLOT, 'w_load')
    a.jne(RES, 0, none_label)
    a.jne(DEST, CART_IDS[cart], 'elsewhere')
    a.request(0x20 | SLOT, 'w_del')                # the trip is used up
    a.set(DEST, 0)
    a.jne(314, 0, 'door')
    a.raw([0x8A] + w(315) + [0x01] + w(1) + [0xFF])   # startScript(Var[315],[1]): resume a tail
    a.stop()
    a.label('door')
    a.lrwe_vars(314, 315)
    a.start(18)
    a.start(19)
    a.stop()
    a.label('elsewhere')                           # a trip for another cart
    a.cursor(2)
    a.cursor(4)
    for other in CART_IDS:
        if other == cart:
            continue
        a.jne(DEST, CART_IDS[other], f'he_{other}')
        a.prompt_forever(f'go_{other}',
                         f'This trip continues on the {CART_NAMES[other]} '
                         f'cartridge. Insert it, then switch your C64 off and on.')
        a.label(f'he_{other}')
    a.halt('stay')


def boot_menu(a, code, new_game_label=None):
    """The engine's load menu in boot mode (MI2 section 9; game.json
    limits.boot_menu): $10 = Load only, $11 = with New game (answers 9).
    A load is a full one (state + the saved room); restart the sentence
    scripts, as the trip arrival does.  Anything else: the menu again."""
    a.label('menu')
    a.request(code, 'w_menu')
    if new_game_label:
        a.jeq(RES, 9, new_game_label)
    a.jne(RES, 0, 'menu')
    a.start(18)
    a.start(19)
    a.stop()


def sc2_variants(gp):
    src = next(gp.unpacked.glob('DISK*/LE/LF_*/SC_002.dmp')).read_bytes()[6:]
    setup = src[SC2_SETUP[0]:SC2_SETUP[1]]
    skip = src[SC2_SKIP[0]:SC2_SKIP[1]]
    out = []
    # sanfran: the original SC_002 with the probe after its setup block.
    # SC_002 opens cutscene([1]) at its first byte, and the save mailbox
    # refuses every request inside a cutscene (ERR_BUSY): end it around the
    # probe, and reopen it with SC_002's own bytes on the way into the intro.
    assert src[:5] == bytes.fromhex('40010100ff'), 'SC_002 no longer opens cutscene([1])'
    a = Asm()
    a.raw([0xC0])                                  # endCutscene
    handshake('sanfran', a, 'no_trip', prepare=lambda a: quiet_setup(a, skip))
    # No trip: the load menu with New game.  Its load is a full one, so the
    # new-game setup (SC_007's quiet path: verbs, actors) runs first and the
    # load then overwrites its state.  New game: undo the one thing the quiet
    # path does that the intro's own SC_007 does not (the window shade, 90),
    # then the intro.
    a.label('no_trip')
    quiet_setup(a, skip, 'w7m')
    boot_menu(a, 0x11, 'new_game')
    a.label('new_game')
    a.raw(bytes.fromhex('075a0000'))               # setState(90, 0)
    a.raw(src[:5])                                 # cutscene([1]) again
    body = src[:SC2_SETUP[1]] + a.bytes() + src[SC2_SETUP[1]:]
    out.append({'unless': OTHER_BOOTS,
                'desc': "San Francisco cart: the intro, with the trip probe "
                        "after SC_002's setup block (tools/games/zak_seams.py). A "
                        "trip bound here: state-only load, delete slot 9, "
                        "replay the door exit (loadRoomWithEgo(Var[314], "
                        "Var[315])). No trip: the load menu with New game (the intro).",
                'scumm_hex': body.hex()})
    for cart in ('world', 'mars'):
        a = Asm()
        a.raw(setup)
        quiet_setup(a, skip)
        handshake(cart, a, 'none')
        a.label('none')
        boot_menu(a, 0x10)                         # no trip: load a game saved here
        out.append({'when': BOOT_FLAG[cart],
                    'desc': f"{CART_NAMES[cart]} cart boot (tools/games/zak_seams.py): "
                            f"SC_002's setup + the skip path, SC_007's quiet path "
                            f"(verbs, actors, kids), then the trip in slot 9: "
                            f"state-only load, delete, replay the door exit; no trip: the load menu.",
                    'scumm_hex': a.bytes().hex()})
    return out


PARACHUTE = 107
PARACHUTE_TAIL = 0x0129     # SC_107: the fall is done; loadRoom(0) then Bermuda (31)


def sc107_variants(gp):
    """The parachute jump (SC_107) from the plane on `world` lands in Bermuda,
    which only `sanfran` carries.  The fall (room 132, "Geronimo!!!" / "OH NO")
    plays on `world`; at PARACHUTE_TAIL it becomes a trip.  `sanfran`'s SC_107
    resumes there when started with [1] (the handshake), so the splashdown,
    "Whew!" and the dolphin all play."""
    src = next(gp.unpacked.glob('DISK*/LE/LF_*/SC_107.dmp')).read_bytes()[6:]
    assert src[PARACHUTE_TAIL:PARACHUTE_TAIL + 2] == bytes([0x72, 0x00]), \
        'SC_107 changed: its tail no longer starts with loadRoom(0)'
    w_ = Asm()
    w_.raw(src[:PARACHUTE_TAIL])
    w_.start(SEAM, [('lit', 0), ('lit', PARACHUTE), ('lit', CART_IDS['sanfran'])])
    w_.halt('aloft')
    # sanfran: a prefix that jumps to the tail when Local[0] == 1.  SCUMM's
    # jumps are relative, so the body after the prefix is unchanged.
    probe = Asm()
    probe.jeq(L(0), 1, 'x')
    probe.label('x')
    plen = len(probe.bytes())
    p = Asm()
    p.raw([0x08] + w(L(0)) + w(1) + w(PARACHUTE_TAIL))   # if (Local[0] == 1) goto tail
    assert len(p.bytes()) == plen
    return [
        {'when': 'world_boot',
         'desc': "World cart: SC_107's fall, then the trip to Bermuda on the San "
                 "Francisco cart (tools/games/zak_seams.py): startScript(30,[0,107,1]).",
         'scumm_hex': w_.bytes().hex()},
        {'unless': ['world_boot', 'viewer_boot'],
         'desc': "San Francisco cart: SC_107 resumes at its Bermuda tail when "
                 "started with [1] (the trip handshake); other callers pass "
                 "nothing and play it whole (tools/games/zak_seams.py).",
         'scumm_hex': (p.bytes() + src).hex()},
    ]


SWITCH = 93                 # dead in the game (a debug click loop, never started)
SC015_FOLLOW = 0x01F7       # SC_015: actorFollowCamera(VAR_EGO), the switch's last step
SC015_VERBS = (0x0140, 0x01F7)   # SC_015: the new kid's verb enables .. freezeScripts(0)
# SC_038's preload lists: the rooms of each region (Var[308+kid], which only
# SC_038 writes).  A cart carries a region when it carries all its rooms.
REGION_ROOMS = {1: [1, 2], 2: [3, 4, 5, 7], 3: [7], 4: [6], 5: [45],
                6: [12, 13, 14], 7: [14, 37, 39, 53], 8: [37, 42, 43, 45],
                9: [10, 31, 40, 54], 10: [26, 27], 11: [28, 30, 182, 185],
                12: [29, 32, 36], 13: [14, 34, 143], 14: [183, 184, 186, 193],
                15: [20, 22, 45], 16: [23, 152], 17: [23, 25, 135, 155],
                18: [18, 19, 45], 19: [44], 20: [37, 38, 45], 21: [11, 46]}


def region_cart(region, cart, carts, resolve):
    """None if `cart` carries the region, else the cart that does.  Each of
    the region's SC_038 preload rooms counts 1/(carts carrying it): a room on
    every cart says nothing, a room on one cart decides (region 13, the Mars
    face: 14 is everywhere, airport alias 143 on two carts, 34 on mars only).
    The best score wins; a tie (the pyramids, region 17: world and mars)
    counts as carried by each."""
    from fractions import Fraction
    rooms = {resolve(r) for r in REGION_ROOMS[region]}
    score = {c: Fraction(0) for c in CART_IDS}
    for r in rooms:
        holders = [c for c in CART_IDS if r in carts[c]]
        for c in holders:
            score[c] += Fraction(1, len(holders))
    best = max(score.values())
    if score[cart] == best:
        return None
    return next(c for c in CART_IDS if score[c] == best)


def switch_variants(gp, carts, resolve):
    """The kid switch to a kid in another region (SC_015 verbs 37-40).
    SC_015's actorFollowCamera(VAR_EGO) becomes startScript(93) (3 bytes,
    a source patch); SC_093 follows here when this cart carries the new
    kid's region, or makes the switch a trip (SC_030 script mode).  The
    destination's handshake starts SC_093 with [1]: follow the kid, then
    SC_015's own verb loop for that kid (the quiet boot set Zak's)."""
    src15 = next(gp.unpacked.glob('DISK*/LE/LF_*/SC_015.dmp')).read_bytes()[6:]
    assert src15[SC015_FOLLOW:SC015_FOLLOW + 3] == bytes.fromhex('d20100')
    verbs = src15[SC015_VERBS[0]:SC015_VERBS[1]]
    out = []
    for cart in CART_IDS:
        a = Asm()
        a.jeq(L(0), 1, 'resume')
        a.raw([0x9A] + w(L(1)) + w(0x2000 | 308) + w(0x2000 | 1))  # Local[1] = Var[308 + VAR_EGO]
        off = {}
        for r in REGION_ROOMS:
            c = region_cart(r, cart, carts, resolve)
            if c:
                off.setdefault(c, []).append(r)
        for dest, regions in sorted(off.items()):
            for r in regions:
                a.jeq(L(1), r, f'to_{dest}')
        a.raw(bytes.fromhex('d20100'))             # actorFollowCamera(VAR_EGO): the original
        a.stop()
        for dest in sorted(off):
            a.label(f'to_{dest}')
            a.start(SEAM, [('lit', 0), ('lit', SWITCH), ('lit', CART_IDS[dest])])
            a.halt(f'h_{dest}')
        a.label('resume')
        a.raw(bytes.fromhex('d20100'))
        a.raw(verbs)
        a.stop()
        e = {'desc': f"Kid switch seam, {CART_NAMES[cart]} cart (tools/games/zak_seams.py): "
                     f"SC_015's actorFollowCamera(VAR_EGO) runs here; a kid whose region "
                     f"(Var[308+kid]) is on another cart becomes a trip. Started with [1] "
                     f"by the trip handshake: follow the kid, then SC_015's verb loop "
                     f"for them. SC_093 is dead in the game.",
             'scumm_hex': a.bytes().hex()}
        if cart in BOOT_FLAG:
            e['when'] = BOOT_FLAG[cart]
        else:
            e['unless'] = ['world_boot', 'mars_boot']
        out.append(e)
    patch = {'file': 'LF_*/SC_015.dmp', 'tag': 'port', '_seam': True,
             'retire_when': 'never (a cart seam)',
             'desc': "Kid switch seam: SC_015 [01F7] actorFollowCamera(VAR_EGO) -> "
                     "startScript(93,[]), same length; SC_093 follows or makes the "
                     "switch a cart trip (tools/games/zak_seams.py).",
             'find_hex': 'd20100', 'replace_hex': '0a5dff', 'count': 1}
    return out, patch


TELEPORT = 165
TELEPORT_LOAD = 0x02B9      # SC_165: loadRoomWithEgo(Var[134], Var[247], -1, -1)
# Room 33's map objects (OC handlers 480..486) set Var[247] to these; SC_165
# itself maps them to regions (Var[308+0] = ...).  1 = "Nothing's happening".
TELEPORT_REGION = {129: 6, 130: 7, 137: 8, 25: 17, 193: 13}


def teleport_off(cart, carts, resolve):
    """{destination cart: [Var[247] values]} for teleports this cart does
    not carry (by region: room 14 hosts three places, so presence lies)."""
    out = {}
    for r, region in TELEPORT_REGION.items():
        c = region_cart(region, cart, carts, resolve)
        if c:
            out.setdefault(c, []).append(r)
    return out


def sc165_variant(gp):
    """SC_165 (the crystal teleport), one variant for every cart: the arrival
    load at TELEPORT_LOAD becomes startScript(30, [Var[247]]) + 3 x breakHere
    (same length: the if/else around it jumps across); SC_030's teleport mode
    loads here or makes the rest a trip.  A [1] prefix resumes at the load on
    the destination, so the arrival (Zak floating down) plays there."""
    src = next(gp.unpacked.glob('DISK*/LE/LF_*/SC_165.dmp')).read_bytes()[6:]
    orig = bytes.fromhex('e48600f700ffffffff')
    assert src[TELEPORT_LOAD:TELEPORT_LOAD + 9] == orig, 'SC_165 changed'
    call = bytes([0x0A, SEAM, 0x81]) + bytes(w(247)) + bytes([0xFF, 0x80, 0x80, 0x80])
    assert len(call) == 9
    body = src[:TELEPORT_LOAD] + call + src[TELEPORT_LOAD + 9:]
    p = Asm()
    p.raw([0x08] + w(L(0)) + w(1) + w(TELEPORT_LOAD))   # if (Local[0] == 1) goto the load
    return {'desc': "Teleport seam (tools/games/zak_seams.py): SC_165's arrival "
                    "loadRoomWithEgo(Var[134],Var[247]) -> startScript(30,[Var[247]]) "
                    "+ 3 breakHere (same length); started with [1] by a trip "
                    "handshake it resumes at that load, so the arrival plays on "
                    "the destination cart.",
            'scumm_hex': (p.bytes() + body).hex()}


PREPOSITION = 21
PREPOSITION_CLASSES = (129, 130, 131, 132)   # with / in / on / to (class 1..4)


def sc021_variant(gp):
    """Port patch, not a seam: SC_021 (which preposition a Use object takes)
    loops `classOfIs(Local[0], [Local[1]])` over classes 129..132.  SCUMM64's
    class test is compiled per literal class, and the converter froze the
    loop on its first value (class 1), so an object whose preposition is
    class 2 (the tree branch, DOBJ 0xc42) never got its "with": Use ran as
    a one-object sentence.  Unrolled with literal classes, same order and
    the same last-match-wins result."""
    src = next(gp.unpacked.glob('DISK*/LE/LF_*/SC_021.dmp')).read_bytes()[6:]
    assert src[:5] == bytes.fromhex('1a72000000'), 'SC_021 changed'
    a = Asm()
    a.set(114, 0)
    for c in PREPOSITION_CLASSES:
        a._jump([0x9D] + w(L(0)) + [0x01] + w(c) + [0xFF], f'no_{c}')   # unless classOfIs
        a.set(114, c)
        a.label(f'no_{c}')
    a.stop()
    return {'desc': "Port patch (tools/games/zak_seams.py sc021_variant): SC_021's "
                    "variable-class preposition loop unrolled into four literal "
                    "classOfIs tests (129..132); the converter froze the loop on "
                    "class 1, so 'Use tree branch' never offered 'with'.",
            'scumm_hex': a.bytes().hex()}


def build(gp):
    carts, resolve = cart_rooms(gp)
    sc30 = []
    for cart in CART_IDS:
        e = {'desc': f"Cart seam, {CART_NAMES[cart]} cart (tools/games/zak_seams.py): "
                     f"startScript(30,[obj,room]) = loadRoomWithEgo(obj,room) "
                     f"when this cart carries the room, else save the trip "
                     f"to slot 9 and ask for the other cartridge. SC_030 is "
                     f"dead in the game (never started).",
             'scumm_hex': seam_script(cart, carts, resolve).hex()}
        if cart in BOOT_FLAG:
            e['when'] = BOOT_FLAG[cart]
        else:
            e['unless'] = ['world_boot', 'mars_boot']
        sc30.append(e)
    patches = [{'file': s['file'], 'tag': 'port', 'retire_when': 'never (a cart seam)',
                'desc': f"Cart seam: {s['desc']}. loadRoomWithEgo(Var[{s['vars'][0]}],"
                        f"Var[{s['vars'][1]}],-1,-1) -> startScript(30,[Var[{s['vars'][0]}],"
                        f"Var[{s['vars'][1]}]]), same length (tools/games/zak_seams.py).",
                'find_hex': lrwe_vars_bytes(*s['vars']).hex(),
                'replace_hex': start_seam_bytes(*s['vars']).hex(),
                'count': 1, '_seam': True} for s in DOOR_SITES]
    sw, swpatch = switch_variants(gp, carts, resolve)
    return sc30, sc2_variants(gp), patches + [swpatch], sc107_variants(gp), sw


def apply(gp, write):
    sc30, sc2, patches, sc107, sw = build(gp)
    p = gp.patches
    cfg = json.loads(p.read_text())
    new = json.loads(json.dumps(cfg))
    rep = new.setdefault('global_script_replacements', {})
    rep['30'] = sc30
    rep[str(PARACHUTE)] = sc107
    rep[str(SWITCH)] = sw
    rep[str(TELEPORT)] = [sc165_variant(gp)]
    rep[str(PREPOSITION)] = [sc021_variant(gp)]
    old2 = rep.get('2')
    old2 = old2 if isinstance(old2, list) else ([old2] if old2 else [])
    keep2 = [e for e in old2 if e.get('when') == 'viewer_boot']
    rep['2'] = keep2 + sc2
    # The M5 stopgap that hid Melissa/Leslie retires with this seam.
    sp = [e for e in new.get('source_patches', []) if not e.get('_seam')
          and not (e.get('file', '').endswith('SC_023.dmp')
                   and 'handshake' in str(e.get('retire_when', '')))]
    new['source_patches'] = sp + patches
    man = json.loads(gp.manifest_path.read_text())
    newman = json.loads(json.dumps(man))
    for c in newman['carts']:
        if c['id'] in BOOT_FLAG:
            c['global_blob'] = f"global_scripts_{c['id']}boot"
    changed = (new != cfg) or (newman != man)
    if write and new != cfg:
        p.write_text(json.dumps(new, indent=2) + '\n')
        print('zak_seams: wrote patches.json')
    if write and newman != man:     # game.json is shared: rewrite only on a real change
        gp.manifest_path.write_text(json.dumps(newman, indent=2) + '\n')
        print('zak_seams: wrote game.json')
    return changed


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument('--write', action='store_true')
    g.add_argument('--check', action='store_true')
    g.add_argument('--dump', action='store_true', help='print the generated scripts as hex')
    a = ap.parse_args()
    gp = GamePaths(GAME)
    if a.dump:
        sc30, sc2, patches, sc107, sw = build(gp)
        for e in sc30 + sc2 + sc107 + sw:
            print(e.get('when') or e.get('unless'), e['scumm_hex'])
        return
    changed = apply(gp, a.write)
    if a.check and changed:
        print('zak_seams: patches.json/game.json differ from tools/games/zak_seams.py')
        sys.exit(1)


if __name__ == '__main__':
    main()
