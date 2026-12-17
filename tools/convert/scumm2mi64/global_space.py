"""Per-game placement of converter/engine-reserved SCUMM globals (plan M2.5).

SCUMM64 reserves a handful of SCUMM globals for its own mechanisms (bit-var
packing, class bits, converter scratch, the startScript arg window, the
dialogue-choice slot, ...).  Their slot numbers used to be MI1 constants in
opcodes.py and in engine headers; Loom natively uses almost every one of
them (docs/plans/plan_loom_ega_v3.md Appendix C).  This module reads each role's
placement from the active game's game.json "global_space" section — the one
source the converter (opcodes.py, global_registry.py, class_alloc.py) and the
engine (tools/build/gen_game_limits.py -> game_limits.{h,inc}) both consume.

Placements are PINNED data, not computed at build time: a slot that moved
whenever the game's script footprint changed would silently invalidate
savegames.  The allocator is the advisory half:

    python3 tools/checks/check_global_space.py            # check the active game
    python3 tools/checks/check_global_space.py --propose  # + list free slots

`--check` verifies every role against the game's own whole-.dmp usage
(script_scan: direct refs, set_var_range spans, indexed-array shadows) and
against each other; global_registry.check_disjoint() / check_game_usage()
remain the build-time gates.

Roles (game.json "global_space"):
  bit_vars        {"base": B, "window": [lo, hi]}  Bit[n] -> bit n&15 of
                  Var[B + (n>>4)]; Var[lo..hi) is the claimed window.
                  MI1: packed at 140 (Bit[0..575] -> 140..175).  v3 games:
                  base 0 is ScummVM's exact aliasing (Loom: Var[214..221]).
  class_bits      [g, ...]   runtime object-class bits (class_alloc.py);
                  each is 16 bits at bit index (g - B) * 16.
  conv_scratch    [s1, s2]   operand staging for multi-var opcodes; s1 is
                  also the engine's LDROOM_VAR_SCRATCH.
  arg_staging     [lo, hi]   startScript/chainScript args, Var[lo..hi).
  arg_overflow    [g, ...]   OPTIONAL: staging for args 5.. of a room-local
                  callee (arg 5 in the first slot); its prologue copies them
                  into Local[5..] (scumm2mi64/high_locals.py).  MI1: room 11
                  LS_201's 8-arg arc.  Absent = 5-arg cap.
  script_args_flag g         prologue-free callee arg flag.
  dialogue_slot   g | null   engine -> dialogue-handler choice slot.
  verb_mailbox    g | null   clicked-verb mailbox shared with the game's own
                  dialogue protocol (MI1 Var[193]).
  mouse_mirror    [x, y]     where the engine mirrors VAR_VIRT_MOUSE_X/Y;
                  the game's SCUMM 20/21 are remapped there (patches.json
                  global_remap), cross-checked by global_registry.
  cursor_state    g          the engine's cursor-visibility refcount
                  (ScummVM _cursor.state; CursorShow/Hide/SoftOn/SoftOff).
                  A v4/v5 game pins it to its own VAR_CURSORSTATE (MI1 52,
                  listed in accepted_overlaps: the scripts read it); v3 has
                  no such var, so it goes to a slot the game never touches
                  (plan M3.1 — Loom's Var[52] is a draft-table slot).
  userput         g          the engine's user-input refcount (ScummVM
                  _userPut; UserputOn/Off set 1/0, SoftOn/SoftOff inc/dec).
                  handle_input accepts a cutscene click only while it is > 0
                  and an override is armed (ScummVM checkExecVerbs gates on
                  _userPut > 0).  v4/v5 pin it to VAR_USERPUT (MI1 53, an
                  accepted overlap); v3 has none, so a slot the game never
                  touches.
  print_capture   g          the engine's print-time snapshot of the last
                  written global, read by the text renderer's %d expansion
                  (vm_rom.c PRINT handlers -> bmptext_font.s var_to_digits).
                  Two engine-private bytes; a slot the game never touches
                  (all three games: 255).
  int_scratch     [g, ...]   OPTIONAL: where a print's getInt(Local[n])
                  number rides (util.resolve_getint).  bmptext expands a
                  number at draw time from the globals only, so the
                  converter stores the local into the k-th slot right
                  before the print and the text names that slot.  As many
                  slots as distinct locals one message prints (MI2's map
                  "NN N MM W": 2).  Absent: locals name print_capture (MI1).
  string_choice   g | null   OPTIONAL: the saved selector of patches.json
                  string_slots.choice: loadString of one of its fixed
                  values stores the value's number (1..N, 0 = none) here,
                  getStringChar reads the letter from the generated table
                  (vm_fetch.s _vm_op_str_getchar).  MI2: the bone-dance
                  code, string 46, in the table's last spare slot.
  talk_actor      g | null   OPTIONAL: the game's VAR_TALK_ACTOR, which the
                  engine keeps as the current speaker (ScummVM
                  setTalkingActor: the actor on every slot-0 print, 255 for
                  the narrator and when an actor's line ends).  Game state
                  by design (accepted_overlaps); null when no script reads
                  it, and the engine writes compile out.  MI1: 25 (the
                  ghost guard's snore waits out the ego's lines).
  sound_result    g | null   OPTIONAL: the game's VAR_SOUNDRESULT, where
                  OP_SOUND_KLUDGE answers iMUSE queries.  Game state by design
                  (accepted_overlaps); null for games with no soundKludge, and
                  the opcode body compiles out.  MI2: 56.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import sys
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional

_TOOLS_DIR = TOOLS
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
from game_paths import GamePaths  # noqa: E402

REQUIRED_ROLES = ('bit_vars', 'class_bits', 'conv_scratch', 'arg_staging',
                  'script_args_flag', 'dialogue_slot', 'verb_mailbox',
                  'mouse_mirror', 'cursor_state', 'userput', 'print_capture')

# The engine still addresses the arg window as $CC48 in a few asm/C sites
# that are not generated yet (vm_slot_helpers.s, verb_dispatch.s, vm_rom.c),
# and VM_VERB_SCRIPT_OFFSET aliases Var[24].  Until those are generated, the
# window is an engine ABI fact: games keep their own Var[20..24] users off it
# via global_remap instead (MI1 already does for VAR_VIRT_MOUSE_X/Y).
ENGINE_FIXED_ARG_STAGING = (20, 25)


def _load(game: Optional[str] = None) -> Dict:
    gs = GamePaths(game).manifest().get('global_space')
    if gs is None:
        raise SystemExit(
            "global_space: game.json has no \"global_space\" section — every "
            "game must pin its reserved-global placement (plan M2.5; run "
            "`python3 -m scumm2mi64.global_space --propose`).")
    missing = [r for r in REQUIRED_ROLES if r not in gs]
    if missing:
        raise SystemExit(f"global_space: game.json global_space lacks {missing}")
    if tuple(gs['arg_staging']) != ENGINE_FIXED_ARG_STAGING:
        raise SystemExit(
            f"global_space: arg_staging {gs['arg_staging']} — the engine still "
            f"hardcodes Var{list(ENGINE_FIXED_ARG_STAGING)}; remap the game's "
            "own users of those slots instead (see ENGINE_FIXED_ARG_STAGING).")
    return gs


_GS = _load()

BIT_BASE: int = _GS['bit_vars']['base']
BIT_WINDOW: range = range(*_GS['bit_vars']['window'])
# Window words no shipped bit uses, free for global_remap targets (game.json
# bit_vars.holes).  MI2 Part One: bits reach 782 but use 33 of the 50 words.
BIT_HOLES: frozenset = frozenset(_GS['bit_vars'].get('holes', ()))
CLASS_BITS: tuple = tuple(_GS['class_bits'])
CONV_SCRATCH: tuple = tuple(_GS['conv_scratch'])
ARG_STAGING: range = range(*_GS['arg_staging'])
ARG_BASE: int = ARG_STAGING.start
SCRIPT_ARGS_FLAG: int = _GS['script_args_flag']
DIALOGUE_SLOT: Optional[int] = _GS['dialogue_slot']
VERB_MAILBOX: Optional[int] = _GS['verb_mailbox']
MOUSE_MIRROR: tuple = tuple(_GS['mouse_mirror'])
CURSOR_STATE: int = _GS['cursor_state']
USERPUT: int = _GS['userput']
PRINT_CAPTURE: int = _GS['print_capture']
TALK_ACTOR: Optional[int] = _GS.get('talk_actor')
SOUND_RESULT: Optional[int] = _GS.get('sound_result')
ARG_OVERFLOW: tuple = tuple(_GS.get('arg_overflow', ()))
INT_SCRATCH: tuple = tuple(_GS.get('int_scratch', ()))
STRING_CHOICE: Optional[int] = _GS.get('string_choice')
# {role: [slots]} — KNOWN latent overlaps with the game's own use, accepted
# with a reason in game.json (MI1: conv_scratch 248/249, global_registry
# KNOWN_GAME_OVERLAPS).  Anything not listed fails check().
ACCEPTED_OVERLAPS: Dict[str, list] = {
    k: v for k, v in _GS.get('accepted_overlaps', {}).items()
    if not k.startswith('_')}


def role_slots() -> Dict[str, FrozenSet[int]]:
    """Every role's claimed slots (None roles -> empty)."""
    def one(v):
        return frozenset() if v is None else frozenset({v})
    return {
        'bit_vars': frozenset(BIT_WINDOW) - BIT_HOLES,
        'class_bits': frozenset(CLASS_BITS),
        'conv_scratch': frozenset(CONV_SCRATCH),
        'arg_staging': frozenset(ARG_STAGING),
        'script_args_flag': one(SCRIPT_ARGS_FLAG),
        'dialogue_slot': one(DIALOGUE_SLOT),
        'verb_mailbox': one(VERB_MAILBOX),
        'mouse_mirror': frozenset(MOUSE_MIRROR),
        'cursor_state': one(CURSOR_STATE),
        'userput': one(USERPUT),
        'print_capture': one(PRINT_CAPTURE),
        'talk_actor': one(TALK_ACTOR),
        'sound_result': one(SOUND_RESULT),
        'arg_overflow': frozenset(ARG_OVERFLOW),
        'int_scratch': frozenset(INT_SCRATCH),
        'string_choice': one(STRING_CHOICE),
    }


