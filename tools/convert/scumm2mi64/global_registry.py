"""Central registry of converter/engine-owned SCUMM globals.

SCUMM64 stores SCUMM Var[0..255] as 16-bit pairs at $CC20-$CE1F. The game's own
scripts use most of that space; on top of it, the converter and the engine
carve out globals for their own mechanisms. Every such claim MUST be declared
here, and `check_disjoint()` must pass, or two mechanisms end up silently
sharing a global.

That is not hypothetical: in June 2026 the high-local overflow pool claimed
Global[176] ("verified free of bit-global base 140-175" — checked against the
documented window, not the actual pins) while the manual class-bit pins
(var_idx 36 -> bit_to_packed -> Global[176]) already lived there. Result:
SC_002, the sentence dispatcher, clobbered the troll-fed / meat-drugged /
cake class bits on every actor-targeted sentence. A disjointness check over
declared claims catches that whole failure class at build time.

Usage:
    from scumm2mi64.global_registry import check_disjoint
    check_disjoint()          # raises RuntimeError on overlap

Run standalone:
    python3 -m scumm2mi64.global_registry

When adding a new converter or engine global:
  1. Claim it here (add to an existing set or a new named claim).
  2. Document it in docs/architecture.md "Reserved SCUMM Globals".
  3. check_disjoint() runs at the top of convert_scripts.py and
     build_global_scripts.py, so an overlapping claim fails the next build.

NOTE on game-script usage: check_disjoint() checks converter/engine claims
against EACH OTHER. For slots that must never be touched by the game's own
scripts (EXCLUSIVE_SLOTS, e.g. MI64_DLG_SLOT), check_game_usage() verifies
them against the whole-.dmp scan (script_scan.py) — wired into
build_global_scripts.py so it runs once per full regen. For all other
claims the game-usage verification is per-claim (see each claim's comment
for how/when it was done).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

from typing import Dict, FrozenSet

from scumm2mi64.opcodes import (
    CLASS_BIT_GLOBALS,
    MI64_DLG_SLOT,
    CONV_SCRATCH_1,
    CONV_SCRATCH_2,
    SCRIPT_ARGS_FLAG,
)
from scumm2mi64 import global_space as _gspace
from scumm2mi64.util import _global_remap


# --- Converter-owned claims -------------------------------------------------

# SCUMM Bit[0..575] packed 16 bits/global (opcodes.bit_to_packed). MI1's own
# bit variables — the game's data, but the *packing window* is a converter
# decision and nothing else may sit in it.
BIT_POOL: FrozenSet[int] = frozenset(_gspace.BIT_WINDOW) - _gspace.BIT_HOLES  # MI1: 140..175

# Runtime class-bit storage (manual --class-bit-map pins today,
# class_alloc.py auto-allocation going forward). var_idx 36/37 in the
# obj.class:var.bit notation -> Global[176]/Global[177].
CLASS_BITS: FrozenSet[int] = frozenset(CLASS_BIT_GLOBALS)

# Staging for startScript args 5.. of a room-local callee
# (global_space.arg_overflow; scumm2mi64/high_locals.py).  Took over from the
# high-local pool (Local[7+] now live in the VM, 2026-10-17), whose globals
# had been verified clean against the whole-.dmp scan.
ARG_OVERFLOW: FrozenSet[int] = frozenset(_gspace.ARG_OVERFLOW)

# Sentence-preposition class overlay (scumm2mi64.prep_overlay): one 4-bit
# delta per participating object, four objects per global, XORed against
# class_table.bin's static tier by eval_classofis. Lives in Var[] rather than
# a new RAM region precisely so it is inside the save vector and needs no
# save-format change — all-zero means "static tier", which is what an old
# savegame and a fresh boot both supply.
# MI1's Var[73]/Var[74] vetted against: ScummVM's v4/v5 VAR_ table
# (both unassigned; 72 = VAR_NEW_ROOM is deliberately NOT claimed), the
# whole-game .dmp scan at the CORRECTED SC header offset (neither is a direct
# ref, inside a set_var_range span, or an indexed-array base), and every other
# claim here. Members come from patches.json so the claim stays game-agnostic.
def _prep_overlay_globals() -> FrozenSet[int]:
    from scumm2mi64 import game_config as _gc
    return frozenset(_gc.section('preposition_overlay')['globals'])


PREP_OVERLAY: FrozenSet[int] = _prep_overlay_globals()

# Converter scratch for staging local-var operands into multi-var opcodes
# (util._stage_local_as_global_scratch). Global[0] (VAR_RESULT) is SCUMM's
# own one-shot scratch and intentionally NOT claimed here.
CONV_SCRATCH: FrozenSet[int] = frozenset({CONV_SCRATCH_1, CONV_SCRATCH_2})

# Script-call argument staging: startScript/chainScript args travel through
# Global[20..24], copied to Local[0..4] by the callee's converter-injected
# prologue. Global[20] doubles as cutscene begin/end arg staging.
# These ARE ordinary SCUMM vars (VAR_LEFTBTN_DOWN etc. in other engines) but
# MI1 doesn't use 20-24 for its own state (verified against every script).
ARG_STAGING: FrozenSet[int] = frozenset(_gspace.ARG_STAGING)  # MI1: 20..24

# "A script staged args in Global[20..] for a prologue-free callee" flag
# (opcodes.py SCRIPT_ARGS_FLAG; set by ls.py/oc.py startScript sites, cleared
# by the gated prologue in build_global_scripts.py).  Must be EXCLUSIVE: a
# stale non-zero value would make the next engine-dispatched sentence
# overwrite its own verb/objA/objB with whatever Global[20..22] last held.
# Vetted: unreferenced by any MI1 .dmp (script_scan whole-game
# scan: direct refs, set_var_range spans), unassigned in ScummVM's v4/v5
# VAR_ table (40 = VAR_HEAPSPACE, 42 = VAR_RESTART_KEY, 41 is a hole), and
# below every indexed-array base in the corpus (lowest is 73) so no
# Var[base+i] shadow can reach it.
SCRIPT_ARGS: FrozenSet[int] = frozenset({SCRIPT_ARGS_FLAG})


# --- Engine-owned claims (src/game, src/vm) ---------------------------------

# Var[193]: clicked-verb mailbox, engine -> dialogue scripts (game.c, ui.c).
#           Shared with the game BY DESIGN: MI1's own dialogue protocol posts
#           and reads Var[193] (SC_014 / LS dispatch chains).
# (Var[194], MI1's money, was claimed here until 2026-10-05; the engine
#           never names it — the name formatter reads the var index from the
#           converter's 0x01 escape and boot_vars seeds it — so it is plain
#           game state.)
# Var[205]: MI64_DLG_SLOT — dialogue choice verb id (ui.c). Must be EXCLUSIVE
#           (any game write between DIALOGUE_BEGIN and the injected poll is
#           consumed as a phantom choice). Var[196] violated this — it is
#           MI1's important-pirates visit counter, written by LS_220 itself,
#           and wedged the room-28 conversation. Enforced by
#           check_game_usage() below.
# VIRT_MOUSE_SLOTS: VAR_VIRT_MOUSE_X/Y remap targets (patches.json
#           global_remap "20"/"21"), written by game.c handle_input every
#           frame.  game.json global_space.mouse_mirror is the single
#           source for the engine (generated game_limits.h) and the converter;
#           the remap of SCUMM 20/21 is cross-checked against it below.  Were 198/199 until
#           2026-10-03: MI1's trial-progress array Var[197+i] — the engine
#           erased trials 1 and 2 every frame.
VIRT_MOUSE_SLOTS: FrozenSet[int] = frozenset(_gspace.MOUSE_MIRROR)
if (_global_remap.get(20), _global_remap.get(21)) != _gspace.MOUSE_MIRROR:
    raise RuntimeError(
        f"global_registry: patches.json global_remap 20/21 "
        f"{(_global_remap.get(20), _global_remap.get(21))} != game.json "
        f"global_space.mouse_mirror {_gspace.MOUSE_MIRROR} — the game would "
        "read the mouse where the engine doesn't write it.")


ENGINE_SLOTS: FrozenSet[int] = (
    frozenset(g for g in (_gspace.VERB_MAILBOX, MI64_DLG_SLOT)
              if g is not None) | VIRT_MOUSE_SLOTS)

# Script-facing save/load var-mailbox (game.json limits.saveload_req_var /
# saveload_res_var → generated game_limits.inc → save_poll in saveload.s).
# Scripts write $80|slot / $40|slot / $60|slot to REQ; the engine answers
# with a SAVE_* code in RES.  Both must be EXCLUSIVE: the engine treats a
# nonzero REQ as a protocol event, and a game write to RES races the
# engine's answer.  Slots 62/63 for mi1-ega, vetted against the
# whole-.dmp scan, every claim here, and indexed-base proximity (185-190 and
# 134-139 rejected: reachable from the Var[165+i]→185 remap / Var[134+i]).
# Empty when the game manifest disables the feature (ids 0/absent).
def _saveload_slots() -> FrozenSet[int]:
    import sys as _sys
    from pathlib import Path as _Path
    _tools = TOOLS
    if str(_tools) not in _sys.path:
        _sys.path.insert(0, str(_tools))
    from game_paths import GamePaths as _GP
    lim = _GP().manifest().get('limits', {})
    ids = {lim.get('saveload_req_var', 0), lim.get('saveload_res_var', 0)}
    return frozenset(ids - {0})


SAVELOAD_SLOTS: FrozenSet[int] = _saveload_slots()

# Engine/converter globals that must be EXCLUSIVE — never touched by any game
# script, directly or via remap, because the engine treats "non-zero" (or any
# stale value) as a protocol event. check_game_usage() verifies these against
# the whole-.dmp scan. Slots shared by design (193/194 and the mouse mirror)
# are excluded.
EXCLUSIVE_SLOTS: FrozenSet[int] = (
    frozenset(g for g in (MI64_DLG_SLOT,) if g is not None)
    | SAVELOAD_SLOTS | SCRIPT_ARGS)


# Targets of util._global_remap: where the converter re-houses SCUMM globals
# the SCUMM64 VM can't address natively (ids > 255) or that collide with the bit
# pool (140-175 sources). Each target carries REAL game state after
# conversion, so nothing else may claim it. The mouse slots are excluded here
# because they are deliberately the same slots as the engine's
# VAR_VIRT_MOUSE_X/Y claim (the remap exists to route the game's reads TO the
# engine's writes).
# Port aliases (patches.json global_map.port_aliases): ids the game never
# uses, pinned onto an engine slot so port code written as SCUMM source can
# name it (Zak's cart seams reach the save mailbox through Var[400..402]).
# They route TO the engine slot, like the mouse mirror, so they claim nothing.
def _port_alias_targets() -> FrozenSet[int]:
    import json
    from game_paths import GamePaths
    p = GamePaths().patches
    if not p.exists():
        return frozenset()
    gm = json.loads(p.read_text()).get('global_map') or {}
    return frozenset(_global_remap[g] for g in gm.get('port_aliases', [])
                     if g in _global_remap)


def _port_alias_ids():
    import json
    from game_paths import GamePaths
    p = GamePaths().patches
    if not p.exists():
        return frozenset()
    return frozenset((json.loads(p.read_text()).get('global_map') or {})
                     .get('port_aliases', []))


PORT_ALIAS_SLOTS: FrozenSet[int] = _port_alias_targets()
REMAP_TARGETS: FrozenSet[int] = (
    frozenset(v for k, v in _global_remap.items()
              if not (v in PORT_ALIAS_SLOTS and k in _port_alias_ids()))
    - VIRT_MOUSE_SLOTS)


CLAIMS: Dict[str, FrozenSet[int]] = {
    'bit-var window (global_space.bit_vars)': BIT_POOL,
    'class-bit window (class_bit_map storage)': CLASS_BITS,
    'startScript arg overflow (global_space.arg_overflow)': ARG_OVERFLOW,
    'preposition-class overlay (prep_overlay.py delta storage)': PREP_OVERLAY,
    'converter scratch (CONV_SCRATCH_1/2)': CONV_SCRATCH,
    'script-arg staging (global_space.arg_staging)': ARG_STAGING,
    'prologue-free callee arg flag (opcodes.SCRIPT_ARGS_FLAG)': SCRIPT_ARGS,
    'engine slots (verb mailbox, dialogue slot, mouse mirror)': ENGINE_SLOTS,
    'save/load var-mailbox (game.json limits.saveload_*_var)': SAVELOAD_SLOTS,
    'remap targets (util._global_remap)': REMAP_TARGETS,
}


# Known UNRESOLVED overlaps between converter claims and the game's own
# variable usage, found by a whole-.dmp scan. These are
# pre-existing latent bugs in _global_remap / CONV_SCRATCH placement — they
# are NOT checked by check_disjoint() (which only covers claim-vs-claim) and
# need their own re-housing session:
#
#   * The game itself uses Var[248] directly and a Var[249+i] indexed array
#     (set_var_range(249,9) in SC_014/SC_032/LF_078; indexed reads in 16
#     scripts). CONV_SCRATCH_1/2 = 248/249 therefore alias live game state,
#     and remap targets 250-255 (sources Var[140..146]) sit INSIDE the
#     Var[249..257] span. Var[257] additionally has no remap entry at all.
#   * Remap targets 183/184 (sources Var[163]/Var[164]) sit under the live
#     room-35 indexed array Var[183+i] (LS_206/LS_207 poster state).
#   * Remap target 197 (source Var[269]) sits under the live indexed array
#     Var[197+i] (LF_028/LS_220, SC_068).
#   * Remap targets 209-218 overlap SC_056's haggling arrays (native
#     Var[209..218]).  Verified 2026-10-02: until then script_scan read
#     global scripts one byte late and SC_056 never decoded correctly.
#     Recorded in patches.json baseline_remap_collisions; latent.
KNOWN_GAME_OVERLAPS = (
    'CONV_SCRATCH 248/249 + remap targets 250-255 vs game Var[248..257] array',
    'remap targets 183/184 vs game Var[183+i] (room 35 LS_206/207)',
    'remap target 197 vs game Var[197+i] (LS_220, SC_068)',
    'remap targets 209-218 vs SC_056 haggling arrays (VERIFIED 2026-10-02 '
    'once script_scan read SC blocks from the right byte; latent, needs '
    'liveness analysis)',
    '_global_remap has DUPLICATE targets: 270..273,276 -> 208..212 AND '
    '165..170 -> 208..213 — two different SCUMM globals share one SCUMM64 slot.',
)


def check_game_usage() -> None:
    """Raise RuntimeError if any EXCLUSIVE_SLOTS member is touched by the
    game's own scripts (whole-.dmp scan: direct refs, set_var_range spans,
    both remapped). Catches the Var[196]-visit-counter class of collision at
    build time. Costs a few seconds, so it is wired into the once-per-regen
    entry point (build_global_scripts.py), not per-room conversion.

    Limitation: indexed-array shadows (Var[base+i] with variable i) are NOT
    expanded — vet those manually when claiming a slot (see the MI64_DLG_SLOT
    comment in opcodes.py for the checklist)."""
    from scumm2mi64.script_scan import scan_global_usage, game_effective_globals
    eff = game_effective_globals(scan_global_usage())
    hits = sorted(EXCLUSIVE_SLOTS & eff)
    if hits:
        raise RuntimeError(
            "global_registry: engine-EXCLUSIVE global(s) used by game "
            f"scripts: {hits}. Relocate the engine slot (opcodes.py + "
            "romcall.h) — do NOT ship; this wedges script<->engine protocols "
            "(a game counter in the dialogue-choice slot was read as a "
            "phantom choice and wedged the dialogue).")


def check_disjoint() -> None:
    """Raise RuntimeError if any two registered claims overlap, or any claim
    leaves the 1-byte-index range the converter can emit."""
    owner: Dict[int, str] = {}
    errors = []
    for name, members in CLAIMS.items():
        for g in sorted(members):
            if not (0 <= g <= 255):
                errors.append(f"Global[{g}] in '{name}' outside 0..255")
                continue
            if g in owner:
                errors.append(
                    f"Global[{g}] claimed by BOTH '{owner[g]}' and '{name}'")
            else:
                owner[g] = name
    if errors:
        raise RuntimeError(
            "global_registry: overlapping converter/engine global claims:\n  "
            + "\n  ".join(errors))


# --- Remap-vs-game collision guard -----------------------------------------
#
# _global_remap re-houses SCUMM globals the SCUMM64 VM can't address (id > 255)
# or that collide with the bit-pack window into low slots.  Each target must
# NOT also be used by the game's own scripts natively (a low SCUMM id that
# passes through unremapped), or both meanings share one SCUMM64 cell.  The
# remap-target audit historically grepped for literal Var[N] and missed the
# INDEXED-ARRAY form Var[base + i] — that is exactly how the room-30 safe
# puzzle (Var[220 + i]) got silently clobbered.  This guard scans
# the whole game for direct refs AND set_var_range spans AND indexed bases and
# reports every remap target that lands on game-native state, so the class
# can't recur invisibly.
#
# BASELINE_REMAP_COLLISIONS records the pre-existing collisions known as of
# 2026-06-18.  These are LATENT: their colliders are not simultaneously live
# with the remapped global in the same game phase, so they have not (yet)
# produced a visible bug — unlike the safe puzzle, whose collider Var[354]
# (actor-being-looked-at) is written on every room exit and is thus always
# live.  Retire them by liveness analysis, not blind relocation (only 23
# clean slots exist for 17+ collisions — see the 2026-06-18 analysis).  The
# guard HARD-FAILS only on (a) any remap target landing on the safe puzzle's
# Var[220..227], or (b) a NEW definite collision beyond this baseline.
# Both sets are per-game data → patches.json "global_registry" (MI1 values
# recorded there; safe_puzzle_slots is [start, stop) for room-30's combo
# array Var[220+i] + step state Var[224..227]).
from scumm2mi64 import game_config as _game_config
_gr_cfg = _game_config.section('global_registry')
BASELINE_REMAP_COLLISIONS: FrozenSet[int] = frozenset(
    _gr_cfg['baseline_remap_collisions'])
SAFE_PUZZLE_SLOTS: FrozenSet[int] = frozenset(
    range(_gr_cfg['safe_puzzle_slots'][0], _gr_cfg['safe_puzzle_slots'][1]))


def check_remap_vs_game(verbose: bool = False) -> None:
    """Raise if any _global_remap target collides with the game's own native
    use of that SCUMM64 slot, beyond the recorded baseline — and unconditionally
    if a target lands on the safe-puzzle slots.  Direct refs and set_var_range
    spans are exact; indexed bases are reported (conservatively) but not used
    for the hard baseline check because their runtime extent is unknown."""
    from scumm2mi64.script_scan import scan_global_usage
    u = scan_global_usage()
    native_direct = {g for g in u['direct']
                     if g < 256 and g not in _global_remap}
    native_range = set()
    for start, count in u['ranges']:
        for g in range(start, start + count):
            if g < 256 and g not in _global_remap:
                native_range.add(g)

    # A global in a RAM array no longer owns its table slot (global_map.json).
    _members = set(_game_config.array_members())
    native_direct -= _members
    native_range -= _members
    targets = set(_global_remap.values()) - VIRT_MOUSE_SLOTS  # mouse mirror: by design
    definite = {t for t in targets
                if t in native_direct or t in native_range}

    safe_hits = sorted(SAFE_PUZZLE_SLOTS & set(_global_remap.values()))
    if safe_hits:
        raise RuntimeError(
            "global_registry: _global_remap target(s) landed on the room-30 "
            f"safe-puzzle slots Var{safe_hits} — this re-breaks the push/pull "
            "combination (Var[220 + i]). Pick clean slots (script_scan)." )

    new = sorted(definite - BASELINE_REMAP_COLLISIONS)
    if new:
        raise RuntimeError(
            "global_registry: NEW _global_remap-vs-game collision(s) at SCUMM64 "
            f"Var{new} — these slots are used natively by the game's own "
            "scripts (direct or set_var_range). Re-home the remapped SCUMM "
            "global(s) to a clean slot (see check_remap_vs_game / script_scan)." )

    if verbose:
        stale = sorted(BASELINE_REMAP_COLLISIONS - definite)
        print(f"check_remap_vs_game: {len(definite)} latent collision(s) "
              f"(baseline), 0 new, safe-puzzle slots clean")
        if stale:
            print(f"  NOTE: baseline entries no longer colliding (tighten "
                  f"BASELINE_REMAP_COLLISIONS): {stale}")
        if definite:
            print(f"  latent (retire by liveness analysis): {sorted(definite)}")


if __name__ == '__main__':
    check_disjoint()
    check_game_usage()
    check_remap_vs_game(verbose=True)
    total = sum(len(v) for v in CLAIMS.values())
    print(f"global_registry: {total} globals across {len(CLAIMS)} claims — "
          f"disjoint OK, exclusive slots game-free OK")
    for name, members in CLAIMS.items():
        ms = sorted(members)
        if not ms:
            print(f"  {name}: (none)")
            continue
        rng = (f"{ms[0]}..{ms[-1]}" if ms == list(range(ms[0], ms[-1] + 1))
               else ', '.join(map(str, ms)))
        print(f"  {name}: {rng}")
