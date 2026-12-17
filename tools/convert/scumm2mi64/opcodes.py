"""MI64 opcode constants and SCUMM compatibility mappings.

This module is the single source of truth for all SCUMM64 VM opcodes and
SCUMM-to-SCUMM64 translation tables.  It has zero dependencies.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
from typing import Tuple


# Highest actor id the SCUMM64 engine can dispatch cleanly. SCUMM MI1 pushes
# playable actor IDs into 0..~12 and uses IDs in the 20s as off-screen
# scratch. 16 comfortably
# covers the engine's talk-color array, drain_putact NPC-slot allocator,
# and every actor_ops target observed in converted rooms, while still
# filtering the scratch-actor idiom at conversion time.
MAX_ACTOR_ID = 16


# SCUMM v4/v5 engine variables whose value is NEVER an object id, so a literal
# compared against one must not be object-remapped.  Dialect knowledge (ScummVM
# vars.cpp setupScummVars), not game knowledge — the ids are fixed by the
# v4/v5 opcode table that SCUMM64 targets, so this table is game-agnostic.
#
# VAR_ROOM is the one that bit: room 15's flint OC gates the dam detonation on
# `if (VAR_ROOM == 15)`, and 15 is also a SCUMM object id (compact 58), so the
# room number was rewritten to 58 and the test could never be true — "use flint
# with cannon ball" produced no output at all.  12 more sites game-wide,
# including SC_045/SC_094's `VAR_ROOM == 80` (the fort).
# VAR_CAMERA_POS_X is the one engine var that carries an X COORDINATE, and
# game.c deliberately keeps it in SCUMM units (ScummVM parity: scripts poll
# `Var[2] == 160`).  Every other coordinate the VM hands a script — getActorX,
# getActorY — is already in SCUMM64 units, so a read of this var inside an
# x-coordinate expression is the only leaf that needs the runtime OP_XSCALE.
SCUMM_SCALE_X_VAR = 2

# VAR_VIRT_MOUSE_X (v3/v4 gid 20; _global_remap sends it to SCUMM64 Var[72]) is
# the SECOND engine var carrying an X COORDINATE, and it was missed when the
# rule above was written: game.c's handle_input fills it with
# `scrn_x + (scroll_x << 1)`, i.e. SCUMM units, deliberately — the engine
# halves it again at the doors that consume it as a coordinate
# (game/vm_queries.s svc_findobj: `game_x = scumm_x >> 1`).  walkActorTo and
# putActor have no such door: their var-form operand reaches the walker
# verbatim, so `walkActorTo(ego, VAR_VIRT_MOUSE_X, VAR_VIRT_MOUSE_Y)` — MI1's
# generic "walk to where the player clicked" handler — sent the ego to DOUBLE
# the clicked x.  In Hell's maze that is objs 905/906, the two hotspots that
# straddle the camera-pan seam: clicking the seam from the right half walked
# the ego off to the far right, so the screen panned left and then straight
# back right.  6 sites game-wide; see SCUMM_SCALE_X_GIDS below.
VIRT_MOUSE_X_GID = 20

# RAW SCUMM gids (as they appear in the IR, BEFORE util._global_remap) of the
# engine-written globals that hold a SCUMM-scale X.  Anything else a script
# can put in an x operand is already SCUMM64-scale: getActorX returns SCUMM64 units
# and every literal is halved at build time.
SCUMM_SCALE_X_GIDS = (SCUMM_SCALE_X_VAR, VIRT_MOUSE_X_GID)

VAR_ROOM_ID = 4   # v4/v5 VAR_ROOM (ScummVM setupScummVars)

NON_OBJECT_ENGINE_VARS = {
    SCUMM_SCALE_X_VAR: 'VAR_CAMERA_POS_X',   # screen x
    VAR_ROOM_ID: 'VAR_ROOM',  # room number
    6: 'VAR_MACHINE_SPEED',
}


def cmp_rhs_is_object_id(var_ref) -> bool:
    """False when the compare's LEFT operand is an engine var that cannot hold
    an object id, or a script global the whole-game IR proves only ever
    holds VAR_ROOM (room_vars.py), so the RHS literal must keep its original
    value."""
    if not (isinstance(var_ref, dict) and var_ref.get('type') == 'global'):
        return True
    gid = var_ref.get('id')
    if gid in NON_OBJECT_ENGINE_VARS:
        return False
    # Lazy: room_vars reads the IR tree; keep this module import-light.
    from scumm2mi64.room_vars import room_holding_globals
    return gid not in room_holding_globals()


# SCUMM Bit[n] -> packed bit for a game with a whole-game map (global_map.json,
# tools/convert/gen_global_map.py); identity otherwise.  Class bits never pass through
# here: class_bit_map entries are already packed positions.
from scumm2mi64 import game_config as _gc_bits   # noqa: E402
_BIT_REMAP = _gc_bits.bit_remap()
_BIT_UNMAPPED = 1 << 20     # var index > 255: every caller drops the access


def map_bit(n: int) -> int:
    if not _BIT_REMAP:
        return n
    return _BIT_REMAP.get(n, _BIT_UNMAPPED)


def bit_to_var_and_bit(bit_idx: int) -> Tuple[int, int]:
    """Convert SCUMM Bit[N] index to (var_idx, bit_num) for LDBITVAR/STBITVAR.
    SCUMM stores bit variables as individual bits within 16-bit global variables.
    Bit[N] → Var[N // 16], bit (N % 16)."""
    return (bit_idx // 16, bit_idx % 16)


# Bit variable strategy: pack 16 bits per VM global using BAND/BOR opcodes.
# LDBITVAR/STBITVAR VM opcodes have ROM streaming issues, so bit variables
# are handled entirely in the converter using LDG/STG + BAND/BOR.
#
# Mapping: SCUMM Bit[N] where N = var_idx*16 + bit_num
#   global_idx = 140 + (N // 16)
#   bit_position = N % 16 (low byte: bits 0-7, high byte: bits 8-15)
#
# MI1 uses bit indices 0-~560, needing globals 140-175 (36 globals).
# SCUMM MI1 doesn't use globals >= 140, so no conflicts.
# Fully deterministic — no table needed, scales to the entire game.
#
# CAUTION: bit_to_packed is ALSO used to lower class_bit_map entries
# (obj.class:var.bit), whose var_idx 36/37 land at Global[176]/Global[177] —
# one and two PAST this window. Those two globals are the class-bit extension
# window, declared below and cross-checked by global_registry.check_disjoint().
# In June 2026 a pool that "verified against 140-175" claimed Global[176] and
# silently clobbered the class bits — verify against the registry, not this
# comment.
# Slot NUMBERS below are per-game data (game.json "global_space", plan
# M2.5); the history comments describe MI1's placement.
from scumm2mi64 import global_space as _gspace  # noqa: E402
_BIT_GLOBAL_BASE = _gspace.BIT_BASE   # MI1: 140 (game.json global_space)

# Class-bit extension window: storage for runtime-mutable object classes
# (class_bit_map pins / class_alloc.py auto-allocation). var_idx 36 → 176 via
# bit_to_packed; 16 bits total. NOT 177: that is _global_remap's target for
# SCUMM Var[171] (insult-lookup overflow pad). Extend ONLY after verifying the
# new global is free of MI1 script usage (script_scan.py, incl. indexed
# shadows) AND adding it to global_registry.py.
CLASS_BIT_GLOBALS = _gspace.CLASS_BITS   # MI1: (176,)

# SCUMM64-reserved SCUMM globals (engine-owned slots, must not collide with any
# supported v5 game's own script usage). See tools/convert/scumm2mi64/global_registry.py
# for the canonical machine-checked registry, and docs/architecture.md
# "Reserved SCUMM Globals" for the prose version.
#
# MI64_DLG_SLOT: the engine writes the clicked dialogue-choice verb id here
# when a dialogue is active. The converter injects a poll-on-this-slot
# preamble into each game's dialogue-handler script.
# Must sit above _BIT_GLOBAL_BASE's expansion range (140-175) and not clash
# with any SCUMM script's own usage.
#
# History: started at Var[199] — collided with MI1 game state (LS_220 in
# LF_028 tracks conversation progress there); moved to Var[190] 2026-04-18;
# moved to Var[196] 2026-05-18 — ALSO collided with MI1 game state: Var[196]
# is the important-pirates VISIT COUNTER, written by LS_220 itself (=1 at the
# end of the first-conversation intro, +=1 after each trial report). The
# write landed between DIALOGUE_BEGIN and the injected click-wait poll, so
# the poll consumed the counter as a phantom "choice 1", SC_014 exited
# without posting Var[193], and the conversation wedged (verbs dead, room 28,
# 2026-06-11). The 2026-05-18 "verified free" claim only checked a grep of
# decompiled text, which missed it.
#
# Now Var[205] (2026-06-11), vetted three ways:
#   - script_scan.scan_global_usage(): no direct ref, no set_var_range span;
#   - not reachable by any live indexed array: nearest base below is
#     Var[197+i] (LS_220/SC_068 trial array) whose index is a passed arg
#     bounded to {1,2,3}; the SC_056 haggle windows start AT 208 and grow up;
#   - unclaimed in global_registry (high-local pool re-housed off 205
#     2026-06-11).
# check_game_usage() in global_registry.py now enforces this at build time —
# do NOT relocate again without keeping that check green.
MI64_DLG_SLOT = _gspace.DIALOGUE_SLOT   # MI1: 205; None = no dialogue bridge

# Converter-reserved scratch globals for staging local-var operands into
# multi-var opcodes (e.g. `putActor(Local[4], Local[1], Local[2])` needs
# 3 scratch globals — one per operand). Used by _stage_local_as_global_scratch.
#
# Global[0] (VAR_RESULT) is SCUMM's own one-shot scratch, safe for single-operand
# stages (e.g. walk_actor_to_object). For 2+ operand opcodes we additionally use
# CONV_SCRATCH_1 / CONV_SCRATCH_2. These sit above _BIT_GLOBAL_BASE's 140-175
# range and below VAR_RESULT-style low reserves — free in MI1's script usage and
# unclaimed by SCUMM64 engine globals.
CONV_SCRATCH_0 = 0     # alias for VAR_RESULT (SCUMM standard)
CONV_SCRATCH_1, CONV_SCRATCH_2 = _gspace.CONV_SCRATCH   # MI1: 248, 249
# Staging slot for LDROOM_ROOM_VAR.  Stage + consume are adjacent (the LDROOM
# is emitted immediately after the store), so it shares CONV_SCRATCH_1 safely.
LDROOM_VAR_SCRATCH = CONV_SCRATCH_1


def bit_to_packed(var_idx: int, bit_num: int):
    """Map SCUMM Bit[N] to (global_idx, bit_position) for packed storage."""
    bit_n = var_idx * 16 + bit_num
    global_idx = _BIT_GLOBAL_BASE + (bit_n // 16)
    bit_pos = bit_n % 16
    if global_idx > 255:
        raise RuntimeError(f"Bit[{bit_n}] maps to Global[{global_idx}] > 255")
    return (global_idx, bit_pos)


def emit_bit_read(conv, var_idx: int, bit_num: int):
    """Emit bytecode to read a packed bit variable onto the eval stack.
    Pushes non-zero if bit is set, 0 if clear.
    Uses BAND (bitwise AND) to isolate the specific bit."""
    gid, bit_pos = bit_to_packed(var_idx, bit_num)
    mask = 1 << bit_pos
    conv.emit(OP_LDG, gid)
    conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
    conv.emit(OP_BAND)


def emit_bit_write(conv, var_idx: int, bit_num: int, set_val: int):
    """Emit bytecode to set or clear a packed bit variable.
    Uses BOR (bitwise OR) to set, BAND to clear."""
    gid, bit_pos = bit_to_packed(var_idx, bit_num)
    mask = 1 << bit_pos
    conv.emit(OP_LDG, gid)
    if set_val:
        # Set: OR with mask
        conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
        conv.emit(OP_BOR)
    else:
        # Clear: AND with inverted mask
        inv = (~mask) & 0xFFFF
        conv.emit(OP_LDI, inv & 0xFF, (inv >> 8) & 0xFF)
        conv.emit(OP_BAND)
    conv.emit(OP_STG, gid)


def emit_bit_write_var(conv, var_idx: int, bit_num: int, load_value) -> None:
    """`Bit[N] = <variable>`: store (value != 0) into a packed bit variable.

    SCUMM writeVar on a bit variable sets the bit when the value is non-zero,
    whatever its width — Loom SC_23 unpacks a draft word with
    `Bit[3435] = Local[1]` where Local[1] = word & 16384.  The lowering used to
    handle only literal values and DROPPED this store silently, so every
    "has this draft been cast" test read a stale bit (room 6's dye pot never
    unlocked the F note).

    Branchless (room-local scripts are relocated, see
    emit_var_class_bit_write):  g = (g & ~mask) | (mask & (0 - (v != 0))).
    `load_value` must push exactly one value.
    """
    gid, bit_pos = bit_to_packed(var_idx, bit_num)
    mask = 1 << bit_pos
    inv = (~mask) & 0xFFFF
    conv.emit(OP_LDG, gid)
    conv.emit(OP_LDI, inv & 0xFF, (inv >> 8) & 0xFF)
    conv.emit(OP_BAND)                          # g & ~mask
    conv.emit(OP_LDI, 0x00, 0x00)               # 0
    load_value()                                # v
    conv.emit(OP_LDI, 0x00, 0x00)
    conv.emit(OP_NE)                            # v != 0  (0 or 1)
    conv.emit(OP_SUB)                           # 0x0000 / 0xFFFF
    conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
    conv.emit(OP_BAND)                          # 0 or mask
    conv.emit(OP_BOR)
    conv.emit(OP_STG, gid)


def emit_class_clear_all(conv, obj_val: int, remapped_obj: int,
                         class_bit_map: dict, is_actor: bool) -> list:
    """setClass(obj, [0]) on a LITERAL object: clear ALL of its class data.

    ScummVM o5_setClass: class 0 (the raw value, not 0x80) zeroes
    `_classData[obj]`, and for a small-header (v3/v4) actor also resets
    `_ignoreBoxes`/`_forceClip`.  SCUMM64 keeps each MUTABLE class in a packed
    runtime bit (class_alloc), so the faithful lowering is "clear every
    mapped bit of this object" (an actor's classes 20/21/22 and its
    _ignoreBoxes/_forceClip are OP_ACTOR_CLASS's, emitted by the caller).
    A non-actor also gets
    the class-24 untouchable-clear sentinel, since its runtime touchability
    mask is separate from the bit.  Static (ROM) class bits that no script
    mutates cannot be cleared at runtime; no game relies on that today.
    Returns the cleared (class, var, bit) list for the build log.
    """
    cleared = []
    for (o, c), (var_idx, bit_num) in sorted(class_bit_map.items()):
        if o == obj_val:
            emit_bit_write(conv, var_idx, bit_num, 0)
            cleared.append((c, var_idx, bit_num))
    if not is_actor:
        conv.emit(OP_SETSTATE, remapped_obj & 0xFF,
                  (remapped_obj >> 8) & 0xFF, 0xFF)
    return cleared


def _emit_obj_match(conv, load_var, obj_id: int) -> None:
    """Push 1 if the object variable names `obj_id` (a run-time id), else 0.

    A POOL object reaches a variable under two numbers: as its pool id from a
    click or a verb dispatch, and as its raw SCUMM id from a literal in the
    room's own scripts, because startScript args and assignments keep such
    literals raw (_remap_nonpool: they are nearly always plain values).  Both
    are accepted for the objects in conv.raw_class_ids ({pool id: raw id},
    the converting room's own pool objects whose raw number is no other
    object's id).  Loom room 4's owl holes are startScript(200,[171]) and a
    `for Local[3] = 171..174` walk: matched on 40171 alone no
    hole was ever marked and the fourth one stayed empty; matched on the raw
    id alone MI2's crypt (16155, clicked) stayed locked.
    """
    load_var()
    conv.emit(OP_LDI, obj_id & 0xFF, (obj_id >> 8) & 0xFF)
    conv.emit(OP_EQ)
    raw = conv.raw_class_ids.get(obj_id)
    if raw is not None:
        load_var()
        conv.emit(OP_LDI, raw & 0xFF, (raw >> 8) & 0xFF)
        conv.emit(OP_EQ)
        conv.emit(OP_BOR)


def emit_var_class_bit_write(conv, load_var, obj_id: int, var_idx: int,
                             bit_num: int, set_val: int) -> None:
    """Conditionally write one object's class bit: `if (var == obj_id) bit = set_val`.

    SCUMM's setClass takes the object off a variable as happily as off a
    literal — `_classData[obj]` is a real array.  SCUMM64 stores each mutable
    class in a FIXED packed bit, so a variable object has no single slot, and
    such a setClass used to be dropped outright (room 18's LS_202 ties a rope
    to `Local[1]` and clears class 6 on it; the drop left the crack's climb
    gate shut forever).  The caller resolves which objects the variable can
    actually name — the ones the same room TESTS with that class — and emits
    one of these per candidate.

    BRANCHLESS on purpose: a jump would need a target inside this script, but
    room-local scripts are relocated into a combined room bytecode after
    conversion, so a raw backpatch here would not be relocated.  Instead the
    equality (0 or 1) is multiplied into the mask:

        set:    g = g | (eq * mask)
        clear:  g = g & (0xFFFF - eq * mask)      i.e. & ~(eq * mask)

    `load_var` is the caller's variable-loader (ls/oc `_emit_var_load` bound to
    the object ref); it must push exactly one value.
    """
    gid, bit_pos = bit_to_packed(var_idx, bit_num)
    mask = 1 << bit_pos
    conv.emit(OP_LDG, gid)                      # g
    if not set_val:
        conv.emit(OP_LDI, 0xFF, 0xFF)           # 0xFFFF (subtrahend base)
    # 0 - eq  ->  0x0000 / 0xFFFF, then AND the mask.  Not `eq * mask`: OP_MUL
    # was an 8-bit low-byte multiply until 2026-10-02 (1 * 0x2000 came out 0,
    # a silent no-op for every bit above 7).  It is int16 now, but the SUB/AND
    # form is the same size and avoids the 16-step multiply loop.
    conv.emit(OP_LDI, 0x00, 0x00)               # 0
    _emit_obj_match(conv, load_var, obj_id)     # eq (0 or 1)
    conv.emit(OP_SUB)                           # 0 - eq = 0x0000 / 0xFFFF
    conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
    conv.emit(OP_BAND)                          # 0 or mask
    if set_val:
        conv.emit(OP_BOR)                       # g | mask
    else:
        conv.emit(OP_SUB)                       # 0xFFFF - mask = ~mask
        conv.emit(OP_BAND)                      # g & ~mask
    conv.emit(OP_STG, gid)


def var_class_read_candidates(class_bit_map, class_val: int, remap) -> list:
    """Objects a VARIABLE-object classOfIs on `class_val` may need to answer
    from a runtime bit instead of the static ROM class table.

    The set is every object class_alloc gave a bit for this base class — the
    variable could name any of them, and for exactly those objects the bit,
    not `class_table.bin`, is the live value.  Returns
    [(compact_obj_id, var_idx, bit_num)] deduped per object, sorted for
    deterministic output.
    """
    base = class_val & 0x7F
    seen = {}
    for (obj, cls), (var_idx, bit_num) in class_bit_map.items():
        if (cls & 0x7F) != base:
            continue
        seen.setdefault(obj, (var_idx, bit_num))
    return [(remap(o), v, b) for o, (v, b) in sorted(seen.items())]


def emit_var_class_bit_read_override(conv, load_var, candidates,
                                     class_val: int) -> None:
    """Correct a runtime OP_CLASSOFIS result from the packed class bits.

    The twin of emit_var_class_bit_write, and it exists for the same reason.
    A mutable class lives in a fixed packed Var bit; `class_table.bin` in cart
    ROM holds only the BOOT value, and eval_classofis has no way to reach the
    bit.  With a LITERAL object the reader resolves to the bit directly
    (emit_bit_read); with a VARIABLE object it fell back to OP_CLASSOFIS and
    read the stale ROM answer.

    That is how the ghost-ship hatch stayed locked after the key unlocked it:
    the key's OC cleared 784.6 (Var[171] bit 0), but SC_025 re-tests the lock
    as `classOfIs(Local[0], 6)` — a variable — so it read bit 5 of the ROM row
    and printed "Hmm.  This door appears to be locked." forever.  Same shape
    for the cannibal-village door (303) and the hut door (314).

    Emits, with the static answer already on the stack:

        S = static
        for each (cand, bit):
            m = 0 - (obj == cand)          # 0x0000 / 0xFFFF
            S = (S & ~m) | (runtime & m)
        push S

    `runtime` is normalised to 0/1 with the SAME polarity as the static answer
    (class byte bit 7 set → "class IS set", clear → "class is NOT set"), so
    the caller's JZ/JNZ contract is untouched.

    Branchless for the same reason as the write twin: room-local scripts are
    relocated into a combined room bytecode after conversion, so a jump
    backpatched here would not be relocated.  `load_var` must push exactly one
    value and is re-run per candidate, so it must not read CONV_SCRATCH_1/2 —
    the caller checks that before calling.
    """
    S, T = CONV_SCRATCH_1, CONV_SCRATCH_2
    want_set = bool(class_val & 0x80)
    conv.emit(OP_STG, S)                        # S = static answer
    for cand, var_idx, bit_num in candidates:
        gid, bit_pos = bit_to_packed(var_idx, bit_num)
        mask = 1 << bit_pos
        # T = 0 - (obj == cand)  ->  0x0000 / 0xFFFF.  OP_SUB rather than
        # `eq * mask` (see emit_var_class_bit_write for why).
        conv.emit(OP_LDI, 0x00, 0x00)
        _emit_obj_match(conv, load_var, cand)
        conv.emit(OP_SUB)
        conv.emit(OP_STG, T)
        # S & ~T
        conv.emit(OP_LDG, S)
        conv.emit(OP_LDI, 0xFF, 0xFF)
        conv.emit(OP_LDG, T)
        conv.emit(OP_SUB)                       # 0xFFFF - T = ~T
        conv.emit(OP_BAND)
        # runtime & T
        conv.emit(OP_LDG, T)
        conv.emit(OP_LDG, gid)
        conv.emit(OP_LDI, mask & 0xFF, (mask >> 8) & 0xFF)
        conv.emit(OP_BAND)                      # 0 or mask
        conv.emit(OP_LDI, 0x00, 0x00)
        conv.emit(OP_NE if want_set else OP_EQ)  # -> 0/1, static polarity
        conv.emit(OP_BAND)
        conv.emit(OP_BOR)
        conv.emit(OP_STG, S)
    conv.emit(OP_LDG, S)


# --- doSentence(STOP) ------------------------------------------------------
#
# ScummVM o5_doSentence(0xFE): drop the queued sentence, stopScript(
# VAR_SENTENCE_SCRIPT), and let the CALLER continue.  The VM implements that
# as OP_DO_SENTENCE with the game's live sentence verb == $FE (vm_rom.c,
# GS_SENT_VERB_ADDR from game.json "sentence_vars".verb: MI1 Var[107], Indy3
# Var[59]), but that global is the game's own (MI1's SC_004 builds clicks
# from it, SC_003 reads it), and SCUMM's STOP never touches it.  So save it
# on the eval stack around the cancel; the STOP path neither yields nor
# touches the stack.
#
# This matters because MI1's cutscene-start script SC_018 opens every
# cutscene (arg != 2) with doSentence(STOP).  When ls.py dropped it, a
# sentence already walking the ego carried on through the cutscene: part 4's
# ghost scene in room 35 interrupts the "walk back toward the church" sentence
# from archway 458, and the sentence then ran archway 459's handler and loaded
# room 34 instead.
def emit_sentence_stop(conv):
    verb = _gc_np.sentence_var('verb')
    if verb is None:
        raise SystemExit("doSentence(STOP) needs game.json sentence_vars.verb "
                         "(the VM signals the cancel through it)")
    conv.emit(OP_LDG, verb)                     # save the live verb
    conv.emit(OP_LDI, 0xFE, 0x00)
    conv.emit(OP_STG, verb)
    conv.emit(OP_DO_SENTENCE)                   # $FE -> cancel, continue
    conv.emit(OP_STG, verb)                     # restore it


# --- Cutscene begin/end arg staging (ScummVM cutSceneData semantics) -------
#
# SCUMM's beginCutscene(args) stores args[0] in cutSceneData[stackPtr] and
# passes it to VAR_CUTSCENE_START_SCRIPT; endCutscene pops it and passes it
# to VAR_CUTSCENE_END_SCRIPT.  MI1's begin/end scripts (SC_018/SC_019)
# branch on that arg: arg 2 (closeups) skips the sentence reset, arg 3
# ("script manages the camera/room itself", e.g. SC_117 hellcliff) skips
# the trailing followCamera(ego).  SCUMM64's OP_CUTSCENE/OP_ENDCUTSCENE
# dispatch those scripts but have no engine-side arg storage — previously
# the arg was DROPPED, so SC_018/SC_019 read stale Global[20] as Local[0]
# and misbranched at every cutscene boundary (stray followCamera bounced
# the player out of closeups / restarted the hellcliff sequence on skip).
#
# Because every cutscene/end_cutscene pair in the corpus is script-local
# and literal (verified: 249 begins, 0 unbalanced scripts), the
# converter can do the cutSceneData bookkeeping STATICALLY: track a
# per-script arg stack at convert time and stage the matching arg into
# Global[20] (the script-arg slot the dispatched script's prologue copies
# to Local[0]) immediately before both opcodes.  Zero engine bytes, zero
# new RAM.  The ESC-skip path is covered too: override targets are labels,
# and the staging is emitted as part of the end_cutscene instruction, so a
# skip that jumps to the label still executes it.

_CUTSCENE_ARG_GLOBAL = 20


# ---------------------------------------------------------------------------
# Prologue-free global scripts and their script-level argument delivery.
#
# SCUMM64 passes startScript args through Global[20..24]; the callee copies them
# into Local[0..] with a converter-injected prologue (build_global_scripts.py).
# Two global scripts are deliberately prologue-free, because the ENGINE writes
# their locals for them:
#   * VAR_SENTENCE_SCRIPT's target (script 2) — verb_dispatch.s /
#     vm_tick_phase1.s write Local[0..2] = verb/objA/objB straight into the
#     slot they just allocated.
#   * the chainScript target (script 3) — chainScript INHERITS the caller's
#     locals, so a prologue would overwrite them.
# An unconditional prologue would clobber both.
#
# But a *script* may also start those scripts with arguments, and then there
# is nothing to deliver them: `startScript(2, [verb, objA, objB])` staged
# Global[20..22] and script 2 ran with Local[0..2] = 0,0,0.  That is exactly
# the room-18 (the crack) bug — its LS_203 is installed as VAR_SENTENCE_SCRIPT
# and re-launches script 2 with the sentence, so EVERY click there reached
# script 2's reach gate as getDist(ego, 0) = 254 and answered "I can't reach
# it."  Script 3 has the same hole; it merely hides it, because its own first
# instruction is `if (Local[0] == 0) Local[0] = Var[107]`.
#
# Fix: give these scripts a prologue GATED on SCRIPT_ARGS_FLAG, which only the
# startScript call sites set (ls.py / oc.py) and which the prologue clears as
# it consumes it.  The engine's dispatch never sets it, so the engine path is
# byte-for-byte unchanged; chainScript never sets it either, so inheritance is
# unchanged.  OP_START_GLOBAL runs the callee nested and synchronously, so the
# flag is set and consumed inside one opcode — no window for a stale flag.
#
# The counts are the SCUMM arity of each script, NOT the highest Local[] each
# reads: script 2 takes (verb, objA, objB) and uses Local[3..4] as its own
# scratch, which SCUMM leaves zeroed.
#
# Which scripts these are is GAME data (patches.json "prologue_free_scripts",
# {script: argc}); it was the MI1 literal {2: 3, 3: 1} here until 2026-10-08,
# and in Loom scripts 2/3 are the cutscene hooks, whose argument the ENGINE
# stages (OP_CUTSCENE / OP_ENDCUTSCENE, cutSceneData above) without the flag
# — so they ran with Local[0] = 0 and SC_2/SC_3 never hid/redrew the distaff
# (plan_loom_ega_v3.md M5.8).
from scumm2mi64 import game_config as _gc_np   # noqa: E402
NO_PROLOGUE_SCRIPT_ARGC = _gc_np.int_keyed('prologue_free_scripts')
NO_PROLOGUE_SCRIPTS = frozenset(NO_PROLOGUE_SCRIPT_ARGC)

# Global that flags "a script staged args in Global[20..] for a prologue-free
# callee".  Claimed in global_registry.py: unreferenced by any MI1 .dmp script
# (script_scan whole-game scan), unassigned in ScummVM's v4/v5 VAR_ table, and
# below every indexed-array base in the corpus (lowest is 73) so no
# Var[base+i] shadow can reach it.
SCRIPT_ARGS_FLAG = _gspace.SCRIPT_ARGS_FLAG   # MI1: 41

# First Var[] of the startScript/chainScript arg window (global_space
# arg_staging; engine-fixed at 20 until the engine side is generated).
ARG_BASE = _gspace.ARG_BASE


def _cutscene_arg_value(inst) -> int:
    """First cutscene arg as a literal int (0 when absent; warn+0 if not
    statically known — the engine-side fallback is then 'stale G20',
    i.e. the pre-fix behavior, for that one site)."""
    args = inst.get('args') or []
    if not args:
        return 0
    a = args[0]
    if isinstance(a, int):
        return a
    if isinstance(a, dict) and a.get('type') == 'literal':
        return int(a.get('value', 0))
    print(f"    WARNING: cutscene arg not a literal ({a!r}) — staging 0")
    return 0


def _cutscene_stack(conv):
    st = getattr(conv, 'cutscene_arg_stack', None)
    if st is None:
        st = []
        conv.cutscene_arg_stack = st
    return st


def emit_cutscene_begin(conv, inst):
    arg = _cutscene_arg_value(inst)
    _cutscene_stack(conv).append(arg)
    conv.emit(OP_LDI, arg & 0xFF, (arg >> 8) & 0xFF)
    conv.emit(OP_STG, _CUTSCENE_ARG_GLOBAL)
    conv.emit(OP_CUTSCENE)


def emit_cutscene_end(conv):
    st = _cutscene_stack(conv)
    if st:
        arg = st.pop()
    else:
        print("    WARNING: end_cutscene without matching cutscene — staging 0")
        arg = 0
    conv.emit(OP_LDI, arg & 0xFF, (arg >> 8) & 0xFF)
    conv.emit(OP_STG, _CUTSCENE_ARG_GLOBAL)
    conv.emit(OP_ENDCUTSCENE)


# MI64 opcodes (matching vm_rom.c)
OP_NOP = 0x00
OP_LDI = 0x10
OP_LDG = 0x0A
OP_STG = 0x15
OP_ADD = 0x1B
OP_SUB = 0x2C  # Moved from 0x1C to keep $1C for the sound opcode (OP_SOUND_CMD)
OP_MUL = 0x1D
OP_EQ = 0x20
OP_NE = 0x21
OP_LT = 0x22
OP_GT = 0x23
OP_JMP = 0x18
OP_JZ = 0x03
OP_JNZ = 0x04
OP_YIELD = 0x80
OP_DELAY = 0x2E
OP_STOP = 0xA0
OP_LDROOM = 0x30
# OP_LDROOM's room operand is an inline immediate, so SCUMM's VARIABLE form
# (0xF2, `loadRoom(Local[0])`) has nowhere to put a runtime value.  Rather than
# spend a new opcode — Bank 17 has 7 bytes free — the converter stages the
# value into LDROOM_VAR_SCRATCH immediately before the opcode and writes this
# sentinel in the room byte; the Bank-18 body (vm/conv_vmops.c
# conv_vm_ldroom_impl) resolves it before anything else reads VM_PENDING_ROOM.
# $FF is not a reachable room id: real ids run 1..98 and the pseudo-room
# aliases stop at 220.  Two sites game-wide — SC_106 (the hell maze's
# wrong-cave re-roll) and SC_125 (the church/crypt switch) — and both were
# SILENTLY DROPPED before 2026-09-16, which left SC_106's loadRoom(0) blank
# with no return trip: a permanent black screen on every wrong cave.
LDROOM_ROOM_VAR = 0xFF
# Stage loadRoomWithEgo's walk destination for the OP_LDROOM that follows it.
# Replaces two `LDI imm; STG n` pairs that wrote SCUMM globals 252/253 — both
# _global_remap TARGETS (SCUMM Var[142]/Var[144]).  Var[144] is MI1's banana
# counter, so every loadRoomWithEgo was corrupting live game state.
# See vm_rom.c's OP_SET_EGO_WALKTO handler and game.c handle_room_change().
OP_SET_EGO_WALKTO = 0x2F
OP_WALKTO_BASE = 0x1E  # Base opcode - high bits encode var params (bit7=actor, bit6=x, bit5=y)
OP_PRINT = 0x50
OP_PRINTEGO = 0x52
OP_PRINT_BASE = 0x14
# print with var-encoded actor (SCUMM bit-7 param flag on OP_PRINT_BASE).
# 4 bytes: opcode, var_idx_lo, var_idx_hi, msg_id.  Emitted for
# `print(Var[n], [Text(...)])` so the VM stages the real speaker into
# VM_MSG_ACTOR (talk-anim + talk-color attribution).  Before 2026-07-23
# these lines fell back to legacy OP_PRINT, which left a stale speaker in
# the mailbox — ego mouth-flapped other actors' off-screen lines.
# Dispatched by the same handler via `(CACHED_OP & 0x7F) == OP_PRINT_BASE`.
OP_PRINT_BASE_VAR = 0x94
OP_PRINTEGO_SCUMM = 0xD8
# Message-id high-byte prefix (oversized-global-script support, SC_056).
# 2 bytes: opcode, hi.  Emitted ONLY when a following PRINT_BASE / VERB_SETNAME
# / DIALOGUE_ADD references a message index >= 256 (the converter caps the
# normal operand at 1 byte).  The VM latches <hi> into a sticky register that
# the next message-carrying opcode combines with its 1-byte lo operand.  No
# existing script emits this, so all other scripts stay byte-identical.
# Value 0x57: free; low-5-bits (0x17) avoid every var-base handler
# (0x53 was rejected — its 0x13 base collides with ACTOROPS var-encoding,
# caught by tools/checks/check_opcode_map.py).
OP_MSGHI = 0x57
# print actor=254 with explicit cell position — used for static "in-bitmap"
# labels like the room-63 dance-map text. Renders via bmptext_string at
# (col, row), no auto-clear; the room change naturally wipes it on exit.
# 5 bytes: opcode, col (0-39), row (0-24), color (0-15), msg_id.
# Opcode chosen to avoid SCUMM v5 var-encoding clusters: 0x42 was
# getActorElevation in SCUMM, unused in SCUMM64. The dispatcher's OP_BOR
# (0x02) check is exact-equality so 0x42 doesn't alias it.
OP_PRINT_AT = 0x42
# Narrator text (print(255)) that asks for a row other than the default rides
# OP_PRINT_AT with this sentinel in the col field: "centre me, and render as a
# normal message (wrap + save/restore + dismiss timer) rather than a permanent
# in-bitmap label".  The actor-254 branch clamps col to 0..39, so 0xFF can
# never collide with a real column.  See the actor-255 branch in ls.py and the
# MSG_TYPE_PRINT_AT dispatch in game.c.
PRINT_AT_CENTERED = 0xFF
# Bitmap row SCUMM64 has always drawn messages on (ui.h UI_MESSAGE_ROW + 1); a
# narrator print resolving to this row keeps emitting the 2-byte OP_PRINT.
NARRATOR_DEFAULT_ROW = 1
# White — what bmptext_message() has always used.  SCUMM's Color() is not
# honoured yet; wiring it up is a separate change.
NARRATOR_COLOR = 1
# SCUMM Color() values are EGA palette indices; the C64 numbers its palette
# differently (EGA 5 magenta is C64 5 GREEN).  Same best-fit table as the
# runtime ACTOROPS TalkColor LUT in vm_rom.c — keep the two in step.  Applied
# at build time to print(254) label colours, which are always literals.
EGA_TO_C64 = (0, 6, 5, 3, 2, 4, 9, 15, 11, 14, 13, 3, 10, 10, 7, 1)
OP_ACTOROPS_BASE = 0x13
OP_INCG = 0x17
OP_DECG = 0x19
OP_LE = 0x24
OP_GE = 0x25
OP_AND = 0x26  # RETIRED 2026-10-19: no VM handler; never emit
OP_OR = 0x27  # RETIRED 2026-10-19: no VM handler; never emit
OP_NOT = 0x28  # RETIRED 2026-10-19: no VM handler; never emit
OP_BAND = 0x01   # Bitwise AND: pop a,b; push (a & b)
OP_BOR = 0x02    # Bitwise OR: pop a,b; push (a | b)
OP_WAIT = 0xAE
OP_CALL = 0x2A
OP_CALL_BG = 0x63   # Start script, freeze-proof (SCUMM startScriptQuick/F flag)
# RECURSIVE startScript variants (SCUMM opcode bit 0x40): same 4-byte layout
# (op, off_lo, off_hi, script_num) but the VM skips the duplicate-kill so
# multiple instances of the same script id COEXIST — ScummVM runScript does
# `if (!recursive) stopScript(script)`.  MI1 uses this for per-instance
# ambient loops (jail cells x3, hellcliff fires x4, bar patron ping-pongs,
# mansion dog feeds x5); without it every re-start killed the prior instance
# and only the LAST animated.
# Values: low-5-bits 0x0A/0x03 are not var-form dispatch bases and neither
# byte is claimed elsewhere — validated by tools/checks/check_opcode_map.py.
OP_CALL_REC = 0xAA
OP_CALL_BG_REC = 0xE3
OP_RAND = 0x16
OP_RAND_V = 0x96    # getRandomNumber with max popped from eval stack
                    # (1 byte, matches ScummVM v5 PARAM_1=var form of o5_getRandomNr).
                    # Emitted by ls.py when the IR's get_random max is a variable;
                    # vm_rom.c's OP_RAND handler branches on the bit-7 flag.
OP_DIV = 0x1A
OP_NEG = 0x29  # RETIRED 2026-10-19: no VM handler; never emit
OP_DUP = 0x0C
OP_DROP = 0x0D
# Runtime twin of _scale_x: pop a SCUMM-scale X, push the SCUMM64-scale X.
# Needed only where the value is produced by the ENGINE at run time and so
# cannot be halved at build time — VAR_CAMERA_POS_X (Var[2]), which game.c
# keeps in SCUMM units for ScummVM parity.  ls.py emits it from
# _scale_x_expr_ops; see vm/vm_rom.c OP_XSCALE.
OP_XSCALE = 0x08

OP_MOD = 0x1F
OP_VERBOP = 0x3A  # RETIRED 2026-10-19: no VM handler; never emit
OP_PICKUP = 0x33
OP_GETOWN = 0x31
OP_SETOWN = 0x32
OP_FINDOBJ = 0x34  # RETIRED 2026-12-17: no VM handler; findObject always emits OP_FINDOBJ_V
OP_FINDOBJ_V = 0x72   # Var-coords variant: op + x_var_idx(2) + y_var_idx(2) = 5 bytes
# actorFromPos (SCUMM o5_actorFromPos, 0x15/0x55/0x95/0xD5): which ACTOR is at
# a screen position.  Var-coords only — every call site in MI1 passes
# VAR_VIRT_MOUSE_X/Y — so there is no literal form to feed.  Layout mirrors
# OP_FINDOBJ_V: op + x_var_idx(2) + y_var_idx(2) = 5 bytes.
OP_ACTORFROMPOS_V = 0x3C   # NOT 0x35: vm_rom.c OP_GETINVCOUNT owns that byte

# getActorCostume (SCUMM o5_getActorCostume, 0x71/0xF1) — ScummVM Actor::_costume.
# SCUMM64 had no opcode at all, so all 20 call sites were silently dropped: 18 ask
# about the ego, and the two that do not are room 021's monkey (LS_204 will only
# accept a GIVE while it reads 6) and room 078's actor 9.
OP_GETACTCOSTUME = 0x56
OP_GETACTCOSTUME_V = 0xD6
OP_SETSTATE = 0x07
OP_DRAW_OBJECT = 0x05   # drawObject(obj, x, y): reposition obj hit-box (6 bytes total)
OP_GETSTATE = 0x0F
OP_LDL = 0x0B
OP_STL = 0x06
OP_GETACTX = 0x43
OP_GETACTY = 0x44
OP_GETACTX_V = 0xC3  # getActorX var-form: actor via Global[var_idx] (3 bytes)
OP_GETACTY_V = 0xC4  # getActorY var-form: actor via Global[var_idx] (3 bytes)
# 0x45/0xC5 were OP_LDBITVAR (literal bit-variable read).  Its VM dispatch
# came out 2026-05-17 as unreachable -- bit reads are emitted by
# util.emit_bit_read, never as this opcode -- and the pair was reclaimed
# 2026-09-16 for getActorFacing (see docs/known_limitations.md).
OP_GETACTFACING = 0x45    # getActorFacing: 2 bytes (op, actor_id); GETACTOR query=7
OP_GETACTFACING_V = 0xC5  # Var-actor variant; 3 bytes: op, var_lo, var_hi.
OP_SETOBJNAME = 0x46
# Inventory queries (vm_rom.c; MAIN svc_invcount / svc_findinv).  An operand
# byte of $FF is popped from the eval stack instead (findInventory: index
# first, then actor).  FINDINV's index is SCUMM's 1-based n.
OP_GETINVCOUNT = 0x35     # 2 B: op actor            -> push count
OP_FINDINV = 0x3D         # 3 B: op actor index      -> push obj id
INV_OPERAND_POP = 0xFF
# Verb-label template escapes: the byte
# after each is a SCUMM64 global index; the renderer draws the label of the verb
# in Var[n] (getVerb) or the name of the object in Var[n] (getName).  Mirror
# game/verb_labels.s / pers/mi1/ui_sentence.s VERB_LABEL_GETVERB/GETNAME.
VERB_LABEL_GETVERB = 0x02
VERB_LABEL_GETNAME = 0x03
# The same escapes inside OP_LOADSTR_LIT's text:
# vm_fetch.s _vm_op_loadstr_lit expands them into STRING_LOAD_BUF, plus GETINT
# (Var[n] as a decimal number).
MSG_TPL_GETVERB = VERB_LABEL_GETVERB
MSG_TPL_GETNAME = VERB_LABEL_GETNAME
MSG_TPL_GETINT = 0x04
MSG_TPL_GETSTRING = 0x05   # + SCUMM string slot: its text in the string store
# 0x47 was OP_STBITVAR (literal bit-variable write), unreachable since
# 2026-05-17 like OP_LDBITVAR; reclaimed 2026-10-05 for walkActorToActor's dist.
OP_WALKDIST = 0x47        # 2 bytes (op, mi64_dist): prefix to the WALKOBJ it qualifies
OP_WALKOBJ_BASE = 0x36
OP_PUTACT_BASE = 0x0E
OP_CUTSCENE = 0x40
OP_ENDCUTSCENE = 0xC0
OP_BEGINOVERRIDE = 0x58
OP_ENDOVERRIDE = 0x59
OP_STARTOBJ = 0x37
OP_STARTOBJ_V = 0x6F  # Variable-verb startObject: pops verb (top), obj from stack
# Sound: both EXACT-match, fixed 4 bytes.
# First param byte: bits 0-2 = command (SND_CMD_* below), bit 7 = id operand
# is a global var index (id_lo = SCUMM64 var idx) instead of a 16-bit immediate.
OP_SOUND_CMD = 0x1C     # $1C subop id_lo id_hi
OP_SOUND_QUERY = 0x3F   # $3F flags id_lo id_hi -> push isSoundRunning(id)
SND_CMD_START = 0
SND_CMD_STOP = 1
SND_CMD_STOPALL = 2
OP_FACEACTOR_BASE = 0x09
OP_ANIMCOSTUME_BASE = 0x11
OP_DIALOGUE_BEGIN = 0xB0
OP_DIALOGUE_ADD = 0xB1
OP_DIALOGUE_WAIT = 0xB2  # RETIRED 2026-10-19: no VM handler; never emit
OP_DIALOGUE_END = 0xB3
OP_DIALOGUE_ADD_DYN = 0xB4  # Dynamic-text dialogue choice (1 byte; pops
                            # choice_id from eval stack; text comes from
                            # STRING_LOAD_BUF set by a prior OP_LOADSTR_LIT).
OP_PRINT_DYN_VAR = 0xB7     # Dynamic-text actor speech (1 byte; pops actor_id
                            # from eval stack; text comes from STRING_LOAD_BUF).
OP_WALKTOACTOR = 0xB5
OP_PANCAMERA = 0x12
OP_SETCAMERA = 0x38
# x word of OP_PANCAMERA / OP_SETCAMERA meaning "pop x from the eval stack"
# (vm_rom.c cam_x_operand tests x_hi == $FF; util.emit_camera_x_var).
CAM_X_FROM_STACK = 0xFFFF
OP_ROOMSCROLL = 0x39
OP_FOLLOWCAM = 0x3B
OP_SETSCREEN = 0x74  # setScreen(top, bottom): viewport bounds.  In SCUMM64
                     # this only toggles room_fullscreen — bottom>=200
                     # suppresses the UI, otherwise normal game-area mode.
                     # SCUMM emits per-cutscene; MI1 boot uses (0,200) for
                     # the intro/credits and (0,144) for normal gameplay.
                     # 3 bytes: op + top(B) + bottom(B).
OP_START_GLOBAL = 0x2B
OP_START_SCRIPT_V = 0x73  # Var-form startScript: pop 16-bit script_num from
                          # eval stack. Used when startScript's ID is a runtime
                          # variable (literal IDs go through OP_CALL/OP_START_GLOBAL).
                          # 1 byte. script_num >= 200 → bundle LS table; < 200 → global.
OP_IS_SCRIPT_RUNNING_V = 0x77  # Var-form isScriptRunning: pop 16-bit script_num
                               # from eval stack, push 1/0 (running/not). 1 byte.
                               # Complement to OP_START_SCRIPT_V — any SCUMM
                               # `isScriptRunning(VarN)` needs this.
OP_IS_SCRIPT_RUNNING = 0x41
OP_SETSTATE_VAR = 0x48
# drawObject(<var obj>, x, y) — the REPOSITION form for a variable object.
# Pops obj_id from the eval stack (same as OP_SETSTATE_VAR), then x/y inline.
# MI1's hell maze LS_213 parks a piece belonging to the other half with
# drawObject(Local[0],100,0); without this it lowered to a draw-in-place.
OP_DRAW_OBJECT_V = 0x54
# --- setState VALUE sentinels (operand values, not opcodes) ----------------
# Visible object states are 0..15, so the high byte values are free to carry
# "which SCUMM opcode did this setState come from" to the engine:
#   $FE/$FF  class-24 untouchable set/clear (vm_fetch.s -> conv_untouch.s)
#   $FD      drawObject (vm_fetch.s -> conv_set_state.s -> conv_drawfamily.s):
#            apply state 1 AND first reset to 0 every object in the room whose
#            hit-box rectangle is identical to this one's, mirroring ScummVM
#            o5_drawObject's trailing same-bbox sweep.  A plain setState must
#            NEVER use this — o5_setState does no such sweep.  Without it the
#            stacked frame-object animation idiom
#            (`if getState(frame)==0 drawObject(frame)`) latches every frame at
#            state 1 after one pass and freezes (room 31's torches).
STATE_DRAWOBJ = 0xFD
OP_GETSTATE_VAR = 0x4A
OP_SETOWN_VAR = 0x4B
OP_GETOWN_VAR = 0x4C
OP_PICKUP_VAR = 0x4D
OP_CHAIN_LOCAL = 0x4F
OP_CHAIN_GLOBAL = 0x5A
OP_DO_SENTENCE = 0x5B
OP_DO_SENTENCE_ARGS = 0x55  # doSentence(verb,objA,objB) explicit args: set Var107/108/109
OP_ACTOR_CLASS = 0x9C  # setClass/classOfIs of an actor class: 0x9C c (2 B), actor popped (util.emit_actor_class)
OP_SAVE_VERBS = 0x9B  # saveRestoreVerbs: 0x9B sub a b c (5 B): sub 1 save / 2 restore / 3 delete verbs a..b under save id c (ScummVM o5_saveRestoreVerbs; patches.json verb_save_restore)
                            # + pending, then continue (NOT stop). For the
                            # doSentence;waitForSentence idiom (room-48 cable
                            # crossing LS_207). 6 bytes: 4E verb aLo aHi bLo bHi
OP_GET_VERB_ENTRY = 0x5D
OP_GETACTROOM = 0x5E
OP_GETDIST = 0x5C
OP_PUTACTINROOM = 0x5F
OP_PUTACTINROOM_V = 0xDF  # Var-actor variant; 4 bytes: op, var_lo, var_hi, room
OP_PUTACTINROOM_LV = 0x78 # Lit-actor, var-room; 4 bytes: op, actor_lit, room_var_lo, room_var_hi
OP_PUTACTINROOM_VV = 0x79 # Var-actor, var-room; 5 bytes: op, actor_var_lo, actor_var_hi, room_var_lo, room_var_hi

# loadString (SCUMM string_ops sub-op 1).  Variable-length:
#   opcode (1) + slot (1) + len (1) + text_bytes[len]
# Engine writes text into STRING_LOAD_BUF and STRING_LOAD_LEN.  Slot is
# recorded but currently only slot 24 (MI1's insult-fight slot) is used;
# other slots no-op until the multi-slot follow-up lands.
OP_LOADSTR_LIT = 0x7B

# Glyph print / drawBox for games with game.json "label_font" (Loom; see
# scumm2mi64/glyph_print.py, plan_loom_ega_v3.md M5.4/M5.5).  Pushes first:
#   x y colour [obj]  OP_PRINT_GLYPH flags len text[len]   (3 + len bytes)
#   x1 y1 x2 y2 colour  OP_DRAW_BOX                        (1 byte)
# 0xB8/0xB9 sit outside every var-base family (tools/checks/check_opcode_map.py).
OP_PRINT_GLYPH = 0xB8
OP_DRAW_BOX = 0xB9

# Slot-0 text position (scumm2mi64/text_slot.py):  [x y]  OP_TEXT_SLOT flags
# (2 bytes).  Outside every var-base family.
OP_TEXT_SLOT = 0xBA

# soundKludge (iMUSE):  [args]  OP_SOUND_KLUDGE n
# (2 bytes), n = pushed 16-bit args, args[0] deepest.  Outside every var-base
# family.  Only games declaring dialect.sound_kludge emit it.
OP_SOUND_KLUDGE = 0xBB
# copyString(dst, src) on a string-store game (patches.json
# string_slots.store):  BC dst src  (3 bytes).
OP_STR_COPY = 0xBC
# A room message as a template:  BD msg
# (2 bytes; OP_MSGHI prefix for msg >= 256).  Bank 17 fetches room message
# `msg` and expands it into STRING_LOAD_BUF, as OP_LOADSTR_LIT does its
# inline text -- a template print costs 2 bytes, the text one message.
OP_LOADSTR_MSG = 0xBD

# Runtime-indexed bit-variable read: pops index, pushes Bit[bit_base + index].
# Encoding:
#   opcode (1) + bit_base_lo (1) + bit_base_hi (1)   = 3 bytes
# SCUMM `move Var[N] = Var[(0x8000+B) + index]` is a bit-array read of
# Bit[B + index]; the converter sees this as `{type: indexed, base: 0x8000+B,
# index: ...}` and emits this opcode with bit_base = B.  SC_157 / SC_158
# (insult-fight pool builder) use this pattern to check learned-insult bits.
OP_LDBITVAR_V = 0x7C

# Runtime-indexed bit-variable WRITE: pops index, pops value, sets
# Bit[bit_base + index] to (value != 0 ? 1 : 0).
# Encoding:
#   opcode (1) + bit_base_lo (1) + bit_base_hi (1)   = 3 bytes
# Stack order: [..., VALUE, INDEX] — index on top (mirrors OP_STA_INDEXED).
# SC_80 (sword teacher's "learn insult" script) does
#   `Bit[140 + Var[239]] = 1` to mark insult N as learned, and
#   `Bit[181 + Var[239]] = 1` to mark its response as known.
# SC_77 / SC_87 also need this for in-fight bookkeeping.
OP_STBITVAR_V = 0x7D

# SCUMM string_ops sub=4 (getStringChar): pop OFFSET, push str29_buf[OFFSET & $FF].
# 1-byte opcode, operands from the eval stack.
# MI1's insult-fight bookkeeping (SC_84) reads the per-pirate insult→reply
# mapping out of SCUMM string slot 29.  Slot 29 is backed by a dedicated
# 256-byte RAM buffer (_str29_buf in vm_fetch.s); slot id from the IR is
# ignored because no MI1 EGA script uses other byte-array slots in this way.
OP_STR_GETCHAR = 0x7E

# SCUMM string_ops sub=3 (setStringChar): pop OFFSET, pop VALUE, store
# str29_buf[OFFSET & $FF] = VALUE & $FF.  Stack order [..., VALUE, OFFSET].
# SC_001 boot populates the default mapping; SC_087 overlays per-pirate values.
OP_STR_SETCHAR = 0x7F

OP_SETBOXFLAGS = 0x60
OP_GETACTWALKBOX = 0x61
OP_GETACTMOVING = 0x75       # getActorMoving: 2 bytes (op, actor_id). Wait-for-result via GETACTOR channel, query=5.
OP_GETACTMOVING_V = 0xF5     # Var-actor variant; 3 bytes: op, var_lo, var_hi.
OP_STOP_SCRIPT = 0x62
OP_DELAY_VAR = 0x2D

# Indexed variable access (dialogue overhaul Phase 1)
# OP_LDG_INDEXED was originally 0x63, but that collides with OP_CALL_BG (also 0x63).
# The VM dispatch in vm_rom.c matched OP_CALL_BG first, leaving the LDG_INDEXED
# branch dead — converter-emitted LDG_INDEXED bytes were silently misinterpreted
# as freeze-proof CALL with garbage offset/script_num. Moved to 0x6D (free, and
# 0x6D & 0x1F = 0x0D does not collide with any masked opcode base).
OP_LDG_INDEXED = 0x6D  # Read vm_globals[base + stack_top]: 2 bytes (opcode, base)
OP_STG_INDEXED = 0x64  # Write vm_globals[base + stack_top]: 2 bytes (opcode, base)
OP_LDA_INDEXED = 0x65  # Read RAM array[stack_top]: 3 bytes (opcode, addr_lo, addr_hi)
OP_STA_INDEXED = 0x66  # Write RAM array[stack_top]: 3 bytes (opcode, addr_lo, addr_hi)
# SCUMM local arrays `Local[base + Var[i]]` (plan_loom_ega_v3.md M2.9b; VM body
# in Bank 18 ROMH, src/vm/conv_local_indexed.s).  5 bytes: op, base, ext_lo,
# ext_hi, ext_cnt.  Local[0..6] resolve to the slot's native locals; Local[7+]
# to ext + 2*(idx-7) while idx-7 < ext_cnt (else read 0 / write dropped).
# LDL: pop index, push value.  STL: stack [.., VALUE, INDEX].
OP_LDL_INDEXED = 0xA4
OP_STL_INDEXED = 0xA5
# Constant local arrays (one literal setVarRange, never written again; plan
# M2.9b option (a)): pop index, push table[index] (0 when index >= n).
# VARIABLE length 2 + 2n: op, n, word*n — util.instruction_size decodes it.
# n <= LDTAB_MAX: the VM re-anchors a streaming slot's 32-byte window at PC
# before running it, so the whole op must fit in 32 bytes.
OP_LDTAB = 0xA6
LDTAB_MAX = 14
# Local[7..MAX_LOCAL] (docs/archive/plan_vm_high_locals.md): 1 byte, first in every
# script whose top local is >= 7.  The VM gives the slot a frame (or waits
# there while the pool is full); OP_LDL/OP_STL with idx >= 7 then reach it,
# and OP_LDL/STL_INDEXED reach it through ext_hi = 0.
OP_LOCALS = 0xA7

# Dialogue overhaul Phase 3: cursor, verb, text opcodes
OP_CURSOR_ON = 0x67   # Show cursor + enable user input (1 byte)
OP_CURSOR_OFF = 0x68  # Hide cursor + disable user input (1 byte)
OP_VERB_OFF = 0x69    # Disable verb: pop verb_id from stack (1 byte)
OP_CLEAR_TEXT = 0x6A  # Clear text display (print actor=255) (1 byte)
OP_VERB_SETNAME = 0x6B  # Set verb button text: verb_id msg_id (3 bytes, Phase 5)
OP_DLG_PRINT_EGO = 0x6C  # Print ego's dialogue line from C-side stored msg_id (1 byte)
# Cursor soft (refcount) variants.
# Hard pair is OP_CURSOR_ON/OFF (0x67/0x68).  The soft pair MUST avoid var-form
# slots: 0x6E was PUTACT|0x60 (putActor var x+y) and 0x76 was WALKOBJ|0x40
# (walkActorToObject var obj).  The original 0x6E/0x76 choice collided with both,
# mis-decoding SC_111's road-return putActor as a 1-byte cursor op → stuck-in-
# road-49.  0x87/0x88 share the SAME low-5-bits family (0x07/0x08)
# as the safe 0x67/0x68 hard pair, which is not a var-base — the VM dispatches
# var-forms by (CACHED_OP & 0x1F) == base.
OP_CURSOR_SOFT_ON = 0x87   # CursorSoftOn / UserputSoftOn:  VAR_CURSORSTATE++ + VAR_USERPUT++ (1 byte)
OP_CURSOR_SOFT_OFF = 0x88  # CursorSoftOff / UserputSoftOff: VAR_CURSORSTATE-- + VAR_USERPUT-- (1 byte)
OP_CLASSOFIS = 0x70  # classOfIs: pop obj_id, count, cls1..clsN → push 1/0 (wait-for-result)
OP_WALKSPEED = 0x71  # setActorWalkSpeed(ego): 3 bytes (op, scumm_sx, scumm_sy). VM halves
                     #   both to game-scale and writes to $CFC8/$CFC9 (ego-only MVP).

# Phase 3 (SC_001 native boot): OP_VERB_OPS is the sub-op dispatcher used by
# SC_022 to define every verb button/inventory slot/sentence/connector.
# Encoding: opcode (0x7A), sub_op (1 B), [payload...]. Every sub-op POPs
# verb_id from the eval stack first. The converter emits one LDI/LDG per
# sub-op so each call is stateless (no held "current verb" register).
# Storage of the per-slot state lives in verb_table[] at $CB42.
OP_VERB_OPS = 0x7A
VERB_NEW       = 0x09  # 2 B (op + sub): pop verb_id, init slot (clear flags/x/y/text)
VERB_TEXT      = 0x02  # 3 B (op + sub + msg_id): set verb label
VERB_TEXT_INLINE = 0x24   # 4+len B (op + sub + label + len + bytes[len]): a kept
                          #   label's text inline, copied by Bank 17 into the label
                          #   store within the opcode
VERB_TEXT_NAMEVAR = 0x22  # 3 B (op + sub + var): label = getName(Var[var]) at draw
                          #   time (MI1 SC_009's inventory verbs)
VERB_COLOR     = 0x03  # 3 B (op + sub + color): set base text color
VERB_HICOLOR   = 0x04  # 3 B (op + sub + color): set global UI hi-color (not per-slot)
VERB_SETXY     = 0x05  # 4 B (op + sub + x + y): literal pixel coords
VERB_SETXY_VAR = 0x25  # 4 B (op + sub + x_var_idx + y_var_idx): var-form coords
VERB_ON        = 0x06  # 2 B (op + sub): set on-flag
VERB_OFF_SUB   = 0x07  # 2 B (op + sub): clear on-flag (parallel to OP_VERB_OFF=0x69)
VERB_DIMCOLOR  = 0x10  # 3 B (op + sub + color): set global UI dim-color (not per-slot)
VERB_DIM       = 0x11  # 2 B (op + sub): ScummVM SO_VERB_DIM (curmode 2): drawn in the dim colour, not clickable
VERB_KEY       = 0x12  # 3 B (op + sub + key): store shortcut byte (no-op storage)
# Image verbs (plan_loom_ega_v3.md M5.1): bind a verb-image catalog entry if the
# object belongs to the current room (ScummVM setVerbObject); drawn by the
# MAIN-side svc_verbimg (game/ui_verbimg.s), only on GAME_HAS_IMAGE_VERBS games.
VERB_IMAGE     = 0x01  # 4 B (op + sub + obj_lo + obj_hi): literal object
VERB_IMAGE_VAR = 0x21  # 4 B (op + sub + gid + 0): object = Var[gid]
VERB_CENTER    = 0x13  # 2 B (op + sub): set center-flag

# Pragmatic compatibility mapping (RETIRED 2026-05-26).
# The MI1 bar-pirate closeup conversations (SC_088/089/090) used to be mapped
# directly to a closeup room load (startScript(N) -> LDROOM), dropping the
# global script's own loadRoom + conversation setup.  That was paired with
# building rooms 79/81/82 with `--entry SC_0xx`, which relied on the fragile
# first_stop_offset heuristic in convert_scripts.py.  The conversation only
# ever worked by accident (a loadRoom spawn-X operand byte == OP_STOP), and
# broke when loadRoom gained the FFFF spawn-at-object sentinel.
#
# The faithful path now works: SC_088/089/090 are present and complete in the
# global ROM (each does its own LDROOM + START_GLOBAL 17 dialogue setup), so we
# let startScript(88/89/90) convert normally to START_GLOBAL.  Rooms 79/81/82
# are built from their real EN room-setup scripts (see regenerate_scripts.sh).
# Keep the dict (empty) so existing `in CLOSEUP_STARTSCRIPT_TO_ROOM` callers
# in oc.py / ls.py stay valid.
from scumm2mi64 import game_config as _game_config
CLOSEUP_STARTSCRIPT_TO_ROOM = _game_config.int_keyed('closeup_startscript_to_room')

# RETIRED 2026-07-11: startScript(25/26) used to be inlined as bare
# setState because GS25/26 weren't in the global-script ROM and classOfIs
# didn't exist.  Both premises are long gone — SC_025/026 now convert
# normally (build_global_scripts.py) with their state/class checks, the
# second door-half arg, the cutscene wrap AND the door-creak
# startSound(2)/(3), so callers must emit a real START_GLOBAL (the
# fall-through path below the dict checks).  The inline also silently
# dropped every arg past the first (double doors never moved).
# Keep the dict (empty) so existing `in GLOBAL_SCRIPT_SETSTATE` callers
# in oc.py / ls.py stay valid (CLOSEUP_STARTSCRIPT_TO_ROOM precedent).
GLOBAL_SCRIPT_SETSTATE = _game_config.int_keyed('global_script_setstate')

# Player-verb map, SCUMM verb id -> SCUMM64 verb id, for ids below 0x20: per-game
# data (patches.json "verb_remap").  Membership matters as much as the
# values: oc.py keeps an OC handler for a verb < 0x20 only if it is listed
# (>= 0x20 are internal verbs, passed through; 0xFF the default handler,
# kept DISTINCT from a real verb-10 handler so the dispatcher can fall back
# to it — asm_verb_dispatch_core + getVerbEntryPoint).  It was an MI1
# constant here until 2026-10-18 (1..11 identity, 13 -> 12: MI1's SCUMM
# "Talk to" is 13 but its SCUMM64 grid numbers it 12, game/ui.h VERB_TALKTO),
# which silently renumbered Indy3's verb 13 ("Talk") onto its 12 ("What
# is"): two labels in one slot.
SCUMM_TO_MI64_VERB = {0xFF: 0xFF}
SCUMM_TO_MI64_VERB.update(_game_config.int_keyed('verb_remap'))

# Opcodes that contain a message ID byte (for adjustment when merging)
# Format: (opcode, offset_of_msg_id_byte_from_opcode)
MSG_ID_OPCODES = {
    OP_PRINTEGO_SCUMM: 1,  # 0xD8 msg_id
    OP_PRINT_BASE: 2,      # 0x14 actor msg_id
    OP_PRINT_BASE_VAR: 3,  # 0x94 var_lo var_hi msg_id
    OP_DIALOGUE_ADD: 2,    # 0xB1 choice_id msg_id (legacy)
    OP_VERB_SETNAME: 2,    # 0x6B verb_id msg_id
}

# WAIT sub-ops (matching vm_rom.c)
WAIT_ACTOR = 0x00
WAIT_MESSAGE = 0x01
WAIT_CAMERA = 0x02
WAIT_SENTENCE = 0x03  # waitForSentence: block until sentence queue drained AND
                      # VAR_SENTENCE_SCRIPT (SC_002) not running (ScummVM o5_wait sub-op 4)

# Special marker bytes for messages
WAIT_MARKER = 0xFF
NEWLINE_MARKER = 0xFE
# First byte of a message the converter laid out wide itself
# (util.widen_overflowing_page): the runtime skips it and turns its word wrap
# off for that message.  Keep = romcall.h WIDE_TEXT_MARKER.
WIDE_TEXT_MARKER = 0x02

# SCUMM special actor values
VAR_EGO = 1  # VAR_EGO typically maps to actor 1 (Guybrush)