# --- Advisory allocator -----------------------------------------------------

# Roles whose slots ARE game state by design: the game's own scripts read and
# write them (bit vars are the game's Bit[] data; the verb mailbox is the
# game's dialogue protocol; the mouse mirror is where the game's 20/21 reads
# are routed; arg staging coincides with SCUMM engine vars 20..24, which are
# remapped away per game).  Every other role must be untouched by the game.
SHARED_BY_DESIGN = frozenset({'bit_vars', 'verb_mailbox', 'mouse_mirror',
                              'arg_staging'})


def game_footprint(unpacked_dir=None) -> Dict:
    """The game's own SCUMM64-space global footprint (after global_remap), over
    REACHABLE code only (scumm_reader.reachable — script_scan decodes dead
    tails too, which put junk like Bit[23057] into Loom's footprint):
    'used' = direct refs + set_var_range spans; 'indexed' = Var[base+i]
    bases (open-ended upward; treated conservatively by the proposer)."""
    from scumm_reader import iter_all_scripts, reachable
    from scumm2mi64.util import _global_remap
    direct, indexed, ranges = set(), set(), []
    max_bit = -1

    def walk(o):
        nonlocal max_bit
        if isinstance(o, dict):
            t, i = o.get('type'), o.get('id')
            if t == 'global' and isinstance(i, int):
                direct.add(i)
            elif t == 'bit' and isinstance(i, int):
                max_bit = max(max_bit, i)
            elif t == 'indexed' and isinstance(o.get('base'), int):
                indexed.add(o['base'])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for _k, _key, insts in iter_all_scripts(
            unpacked_dir or GamePaths().unpacked):
        for ins in reachable(insts):
            walk(ins)
            res = ins.get('result')
            if (ins.get('type') == 'set_var_range' and isinstance(res, dict)
                    and res.get('type') == 'global'
                    and isinstance(ins.get('count'), int)):
                ranges.append((res['id'], ins['count']))
    # A global in a RAM array (global_map.json) has no table slot of its own,
    # and packed bits are what the window has to hold.
    from scumm2mi64 import game_config as _gc
    members, bit_remap = _gc.array_members(), _gc.bit_remap()
    if bit_remap:
        max_bit = max(bit_remap.values())
    direct -= set(members)
    used = {_global_remap.get(g, g) for g in direct}
    for start, count in ranges:
        used.update(_global_remap.get(g, g) for g in range(start, start + count)
                    if g not in members)
    return {'used': {g for g in used if 0 <= g <= 255},
            'indexed': {_global_remap.get(b, b) for b in indexed if b < 256},
            'max_bit': max_bit,
            'unaddressable': sorted(g for g in direct
                                    if g > 255 and g not in _global_remap)}


def check(verbose: bool = True) -> List[str]:
    """Return a list of problems with the pinned placement (empty = OK)."""
    fp = game_footprint()
    problems = []
    roles = role_slots()
    owner: Dict[int, str] = {}
    for name, slots in roles.items():
        for g in sorted(slots):
            if not 0 <= g <= 255:
                problems.append(f"{name}: Var[{g}] outside 0..255")
            elif g in owner:
                problems.append(f"Var[{g}] claimed by {owner[g]} AND {name}")
            else:
                owner[g] = name
        if name in SHARED_BY_DESIGN:
            continue
        hits = sorted((slots & fp['used'])
                      - set(ACCEPTED_OVERLAPS.get(name, ())))
        if hits:
            problems.append(f"{name}: game scripts use Var{hits}")
    if fp['max_bit'] >= 0:
        top = BIT_BASE + (fp['max_bit'] >> 4)
        if top >= BIT_WINDOW.stop:
            problems.append(
                f"bit_vars: Bit[{fp['max_bit']}] lands in Var[{top}], past "
                f"the window end {BIT_WINDOW.stop}")
    if fp['unaddressable'] and verbose:
        # Not a placement problem (the converter drops those refs with its own
        # warning), but the allocator is where free slots for them come from.
        print(f"  WARNING: game globals > 255 with no global_remap entry "
              f"(their refs are dropped): {fp['unaddressable']}")
    if verbose:
        for name, slots in roles.items():
            print(f"  {name:17s} {sorted(slots)}")
        print(f"  game max Bit[] {fp['max_bit']}; "
              f"{len(fp['used'])} globals used, indexed bases "
              f"{sorted(fp['indexed'])}")
    return problems


def free_slots() -> List[int]:
    """Slots no game script touches and no registry claim holds (roles here
    plus the high-local pool, prep overlay, save mailbox, remap targets),
    excluding the
    SCUMM engine-var range a v3/v4 game might read implicitly (< 54) and
    anything within 16 above an indexed-array base."""
    fp = game_footprint()
    taken = set(fp['used'])
    for b in fp['indexed']:
        taken.update(range(b, b + 16))
    from scumm2mi64.global_registry import CLAIMS
    for slots in CLAIMS.values():
        taken |= slots
    return [g for g in range(54, 256) if g not in taken]


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--propose', action='store_true',
                    help='list free slots for new/relocated roles')
    a = ap.parse_args(argv)
    print(f"global_space ({GamePaths().game}):")
    probs = check()
    if a.propose:
        print(f"  free slots: {free_slots()}")
    if probs:
        print("PROBLEMS:\n  " + "\n  ".join(probs))
        sys.exit(1)
    print("global_space: OK")


if __name__ == '__main__':
    main()
