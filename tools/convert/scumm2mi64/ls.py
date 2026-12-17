"""Convert SCUMM EN/EX/LS/SC scripts to MI64 bytecode.

Handles entry/exit scripts, local scripts, and script scanning.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import re
import struct
import sys
from pathlib import Path
from typing import List, Dict, Optional, Tuple

from .opcodes import *
from scumm2mi64 import game_config as _game_config
from scumm2mi64 import glyph_print as _glyph_print
from scumm2mi64 import text_slot as _text_slot
from source_patches import dmp_bytes  # noqa: E402  (patches.json source_patches)
from game_paths import GamePaths as _GamePaths  # noqa: E402
# actorOps Name -> setObjectName(actor id, name) in a game with the saved
# rename table (game.json limits.object_names.bytes; MI2).  See the NAME arm.
_ACTOR_NAMES_AS_OBJ = bool((_GamePaths().manifest().get('limits') or {})
                           .get('object_names', {}).get('bytes'))
# Dialogue-bridge facts of the active game (patches.json "dialogue_bridge"):
# which globals/scripts/verb-ids the game's software dialogue system uses.
# The DETECTION/emission mechanism below stays game-agnostic.
# An explicitly EMPTY section ({} — e.g. Loom) means the game has no such
# dialogue system: every fact is _NO_DLG (-1, never a valid id — NOT None,
# which _var_global_id() returns for locals), so no script/var ever matches
# and the bridge never activates.  A partially filled section is an error.
_NO_DLG = -1
_dlg = {k: v for k, v in _game_config.section('dialogue_bridge').items()
        if not k.startswith('_')}
_DLG_KEYS = ('begin_script', 'click_var', 'commit_var', 'rowcalc_var',
             'reply_var', 'choice_verb_base', 'page_up_verb',
             'page_down_verb', 'sentence_chain_script')
if _dlg and set(_DLG_KEYS) - set(_dlg):
    raise SystemExit(f"ls.py: patches.json dialogue_bridge lacks "
                     f"{sorted(set(_DLG_KEYS) - set(_dlg))} (declare all, or "
                     "{} for a game without this dialogue system)")
DLG_BEGIN_SCRIPT = _dlg.get('begin_script', _NO_DLG)
DLG_CLICK_VAR = _dlg.get('click_var', _NO_DLG)
DLG_COMMIT_VAR = _dlg.get('commit_var', _NO_DLG)
DLG_ROWCALC_VAR = _dlg.get('rowcalc_var', _NO_DLG)
DLG_REPLY_VAR = _dlg.get('reply_var', _NO_DLG)
DLG_CHOICE_VERB_BASE = _dlg.get('choice_verb_base', _NO_DLG)
DLG_PAGE_UP_VERB = _dlg.get('page_up_verb', _NO_DLG)
DLG_PAGE_DOWN_VERB = _dlg.get('page_down_verb', _NO_DLG)
SENTENCE_CHAIN_SCRIPT = _dlg.get('sentence_chain_script', _NO_DLG)

# --- DLG_BEGIN_SCRIPT's flag resets --------------------------------------
# The engine owns the dialogue MENU, so the converter replaces
# `startScript(DLG_BEGIN_SCRIPT)` with the single opcode OP_DIALOGUE_BEGIN
# (see the start_script handler).  But the script being replaced is not pure
# UI: its leading instructions also RESET the game's own conversation flags,
# and other scripts still read those.  So inline that prefix at every
# substitution site — otherwise a flag stays stuck at whatever the last
# conversation left in it, for the rest of the game.
#
# MI1: SC_032's prefix clears Bit[118], "suppress the ego echo".  Room 29's
# voodoo-lady mind-reading sets it deliberately (she reads Guybrush's mind,
# so his chosen lines are not spoken) — and with SC_032's body gone nothing
# ever cleared it again, so from that scene on Guybrush silently stopped
# speaking ANY dialogue line he picked.  The per-line recompute in SC_014
# that would also have cleared it is unreachable in SCUMM64: it sits behind
# `Local[0] == 2`, and the injected click-wait always starts SC_014 with
# Local[0] = 1.
#
# Only the LITERAL BIT writes of the prefix are inlined.  A plain var write
# is skipped rather than ending the scan: the ones MI1 has (rowcalc/reply
# var) are menu-layout bookkeeping that SCUMM64's own menu owns, and the main
# loop drops those writes everywhere else too.  The scan stops at the first
# instruction that is neither — so the UI half (cursor/verb ops) and
# everything past it stays the engine's business.
_dlg_begin_reset_bits_cache = None
_dlg_begin_reset_vars = []


def _dlg_begin_reset_bits():
    """[(scumm_bit_index, value)] — the flag resets DLG_BEGIN_SCRIPT opens with."""
    global _dlg_begin_reset_bits_cache
    if _dlg_begin_reset_bits_cache is not None:
        return _dlg_begin_reset_bits_cache
    if DLG_BEGIN_SCRIPT == _NO_DLG:
        _dlg_begin_reset_bits_cache = []
        return _dlg_begin_reset_bits_cache

    from game_paths import GamePaths
    from scumm_reader import make_reader

    hits = sorted(GamePaths().unpacked.glob(
        f'*/LE/LF_*/SC_{DLG_BEGIN_SCRIPT:03d}.dmp'))
    if not hits:
        raise SystemExit(
            f"ls.py: dialogue_bridge.begin_script = {DLG_BEGIN_SCRIPT}, but no "
            f"SC_{DLG_BEGIN_SCRIPT:03d}.dmp was found under "
            f"{GamePaths().unpacked} — cannot inline its flag resets at the "
            "OP_DIALOGUE_BEGIN sites, and dropping them silently strands the "
            "game's conversation flags (see the comment above).")
    data = dmp_bytes(hits[0])
    if data[4:6] != b'SC':
        raise SystemExit(f"ls.py: {hits[0]} has bad magic {data[4:6]!r}")

    bits = []
    global _dlg_begin_reset_vars
    _dlg_begin_reset_vars = []
    for inst in make_reader(data[6:]).disasm_all():
        if inst.get('type') != 'move':
            break
        result = inst.get('result', {})
        val = _var_literal(inst.get('value', {}))
        bid = _var_bit_id(result)
        if bid is not None and val is not None:
            bits.append((bid, val))
        elif result.get('type') == 'global' and val is not None:
            # The row and reply vars are menu bookkeeping SCUMM64's menu owns.  Any
            # other is the game's own: MI2's SC_32 zeroes Var[304], the options
            # in this menu.  Left to climb, `Var[304] < 3` went false for good
            # and the voodoo lady never offered "How's business?", the first
            # link of the Largo and doll topics.
            if result.get('id') not in (DLG_ROWCALC_VAR, DLG_REPLY_VAR):
                _dlg_begin_reset_vars.append((result, val))
            continue
        else:
            break
    print(f"  dialogue: SC_{DLG_BEGIN_SCRIPT:03d} flag resets inlined at every "
          f"DIALOGUE_BEGIN: {[f'Bit[{b}]={v}' for b, v in bits] or 'none'}"
          f" vars {[(r.get('id'), v) for r, v in _dlg_begin_reset_vars] or 'none'}")
    _dlg_begin_reset_bits_cache = bits
    return bits

# Runtime-string subsystem facts (patches.json "string_slots"): which SCUMM
# string slot the game uses as a byte ARRAY (set/getStringChar) — backed by
# the engine's single 256-byte buffer. loadString needs no config, but the
# engine also has only ONE STRING_LOAD_BUF, so conversion hard-fails if a
# game loads more than one distinct slot (converter-guaranteed invariant).
STR_BYTE_ARRAY_SLOT = _game_config.section('string_slots')['byte_array_slot']
# String store slots: LOADSTR_LIT keeps
# these, getString() reads them, copyString copies between them.
STR_STORE_SLOTS = set(_game_config.section('string_slots').get('store') or [])
# Fixed-choice slot (string_slots.choice): loadString stores the literal's
# number in global_space.string_choice, getStringChar reads the generated
# table (vm_fetch.s _vm_op_str_getchar).  MI2: the bone-dance code, string 46.
_STR_CHOICE = _game_config.section('string_slots').get('choice') or {}
STR_CHOICE_SLOT = _STR_CHOICE.get('slot')
STR_CHOICE_VALUES = list(_STR_CHOICE.get('values', []))
# v3's own 0x3B waitForActor waits while the actor moves in Indy3 and is a
# NOP in Loom (ScummVM o3_waitForActor): game.json dialect.wait_for_actor_waits.
_WAIT_FOR_ACTOR_WAITS = _game_config.dialect_flag('wait_for_actor_waits')
_loadstr_slots_seen = set()

# startScript(target,[args]): which literal arg indices are x/y coordinates for
# a downstream putActor, so the emitter scales them (x_scale/y_scale) instead of
# object-remapping them.  A raw coordinate literal collides with a non-stateful
# object id (e.g. SC_110's x=134 -> pool 40134), so without this it was both
# pool-remapped AND left unscaled.  {target_script: {arg_index: 'x'|'y'}}.
# Keys are either "<script>" (any caller) or "<room>:<script>" (that room's
# copy only).  Room scoping is REQUIRED for local scripts: LS_200 means a
# different thing in every room — room 002 passes its monkey's wander CENTRE
# (a coordinate), while rooms 018/052/053 pass actor and object ids through
# the same call, and x-scaling those would corrupt them.
_STARTSCRIPT_COORD_ARGS = {}
for _k, _v in _game_config.section('startscript_coord_args').items():
    if _k == '_comment':
        continue
    _room, _, _scr = _k.rpartition(':')
    _STARTSCRIPT_COORD_ARGS[(int(_room) if _room else None, int(_scr))] = \
        {int(ai): kind for ai, kind in _v.items()}


# Room-local scripts that keep their x arithmetic in SCUMM units ("room:LS").
# Their args arrive unscaled — computed, so startscript_coord_args cannot halve
# them — and halving at the leaves would distort non-linear math (room 011's
# LS_201 squares an x distance for the vista rock's arc, and its x step of 1
# would halve to 0).  So the whole script runs in SCUMM units and only the
# hand-off to the engine converts: a variable putActor/walkActorTo x gets a
# runtime OP_XSCALE.  Literal x operands are build-time scaled as everywhere.
_SCUMM_X_SCRIPTS = {
    (int(_k.split(':')[0]), int(_k.split(':')[1]))
    for _k in _game_config.section('scumm_unit_x_scripts').get('scripts', [])
}


# patches.json "label_no_bg": room:script pairs
# whose print(254) labels draw with no black cell background -- the colour
# byte's bit 7, read by gfx/proptext.s.  A per-scene choice: it only reads
# well where the picture under the text is plain (room 36's notice board).
# The script is a local script number, or a file stem for the others ("EN").
_TPL_TOKEN = re.compile(r'\{get(Name|Verb)Var\((\w+):(\d+)\)\}')

# game.json dialect print_getname (scumm_disasm.py): the reader keeps every
# getName escape as a {getNameVar(...)} token.  _message_template turns the
# global-var ones into templates; any token still reaching plain text is
# stripped (_parse_text here and in oc.py), which is what the reader did.
from scumm_reader import dialect as _reader_dialect   # noqa: E402
_PRINT_GETNAME = 'print_getname' in _reader_dialect()
_NAME_TOKEN_RE = re.compile(r'\{getNameVar\(\w+:\d+\)\}')
_TPL_STRING = re.compile(r'\{getString\((\d+)\)\}')


def _message_template(raw, parse_text, var_gid, where):
    """Text with getName / getVerb placeholders as an OP_LOADSTR_LIT
    template (bytes), or None when it has none.  Literal pieces go through
    `parse_text` like any message; each placeholder becomes MSG_TPL_GETNAME /
    MSG_TPL_GETVERB + the SCUMM64 global index, expanded by Bank 17 at run
    time.  Raises on what the engine cannot do,
    rather than printing the placeholder as text as the game once did."""
    strings = any(int(x) in STR_STORE_SLOTS for x in _TPL_STRING.findall(raw or ''))
    if not _TPL_TOKEN.search(raw or '') and not strings:
        return None
    esc, marked = [], ''
    for piece in re.split(r'(\{get(?:Name|Verb)Var\(\w+:\d+\)\}|\{getString\(\d+\)\})', raw):
        ms = _TPL_STRING.fullmatch(piece)
        if ms and int(ms.group(1)) in STR_STORE_SLOTS:
            slot = int(ms.group(1))
            if len(esc) >= 10:
                raise ValueError(f"{where}: more than 10 placeholders")
            marked += chr(0x10 + len(esc))
            esc.append((MSG_TPL_GETSTRING, slot))
            continue
        m = _TPL_TOKEN.fullmatch(piece)
        if not m:
            marked += piece
            continue
        if m.group(2) == 'local' and not _PRINT_GETNAME:
            # getName(Local[n]): staged like a getInt local (util.
            # resolve_getint): with global_space.int_scratch the local is
            # copied into a scratch global just before the print
            # (flush_int_stores, run by _emit_template) and the template
            # names that slot.  Zak: SC_073 "The <item> you brought me...".
            # Not under dialect print_getname (MI2), which drops these names
            # (below): its output stays as it was.
            from .global_space import INT_SCRATCH
            from .util import PENDING_INT_STORES
            if INT_SCRATCH:
                n = int(m.group(3))
                slot = PENDING_INT_STORES.get(n)
                if slot is None:
                    free = [g for g in INT_SCRATCH
                            if g not in PENDING_INT_STORES.values()]
                    if not free:
                        raise ValueError(f"{where}: {piece}: more locals than "
                                         f"global_space.int_scratch slots")
                    slot = PENDING_INT_STORES[n] = free[0]
                if len(esc) >= 10:
                    raise ValueError(f"{where}: more than 10 placeholders")
                marked += chr(0x10 + len(esc))
                esc.append((MSG_TPL_GETNAME if m.group(1) == 'Name'
                            else MSG_TPL_GETVERB, slot))
                continue
        if m.group(2) != 'global':
            if _PRINT_GETNAME:
                # A print's getName(<local>) (game.json dialect
                # print_getname): dropped, as the reader always did before.
                print(f"    {where}: {piece}: local var, name dropped")
                continue
            raise ValueError(f"{where}: {piece}: only global vars are supported")
        gid = var_gid({'type': 'global', 'id': int(m.group(3))})
        if gid is None or not 0 < gid <= 255:
            raise ValueError(f"{where}: {piece}: the var must map to 1..255 (got {gid})")
        if len(esc) >= 10:
            raise ValueError(f"{where}: more than 10 placeholders")
        marked += chr(0x10 + len(esc))      # survives parse_text untouched
        esc.append((MSG_TPL_GETNAME if m.group(1) == 'Name' else MSG_TPL_GETVERB, gid))
    if not esc:
        # Only dropped local names (print_getname): no runtime text left, so
        # the site keeps its plain path, whose _parse_text drops the token.
        return None
    out = bytearray()
    operand = False
    for ch in parse_text(marked).encode('latin-1', errors='replace'):
        if operand:
            # the SCUMM64 global of a $01 number escape (util.resolve_getint):
            # any byte, never a marker or a template escape.  The Bank-17
            # template copy (vm_fetch.s loadstr_body) does not know $01
            # takes an operand, so one of $02-$05 would read as an escape.
            if MSG_TPL_GETVERB <= ch <= MSG_TPL_GETSTRING:
                raise ValueError(f"{where}: getInt of SCUMM64 Var[{ch}] in a "
                                 f"template: the operand reads as a template "
                                 f"escape (teach vm_fetch.s loadstr_body $01)")
            out.append(ch)
            operand = False
        elif ch == 0x01:
            out.append(ch)
            operand = True
        elif 0x10 <= ch < 0x10 + len(esc):
            out += bytes(esc[ch - 0x10])
        elif ch in (MSG_TPL_GETVERB, MSG_TPL_GETNAME, MSG_TPL_GETINT, MSG_TPL_GETSTRING):
            raise ValueError(f"{where}: literal byte ${ch:02X} would read as a "
                             f"template escape")
        else:
            out.append(ch)
    if len(out) > 95:
        raise ValueError(f"{where}: template {bytes(out)!r} is over the 95-byte "
                         f"STRING_LOAD_BUF")
    return bytes(out)


def _emit_template(conv, tpl, is_print=False):
    """Load template `tpl` (bytes) into STRING_LOAD_BUF: in a room script as
    one room message + OP_LOADSTR_MSG (2 bytes a use: MI2's bones song
    prints its two template lines 48 times, which inline overflowed the room's
    16 KB script bank), in a global script inline as OP_LOADSTR_LIT (no room
    message table)."""
    # build_room turns '^' into a wait marker in messages: an escape operand
    # of $5E (global 94) would be rewritten, so such a template stays inline.
    if is_print:                    # numbers as of the print (snapshot_print_globals)
        tpl = snapshot_print_globals(conv, tpl.decode('latin-1')).encode('latin-1')
    flush_int_stores(conv)          # getInt(Local) numbers (util.resolve_getint)
    if getattr(conv, 'is_global_script', False) or 0x5E in tpl:
        conv.emit(OP_LOADSTR_LIT, 0, len(tpl))
        for ch in tpl:
            conv.emit(ch)
        return
    msg_id = conv.add_raw_message(tpl.decode('latin-1'))
    _emit_msghi(conv, msg_id)
    conv.emit(OP_LOADSTR_MSG, msg_id & 0xFF)


def _label_key(k):
    room, scr = k.split(':')
    return (int(room), int(scr) if scr.isdigit() else scr)


_LABEL_NO_BG = {
    _label_key(_k)
    for _k in _game_config.section('label_no_bg').get('scripts', [])
}
LABEL_NO_BG_FLAG = 0x80


def _coord_args_for(room_id, script_id):
    """Room-scoped entry wins over the unscoped one."""
    return (_STARTSCRIPT_COORD_ARGS.get((room_id, script_id))
            or _STARTSCRIPT_COORD_ARGS.get((None, script_id))
            or {})


def _object_xy_literal(dmp_path, ref, kind):
    """getActorX/Y(literal object) on v5: ScummVM's getObjX/Y answer with the
    object's walk point.  SCUMM64's query only knows actors, and took MI2's
    getActorX(203) (room 20, the coffin scene) for an actor, so the ego landed at
    (26,6).  Resolved here from the room's objects.json, in SCUMM64 units; drawObject
    moves no v5 walk point.  None = not this case."""
    lit = _var_literal(ref)
    if (lit is None or lit < _game_config.num_actors()
            or _game_config.scumm_version() < 5):
        return None
    room = _room_of_dmp(dmp_path)
    if room is None:
        return None
    import json
    from game_paths import GamePaths
    for p in GamePaths().base.glob(f'rooms/room_{room:03d}_*/objects.json'):
        objs = json.load(open(p))
        for o in (objs if isinstance(objs, list) else objs['objects']):
            if o.get('id') == lit:
                return max(0, o['walk_x'] // 2) if kind == 'get_actor_x' else o['walk_y']
    return None


def _scumm_gid_of(ref):
    """The SCUMM global id of a store target: a plain global, or a RAM-array
    member lower_array_literals rewrote to {indexed, base, from_literal,
    index: literal} (base + index).  None for anything else."""
    if not isinstance(ref, dict):
        return None
    if ref.get('type') == 'global':
        return ref.get('id')
    idx = ref.get('index') or {}
    if (ref.get('type') == 'indexed' and ref.get('from_literal')
            and idx.get('type') == 'literal'):
        return ref.get('base') + idx.get('value')
    return None


def _room_of_dmp(dmp_path):
    """Room number from a .../LF_NNN/... path, or None."""
    for part in dmp_path.parts:
        if part.startswith('LF_') and part[3:].isdigit():
            return int(part[3:])
    return None

# Locals that hold a NON-OBJECT index, keyed by script stem ("SC_082").  A
# `Local[N] == <literal>` compare is normally an object dispatch (a verb script
# comparing the object it was passed), so the literal is object-remapped — that
# is load-bearing for room verb handlers (LS_210 compares Local[0] against
# 'sword'/'shovel'/'pieces of eight').  But when the Local holds a table index
# instead, the remap silently rewrites the case constant and the branch becomes
# unreachable.  There is no syntactic way to tell the two apart, so the
# exceptions are listed as game data here.  {script_stem: {local_ids}}.
_LITERAL_COMPARE_NO_REMAP = {
    k: set(v)
    for k, v in _game_config.section('literal_compare_no_remap').items()
    if k != '_comment'
}

# The opposite exception, for a POOL object: the compare-RHS remap below skips
# ids that map above POOL_BASE because, across the whole game, such a literal
# is nearly always a verb/key/case/timer that merely collides with a
# non-stateful object's SCUMM id (SC_014's dialogue verbs 120..128).  A few
# scripts really do compare the object they were handed against a pool object:
# room 15's LS_200 is the lens-on-sun handler (`startScript(Var[242],
# [Local[0]])` from the spyglass's use verb) and tests `Local[0] == 194`, the
# sun — a hotspot with no state, so a pool id at run time.  Without the remap
# the compare never matches and the dam never blows.  {"LF_015/LS_200": [0]}
# or a global script stem; the Local(s) listed hold a real object id.
_LITERAL_COMPARE_POOL_REMAP = {
    k: set(v)
    for k, v in _game_config.section('literal_compare_pool_remap').items()
    if k != '_comment'
}

# Scripts whose getActorRoom names its actor through a variable (a Local, or a
# global other than VAR_EGO), keyed like literal_compare_pool_remap: 'LF_rrr/stem'
# or a global stem.  OP_GETACTROOM has no var form ($DE is WALKTO|$C0), so the
# actor goes on the eval stack (operand EGO_OPERAND_POP); a dynamic-ego game
# does that everywhere, other games only in the scripts listed here.  Outside
# the list such a getActorRoom is still DROPPED (its result var keeps a stale
# value): opt-in, so fixing one script changes no other.
_GETACTROOM_POP = {
    k for k, v in (_game_config.section_opt('get_actor_room_pop') or {}).items()
    if not k.startswith('_') and v
}

from .game_config import local_globals as _local_globals


def locals_to_globals(insts, room, stem):
    """patches.json locals_in_globals: `room.script: {local: global}`.

    `animateCostume(Local[n], f)` costs 8 bytes and with a global 4, because the
    actor operand can only name a variable.  A script that runs in one instance at
    a time and hands the local to nothing can keep it in a global.  This exists for
    MI2's bone dance (room 60 LS_212): 336 of them, and a room past its 16 KB.
    """
    moved = _local_globals(room, stem)
    if not moved:
        return insts

    def walk(o):
        if isinstance(o, dict):
            if o.get('type') == 'local' and o.get('id') in moved:
                return {**o, 'type': 'global', 'id': moved[o['id']]}
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return o
    return [walk(i) for i in insts]


from .anim_throttle import (find_animation_yields, ticks_for as anim_ticks_for,
                            spawn_scale_for, emit_scale_on_stack)

from .util import (emit_lights, DLG_MSG_REMOVE, DLG_MSG_INPUT_MENU, resolve_getint,
                   flush_int_stores, drop_int_stores, snapshot_print_globals)
from .util import (
    is_fixed_ego, emit_popped_actor, emit_sentence_push, ACTOR_WIDTH_DEFAULT,
    callee_object_arg_indices,
    callee_room_arg_indices,
    arg_stage_global, arg_stage_count,
    local_ok, emit_var_step,
    ScriptConverter, adjust_message_ids,
    _emit_var_load, _emit_var_store, _emit_obj_load,
    _emit_var_store_check, _emit_var_load_check,
    emit_sound_kludge,
    warn_dropped,
    _var_literal, _var_global_id, _var_local_id, _var_bit_id,
    _global_constants,
    _cmp_operand_as_value,
    is_scumm_scale_x_ref, emit_scumm_x_to_mi64, emit_camera_x_var,
    copied_from_scumm_scale_x, emit_userput,
    _eval_constant_expression, _indexed_array_addr,
    array_member_ref, lower_array_literals,
    _stage_local_as_global_scratch,
    remap_class_byte, CLASS_REMAP,
    is_actor_class_byte, is_actor_target, emit_actor_class,
    emit_actor_class_query,
    _global_remap,
    find_setboxflags_loop_unrolls,
    find_ownership_walk_unrolls,
    find_class_probe_loop_unrolls,
    emit_ownership_walk_unroll,
    is_dyn_mug_class, emit_dyn_class_read, emit_dyn_class_write,
    single_holder_slot, emit_single_holder_read, emit_single_holder_write,
    is_prep_class, emit_prep_class_write,
    classofis_bit_override,
    try_inline_startobject,
    dyn_class_branch_is_jz,
    POOL_BASE,
)


def _emit_chain4_with_arg_restore(conv):
    """Emit `chainScript(4)` (chain to SC_004, the verb/sentence input handler),
    re-staging the chaining script's click-info args into Global[20..22] first.

    Why: SCUMM64's calling convention passes a script's args through Global[20..24]
    (a started/chained global script's prologue copies G20..->Local[0..]).  ui
    stages the click {area, code, mode} into Global[20..22]; SC_004's commit gate
    is Local[0]==2 (area==scene-click).  A verb-dispatch override (Var[32]>=200,
    e.g. room 42 LS_204) reuses Global[20..] to pass an argument to its OWN
    startScript (LS_204 does `Global[20]=0; startScript(201)`), clobbering the
    area before it chains to SC_004 — so SC_004's prologue reads the stale 0 and
    the gate fails (the idol's Look-at/Pick-up dead-ended).  CHAIN_GLOBAL copies
    the chaining script's locals to SC_004's slot, but the prologue immediately
    overwrites them from Global[20..], so the args must travel through Global[20..].

    The override received {area, code, mode} in its Local[0..2] (the engine's
    nested-start arg copy), and never overwrites them, so restoring Local[0..2] ->
    Global[20..22] reconstructs the real click-info for SC_004.  Idempotent when
    Global[20..] wasn't clobbered (just rewrites the same values).
    """
    for _ai in range(3):
        conv.emit(OP_LDL, _ai)        # LDL Local[ai]  (area/code/mode)
        conv.emit(OP_STG, ARG_BASE + _ai)   # STG Global[20+ai]
    conv.emit(OP_CHAIN_GLOBAL, SENTENCE_CHAIN_SCRIPT)


def _stage_chain_local_args(conv, script_id, args_list, remap):
    """Stage chainScript args into Global[20..] for a room-LOCAL target.

    SCUMM passes chainScript args as the target's Local[0..] (ScummVM
    o5_chainScript → runScript). OP_CHAIN_LOCAL inherits the CALLER's
    locals (vm_chain_save/restore_locals), and the target's prologue —
    when it has one — then overwrites Local[0..N-1] from Global[20..].
    So args must travel through the globals, zero-filled to the target's
    prologue size, exactly like the start_script path. Before this, the
    args were silently DROPPED (bare OP_CHAIN_LOCAL): the target read
    inherited caller locals, and its 1-arg prologue put stale Global[20]
    into Local[0] — e.g. the bar's LS_202 chainScript(203,[3 args]).

    Zero-arg chain sites emit nothing, preserving the legacy
    inherit-only behavior (their targets are excluded from prologue
    sizing by the pre-scan, so nothing overwrites the inherited locals
    beyond what already happened before this fix).
    """
    if not args_list:
        return
    for ai, arg_inst in enumerate(args_list):
        _ag = arg_stage_global(script_id, ai)
        if _ag is None:
            break
        arg_val = _var_literal(arg_inst)
        if arg_val is not None:
            conv._emit_word_value(remap(arg_val))
        elif not _emit_var_load(conv, arg_inst):
            continue
        conv.emit(OP_STG, _ag)
    for ai in range(arg_stage_count(script_id, len(args_list)),
                    conv.local_prologue_counts.get(script_id, 1)):
        conv._emit_word_value(0)
        conv.emit(OP_STG, arg_stage_global(script_id, ai))


def _resolve_class_byte(c, insts, current_idx):
    """Resolve a class arg to a literal SCUMM64 class byte (with polarity preserved).
    Returns the SCUMM class number if literal; otherwise scans backward from
    current_idx for the most recent `assign Local[X] = literal` to substitute.

    Used by classOfIs/setClass handlers so SC_008's `classOfIs(_, [Local[1]])`
    pattern (Local[1] iterates 129..132) resolves to a literal class at
    conversion time. Returns None if no literal can be substituted.
    """
    lit = _var_literal(c)
    if lit is not None:
        return lit
    # Look up by Local[X] back-scan. Stop at jumps/labels/calls — only
    # substitute when the assignment is in straight-line code that reaches
    # the current instruction. Loops are OK: the substituted literal takes
    # the loop's first-iteration value, which is the smallest in the iter
    # range. Subsequent iterations check the same SCUMM64 bit, so SC_008's
    # truthiness over the 129..132 range survives.
    if not isinstance(c, dict) or c.get('type') != 'local':
        return None
    target_lid = c.get('id')
    if target_lid is None:
        return None
    for j in range(current_idx - 1, -1, -1):
        inst = insts[j]
        ity = inst.get('type')
        if ity == 'move':
            res = inst.get('result', {})
            if (isinstance(res, dict) and res.get('type') == 'local'
                    and res.get('id') == target_lid):
                val = inst.get('value', {})
                vlit = _var_literal(val)
                if vlit is not None:
                    return vlit
                # Non-literal assignment — give up.
                return None
        elif ity in ('increment', 'decrement'):
            # Increment/decrement to the same local: skip and keep walking
            # backward to find the last LITERAL assign. SC_008's loop fits
            # this branch — the back-scan crosses the `Local[1]++` and
            # finds the initial `Local[1] = 129` move. The substituted
            # literal lags by the iteration count, but the runtime checks
            # the same SCUMM64 bit each loop iteration so SC_008's truthiness
            # over the 129..132 range survives.
            v = inst.get('var', {})
            if isinstance(v, dict) and v.get('id') == target_lid:
                continue
        # Crossing a control-flow boundary loses the static value: a jump
        # could re-enter from elsewhere with a different binding. (Loops
        # are OK — we only fail on jump/stop, not on labels.)
        if ity in ('stop_self', 'jump'):
            return None
    return None

def _emit_msghi(conv, msg_id):
    """Emit the OP_MSGHI <hi> prefix before a message-carrying opcode when the
    message index exceeds one byte (>= 256).  The caller emits (msg_id & 0xFF)
    as the opcode's own 1-byte msg operand; the VM combines the two.

    Only SC_056 (Stan) currently triggers this — every other script's bytecode
    stays byte-identical.
    """
    if msg_id >= 256 or conv.wide_msg:
        conv.emit(OP_MSGHI, (msg_id >> 8) & 0xFF)


def _scan_bytecode_for_start_scripts(bytecode: bytes) -> set:
    """Scan SCUMM v4 bytecode for startScript references, return set of script numbers."""
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader
    result = set()
    try:
        reader = make_reader(bytecode)
        for inst in reader.disasm_all():
            if inst.get('type') == 'start_script':
                ref = inst.get('script', {})
                if ref.get('type') == 'literal':
                    result.add(ref['value'])
    except Exception:
        pass
    return result


def _scan_oc_called_scripts(data: bytes) -> set:
    """Scan an OC .dmp binary's verb handlers for startScript references."""
    if len(data) < 19:
        return set()
    name_offset = data[18]
    ptr = 19
    offsets = set()
    while ptr < name_offset and ptr < len(data) - 2:
        verb_id = data[ptr]
        if verb_id == 0:
            break
        off = struct.unpack('<H', data[ptr+1:ptr+3])[0]
        offsets.add(off)
        ptr += 3
    result = set()
    sorted_offs = sorted(offsets)
    for i, off in enumerate(sorted_offs):
        end = sorted_offs[i+1] if i+1 < len(sorted_offs) else len(data)
        result |= _scan_bytecode_for_start_scripts(data[off:end])
    return result


def scan_called_scripts_binary(dmp_path: Path) -> set:
    """Scan a SCUMM .dmp binary for startScript references."""
    data = dmp_bytes(dmp_path)
    if len(data) < 7:
        return set()

    magic = data[4:6]
    if magic in (b'EN', b'EX'):
        bytecode = data[6:]
    elif magic == b'LS':
        bytecode = data[7:]  # Skip 1-byte script number
    elif magic == b'SC':
        bytecode = data[6:]
    elif magic == b'OC':
        return _scan_oc_called_scripts(data)
    else:
        return set()

    return _scan_bytecode_for_start_scripts(bytecode)


def _scan_bytecode_call_meta(bytecode: bytes, called: set, max_args: Dict[int, int]) -> None:
    """Update `called` and per-target `max_args` from one bytecode blob.

    Counts literal-target start_script sites (like
    _scan_bytecode_for_start_scripts) AND chain_script sites that pass
    args: a chained-to script whose chain site passes args needs the
    G20-copying prologue too (the chain path stages args into
    Global[20..]; without a prologue they never reach the target's
    locals). Zero-arg chains are deliberately NOT counted — their
    targets keep the legacy inherit-caller-locals behavior.
    """
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader
    try:
        reader = make_reader(bytecode)
        insts = reader.disasm_all()
    except Exception:
        return
    for inst in insts:
        t = inst.get('type')
        if t not in ('start_script', 'chain_script'):
            continue
        ref = inst.get('script', {})
        if ref.get('type') != 'literal':
            continue
        sid = ref['value']
        nargs = len(inst.get('args', []))
        if t == 'start_script' or nargs >= 1:
            called.add(sid)
        if nargs > max_args.get(sid, 0):
            max_args[sid] = nargs


def _scan_bytecode_max_local(bytecode: bytes) -> int:
    """Highest Local[N] referenced anywhere in one bytecode blob (-1 = none).

    Mirrors build_global_scripts.py's prologue-sizer walk, with one
    deliberate difference: assignment TARGETS are counted too. An
    overcount only makes the prologue copy an arg the script overwrites
    before reading (harmless — sizing is further clamped by the max
    arg count callers actually pass); an undercount would drop a real
    argument, which is exactly the bug this sizer exists to fix.
    """
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader
    max_ref = -1

    def _walk(x):
        nonlocal max_ref
        if isinstance(x, dict):
            if x.get('type') == 'local':
                idx = x.get('id', -1)
                if isinstance(idx, int) and idx > max_ref:
                    max_ref = idx
            for v in x.values():
                _walk(v)
        elif isinstance(x, list):
            for it in x:
                _walk(it)
        elif isinstance(x, str):
            for m in re.findall(r'Local\[(\d+)\]', x):
                if int(m) > max_ref:
                    max_ref = int(m)

    try:
        reader = make_reader(bytecode)
        for inst in reader.disasm_all():
            _walk(inst)
    except Exception:
        return -1
    return max_ref


def scan_script_meta_binary(dmp_path: Path, called: set,
                            max_args: Dict[int, int]) -> Optional[int]:
    """Scan a SCUMM .dmp: update called-set + per-target max literal arg
    count, and return the unit's own max Local[N] reference (None for OC
    files and unreadable/short files).

    Superset of scan_called_scripts_binary, used by convert_scripts.py to
    size room-local prologues: a called LS gets a prologue of
    N = min(5, max_local_ref+1, max args any site passes it) arg copies.
    """
    data = dmp_bytes(dmp_path)
    if len(data) < 7:
        return None

    magic = data[4:6]
    if magic in (b'EN', b'EX', b'SC'):
        bytecode = data[6:]
    elif magic == b'LS':
        bytecode = data[7:]
    elif magic == b'OC':
        if len(data) < 19:
            return None
        name_offset = data[18]
        ptr = 19
        offsets = set()
        while ptr < name_offset and ptr < len(data) - 2:
            if data[ptr] == 0:
                break
            offsets.add(struct.unpack('<H', data[ptr+1:ptr+3])[0])
            ptr += 3
        sorted_offs = sorted(offsets)
        for i, off in enumerate(sorted_offs):
            end = sorted_offs[i+1] if i+1 < len(sorted_offs) else len(data)
            _scan_bytecode_call_meta(data[off:end], called, max_args)
        return None
    else:
        return None

    _scan_bytecode_call_meta(bytecode, called, max_args)
    return _scan_bytecode_max_local(bytecode)


_ROOM_MOVED_OBJECTS: Dict[Path, set] = {}


def _room_moved_objects(dmp_path: Path) -> set:
    """SCUMM ids that a script in dmp_path's directory moves at runtime with a
    literal drawObject(obj, x, y) (x != 255, the draw-in-place sentinel).

    Such an object's walk-to point is not static room data: ScummVM's
    o5_drawObject shifts od.walk_x/walk_y by the draw delta, and SCUMM64's
    conv_drawobj.s does the same to the RoomObject row.  putActorAtObject on
    one of them must therefore resolve at RUNTIME (see the
    put_actor_at_object handler).  Room 39's caves are the case: all sit at
    (0,0) until LS_200/LS_201 draw them into the rolled layout.
    """
    d = dmp_path.parent
    if d in _ROOM_MOVED_OBJECTS:
        return _ROOM_MOVED_OBJECTS[d]
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader
    moved = set()
    for f in sorted(d.glob('*.dmp')):
        data = dmp_bytes(f)
        hl = 6 if data[4:6] in (b'EN', b'EX') else 7
        try:
            insts = make_reader(data[hl:]).disasm_all()
        except Exception:
            continue
        for inst in insts:
            if inst.get('type') != 'draw_object' or 'x' not in inst:
                continue
            oid = _var_literal(inst.get('obj', {}))
            x = _var_literal(inst.get('x', {}))
            if oid is not None and x is not None and x != 0xFF:
                moved.add(oid)
    _ROOM_MOVED_OBJECTS[d] = moved
    return moved


_OBJ_IMAGE_COUNT: Dict[int, int] = {}


def _obj_image_count(scumm_id: int) -> int:
    """How many images (states 1..N) an object ships: its OI*.ppm exports in
    the unpacked room data.  0 when none is found.  setState(obj, <var>)
    lowers to one compare per state over this range."""
    if scumm_id not in _OBJ_IMAGE_COUNT:
        from game_paths import GamePaths
        n = 0
        for d in GamePaths().unpacked.glob(
                f'*/LE/LF_*/RO/objects/{scumm_id:04d}_*'):
            n = max(n, len(list(d.glob('OI*.ppm'))))
        _OBJ_IMAGE_COUNT[scumm_id] = n
    return _OBJ_IMAGE_COUNT[scumm_id]


_ROOM_INPUT_MENU: Dict[Path, bool] = {}


def _mentions_global(node, gid) -> bool:
    if isinstance(node, dict):
        if node.get('type') == 'global' and node.get('id') == gid:
            return True
        return any(_mentions_global(v, gid) for v in node.values())
    if isinstance(node, list):
        return any(_mentions_global(v, gid) for v in node)
    return False


def _room_input_menu(dmp_path: Path) -> bool:
    """True when this room puts up a dialogue-choice menu that NO script
    waits on: a room script runs startScript(DLG_BEGIN_SCRIPT) and none of the
    room's scripts reads the dialogue click var.  The choices are then plain
    SCUMM verbs that the room's own input script (VAR_VERB_SCRIPT) handles as
    verb clicks, and the room turns them On and Off itself — MI2's card
    drawer (room 32: "I think I'll try a different drawer.", and verb 122,
    "Hmmm... I'll have to remember that.", switched on per card).  In such a
    room a VerbOps on a choice verb becomes a menu add/remove (the verb_ops
    handler), and the engine keeps the menu up as an input menu once its
    building script ends (game/dlg_cmd.s).  MI1 has no such room."""
    d = dmp_path.parent
    if d in _ROOM_INPUT_MENU:
        return _ROOM_INPUT_MENU[d]
    from scumm_reader import make_reader
    from game_paths import GamePaths
    starts = reads_click = False
    for f in sorted(d.glob('*.dmp')):
        data = dmp_bytes(f)
        hl = 6 if data[4:6] in (b'EN', b'EX') else 7
        try:
            insts = make_reader(data[hl:]).disasm_all()
        except Exception:
            continue
        for inst in insts:
            if (inst.get('type') == 'start_script'
                    and _var_literal(inst.get('script', {})) == DLG_BEGIN_SCRIPT):
                starts = True
        if _mentions_global(insts, DLG_CLICK_VAR):
            reads_click = True
    res = DLG_BEGIN_SCRIPT != _NO_DLG and starts and not reads_click
    if res and not GamePaths().manifest().get('dialect', {}).get('input_menu'):
        raise ValueError(
            f"{d.name}: an input-menu room (a dialogue menu no script waits "
            f"on), but game.json dialect.input_menu is not set: the engine "
            f"side is compiled out (GAME_INPUT_MENU), so the menu would hang")
    _ROOM_INPUT_MENU[d] = res
    return res


_ROOM_GLOBAL_LITERAL_COMPARES: Dict[Path, Dict[int, set]] = {}


def _room_global_literal_compares(dmp_path: Path) -> Dict[int, set]:
    """{global id: {literal, ...}} for every `Var[G] == lit` / `!= lit` test in
    any script in dmp_path's directory.

    Compares already remap an object-id literal; a literal ASSIGNED to the same
    global elsewhere in the room must get the same remap, or the two id spaces
    never meet.  Room 39's cave teleport (LS_204) does `Var[265] = 510` while
    LS_200/LS_201 test `Var[265] == 510` (-> compact 152): the raw store never
    matched, so LS_206's "not the cave you came from" test and its fall-back
    target (Var[163] = Var[265], compared by LS_205 against the entered cave's
    compact id) were both dead.  Keyed per room directory, like
    _room_moved_objects.
    """
    d = dmp_path.parent
    if d in _ROOM_GLOBAL_LITERAL_COMPARES:
        return _ROOM_GLOBAL_LITERAL_COMPARES[d]
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader
    cmp = {}
    for f in sorted(d.glob('*.dmp')):
        data = dmp_bytes(f)
        hl = 6 if data[4:6] in (b'EN', b'EX') else 7
        try:
            insts = make_reader(data[hl:]).disasm_all()
        except Exception:
            continue
        for inst in insts:
            if inst.get('type') not in ('cond_eq', 'cond_ne'):
                continue
            gid = _var_global_id(inst.get('var', {}))
            lit = _var_literal(inst.get('value', {}))
            if gid is not None and lit is not None:
                cmp.setdefault(gid, set()).add(lit)
    _ROOM_GLOBAL_LITERAL_COMPARES[d] = cmp
    return cmp


_OBJID_FAMILY_INDEX = None


def _objid_family_index():
    """{scumm object id: (room, name)} over the unpacked game — the key that
    groups an animation's frame objects (see objid_expr_xlate)."""
    global _OBJID_FAMILY_INDEX
    if _OBJID_FAMILY_INDEX is None:
        idx = {}
        for d in _game_config.GamePaths().unpacked.glob('*/LE/LF_*/RO/objects/*'):
            if d.is_dir() and d.name[:4].isdigit():
                idx[int(d.name[:4])] = (d.parent.parent.parent.name,
                                        d.name[5:])
        _OBJID_FAMILY_INDEX = idx
    return _OBJID_FAMILY_INDEX


def convert_script_binary(dmp_path: Path, conv: ScriptConverter,
                           x_scale: float, y_scale: float,
                           id_map: Dict[int, int],
                           script_offsets: Dict[int, int],
                           class_bit_map: Dict,
                           rooms_dir: Optional[Path] = None,
                           global_script_set: Optional[set] = None,
                           full_entry: bool = False) -> bool:
    """Convert an EN/EX/LS .dmp binary directly to MI64 bytecode.

    Reads the SCUMM binary, disassembles with ScummV5Reader, and converts
    instructions to MI64 opcodes. Populates the provided ScriptConverter.
    EN/EX scripts emit STOP (room init handled by bundle format, not SCUMM scripts).
    LS scripts get full conversion with dialogue, cutscene, and control flow support.
    When full_entry=True, EN scripts are routed through the full LS conversion path
    to preserve conditional logic (e.g., game state checks gating script startup).
    Returns True on success, False on failure.
    """
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader

    data = dmp_bytes(dmp_path)
    if len(data) < 6:
        return False

    # Parse header — detect script type from magic bytes
    magic = data[4:6]

    # Empty script: a header-only .dmp with no bytecode body — e.g. room 088's
    # (the fighting pseudo-room) EN and EX, which the original game ships empty.
    # Emit a bare STOP so the script converts to a valid no-op instead of
    # failing the whole room (which previously forced a hand-authored 1-byte
    # stub). EN/EX carry a 6-byte header; LS a 7-byte header (extra script-num).
    header_len = 6 if magic in (b'EN', b'EX') else 7
    if len(data) <= header_len:
        conv.emit(OP_STOP)
        return True
    if full_entry and magic == b'EN':
        # Full conversion mode: route EN through the LS conversion path to
        # preserve conditional logic (game state checks, branching, etc.).
        # EN has a 6-byte header (4-byte size + 2-byte "EN" tag), no script num.
        print(f"  EN: full-entry mode — converting with full conditional support")
        # Emit --init-state entries at the start (before SCUMM instructions)
        for obj_id, state in conv.init_states:
            conv.emit(OP_SETSTATE, obj_id & 0xFF, (obj_id >> 8) & 0xFF, state)
            print(f"  EN: setState({obj_id}, 0x{state:02X}) — initial object state")
        bytecode = data[6:]
    elif magic == b'EX':
        # EX scripts run synchronously in game_change_room before room
        # teardown. They use the same opcode set as LS
        # (move, cond_*, start_script, set_class, etc.), so route them through
        # the full LS conversion path. Skipping the 6-byte SCUMM header gives
        # us the raw bytecode.
        bytecode = data[6:]
        if not bytecode:
            return False
        # fall through to the LS-style instruction-by-instruction emit below.
    elif magic == b'EN':
        # EN scripts contain complex room initialization ops (load_room,
        # room_ops, set_class, set_box_flags, etc.) that our C64 engine handles
        # through the bundle format, not SCUMM scripts.
        # We extract: start_script calls, VAR_VERB_SCRIPT, fullscreen detection,
        # global variable assignments (move + expression → global), and
        # unconditional Bit[N] = literal writes.
        en_start_scripts = []
        en_verb_script_target = None  # VAR_VERB_SCRIPT assignment target
        en_global_assigns = []  # (kind, ...) tuples
        if magic == b'EN':
            try:
                en_reader = make_reader(data[6:])
                all_en_insts = list(en_reader.disasm_all())

                # --- Pass 1: detect ifState/ifNotState → setBoxFlags conditional patterns ---
                # ifState(obj, state) → target: jump when state MATCHES (v4 opcode 0x0F)
                # ifNotState(obj, state) → target: jump when state DOESN'T match (v4 opcode 0x2F)
                #   true branch:  setBoxFlags between conditional and target (fall-through)
                #   false branch: setBoxFlags between target and (jump after true branch)
                cond_sbf_offsets = set()  # instruction offsets inside conditional branches
                cond_blocks = []  # {obj, state, is_if_state, true_sbf, false_sbf}

                for i, inst in enumerate(all_en_insts):
                    if inst.get('type') not in ('if_state', 'if_not_state'):
                        continue
                    obj_ref = inst.get('obj', {})
                    state_ref = inst.get('state', {})
                    obj_val = _var_literal(obj_ref)
                    state_val = _var_literal(state_ref)
                    cond_target = inst.get('target')
                    if obj_val is None or state_val is None or cond_target is None:
                        continue

                    # Collect true branch setBoxFlags (before cond_target)
                    true_sbf = []
                    jump_end = None
                    for j in range(i + 1, len(all_en_insts)):
                        if all_en_insts[j]['offset'] >= cond_target:
                            break
                        jt = all_en_insts[j].get('type')
                        if jt == 'set_box_flags':
                            bv = _var_literal(all_en_insts[j].get('box', {}))
                            fv = _var_literal(all_en_insts[j].get('val', {}))
                            if bv is not None and fv is not None:
                                true_sbf.append((bv, fv))
                                cond_sbf_offsets.add(all_en_insts[j]['offset'])
                        elif jt == 'jump':
                            jump_end = all_en_insts[j].get('target')

                    # Collect false branch setBoxFlags (at/after cond_target, before jump_end)
                    false_sbf = []
                    for j in range(i + 1, len(all_en_insts)):
                        off = all_en_insts[j]['offset']
                        if off < cond_target:
                            continue
                        if jump_end is not None and off >= jump_end:
                            break
                        if all_en_insts[j].get('type') == 'set_box_flags':
                            bv = _var_literal(all_en_insts[j].get('box', {}))
                            fv = _var_literal(all_en_insts[j].get('val', {}))
                            if bv is not None and fv is not None:
                                false_sbf.append((bv, fv))
                                cond_sbf_offsets.add(all_en_insts[j]['offset'])

                    if true_sbf or false_sbf:
                        cond_blocks.append({
                            'obj': obj_val, 'state': state_val,
                            'is_if_state': inst.get('type') == 'if_state',
                            'true_sbf': true_sbf, 'false_sbf': false_sbf
                        })

                # --- Pass 1b: detect start_script/chain_script gated by any conditional ---
                # SCUMM EN scripts often guard startScript() with Global-state checks
                # (e.g., `cond_eq Global[101] == 61 → skip; startScript(203, [61])`).
                # The flat extraction in Pass 3 below emits every start_script
                # unconditionally, which fires scripts that the original game only
                # runs in specific states. Record the offsets of any start_script /
                # chain_script that lives inside a conditional's true OR false
                # branch; Pass 3 skips those.
                cond_types_all = (
                    'cond_eq', 'cond_ne', 'cond_ge', 'cond_le', 'cond_gt',
                    'cond_lt', 'cond_zero', 'cond_not_zero',
                    'if_state', 'if_not_state', 'class_of_is',
                )
                cond_ss_offsets = set()
                cond_sb_offsets = set()  # bit-write moves inside conditionals
                for i, inst in enumerate(all_en_insts):
                    if inst.get('type') not in cond_types_all:
                        continue
                    cond_target = inst.get('target')
                    if cond_target is None or cond_target <= inst['offset']:
                        continue  # backward jump (loop) — leave untouched
                    # If the true branch ends in an unconditional JUMP, its
                    # target bounds the else branch.
                    jump_end = None
                    for j in range(i + 1, len(all_en_insts)):
                        if all_en_insts[j]['offset'] >= cond_target:
                            break
                        if all_en_insts[j].get('type') == 'jump':
                            jt = all_en_insts[j].get('target')
                            if jt is not None and jt > cond_target:
                                jump_end = jt
                    end = jump_end if jump_end is not None else cond_target
                    for j in range(i + 1, len(all_en_insts)):
                        jo = all_en_insts[j]['offset']
                        if jo >= end:
                            break
                        jt = all_en_insts[j].get('type')
                        if jt in ('start_script', 'chain_script'):
                            cond_ss_offsets.add(jo)
                        elif jt == 'move':
                            # Gate bit-writes inside conditionals so we don't
                            # flip a bit unconditionally that the original
                            # game only flips on a state branch.
                            rr = all_en_insts[j].get('result', {})
                            if _var_bit_id(rr) is not None:
                                cond_sb_offsets.add(jo)

                # --- Pass 2: emit conditional setBoxFlags blocks ---
                # SCUMM v4 jumpRelative(cond) jumps when cond is FALSE.
                #
                # ifState(obj,S): jumpRelative(getState(obj) == S)
                #   fall-through (true_sbf) = state MATCHES S
                #   jump target (false_sbf) = state does NOT match S
                #
                # ifNotState(obj,S): jumpRelative(getState(obj) != S)
                #   fall-through (true_sbf) = state does NOT match S
                #   jump target (false_sbf) = state MATCHES S
                #
                # SCUMM64 emit: GETSTATE; LDI S; EQ; JZ
                #   EQ true (state matches) → JZ doesn't jump → fall through
                #   EQ false (state doesn't match) → JZ jumps
                # Therefore: SCUMM64 fall through = match, JZ target = no match
                #   ifState:    match = true_sbf,  no match = false_sbf
                #   ifNotState: match = false_sbf, no match = true_sbf
                for block in cond_blocks:
                    obj_id = id_map.get(block['obj'], block['obj'])
                    is_if_state = block['is_if_state']
                    # Select correct branch mapping
                    if is_if_state:
                        match_sbf = block['true_sbf']
                        no_match_sbf = block['false_sbf']
                    else:
                        match_sbf = block['false_sbf']
                        no_match_sbf = block['true_sbf']
                    # GETSTATE obj → push current state
                    conv.emit(OP_GETSTATE, obj_id & 0xFF, (obj_id >> 8) & 0xFF)
                    # LDI state → push expected state
                    conv.emit(OP_LDI, block['state'] & 0xFF, 0)
                    # EQ → push 1 if equal (state matches), 0 if not
                    conv.emit(OP_EQ)
                    # JZ @not_match: jump when state does NOT match
                    conv.emit(OP_JZ)
                    jz_pos = len(conv.bytecode)
                    conv.bytecode.extend([0, 0])  # placeholder
                    # Fall through: state MATCHES → emit match_sbf
                    for bv, fv in match_sbf:
                        conv.emit(OP_SETBOXFLAGS, bv & 0xFF, fv & 0xFF)
                    # JMP @done (skip over non-match branch)
                    conv.emit(OP_JMP)
                    jmp_pos = len(conv.bytecode)
                    conv.bytecode.extend([0, 0])  # placeholder
                    # JZ target: state does NOT match → emit no_match_sbf
                    not_match_pos = len(conv.bytecode)
                    conv.bytecode[jz_pos] = not_match_pos & 0xFF
                    conv.bytecode[jz_pos + 1] = (not_match_pos >> 8) & 0xFF
                    for bv, fv in no_match_sbf:
                        conv.emit(OP_SETBOXFLAGS, bv & 0xFF, fv & 0xFF)
                    # Patch JMP target
                    done_pos = len(conv.bytecode)
                    conv.bytecode[jmp_pos] = done_pos & 0xFF
                    conv.bytecode[jmp_pos + 1] = (done_pos >> 8) & 0xFF
                    cond_name = "ifState" if is_if_state else "ifNotState"
                    print(f"  EN: conditional setBoxFlags: {cond_name}({block['obj']},{block['state']}) match={match_sbf} no_match={no_match_sbf}")

                # --- Pass 3: flat extraction (skipping conditional setBoxFlags) ---
                # Detect canonical var-box setBoxFlags counted loops and unroll
                # them to literal SETBOXFLAGS bursts.  See
                # find_setboxflags_loop_unrolls.
                en_sbf_unroll, _en_sbf_skip = find_setboxflags_loop_unrolls(all_en_insts)
                for inst in all_en_insts:
                    # Detect fullscreen rooms: setScreen(0, >=200) in EN bytecode
                    if (inst.get("type") == "room_ops"
                            and (inst.get("sub", 0) & 0x1F) == 0x03
                            and isinstance(inst.get("b"), int)
                            and inst["b"] >= 200):
                        conv.fullscreen = True
                    # Emit unconditional setBoxFlags (those NOT inside conditionals)
                    if inst.get("type") == "set_box_flags":
                        if inst['offset'] in cond_sbf_offsets:
                            continue  # already handled in conditional block
                        unrolled = en_sbf_unroll.get(inst['offset'])
                        if unrolled is not None:
                            for bx, fl in unrolled:
                                conv.emit(OP_SETBOXFLAGS)
                                conv.emit(bx)
                                conv.emit(fl)
                            print(f"  EN: setBoxFlags var-loop unrolled "
                                  f"({len(unrolled)} iter, "
                                  f"boxes {unrolled[0][0]}..{unrolled[-1][0]}, "
                                  f"flag={unrolled[0][1]:#04x})")
                            continue
                        box_ref = inst.get("box", {})
                        val_ref = inst.get("val", {})
                        box_val = _var_literal(box_ref)
                        flags_val = _var_literal(val_ref)
                        if box_val is not None and flags_val is not None:
                            conv.emit(OP_SETBOXFLAGS)
                            conv.emit(box_val & 0xFF)
                            conv.emit(flags_val & 0xFF)
                            print(f"  EN: setBoxFlags({box_val}, {flags_val})")
                    # Extract start_script calls to local/global scripts
                    if inst.get("type") == "start_script":
                        if inst['offset'] in cond_ss_offsets:
                            script_val = inst.get("script", {})
                            sid = script_val.get("value") if isinstance(script_val, dict) else "?"
                            print(f"  EN: skipping gated startScript({sid}) at 0x{inst['offset']:04X}")
                            continue
                        script_val = inst.get("script", {})
                        if isinstance(script_val, dict) and script_val.get("type") == "literal":
                            en_start_scripts.append(script_val["value"])
                    # Extract VAR_VERB_SCRIPT assignment (global 32 in MI1)
                    if inst.get("type") == "move":
                        result_ref = inst.get("result", {})
                        val_ref = inst.get("value", {})
                        # Bit[N] = literal — emit a packed bit-write at room
                        # entry. Conditional bit-writes are gated by
                        # cond_sb_offsets above (handled like start_script).
                        bid = _var_bit_id(result_ref)
                        if bid is not None:
                            if inst['offset'] in cond_sb_offsets:
                                print(f"  EN: skipping gated Bit[{bid}]=… at 0x{inst['offset']:04X}")
                            else:
                                bv = _var_literal(val_ref)
                                if bv is not None:
                                    en_global_assigns.append(('bit', bid, bv))
                            continue
                        if _var_global_id(result_ref) == 32:
                            val = _var_literal(val_ref)
                            if val is not None:
                                en_verb_script_target = val
                        # Extract Global[gid] <- {literal | Global[src]}
                        # Save-pattern moves like `G[163] = G[33]` are required
                        # to make symmetric EX restores work.
                        elif _var_global_id(result_ref) is not None:
                            gid = _var_global_id(result_ref)
                            val = _var_literal(val_ref)
                            src_gid = _var_global_id(val_ref)
                            if val is not None and 0 < gid <= 255:
                                en_global_assigns.append(('lit', gid, val))
                            elif (src_gid is not None
                                    and 0 < gid <= 255 and 0 < src_gid <= 255):
                                en_global_assigns.append(('gvar', gid, src_gid))
                    # Extract constant expression results → global
                    # e.g. Var[163] = (365 - 341) / 3
                    if inst.get("type") == "expression":
                        result_ref = inst.get("result", {})
                        gid = _var_global_id(result_ref)
                        if gid is not None and 0 < gid <= 255:
                            val = _eval_constant_expression(inst.get("ops", []))
                            if val is not None:
                                en_global_assigns.append(('lit', gid, val))
            except Exception:
                pass

            # Dedup redundant unconditional `('lit', gid, val)` writes to the
            # same global. The legacy EN extractor flattens conditional
            # branches, which means a SCUMM source like
            #   if (Bit[383]) Var[273] = 1 else Var[273] = 0
            # ends up emitting BOTH writes unconditionally — the first is
            # always overwritten, costing 5 bytes per redundant entry with
            # no behavioral effect. Last-writer-wins matches what would
            # actually happen at runtime in the original interpreter.
            #
            # Critical for r70 specifically: with the EN bit-write fix,
            # r70's EN bytecode crosses a 16-byte threshold that breaks
            # the cutscene's r70→r72 transition (bmptext bg corruption +
            # downstream r33 dispatch failure).
            # The dedup saves exactly 5 bytes (one redundant Var[211]
            # write), keeping r70 EN at 14 bytes and ducking the trap.
            if en_global_assigns:
                _last_lit_for_gid = {}
                _deduped = []
                for _e in en_global_assigns:
                    if _e[0] == 'lit':
                        _, _gid, _ = _e
                        _last_lit_for_gid[_gid] = len(_deduped)
                        _deduped.append(_e)
                    else:
                        _deduped.append(_e)
                # Walk again, drop non-final 'lit' entries per gid.
                _final_idx_per_gid = {}
                for _i, _e in enumerate(_deduped):
                    if _e[0] == 'lit':
                        _final_idx_per_gid[_e[1]] = _i
                _filtered = []
                for _i, _e in enumerate(_deduped):
                    if _e[0] == 'lit' and _final_idx_per_gid.get(_e[1]) != _i:
                        print(f"  EN: dedup Global[{_e[1]}] = {_e[2]} (overwritten by later write)")
                        continue
                    _filtered.append(_e)
                en_global_assigns = _filtered

            # Bisect knob for the EN bit-write fix. While we're hunting the
            # downstream consumer that reacts to one of these bits, the
            # SCUMM64_EN_BIT_FILTER env var lets us emit only a chosen subset:
            #   unset / "all"           → emit every extracted bit-write
            #   "none"                  → emit none (equivalent to reverted)
            #   "123" or "123,539,561"  → emit only those Bit[N] writes
            import os as _os
            _bit_filter_raw = (_os.environ.get('SCUMM64_EN_BIT_FILTER', _os.environ.get('MI64_EN_BIT_FILTER')) or 'all').strip().lower()
            if _bit_filter_raw in ('', 'all'):
                _bit_filter = None
            elif _bit_filter_raw == 'none':
                _bit_filter = set()
            else:
                _bit_filter = {int(t) for t in _bit_filter_raw.split(',') if t.strip().isdigit()}

            # Per-room NOP-bloat knob (session-3 counter-test). Pushes a
            # specific room's EN past 16 bytes to test whether the trap is
            # r70-specific or a generic engine bug.
            #   SCUMM64_EN_BLOAT=34:10           → add 10 NOPs to r34's EN
            #   SCUMM64_EN_BLOAT=34:10,58:5      → multiple rooms (comma-sep)
            _bloat_raw = (_os.environ.get('SCUMM64_EN_BLOAT', _os.environ.get('MI64_EN_BLOAT')) or '').strip()
            _bloat_n = 0
            if _bloat_raw:
                _bloat_map = {}
                for _ent in _bloat_raw.split(','):
                    if ':' in _ent:
                        _r, _n = _ent.split(':', 1)
                        try:
                            _bloat_map[int(_r)] = int(_n)
                        except ValueError:
                            pass
                # Determine room id from dmp path: ".../LF_NNN/RO/scripts/EN.dmp"
                _ps = str(dmp_path)
                _idx = _ps.find('LF_')
                if _idx >= 0:
                    try:
                        _room_id = int(_ps[_idx + 3:_idx + 6])
                        _bloat_n = _bloat_map.get(_room_id, 0)
                    except ValueError:
                        pass

            # Emit global variable assignments found in EN
            for entry in en_global_assigns:
                kind = entry[0]
                if kind == 'lit':
                    _, gid, val = entry
                    # VAR_SENTENCE_SCRIPT (gid 33) used to be rewritten here
                    # to `script_offsets[val] | 0x8000` — a BUILD-TIME bytecode
                    # offset baked into a room-PERSISTENT SCUMM global.  That
                    # was wrong twice over and wedged room 77.  The number is now
                    # stored as-is and resolved against the CURRENT room's LS
                    # table at dispatch time (game/verb_dispatch.s), which is
                    # what ScummVM's checkAndRunSentenceScript does.
                    conv.emit(OP_LDI)
                    conv.emit_word(val & 0xFFFF)
                    conv.emit(OP_STG, gid)
                    print(f"  EN: Global[{gid}] = {val}")
                elif kind == 'gvar':
                    _, gid, src = entry
                    conv.emit(OP_LDG, src)
                    conv.emit(OP_STG, gid)
                    print(f"  EN: Global[{gid}] = Global[{src}]")
                elif kind == 'bit':
                    _, bid, val = entry
                    if _bit_filter is not None and bid not in _bit_filter:
                        print(f"  EN: Bit[{bid}] = {val} — skipped by SCUMM64_EN_BIT_FILTER")
                        continue
                    var_idx, bit_num = bit_to_var_and_bit(bid)
                    if var_idx > 255:
                        print(f"  EN: Bit[{bid}] = {val} — skipped (var > 255)")
                        continue
                    # Diagnostic knobs (en_bit_write regression hunt):
                    #   SCUMM64_EN_BIT_FORCE_VAL=0|1 → emit a bit-write that targets the
                    #     same Var/bit but with a forced set value. Isolates "the
                    #     resulting bit state matters" vs "the opcode sequence runs".
                    #   SCUMM64_EN_BIT_AS_NOPS=1   → emit 8 OP_NOP bytes instead of any
                    #     bit-write. Preserves the +8 byte EN-layout shift but skips
                    #     all Var[175]-region access. If corruption still repros,
                    #     blame the shift; if it disappears, blame Var[175] access.
                    _force = _os.environ.get('SCUMM64_EN_BIT_FORCE_VAL', _os.environ.get('MI64_EN_BIT_FORCE_VAL'))
                    _as_nops = _os.environ.get('SCUMM64_EN_BIT_AS_NOPS', _os.environ.get('MI64_EN_BIT_AS_NOPS'))
                    if _as_nops is not None and _as_nops.strip().isdigit():
                        n = int(_as_nops.strip())
                        for _ in range(n):
                            conv.emit(OP_NOP)
                        print(f"  EN: Bit[{bid}] = {val} → emitted as {n}x NOP (shift only)")
                    elif _force is not None and _force.strip() in ('0', '1'):
                        forced_val = int(_force.strip())
                        emit_bit_write(conv, var_idx, bit_num, forced_val)
                        print(f"  EN: Bit[{bid}] = {val} → forced to {forced_val} (Var[{140 + var_idx}], bit {bit_num})")
                    else:
                        emit_bit_write(conv, var_idx, bit_num, val)
                        print(f"  EN: Bit[{bid}] = {val} (Var[{140 + var_idx}], bit {bit_num})")
            # Emit startScript calls found in EN
            for script_id in en_start_scripts:
                _kls = getattr(conv, 'known_local_scripts', set())
                _gss = conv.global_script_set or set()
                conv.emit(OP_STOP_SCRIPT, script_id & 0xFF)  # Kill duplicate (SCUMM v5)
                if script_id in script_offsets:
                    conv.emit(OP_CALL)
                    conv.emit_word(script_offsets[script_id])
                    conv.emit(script_id)
                    print(f"  EN: startScript({script_id}) -> offset {script_offsets[script_id]}")
                elif script_id in _gss:
                    conv.emit(OP_START_GLOBAL)
                    conv.emit(script_id)
                    print(f"  EN: startScript({script_id}) -> global")
                elif script_id in _kls:
                    conv.emit(OP_CALL)
                    conv.startscript_fixups.append((len(conv.bytecode), script_id))
                    conv.emit_word(0)
                    conv.emit(script_id)
                    print(f"  EN: forward ref startScript({script_id}) — will patch later")
                else:
                    print(f"  EN: startScript({script_id}) — unknown, skipping")
            # Store detected VAR_VERB_SCRIPT target so convert_scripts.py can use it
            # for the bundle header verb_script field.
            conv.en_verb_script_target = en_verb_script_target
            # Emit VAR_VERB_SCRIPT hook: LDI <script_num>; STG 32
            # Writes the SCUMM script_num (typically 200+ for room scripts
            # like LS_202 in r28) into SCUMM64 Global[32]. Engine's
            # ui_send_scumm_input reads Global[32] on each click and
            # dispatches via rom_vm_start_local_script_nested (resolved
            # against the current room bundle's LS table at runtime).
            if en_verb_script_target is not None and en_verb_script_target != 4:
                conv.emit(OP_LDI)
                conv.emit_word(en_verb_script_target)
                conv.emit(OP_STG, 32)
                print(f"  EN: VAR_VERB_SCRIPT={en_verb_script_target}, Global[32]")
        # Emit initial object states (from --init-state CLI arg)
        for obj_id, state in conv.init_states:
            conv.emit(OP_SETSTATE, obj_id & 0xFF, (obj_id >> 8) & 0xFF, state)
            print(f"  EN: setState({obj_id}, {state}) — initial object state")
        # Per-room NOP bloat (SCUMM64_EN_BLOAT counter-test, see plan).
        if _bloat_n > 0:
            for _ in range(_bloat_n):
                conv.emit(OP_NOP)
            print(f"  EN: bloated by {_bloat_n}× NOP (SCUMM64_EN_BLOAT)")
        conv.emit(OP_STOP)
        return True
    elif magic == b'LS':
        bytecode = data[7:]  # Skip 1-byte script number
    elif magic == b'SC':
        # SC chunks are 4-byte length + 'SC' magic + bytecode.
        # There is no extra 2-byte prefix in the payload.
        bytecode = data[6:]
    else:
        print(f"  Binary script: bad magic {magic!r} in {dmp_path.name}")
        return False

    if not bytecode:
        return False

    reader = make_reader(bytecode)
    insts = lower_array_literals(reader.disasm_all())
    if not insts:
        return False
    _objlit_done = set()     # values object_literals already remapped (below)
    # high_locals.begin_script: Local[7+] renamed into spare native locals
    from .high_locals import remap_insts as _hl_remap
    insts = _hl_remap(insts, getattr(conv, 'low_local_remap', None))
    _lv_room = _room_of_dmp(dmp_path)
    # patches.json sound_only_stubs: music sequencers that would spin.  With
    # no sound they poll a result that stays 0 and never reach their yield,
    # which freezes the VM inside one tick (MI2 room 50's LS_212; the global
    # SC_141, LeChuck's dock music after the crate, listed as "SC_141").
    _stubs = _game_config.section_opt('sound_only_stubs') or ()
    if (dmp_path.stem in _stubs if dmp_path.stem.startswith('SC_')
            else f'{_lv_room}.{dmp_path.stem}' in _stubs):
        print(f"    sound-only script stubbed: {dmp_path.stem}")
        insts = [{'type': 'stop', 'offset': 0}]
    if _lv_room is not None:
        insts = locals_to_globals(insts, _lv_room, dmp_path.stem)
        # patches.json object_literals: {room: [ids]}, loop seeds, expression
        # operands and assignments no scan can tell from a plain number.  Ids
        # that are never a coordinate or a counter in that room's scripts.
        _lits = {}
        for _e in (_game_config.section_opt('object_literals') or {}).get(
                str(_lv_room), ()):
            if isinstance(_e, dict):      # a run's end bound: {lit, as, plus}
                _lits[_e['lit']] = id_map.get(_e['as'], _e['as']) + _e['plus']
            else:
                _lits[_e] = id_map.get(_e, _e)
        if _lits:
            # Not the object operands themselves (obj/obj_a/obj_b): their
            # handlers remap the raw SCUMM id, so rewriting it here remapped it
            # TWICE -- room 60's getState(669) became 669 -> 167 -> 16167, a
            # tombstone in room 16 (11 sites in LS_203/205/209/211).
            def _lit_walk(o, top=False):
                if isinstance(o, dict):
                    if o.get('type') == 'literal' and o.get('value') in _lits:
                        return {**o, 'value': _lits[o['value']]}
                    # 'actor' too: getActorX/Y(<object>) carry an object id
                    # there, and their handler resolves it at build time only
                    # while it is still the raw SCUMM id (room 79's LS_211:
                    # rewritten, getActorY(770) became a query for actor 42).
                    return {k: (v if top and k in ('obj', 'obj_a', 'obj_b', 'actor')
                                else _lit_walk(v)) for k, v in o.items()}
                if isinstance(o, list):
                    return [_lit_walk(v) for v in o]
                return o
            insts = [_lit_walk(i, top=True) for i in insts]
            # These are SCUMM64 ids now: the object-id cursor rule below must not
            # remap them AGAIN (room 60's LS_201 plank walk `Local[1] = 685`
            # became 153 here and then 16153, so Pick up handed the
            # inventory a non-object and the plank vanished).
            _objlit_done = set(_lits.values())
    # Constant local arrays -> inline OP_LDTAB tables (local_arrays.py).
    from scumm2mi64.local_arrays import constant_local_arrays
    conv.const_local_arrays = constant_local_arrays(insts)
    _const_fill_offsets = {o for o, _v in conv.const_local_arrays.values()}

    # Background-animation throttle (scumm2mi64/anim_throttle.py).  SCUMM
    # writes background animations as `drawObject; breakHere` loops with no
    # delay, because the original engine sleeps to hold 10 Hz.  SCUMM64 does not
    # sleep, so such a loop redraws its object EVERY PASS and sets the rate the
    # whole game runs at — room 28's LS_206 alone costs 11.1 fps -> 5.1.  Where
    # a loop provably does nothing but draw, its breakHere becomes a delay.
    _anim_marks = {}
    _anim_spawn_scale = 1
    _anim_room = _room_of_dmp(dmp_path)
    if _anim_room is not None:
        _anim_spawn_scale = spawn_scale_for(_anim_room, dmp_path.stem)
        if _anim_spawn_scale > 1:
            print(f"    anim-throttle: {dmp_path.stem} — spawn delay x"
                  f"{_anim_spawn_scale} (animation controller)")
        _anim_ticks = anim_ticks_for(_anim_room, dmp_path.stem)
        if _anim_ticks:
            _marked, _loops = find_animation_yields(insts)
            if _marked:
                _anim_marks = {off: _anim_ticks for off in _marked}
                _ndraw = sum(1 for lp in _loops
                             for i in insts[lp[0]:lp[1] + 1]
                             if i.get('type') == 'draw_object')
                print(f"    anim-throttle: {dmp_path.stem} — "
                      f"{len(_anim_marks)} breakHere -> delay({_anim_ticks}) "
                      f"in {len(_loops)} draw-only loop(s), {_ndraw} drawObject")

    # Collect jump targets for label recording
    jump_targets = set()
    for inst in insts:
        for key in ('target', 'jump_target'):
            t = inst.get(key)
            if t is not None:
                jump_targets.add(t)

    # --- Expression-computed object ids -----------------------------------
    # SCUMM animates a frame family by COMPUTING the frame id, not only by
    # walking a literal-seeded cursor (objid_cursor_vars below):
    #
    #     Local[4] = 204 + Local[0]*14 + Local[1];  drawObject(Local[4])
    #
    # The literal base sits inside an expression, so no literal remap can
    # reach it and it shipped as the RAW SCUMM id.  At runtime a raw id below
    # MAX_OBJECTS is a COMPACT slot: room 15's waterfall (frames 204..245)
    # stamped state 1 on the ghost-ship deck doors (compact 205/207), the
    # hatch, LeChuck, the Sword Master map pin ... on every visit, so the
    # doors were already open when the ego first boarded.
    # Room 11's `drawObject(123 + random(2))` hit a banana, LeChuck, a sign.
    # Nor can the base just be remapped: room 15's family is not affine in
    # SCUMM64 (204..235 pool, 236..245 identity, 241 compact 93).
    #
    # So the computed SCUMM id is translated at the USE site, at runtime:
    # `if (v < MAX_OBJECTS) v += POOL_BASE`, then one equality case per
    # reachable id whose SCUMM64 id is neither its pool nor its identity id.
    # The reachable range comes from a small interval evaluation of the
    # expression (literal-bounded loop counters, random(N)); an operand it
    # cannot bound falls back to [base, base + OBJID_WALK_SPAN].  A range with
    # nothing to translate (room 28's 335..340 identity frames) costs nothing.
    # Only a def IMMEDIATELY feeding its use qualifies (no other write to the
    # var, no jump landing in between), so the value at the use is exactly
    # the expression's.  {use offset: (pool_mode, [(from, to), ...])}.
    from scumm2mi64.game_config import max_objects as _max_objects
    _MAX_OBJ = _max_objects()
    _OBJ_SPAN = 40                   # = OBJID_WALK_SPAN below
    _cond_types = ('cond_eq', 'cond_ne', 'cond_lt', 'cond_gt',
                   'cond_le', 'cond_ge')

    def _script_const(ref):
        """A literal, or a global THIS script assigns only constants to
        (room 28's `Var[163] = (350 - 341) / 3` loop bound), else None."""
        v = _var_literal(ref)
        if v is not None or not (isinstance(ref, dict)
                                 and ref.get('type') == 'global'):
            return v
        vals = set()
        for i in insts:
            r = i.get('result')
            if (isinstance(r, dict) and r.get('type') == 'global'
                    and r.get('id') == ref.get('id')):
                if i.get('type') == 'move':
                    c = _var_literal(i.get('value', {}))
                elif i.get('type') == 'expression':
                    c = _eval_constant_expression(i.get('ops', []))
                else:
                    c = None
                if c is None:
                    return None
                vals.add(c)
        return vals.pop() if len(vals) == 1 else None

    def _local_interval(lid, at):
        """[lo, hi] of loop counter Local[lid] as seen by the def at index
        `at`: its nearest preceding assignment (must be a literal) and the
        bound on the loop back-edge that re-enters at or before `at`.  Scoped
        to the loop because SCUMM reuses locals — room 28's LS_204 walks
        Local[0] over 0..2 and later over 335..369.  None if not bounded."""
        seed = None
        for i in reversed(insts[:at]):
            r = i.get('result')
            if (isinstance(r, dict) and r.get('type') == 'local'
                    and r.get('id') == lid):
                seed = (_var_literal(i.get('value', {}))
                        if i.get('type') == 'move' else None)
                break
        if seed is None:
            return None
        def_off = insts[at]['offset']
        for i in insts[at + 1:]:
            r = i.get('result')
            if (isinstance(r, dict) and r.get('type') == 'local'
                    and r.get('id') == lid):
                return None
            vr = i.get('var', {})
            if (i.get('type') in _cond_types and isinstance(vr, dict)
                    and vr.get('type') == 'local' and vr.get('id') == lid
                    and isinstance(i.get('target'), int)
                    and i['target'] <= def_off):
                bound = _script_const(i.get('value', {}))
                if bound is None:
                    return None
                return (min(seed, bound), max(seed, bound))
        return None

    def _expr_interval(ops, at):
        st = []
        for e in ops:
            o = e.get('op')
            if o == 'load':
                ref = e.get('val', {})
                v = _var_literal(ref)
                if v is not None:
                    st.append((v, v))
                elif isinstance(ref, dict) and ref.get('type') == 'local':
                    st.append(_local_interval(ref.get('id'), at))
                else:
                    st.append(None)
            elif o == 'embedded':
                ei = e.get('inst', {})
                m = (_var_literal(ei.get('max', {}))
                     if ei.get('type') == 'get_random' else None)
                st.append((0, m) if m is not None else None)
            elif o in ('add', 'sub', 'mul') and len(st) >= 2:
                b, a = st.pop(), st.pop()
                if a is None or b is None:
                    st.append(None)
                elif o == 'add':
                    st.append((a[0] + b[0], a[1] + b[1]))
                elif o == 'sub':
                    st.append((a[0] - b[1], a[1] - b[0]))
                else:
                    p = [x * y for x in a for y in b]
                    st.append((min(p), max(p)))
            else:
                return None
        return st[0] if len(st) == 1 else None

    def _objid_xlate_plan(ops, at):
        lits = [_var_literal(e.get('val', {})) for e in ops
                if e.get('op') == 'load']
        lits = [v for v in lits if v is not None and v > 0]
        if not lits:
            return None
        rng = _expr_interval(ops, at)
        if rng is None or rng[1] - rng[0] > 255:
            # Unbounded operand (a var-bounded loop, an arg, a global): take
            # the base's FRAME FAMILY — the run of consecutive ids that share
            # its room and name (room 15's unnamed 204..245; SC_102's unnamed
            # 304..307, which stops at 308 "jungle").
            base = max(lits)
            fam = _objid_family_index()
            hi = base
            while (hi + 1 - base <= _OBJ_SPAN and fam.get(hi + 1) is not None
                   and fam.get(hi + 1) == fam.get(base)):
                hi += 1
            rng = (base, hi)
        lo, hi = max(rng[0], 1), rng[1]
        # The base literal must itself be a reachable id.  Otherwise the
        # expression offsets a var that already holds a SCUMM64 id — room 15's
        # LS_201 `Local[1] = Local[0] + 3` off a cursor whose seed the
        # objid-cursor rule has already remapped to 40195.
        if hi < lo or not any(lo <= v <= hi for v in lits):
            return None
        dflt = lambda v: v + POOL_BASE if v < _MAX_OBJ else v
        pool = 'none' if lo >= _MAX_OBJ else ('all' if hi < _MAX_OBJ
                                               else 'cmp')
        # drawObject/setState only ever reach the CURRENT room's objects, so
        # only those need a case (room 86's fallback window otherwise listed
        # eleven other rooms' compacted items).
        cases = [(dflt(v), id_map[v]) for v in range(lo, hi + 1)
                 if v in id_map and id_map[v] != dflt(v)
                 and (_room_obj_ids is None or v in _room_obj_ids)]
        if pool == 'none' and not cases:
            return None
        return pool, cases, (lo, hi)

    _room_obj_ids = None
    _obj_dir = dmp_path.parent.parent / 'objects'
    if _obj_dir.is_dir():
        _room_obj_ids = {int(d.name[:4]) for d in _obj_dir.iterdir()
                         if d.is_dir() and d.name[:4].isdigit()}
    objid_expr_xlate = {}
    for _k, _d in enumerate(insts):
        if _d.get('type') != 'expression':
            continue
        _r = _d.get('result', {})
        if not (isinstance(_r, dict) and _r.get('type') in ('local', 'global')):
            continue
        _key = (_r.get('type'), _r.get('id'))
        for _u in insts[_k + 1:_k + 4]:
            if _u.get('offset') in jump_targets:
                break
            _o = _u.get('obj')
            if (_u.get('type') in ('draw_object', 'set_state')
                    and isinstance(_o, dict)
                    and (_o.get('type'), _o.get('id')) == _key):
                _plan = _objid_xlate_plan(_d.get('ops', []), _k)
                if _plan is not None:
                    objid_expr_xlate[_u['offset']] = _plan[:2]
                    print(f"  objid expr: {_key[0]}[{_key[1]}] computed in "
                          f"{_plan[2][0]}..{_plan[2][1]} -> runtime translate "
                          f"(pool={_plan[0]}, cases={_plan[1]})")
                break
            _w = _u.get('result') or (_u.get('var') if _u.get('type') in
                                      ('increment', 'decrement') else None)
            if (isinstance(_w, dict)
                    and (_w.get('type'), _w.get('id')) == _key):
                break

    def _emit_objid_xlate(plan, off):
        """The object id is on the eval stack: translate SCUMM -> SCUMM64 in
        CONV_SCRATCH_1 and leave the SCUMM64 id on the stack."""
        pool, cases = plan
        S = CONV_SCRATCH_1
        conv.emit(OP_STG, S)
        if pool != 'none':
            skip = 0x7D000000 + 64 * off
            if pool == 'cmp':
                conv.emit(OP_LDG, S)
                conv._emit_word_value(_MAX_OBJ)
                conv.emit(OP_LT)
                conv.emit(OP_JZ)
                conv.emit_jump_fixup(skip)
            conv.emit(OP_LDG, S)
            conv._emit_word_value(POOL_BASE)
            conv.emit(OP_ADD)
            conv.emit(OP_STG, S)
            conv.record_label(skip)
        for n, (frm, to) in enumerate(cases, 1):
            nxt = 0x7D000000 + 64 * off + n
            conv.emit(OP_LDG, S)
            conv._emit_word_value(frm)
            conv.emit(OP_EQ)
            conv.emit(OP_JZ)
            conv.emit_jump_fixup(nxt)
            conv._emit_word_value(to)
            conv.emit(OP_STG, S)
            conv.record_label(nxt)
        conv.emit(OP_LDG, S)

    # Collect Locals used as the X operand of putActor / walkActorTo. A literal
    # `move Local=N` into one of these is a SCUMM x-coordinate (0-319) that must
    # be halved to SCUMM64 game scale — exactly as a literal X operand is halved at
    # the putActor/walk site. The converter only sees the bare literal at the
    # `move`, so without this it stages the unscaled value and the actor lands
    # off-screen. Needed for cutscene zipline/mount scripts (room-48
    # LS_203/204/205 stage waypoints via `move Local=lit; putActor(ego,Local)`).
    # Y-coords and non-literal (computed, e.g. getActorX-derived) values are
    # left alone — only literal moves into X-operand Locals are scaled.
    xcoord_locals = set()
    xcoord_local_sites = []   # (offset, local_id) — for the loop-scoped test below
    # The Y operand's sites, for the same loop-scoped test: y is never scaled
    # (y_scale 1.0), but a literal compared against a y-carrying Local is a
    # coordinate, never an object id — see _is_loop_scoped_coord.
    ycoord_local_sites = []
    for inst in insts:
        if inst.get('type') in ('put_actor', 'walk_actor_to'):
            xo = inst.get('x', {})
            if isinstance(xo, dict) and xo.get('type') == 'local' and xo.get('id') is not None:
                xcoord_locals.add(xo['id'])
                xcoord_local_sites.append((inst['offset'], xo['id']))
            yo = inst.get('y', {})
            if isinstance(yo, dict) and yo.get('type') == 'local' and yo.get('id') is not None:
                ycoord_local_sites.append((inst['offset'], yo['id']))

    # Second anchor, the same one the GLOBAL pass below already applies: a var
    # COMPARED AGAINST a getActorX result holds a coordinate too, because the
    # threshold has to be in the same units as the engine's answer.  It is
    # never an X operand itself, so the put_actor/walk scan above cannot see
    # it.
    #
    # Room 39's LS_202 is the forcing case — the hell maze's treadmill:
    #     if (getActorX(EGO) <= 304) { Local[0] = 304 } else { Local[0] = 336 }
    #     do { breakHere() } until (getActorX(EGO) < Local[0])
    # The `<= 304` literal was scaled (its LHS is a getActorX result) but the
    # `Local[0] = 304/336` moves were not, so the wait compared a SCUMM64 x
    # (0..319) against a SCUMM threshold.  `x < 336` is then ALWAYS true and
    # the leftward-crossing arm fired the instant the ego reached the right
    # half — camera pan, forced walk, and LS_203 tearing down the half the
    # player was standing in.  Reads as "the right half of the maze is empty
    # flat background".
    _getactorx_res_local = {inst.get('result', {}).get('id')
                            for inst in insts
                            if inst.get('type') == 'get_actor_x'
                            and (inst.get('result') or {}).get('type') == 'local'}
    _getactorx_res_global = {inst.get('result', {}).get('id')
                             for inst in insts
                             if inst.get('type') == 'get_actor_x'
                             and (inst.get('result') or {}).get('type') == 'global'}
    xcoord_cmp_local_sites = []      # (offset, local_id) — comparison anchors only
    for inst in insts:
        if not str(inst.get('type', '')).startswith('cond_'):
            continue
        a, b = inst.get('var') or {}, inst.get('value') or {}
        for known, other in ((a, b), (b, a)):
            known_is_x = ((known.get('type') == 'global'
                           and known.get('id') in _getactorx_res_global)
                          or (known.get('type') == 'local'
                              and known.get('id') in _getactorx_res_local))
            # Do NOT exclude locals that are themselves a getActorX result
            # somewhere in the script: LS_202 uses Local[0] as the threshold
            # first and re-fills it from getActorX after the crossing, and a
            # getActorX result IS an x coordinate anyway — scaling a LITERAL
            # moved into it is right either way (the getActorX write is not a
            # literal move, so it is untouched).  Only a var compared against
            # ITSELF is meaningless.
            if (known_is_x and other.get('type') == 'local'
                    and other.get('id') is not None
                    and (known.get('type'), known.get('id'))
                        != (other.get('type'), other.get('id'))):
                xcoord_locals.add(other['id'])
                xcoord_local_sites.append((inst['offset'], other['id']))
                xcoord_cmp_local_sites.append((inst['offset'], other['id']))

    # The same question for GLOBALS.  SCUMM cutscenes stage walk targets and
    # wait thresholds in scratch globals (Var[100], Var[140]) exactly as they
    # do in Locals — `Exprmode Var[140] = (540 - 28); walkActorTo(ego,Var[140],
    # 143)` — and every literal in that arithmetic is SCUMM scale.  Left
    # unscaled the actor is sent to twice the intended X.  MI1's cannibal
    # village is the forcing case: SC_103 walks the three-headed monkey's
    # scene with four such globals, and SC_101/LF_037/LF_053 use the same
    # idiom for their wait thresholds.
    #
    # Two anchors prove a global is holding a SCUMM64-scale X:
    #   (a) it is the X operand of putActor / walkActorTo;
    #   (b) it is compared against a var this script filled from getActorX —
    #       the `until getActorX(5) < Var[140]` shape, whose threshold has to
    #       be in the same units as the engine's answer.
    # Globals are shared across scripts, so unlike Locals there is no "pure
    # carrier" tier: a write is scaled only when it REACHES one of those uses
    # before the global is rewritten (Var[100] is also MI1's dialogue verb
    # scratch, four lines later in this very script).
    xcoord_global_sites = []   # (offset, global_id)
    for inst in insts:
        if inst.get('type') in ('put_actor', 'walk_actor_to'):
            xo = inst.get('x', {})
            if isinstance(xo, dict) and xo.get('type') == 'global' and xo.get('id') is not None:
                xcoord_global_sites.append((inst['offset'], xo['id']))
    _getactorx_results = set()
    for inst in insts:
        if inst.get('type') == 'get_actor_x':
            r = inst.get('result') or {}
            if r.get('type') == 'global' and r.get('id') is not None:
                _getactorx_results.add(r['id'])
    for inst in insts:
        if not str(inst.get('type', '')).startswith('cond_'):
            continue
        a, b = inst.get('var') or {}, inst.get('value') or {}
        for known, other in ((a, b), (b, a)):
            if (known.get('type') == 'global'
                    and known.get('id') in _getactorx_results
                    and other.get('type') == 'global'
                    and other.get('id') is not None
                    and other['id'] not in _getactorx_results):
                xcoord_global_sites.append((inst['offset'], other['id']))
    xcoord_globals = {g for _, g in xcoord_global_sites}

    # Variables used as the OBJECT operand of setState/drawObject/getState —
    # object-id CURSORS.  SCUMM animates a stack of frame objects by walking
    # their ids:
    #
    #     Local[0] = 151; drawObject(Local[0]); breakHere(); Local[0]++;
    #     unless (Local[0] > 156) goto ...
    #
    # so every literal that SEEDS or BOUNDS such a variable is an object id and
    # must be remapped into SCUMM64's id space.  Two defaults are wrong here and
    # are overridden below: a plain `move var, literal` is normally not remapped
    # at all, and a comparison RHS normally suppresses POOL remaps (a literal
    # that maps into the pool is usually a coordinate/verb that merely collides
    # with a non-stateful object's id — but for a cursor it really is an object).
    #
    # This is safe only because the id map is AFFINE over any walked run:
    # tools/convert/gen_object_defs_wholegame.py keeps every run either all-identity or
    # all-pool, so `Local[0]++` still lands on the next frame after remapping.
    # If that ever breaks, the generator fails the run rather than letting this
    # emit a cursor that walks out of its family.
    #
    # Generalises the room-28-only `magic == b'EN'` loop-counter patch in the
    # `move` handler below, which was the same bug found from the other end.
    # "Is this var ever a setState/drawObject operand anywhere in the script"
    # is too coarse on its own — SCUMM reuses Local[0] and Var[100] as scratch
    # counters, so room 11's LS_205 walks frames 133..137 with Local[0] and
    # then re-purposes the SAME local as a plain `Local[0] = 15` countdown.
    # Every literal below is therefore bounded to the var's LIVE RANGE, exactly
    # as _literal_move_is_xcoord / _is_loop_scoped_xcoord do for coordinates.
    # 'if_state'/'if_not_state' are v4's getState (o4_ifState, opcode 0x8F) —
    # MI1 IS v4, so naming only the v5 'get_state' here missed every getState
    # in the game.  Room 39's LS_206 is the case that exposed it: it picks the
    # correct cave with `Local[0] = 507..510/538` in the arms of an if/else,
    # then gates on `if (getState(Local[0]) == 0)`.  With the gate invisible,
    # Local[0] was never an object-id cursor, the five literals shipped as RAW
    # SCUMM ids into Var[163] (SCUMM64 Var[183]) — while each cave's verb script
    # passes its COMPACT id to LS_205, which compares the two.  Compact 151 IS
    # scumm 509, so the comparison could never match and the maze counter never
    # advanced: the hell maze was unwinnable.
    #
    # The other obj-carrying IR types (set_owner, pickup_object/2, set_class,
    # class_of_is, walk_actor_to_object, put_actor_at_object, start_object,
    # get_object_owner, set_object_name, get_verb_entrypoint) are deliberately
    # NOT added here — each widens the "this var holds an object id" inference
    # game-wide and wants its own blast-radius check.
    objid_cursor_vars = set()
    objid_cursor_sites = []          # (offset, (var_type, var_id))
    for inst in insts:
        if inst.get('type') in ('set_state', 'draw_object', 'get_state',
                                'if_state', 'if_not_state'):
            o = inst.get('obj')
            if (isinstance(o, dict) and o.get('type') in ('local', 'global')
                    and o.get('id') is not None):
                key = (o['type'], o['id'])
                objid_cursor_vars.add(key)
                objid_cursor_sites.append((inst['offset'], key))

    # Offsets at which each Local/Var is (re)assigned — the live-range bound
    # for the two tests below.  increment/decrement carry no 'result' and so do
    # not end a range, which is what the walk loops need.
    var_def_sites = {}               # (var_type, var_id) -> [offset, ...]
    for inst in insts:
        r = inst.get('result')
        if (isinstance(r, dict) and r.get('type') in ('local', 'global')
                and r.get('id') is not None):
            var_def_sites.setdefault((r['type'], r['id']), []).append(inst['offset'])

    def _move_is_objid_cursor(result_ref, off):
        """True if the literal assigned at `off` SEEDS an object-id walk: the
        var reaches a setState/drawObject use before it is reassigned."""
        key = (result_ref.get('type'), result_ref.get('id'))
        if key not in objid_cursor_vars:
            return False
        nxt = min((o for o in var_def_sites.get(key, ()) if o > off),
                  default=None)
        return any(k == key and o > off and (nxt is None or o < nxt)
                   for o, k in objid_cursor_sites)

    # Seeds that survive the live-range test above.  They anchor the walk: any
    # OTHER literal moved into or compared against the same var within
    # OBJID_WALK_SPAN of one of them is part of the same frame family, and gets
    # the same remap.  The anchor is what keeps room 11's `Local[0] = 15`
    # countdown out (118 away from its 133..137 walk), while still catching
    # room 30's `if (Var[224] > 407) Var[224] = 404` — whose branches are
    # FORWARD, so a loop-body test would miss both bounds.
    # 40, not 32: room 28's LS_204 walks 335..369 (span 34) to tear the pirate
    # tableau down.  MUST match gen_object_defs_wholegame._WALK_MAX_SPAN — the
    # generator decides which ids may be compacted, this decides which literals
    # get remapped, and they have to agree on which literals those are.
    OBJID_WALK_SPAN = 40
    _objid_seed_anchors = {}         # (var_type, var_id) -> {literal, ...}
    for inst in insts:
        if inst.get('type') != 'move':
            continue
        r, v = inst.get('result'), inst.get('value')
        if not (isinstance(r, dict) and isinstance(v, dict)
                and v.get('type') == 'literal'
                and isinstance(v.get('value'), int)):
            continue
        if v['value'] in _objlit_done:
            continue
        if _move_is_objid_cursor(r, inst['offset']):
            _objid_seed_anchors.setdefault(
                (r['type'], r['id']), set()).add(v['value'])

    def _is_objid_cursor_literal(var_ref, lit):
        """True if `lit`, used with `var_ref`, is a frame id in an object-id
        walk this script drives."""
        if lit in _objlit_done:
            return False
        anchors = _objid_seed_anchors.get(
            (var_ref.get('type'), var_ref.get('id')))
        return bool(anchors) and any(abs(lit - a) <= OBJID_WALK_SPAN
                                     for a in anchors)

    # Offsets at which each Local is (re)assigned.  Bounds the "is this
    # literal an x-coordinate" question to the local's live range — see
    # _literal_move_is_xcoord.  increment/decrement carry no 'result' and so
    # do not end a range, which is what the slide loops need.
    local_def_sites = {}   # local_id -> [offset, ...] in ascending order
    for inst in insts:
        r = inst.get('result')
        if isinstance(r, dict) and r.get('type') == 'local' and r.get('id') is not None:
            local_def_sites.setdefault(r['id'], []).append(inst['offset'])

    def _refs_local(node, lid):
        """Recursively: does this operand tree mention Local[lid]?"""
        if isinstance(node, dict):
            if node.get('type') == 'local' and node.get('id') == lid:
                return True
            return any(_refs_local(v, lid) for v in node.values())
        if isinstance(node, (list, tuple)):
            return any(_refs_local(v, lid) for v in node)
        return False

    _reused_local_cache = {}

    def _local_reused_off_axis(lid):
        """True if Local[lid] is read anywhere other than as a putActor /
        walkActorTo X operand — i.e. the script re-purposes it."""
        if lid not in _reused_local_cache:
            hit = False
            _cmp_anchor_offs = {o for o, l in xcoord_cmp_local_sites if l == lid}
            for inst in insts:
                is_move = inst.get('type') in ('put_actor', 'walk_actor_to')
                # A comparison against a getActorX result is an ON-AXIS use,
                # not a re-purpose — it is the very thing that proved this
                # local is a coordinate.  Counting it as reuse would drop the
                # "pure carrier" tier and fall back to the live range, which a
                # two-armed `if/else` assignment defeats (see the docstring):
                # room 39's LS_202 assigns Local[0] in both arms and is read
                # ONLY by the two waits.
                if inst.get('offset') in _cmp_anchor_offs:
                    continue
                # ...nor is a getActorX result tested against a literal: that
                # literal is scaled below, so a sentinel moved into the local
                # must be too.  Zak's SC_070: `Local[1] = Local[2] = 1000;
                # if (kid in room 16) Local[n] = getActorX(n)`, then
                # `Local[1] == Local[2]` and `Local[1] != 1000`; Local[1] kept
                # 1000 against Local[2]'s 500.  Zak only (dialect
                # "xcoord_literal_tests"): it also changes MI2's room 79
                # LS_209, which no replay has checked.
                if (_game_config.dialect_flag('xcoord_literal_tests')
                        and lid in _getactorx_res_local
                        and str(inst.get('type', '')).startswith('cond_')
                        and (inst.get('value') or {}).get('type') == 'literal'):
                    continue
                for key, val in inst.items():
                    if key == 'result' or (is_move and key == 'x'):
                        continue          # assignment target / the X use itself
                    if _refs_local(val, lid):
                        hit = True
                        break
                if hit:
                    break
            _reused_local_cache[lid] = hit
        return _reused_local_cache[lid]

    def _literal_move_is_xcoord(lid, off):
        """True if a literal assigned to Local[lid] at `off` is a SCUMM
        x-coordinate that must be halved to SCUMM64 scale.

        "Is this local ever an X operand somewhere in the script"
        (xcoord_locals) is too coarse: SCUMM reuses locals as scratch.  Room
        42's LS_207 is the case — Local[2] is putActor's x for the fish
        spawn, then `Local[2] = 3` starts an animateCostume chore counter.
        Scaling that 3 to 1 made the fish cycle the wrong chores.

        Two tiers, because a live-range test alone is not control-flow aware:
        a local whose ONLY reads are X operands is a pure coordinate carrier,
        so every literal moved into it is a coordinate no matter which branch
        assigns it.  That case has to come first — room 48's LS_204/205 stage
        their waypoints in both arms of an if/else (`Local[1] = 264` /
        `Local[1] = 154`), and a linear "next def" scan stops the then-arm's
        range at the else-arm's assignment and never sees the putActor.

        Only when the local IS re-purposed do we fall back to the live range,
        which is what separates room 42's counter from room 35's slide.
        """
        if lid not in xcoord_locals:
            return False
        if not _local_reused_off_axis(lid):
            return True
        nxt = min((o for o in local_def_sites.get(lid, ()) if o > off),
                  default=None)
        return any(l == lid and o > off and (nxt is None or o < nxt)
                   for o, l in xcoord_local_sites)

    def _global_write_is_xcoord(result_ref, off):
        """True if the value written to a GLOBAL at `off` is a SCUMM
        x-coordinate that must be scaled to SCUMM64 units.

        Globals outlive the script, so the two-tier "pure carrier" shortcut
        _literal_move_is_xcoord uses for Locals is not available: Var[100] is
        a walk target in one half of SC_103 and MI1's dialogue verb scratch in
        the other.  Only the live range answers — the write must REACH an
        x-coordinate use (xcoord_global_sites) before the global is written
        again in this script.  increment/decrement carry no 'result' and so do
        not end a range, matching the Local rule.
        """
        if result_ref.get('type') != 'global':
            return False
        gid = result_ref.get('id')
        if gid is None or gid not in xcoord_globals:
            return False
        key = ('global', gid)
        nxt = min((o for o in var_def_sites.get(key, ()) if o > off),
                  default=None)
        return any(g == gid and o > off and (nxt is None or o < nxt)
                   for o, g in xcoord_global_sites)

    def _global_cmp_is_xcoord(var_ref, target, off):
        """True if a literal compared against a GLOBAL at `off` is an x
        coordinate: the clamp idiom `if (G > lit) G = lit2; walkActorTo(..,G,..)`.
        The write inside the guarded block (off < write < target) reaches an
        x-coordinate use (_global_write_is_xcoord), so lit2 is halved there;
        the bound must be halved with it.  Loom room 24 LS_200 (crossing the
        fence) clamps the click x with `if (Var[106] > 491) Var[106] = 491`:
        491 stayed in SCUMM units against a SCUMM64-unit Var[106], the clamp
        never fired and Bobbin was walked back across the gate it had just
        locked behind him.
        """
        if var_ref.get('type') != 'global' or not isinstance(target, int):
            return False
        gid = var_ref.get('id')
        if gid is None or gid not in xcoord_globals:
            return False
        nxt = min((o for o in var_def_sites.get(('global', gid), ()) if o > off),
                  default=None)
        if nxt is None or nxt >= target:
            return False
        # Only a LITERAL write is the clamp: MI2 room 66 compares getActorY's
        # result and then overwrites the global with getActorX inside the
        # same block, which is no bound on an x.
        w = next((i for i in insts if i.get('offset') == nxt), None)
        if w is None or (w.get('value') or {}).get('type') != 'literal':
            return False
        return _global_write_is_xcoord(var_ref, nxt)

    def _is_loop_scoped_xcoord(var_ref, target, off):
        """True if `var_ref` is a Local driving putActor/walkActorTo as its X
        operand FROM INSIDE the loop that this backward branch closes.

        SCUMM reuses locals as scratch, so "is ever an X operand anywhere in
        the script" (xcoord_locals) is too coarse to decide that a comparison
        literal is a coordinate.  Room 42's LS_207 is the counter-example:
        Local[2] is putActor's x for the fish spawn, then re-purposed a few
        lines later as an animateCostume chore counter cycling 3..7.  Treating
        the `unless (Local[2] > 7)` bound as a coordinate halved it to 3 and
        cut the chore loop to a single pass.

        The slide-through-a-doorway idiom this rule exists for always has the
        putActor INSIDE the loop the compare closes (room 35 LS_202/204, room
        37 LS_201, room 72 LS_202), so scoping to the loop body separates the
        two cleanly.  Anything else keeps the old behaviour.
        """
        return _is_loop_scoped_coord(var_ref, target, off, xcoord_local_sites)

    def _is_loop_scoped_coord(var_ref, target, off, sites):
        if var_ref.get('type') != 'local' or target is None or target >= off:
            return False
        lid = var_ref.get('id')
        return any(l == lid and target <= o < off for o, l in sites)

    # Dialogue state tracking (SCUMM VerbOps → SCUMM64 DLG_*)
    dialogue_choice_id = 0  # Current choice number (1-based), 0 = not in dialogue

    # Static _string[0] row for print(255) — see the actor-255 branch below.
    # Starts at the engine default; a text-less print(255,[Pos,...]) moves it.
    narrator_row = NARRATOR_DEFAULT_ROW
    # Static _string[0] colour for narrator lines (text_slot.SlotColor).
    slot_color = _text_slot.SlotColor()
    # Static _string[1] defaults for print(254) in-bitmap labels: centre flag,
    # position and colour are all sticky (see the actor-254 branch below).
    label_centered = False
    glyph_defaults = _glyph_print.LabelDefaults()   # label_font games
    label_pos = None        # (scumm_x, scumm_y) saved by a text-less parse
    label_color = None
    label_page_wraps = []   # (orig_row, rows_added) since the last screen clear
    label_page_rows = {}    # UI-font games: row -> pos_y of the label on it
    label_last = None       # UI-font games: (row, col, end col) of the last label
    dialogue_active = False  # True between startScript(32) and DIALOGUE_WAIT
    dialogue_dispatch_end = -1  # SCUMM offset where DROP+DIALOGUE_END should be emitted
    # True from an emitted OP_DIALOGUE_BEGIN until the matching OP_DIALOGUE_END.
    # NOT the same as `dialogue_active`, which drops at the click-wait: the
    # engine's dlg_mode stays up across the whole conversation (ego echo, NPC
    # reply, follow-up rounds) and only comes down on DIALOGUE_END or the owning
    # slot dying.  See the cursor_command branch for where the END is emitted.
    dlg_menu_open = False
    conv._auto_choice_id = 0  # Auto-incrementing choice ID for verb_ops without preceding expression
    conv._dlg_runtime_choice = False  # last commit-var store was not static
    suppress_yield_after_dlg_wait = False  # Suppress YIELD between DLG_WAIT and dispatch chain
    # Engine-agnostic dialogue: inject click-wait (poll MI64_DLG_SLOT) + SC_014
    # launch at the first break_here after DIALOGUE_BEGIN. Replaces the C-side
    # VM_START_GSCRIPT mailbox hack that starts SC_014 from a hardcoded PC with
    # hand-poked locals.
    dialogue_click_wait_injected = False

    # Locals in THIS script that hold a non-object index (see the
    # _LITERAL_COMPARE_NO_REMAP comment).  Keyed by dmp stem so the same
    # mechanism covers global (SC_xxx) and room (LS_xxx) scripts without
    # threading a script number through the signature.
    _no_remap_locals = _LITERAL_COMPARE_NO_REMAP.get(dmp_path.stem, set())
    _pool_remap_locals = (
        _LITERAL_COMPARE_POOL_REMAP.get(dmp_path.stem, set())
        | _LITERAL_COMPARE_POOL_REMAP.get(
            f"LF_{_room_of_dmp(dmp_path):03d}/{dmp_path.stem}"
            if _room_of_dmp(dmp_path) is not None else '', set()))
    # A v5 Local holding findObject's result IS an object id, so its compares
    # must see pool ids too.  MI2's map, LS_200: `Local[2] == 17` against live
    # 16017 missed Woodtick's approach path.
    if _game_config.scumm_version() >= 5:
        _pool_remap_locals = _pool_remap_locals | {
            _i['result'].get('id') for _i in insts
            if _i.get('type') == 'find_object'
            and isinstance(_i.get('result'), dict)
            and _i['result'].get('type') == 'local'}
    # Random SELECTORS: a Local whose every write is `getRandomNr(..) (+ k)`
    # holds a layout/case number, never an object id -- the dice roll is the
    # proof -- so `Local[N] == K` compares against it are case labels too.
    # Without this, room 39's LS_201 (right-half maze layouts 11..18) had its
    # `Local[0] == 15` and `== 18` arms remapped to 58/59 (SCUMM objects 15/18
    # have compact ids), so those two layouts never unlocked a single walkbox
    # and the whole right half stayed sealed whenever either was rolled.
    _rand_writes = {}
    for _i in insts:
        _r = _i.get('result')
        if isinstance(_r, dict) and _r.get('type') == 'local':
            _is_rand = (_i.get('type') == 'expression' and any(
                o.get('op') == 'embedded'
                and (o.get('inst') or {}).get('type') == 'get_random'
                for o in _i.get('ops', [])))
            _rand_writes.setdefault(_r.get('id'), []).append(_is_rand)
    _no_remap_locals = _no_remap_locals | {
        lid for lid, w in _rand_writes.items() if w and all(w)}
    # Room SELECTORS: a Local the same script uses as a ROOM operand --
    # putActorInRoom's room, loadRoom/loadRoomWithEgo's room, or either side
    # of a VAR_ROOM compare -- holds a room number, so `Local[N] == K`
    # compares against it are room ids, never object ids.  The Local twin of
    # room_vars.room_holding_globals() for script globals.  Without this,
    # MI1's SC_064 (the storekeeper's room-to-room chase, one self-restart per
    # room) had its `Local[0] == 85` arm remapped to 69 (SCUMM object 85, a
    # cabinet, has compact id 69): the restart into room 85 (the Melee map)
    # matched no arm, fell through to stopScript(0), and the storekeeper was
    # never seen again -- the chase died at the lookout.
    _room_locals = set()
    for _i in insts:
        _t = _i.get('type')
        _cands = []
        if _t in ('put_actor_in_room', 'load_room', 'load_room_with_ego'):
            _cands.append(_i.get('room'))
        elif _t in ('cond_eq', 'cond_ne'):
            _v, _w = _i.get('var'), _i.get('value')
            if (isinstance(_v, dict) and _v.get('type') == 'global'
                    and _v.get('id') == VAR_ROOM_ID):
                _cands.append(_w)
            elif (isinstance(_w, dict) and _w.get('type') == 'global'
                    and _w.get('id') == VAR_ROOM_ID):
                _cands.append(_v)
        for _c in _cands:
            if isinstance(_c, dict) and _c.get('type') == 'local':
                _room_locals.add(_c.get('id'))
    _no_remap_locals = _no_remap_locals | _room_locals

    # Walk N frames, then face the walker:  walkActorTo*(W, ..); breakHere xN;
    # faceActor(F, W).  SCUMM steps a walking actor once per frame at its walk
    # speed (ActorOps StepDist, default 8,2), so after N frames W has covered
    # N steps and faceActor reads THAT displacement (v4 faceToObject: up/down
    # when it is under half the target's width horizontally).  SCUMM64's walker
    # does not take a step per VM tick -- it started a frame late and moved
    # once in LS_207's three -- so the facing came out "front" where SCUMM
    # says "right".  Wait instead until W has covered N steps' worth of x or y
    # (the same vector, however many ticks it takes) or has stopped moving.
    # MI1's hell maze LS_207 is the case: the navigator head's hint.
    _walk_face_waits, _walk_face_skip = {}, set()
    _used_locals = set()
    def _collect_locals(node):
        if isinstance(node, dict):
            if node.get('type') == 'local' and isinstance(node.get('id'), int):
                _used_locals.add(node['id'])
            for v in node.values():
                _collect_locals(v)
        elif isinstance(node, list):
            for v in node:
                _collect_locals(v)
    _collect_locals(insts)
    _free_locals = [l for l in range(6, 0, -1) if l not in _used_locals]
    for _k, _wi in enumerate(insts):
        if _wi.get('type') not in ('walk_actor_to_object', 'walk_actor_to_actor',
                                   'walk_actor_to'):
            continue
        _W = _var_literal(_wi.get('actor', {}))
        if _W is None:
            continue
        _j = _k + 1
        while _j < len(insts) and insts[_j].get('type') == 'break_here':
            _j += 1
        _n = _j - _k - 1
        if (_n == 0 or _j >= len(insts) or insts[_j].get('type') != 'face_actor'
                or _var_literal(insts[_j].get('obj', {})) != _W
                or _var_literal(insts[_j].get('actor', {})) is None
                or len(_free_locals) < 2):
            continue
        _sx, _sy = 8, 2                          # ScummVM Actor defaults
        for _ai in insts:
            if (_ai.get('type') == 'actor_ops'
                    and _var_literal(_ai.get('actor', {})) == _W):
                for _op in _ai.get('ops', []):
                    if _op.get('sub') == 2:
                        _a1, _a2 = _var_literal(_op.get('a1', {})), _var_literal(_op.get('a2', {}))
                        if _a1 is not None and _a2 is not None:
                            _sx, _sy = _a1, _a2
        _F = _var_literal(insts[_j]['actor'])
        _brk = [insts[_q]['offset'] for _q in range(_k + 1, _j)]
        _walk_face_waits[_brk[0]] = (_W, _F, max(1, int(_n * _sx * x_scale)),
                                     max(1, _n * _sy), _free_locals[0],
                                     _free_locals[1], _n)
        _walk_face_skip.update(_brk[1:])
        print(f"    walk-then-face: {_n} frame(s) of actor {_W} before "
              f"faceActor({_F}, {_W}) -> wait for |dx| >= {int(_n * _sx * x_scale)} "
              f"or |dy| >= {_n * _sy}, at least {_n} tick(s) "
              f"(Local[{_free_locals[0]}]/[{_free_locals[1]}] scratch)")

    def _emit_state_var_chain(obj_val, state_ref, off):
        """setState(<literal obj>, <var state>) — the VM's SETSTATE ops take
        the state inline, so test the var against each state the object has
        (0 and its images 1..N, _obj_image_count) and set that one."""
        n = _obj_image_count(obj_val)
        if n == 0 or not _emit_var_load_check(conv, state_ref):
            print(f"    WARNING: setState({obj_val}, <var>) at SCUMM offset "
                  f"0x{off:04X}: no image count / unloadable state, dropped")
            return
        remapped = _remap(obj_val)
        for k in range(n + 1):
            _emit_var_load(conv, state_ref)
            conv._emit_word_value(k)
            conv.emit(OP_EQ)
            conv.emit(OP_JZ)
            patch_pos = len(conv.bytecode)
            conv.emit_word(0)
            conv.emit(OP_SETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF,
                      STATE_DRAWOBJ if k == 1 else k)
            land = len(conv.bytecode)
            conv.bytecode[patch_pos] = land & 0xFF
            conv.bytecode[patch_pos + 1] = (land >> 8) & 0xFF
            conv.self_resolved_jumps.append(patch_pos)

    def _remap(oid):
        """Remap SCUMM object ID to SCUMM64 object ID."""
        return id_map.get(oid, oid)

    def _remap_nonpool(oid):
        """Like _remap, but leave POOL ids (>= POOL_BASE) unmapped.  A literal
        that maps into the pool is (whole-game) a coordinate/value/verb that
        merely collides with a non-stateful object's SCUMM id, not a real
        object reference (same rationale as the comparison-RHS guard).  Used
        for startScript/chainScript args: SC_057 passes putActor coordinates
        134/123 to SC_110, which were remapped 134->40134 / 123->40123 and
        teleported the ego off-screen (invisible -> can't move -> hung).
        Stateful object args (compact id < POOL_BASE, e.g. an inventory item)
        still remap normally."""
        r = id_map.get(oid, oid)
        return oid if r >= POOL_BASE else r

    def _arg_remap(callee, ai, val):
        """_remap_nonpool for a startScript/chainScript literal arg -- unless
        the callee reads that Local as a ROOM number (util.callee_room_arg_
        indices), in which case the value is a room id and travels raw."""
        if ai in callee_room_arg_indices(callee):
            return val
        if ai in callee_object_arg_indices(callee):
            return _remap(val)
        return _remap_nonpool(val)

    def _scale_dx(val):
        """Scale a RELATIVE x delta (a screen-boundary offset).

        NOT _scale_x: that one clamps a negative result to 0, because an
        absolute walk target cannot be off-screen left.  A delta is different
        — it is added to getActorX downstream, and negative deltas are exactly
        how the island-map screens carry the ego leftwards across a boundary.
        Clamping one to 0 would turn "move 100 left" into "don't move".

        Sign-extend, scale, and re-encode as 16-bit two's complement so the
        VM's ADD sees the same negative value SCUMM did.
        """
        if x_scale == 1.0 or not isinstance(val, int):
            return val
        v = val - 0x10000 if val >= 0x8000 else val
        return int(v * x_scale) & 0xFFFF

    def _scale_x(val):
        if x_scale != 1.0 and isinstance(val, (int, float)):
            # Sign-extend signed-16-bit X (walk-offscreen idiom, e.g. -25 =
            # 65511) before scaling — else a small negative flips to a large
            # positive and the actor walks the wrong way. Then clamp to >=0:
            # SCUMM64's walkbox pipeline can't route to a negative X, so
            # "walk off-left" becomes "walk to the left edge" (x=0). See
            # util.scale_x.
            if isinstance(val, int) and val >= 0x8000:
                val -= 0x10000
            scaled = int(val * x_scale)
            return 0 if scaled < 0 else scaled
        return val

    def _scale_y(val):
        if y_scale != 1.0 and isinstance(val, (int, float)):
            return int(val * y_scale)
        return val

    def _scale_x_expr_ops(ops):
        """Halve a SCUMM-scale X coordinate that an *expression* computes.

        The literal path (`move Local=lit; putActor(...,Local)`) is scaled by
        _literal_move_is_xcoord, but SCUMM also builds coordinates
        arithmetically — room 51's LS_208 walks the Fettucini brothers up to
        the ego with `Local[1] = 100 + Local[0]*8` inside a 14-pass putActor
        loop.  Left unscaled those land at SCUMM x 212/283 instead of SCUMM64
        106/141 (room 51 is only 216 wide), so both brothers ended up snapped
        against the wrong walkbox instead of flanking the ego.

        Scaling is structural, not a blanket `/2` on the result, because some
        leaves are ALREADY in SCUMM64 units:
          * literal            -> halve (SCUMM units)
          * getActorX/Y result -> leave (the engine returns SCUMM64 units)
          * variable / local   -> leave (either already-scaled, or unitless)
          * random(N)          -> halve N (a coordinate *span*)
          * add/sub            -> scale both sides
          * mul                -> scale exactly ONE side, preferring the
                                  literal (`counter * step` scales the step;
                                  `random(160) * 2` scales the 2)
          * div                -> scale the numerator only
        So `getActorX(ego) - 20` becomes `getActorX(ego) - 10`, not
        `(getActorX(ego) - 20) / 2`.

        Returns a fresh ops list; the caller only applies it when the result
        Local is an x-coordinate carrier (_literal_move_is_xcoord).
        """
        if x_scale == 1.0:
            return ops
        # Copy every dict we may rewrite so the reader's instruction list
        # (already scanned by the local_def_sites / xcoord pre-passes) is
        # left untouched.
        new_ops = []
        for eop in ops:
            if eop.get('op') == 'load':
                new_ops.append({'op': 'load', 'val': dict(eop.get('val', {}))})
            elif eop.get('op') == 'embedded':
                inst_c = dict(eop.get('inst', {}))
                if 'max' in inst_c and isinstance(inst_c['max'], dict):
                    inst_c['max'] = dict(inst_c['max'])
                new_ops.append({'op': 'embedded', 'inst': inst_c})
            else:
                new_ops.append(dict(eop))

        # RPN -> tree.  Bail out (unscaled) on anything we can't model.
        stack = []
        for eop in new_ops:
            o = eop.get('op')
            if o == 'load':
                stack.append(('leaf', eop))
            elif o == 'embedded':
                stack.append(('emb', eop))
            elif o in ('add', 'sub', 'mul', 'div'):
                if len(stack) < 2:
                    return ops
                right = stack.pop()
                left = stack.pop()
                stack.append((o, left, right))
            else:
                return ops
        if len(stack) != 1:
            return ops

        def _is_literal_leaf(node):
            return (node[0] == 'leaf'
                    and node[1]['val'].get('type') == 'literal'
                    and isinstance(node[1]['val'].get('value'), int))

        def _is_scumm_scale_leaf(node):
            """A leaf the ENGINE fills in SCUMM units — VAR_CAMERA_POS_X.
            Cannot be halved at build time (its value only exists at run
            time), so it is marked here and expanded to `load; XSCALE` below.
            """
            return (node[0] == 'leaf'
                    and node[1]['val'].get('type') == 'global'
                    and node[1]['val'].get('id') == SCUMM_SCALE_X_VAR)

        def _mark(node):
            kind = node[0]
            if kind == 'leaf':
                if _is_literal_leaf(node):
                    v = node[1]['val']
                    v['value'] = _scale_x(v['value'])
                elif _is_scumm_scale_leaf(node):
                    node[1]['__xscale__'] = True
            elif kind == 'emb':
                inst_c = node[1].get('inst', {})
                if inst_c.get('type') == 'get_random':
                    m = inst_c.get('max', {})
                    if m.get('type') == 'literal' and isinstance(m.get('value'), int):
                        # random() spans are inclusive-ish; never collapse to 0.
                        m['value'] = max(1, _scale_x(m['value']))
                # get_actor_x / get_actor_y already return SCUMM64 units.
            elif kind in ('add', 'sub'):
                _mark(node[1])
                _mark(node[2])
            elif kind == 'mul':
                if _is_literal_leaf(node[2]):
                    _mark(node[2])
                elif _is_literal_leaf(node[1]):
                    _mark(node[1])
                else:
                    _mark(node[1])
            elif kind == 'div':
                _mark(node[1])

        _mark(stack[0])
        # Expand every MARKED leaf into `load <var>; xscale`.  RPN, so the
        # extra op lands directly on the value it scales and the arity of the
        # binops above it is unchanged.  Marked, not matched by value: a
        # camera read that _mark deliberately left alone (the unscaled side of
        # a mul) must stay unscaled.
        if any(e.get('__xscale__') for e in new_ops):
            expanded = []
            for eop in new_ops:
                marked = eop.pop('__xscale__', False)
                expanded.append(eop)
                if marked:
                    expanded.append({'op': 'xscale'})
            new_ops = expanded
        return new_ops

    def _parse_text(text_raw: str) -> str:
        """Process raw SCUMM text for SCUMM64."""
        text = text_raw
        if _PRINT_GETNAME and text:
            text = _NAME_TOKEN_RE.sub('', text)
        if _TPL_TOKEN.search(text or '') or any(
                int(x) in STR_STORE_SLOTS for x in _TPL_STRING.findall(text or '')):
            # A getName/getVerb/getString placeholder reaching literal text is drawn
            # verbatim ("I have this {getNameVar(global:300)}."): route the
            # site through _message_template.
            print(f"    Warning: runtime placeholder printed as literal text: "
                  f"{text!r}")
        text = text.replace('^', chr(NEWLINE_MARKER))
        # SCUMM control codes: \xfe\x01 = newline, \xff = wait
        text = re.sub(r'\\xfe\\x01', chr(NEWLINE_MARKER), text)
        text = re.sub(r'\\xff', chr(WAIT_MARKER), text)
        # Accented characters.  A translated release (input charset cp437)
        # keeps each CP437 letter its UI font draws and folds the rest to the
        # plain letter (game_config.cp437_text); any other input folds the
        # few it has, or drops them, as it always has.
        cp437 = _game_config.cp437_text()
        if cp437:
            text = re.sub(r'\\x([89a-eA-E][0-9a-fA-F])',
                          lambda m: cp437.get(int(m.group(1), 16), m.group(0)), text)
        text = re.sub(r'\\x8[89a]', 'e', text)
        text = re.sub(r'\\x82', 'e', text)
        text = re.sub(r'\\x85', 'a', text)
        text = re.sub(r'\\x0[fF]', '', text)
        # \xFA is SCUMM's hard space (the credits' "Aaron\xFAMuszalski"):
        # kept as byte $FA, which both renderers draw as a space and no
        # word-wrap breaks at (they break at $20).  Stripped, names ran
        # together ("AaronMuszalski").
        text = re.sub(r'\\x[fF][aA]', chr(0xFA), text)
        # Strip remaining unknown escape sequences
        text = re.sub(r'\\x[0-9a-fA-F]{2}', '', text)
        text = text.rstrip()
        if not text:
            text = ' '
        # last: the escape operand is any byte, which the rewrites above
        # would take for text (util.resolve_getint)
        text = resolve_getint(text)
        return text


    def _resolve_actor(ref):
        """Resolve actor reference to (actor_id, is_var_global, local_id).

        Exactly one of actor_id / local_id is non-None on success:
          literal actor:      (N,    False, None)
          Var[1] (ego):       (1,    False, None)   # fast-path
          global var actor:   (gid,  True,  None)
          local var actor:    (None, False, lid)    # caller must stage via scratch
          unresolvable:       (None, False, None)
        """
        lit = _var_literal(ref)
        if lit is not None:
            return (lit, False, None)
        gid = _var_global_id(ref)
        if is_fixed_ego(ref):  # Var[1] = VAR_EGO
            return (1, False, None)
        if gid is not None:
            return (gid, True, None)
        lid = _var_local_id(ref)
        if lid is not None:
            return (None, False, lid)
        return (None, False, None)

    def _classify_operand(ref):
        """Classify a SCUMM var reference for var-encoded opcode emission.

        Returns (kind, value):
          ('lit',  N)    - immediate literal value N
          ('gvar', gid)  - global variable at index gid (0..255)
          ('lvar', lid)  - local variable at index lid (0..6)
          (None, None)   - unresolvable (bit var, expression, out-of-range, ...)

        Var[1] (VAR_EGO) fast-paths to ('lit', 1): SCUMM64's ego actor id is
        always 1, and the 3-byte literal form is more compact than the
        var-indexed form. Matches _resolve_actor's historical behavior so
        existing bytecode size stays unchanged.

        The 'lvar' branch needs staging into a scratch global before the
        consuming opcode — callers hand off to _stage_lvar_to_gvar().
        """
        lit = _var_literal(ref)
        if lit is not None:
            return ('lit', lit)
        gid = _var_global_id(ref)
        if is_fixed_ego(ref):  # Var[1] = VAR_EGO: treat as literal 1
            return ('lit', 1)
        if gid is not None:
            if gid > 255:
                return (None, None)
            return ('gvar', gid)
        lid = _var_local_id(ref)
        if lid is not None:
            if not local_ok(conv, lid):
                return (None, None)
            return ('lvar', lid)
        return (None, None)

    def _stage_lvar_to_gvar(kind, value, scratch_global):
        """Promote 'lvar' to 'gvar' by emitting LDL+STG into scratch_global.
        Other kinds pass through unchanged. Returns (kind, value) or
        (None, None) if staging refused (local out of range)."""
        if kind == 'lvar':
            if not _stage_local_as_global_scratch(conv, value, scratch_global):
                return (None, None)
            return ('gvar', scratch_global)
        return (kind, value)

    def _stage_x_operand(x_op, x_ref, scratch_global=CONV_SCRATCH_1):
        """Stage a walkActorTo/putActor X operand.

        Same as _stage_lvar_to_gvar, except that an engine global holding a
        SCUMM-scale X (VAR_CAMERA_POS_X, VAR_VIRT_MOUSE_X) is converted with a
        runtime OP_XSCALE first: the VM reads this operand as a plain global
        INDEX and hands the walker whatever is in it, with no scaling of its
        own.  See util.is_scumm_scale_x_ref.
        """
        if is_scumm_scale_x_ref(x_ref) or (
                x_op[0] != 'lit' and
                (_room_of_dmp(dmp_path), getattr(conv, 'script_num', None))
                in _SCUMM_X_SCRIPTS):
            return emit_scumm_x_to_mi64(conv, x_ref, scratch_global)
        return _stage_lvar_to_gvar(*x_op, scratch_global=scratch_global)

    def _stage_indexed_xy(x, y, inst):
        """An indexed x / y operand (`Var[base + Var[n]]`) that
        _classify_operand cannot name: load it through the indexed path into
        a scratch global.  x is a SCUMM coordinate, so it is XSCALEd on the
        way (the VM takes a var x verbatim).  MI2 room 49's LS_200 places the
        shopkeeper at one of five spots this way,
        `putActor(9, Var[160 + Var[100]], Var[165 + Var[100]])`; the whole
        putActor used to be dropped without a word.  Returns (x, y, x_staged)."""
        x_ref, y_ref = inst.get('x', {}), inst.get('y', {})
        x_staged = False
        if x[0] is None and isinstance(x_ref, dict) and x_ref.get('type') == 'indexed':
            x = emit_scumm_x_to_mi64(conv, x_ref, CONV_SCRATCH_1)
            x_staged = x[0] is not None
        if y[0] is None and isinstance(y_ref, dict) and y_ref.get('type') == 'indexed':
            if _emit_var_load(conv, y_ref):
                conv.emit(OP_STG, CONV_SCRATCH_2)
                y = ('gvar', CONV_SCRATCH_2)
        return x, y, x_staged

    def _emit_byte_operand(kind, value):
        """Emit a byte-param operand after the opcode byte.
        Literal → 1 byte. 'gvar' → 2 bytes (idx_lo, ignored hi=0).
        VM's vm_fetch_byte_param reads 2 bytes when the mask bit is set on
        VM_OPCODE, otherwise 1 byte — so size depends on caller's opcode."""
        if kind == 'gvar':
            conv.emit(value & 0xFF)
            conv.emit(0)
        else:  # 'lit'
            conv.emit(value & 0xFF)

    def _emit_word_operand(kind, value, scale_fn=None):
        """Emit a word-param operand. Always 2 bytes (literal word OR var_idx+0).
        scale_fn applied only on 'lit' path (coordinate scaling)."""
        if kind == 'gvar':
            conv.emit(value & 0xFF)
            conv.emit(0)
        else:  # 'lit'
            v = scale_fn(value) if scale_fn else value
            conv.emit_word(v)

    # Track variables holding x-coordinates (from getActorX) for auto-scaling
    x_coord_vars = set()  # set of (var_type, var_id) tuples

    # ...and UNTAINT it again when the same var is overwritten by a query that
    # definitively does not yield an x coordinate.  SCUMM reuses VAR_RESULT
    # (Global[0]) as the universal scratch, so the taint is otherwise permanent
    # for the rest of the script and silently halves the next literal compared
    # against it.  SC_075 (boarding the ghost ship) is the worst case:
    #
    #     0x0077  getActorX(ego) -> VAR_RESULT      ; taints ('global', 0)
    #     0x007c  unless (VAR_RESULT < 320)         ; 320 -> 160   correct
    #     0x0263  getActorY(ego) -> VAR_RESULT      ; still tainted!
    #     0x0268  unless (VAR_RESULT < 130)         ; 130 ->  65   WRONG
    #
    # The ego walks to y=125 and the script spins until y < 65, which never
    # happens — and because that poll sits between startScript(207) (the
    # "Yikes!" yelp loop) and the stopScript that ends it, the ego yelps
    # forever inside a cutscene that can never reach its endCutscene.  Note
    # the SAME literal 130 converts correctly at 0x0068, earlier in the very
    # same script, because the x taint has not been applied yet.
    #
    # Arithmetic is deliberately NOT listed: an x coordinate plus or minus a
    # delta is still an x coordinate, and three call sites (rooms 42/83,
    # SC_144) depend on the taint surviving an add/sub.  Only queries whose
    # result is a different KIND of quantity clear it.
    _NON_XCOORD_PRODUCERS = ('get_actor_y', 'get_actor_walkbox', 'get_dist')

    # ...and the taint above is LINEAR: once set it covers every later offset
    # until one of those three queries.  SCUMM reuses locals, so a getActorX
    # into Local[1] at 0x086E of MI2's SC_048 still halved the literals of an
    # unrelated object loop at 0x2546 (`Local[1] = 16 .. < 999`, `!= 76`):
    # 76 became 38, so the jail confiscated the pieces of eight and spared
    # object 38.  _xtaint_reach is the control-flow answer: the vars some
    # getActorX result can reach at each offset without being overwritten
    # (forward union over jumps; arithmetic keeps the taint, as above).  A
    # compare counts as an x compare only if BOTH say so, so this only ever
    # removes a taint: a clamp like `if (x < 40) x = 40; if (x > 280) ...`
    # stays scaled, because the getActorX path still reaches the second test.
    # MI1 converts byte-identically (no compare loses its taint there).
    def _xtaint_reach_of(insts):
        keep = ('add', 'subtract', 'multiply', 'divide', 'expression')
        idx = {i['offset']: n for n, i in enumerate(insts)}
        def _key(r):
            return (r.get('type'), r.get('id')) if isinstance(r, dict) else None
        def _succ(n):
            i = insts[n]; t = i.get('type'); out = []
            if t in ('stop', 'chain_script'):
                return out
            if t != 'jump' and n + 1 < len(insts):
                out.append(n + 1)
            tg = i.get('target')
            if isinstance(tg, int) and tg in idx:
                out.append(idx[tg])
            return out
        live_in = [set() for _ in insts]
        work = list(range(len(insts)))
        while work:
            n = work.pop()
            i = insts[n]; t = i.get('type'); r = _key(i.get('result'))
            out = set(live_in[n])
            if t == 'get_actor_x' and r:
                out.add(r)
            elif r and t not in keep:
                out.discard(r)
            for m in _succ(n):
                if not out <= live_in[m]:
                    live_in[m] |= out
                    work.append(m)
        return {insts[n]['offset']: live_in[n] for n in range(len(insts))}
    _xtaint_reach = _xtaint_reach_of(insts)

    # Detect canonical var-box setBoxFlags counted loops and unroll them
    # to literal SETBOXFLAGS bursts.  The move/inc/cond_lt that the loop
    # is built from are added to ls_sbf_skip so the main dispatch below
    # suppresses their normal emit (eval-stack push/pop + JZ).
    ls_sbf_unroll, ls_sbf_skip = find_setboxflags_loop_unrolls(insts)

    # Counted object-id walks that PICK UP their cursor are unrolled to literal
    # pickups so each id can hold a compact slot — the only kind of id that can
    # be owned.  MI1's two are both OC handlers, so this side is parity only
    # (the recurring "check the other converter" gap); keep them identical.
    ls_own_unroll, ls_own_skip = find_ownership_walk_unrolls(insts)

    # Class-probe loops (SC_008's preposition oracle) walk a RANGE of
    # classes with a variable class operand SCUMM64 cannot express; unroll
    # to one literal probe per class.  See find_class_probe_loop_unrolls.
    ls_cls_unroll, ls_cls_skip = find_class_probe_loop_unrolls(insts)

    skip_dead_code = False  # Set True after DO_SENTENCE-as-stop to skip unreachable code
    # Tracks the var (as a comparable key) that the IMMEDIATELY PRECEDING
    # instruction filled with a getObjectOwner / getState result.  The
    # comparison handler below uses it to suppress the object-id remap of the
    # comparison's RHS: an owner (OWNER_ROOM=15, actor 1..13) or state (0..N)
    # is a semantic constant, NOT an object id, so remapping it (e.g. 15→58
    # because SCUMM obj 15 moved to SCUMM64 58) silently rewrites the constant and
    # breaks the compare.  This regressed SC_004's `getObjectOwner(obj) != 15`
    # walk-to-object gate, aborting every WALKTO-to-object (all room exits).
    _owner_state_result_key = None

    def _var_cmp_key(ref):
        if not isinstance(ref, dict):
            return None
        return (ref.get('type'), ref.get('id'), ref.get('name'))

    for _i, inst in enumerate(insts):
        off = inst['offset']
        itype = inst.get('type', 'unknown')
        drop_int_stores(f"before SCUMM offset 0x{off:04X}")
        # Drop a stale getActorX taint before this instruction's own handling
        # (see _NON_XCOORD_PRODUCERS above).  Ordering inside one instruction
        # is irrelevant — no instruction both reads a compare literal and
        # writes the compared var.
        if itype in _NON_XCOORD_PRODUCERS:
            _res = inst.get('result')
            if isinstance(_res, dict):
                x_coord_vars.discard((_res.get('type'), _res.get('id')))
        # Capture (and clear) the owner/state-result marker from the previous
        # iteration so it applies to exactly this one instruction.
        _prev_owner_state_key = _owner_state_result_key
        _owner_state_result_key = None

        # Record label if this is a jump target
        if off in jump_targets:
            conv.record_label(off)
            skip_dead_code = False  # Reachable from a jump — resume emitting
        conv.record_label(off)

        # Skip unreachable code after DO_SENTENCE (which sets YIELD_STOP)
        if skip_dead_code:
            continue

        # Walk-N-frames-then-face (see _walk_face_waits below): the first
        # break_here becomes a displacement wait, the rest are dropped.
        if off in _walk_face_waits:
            _wW, _wF, _tx, _ty, _tl, _tc, _tn = _walk_face_waits[off]
            _top = 0x7E000000 + 4 * off          # synthetic label keys: ints,
            _done = _top + 1                      # clear of any script offset
            _moving = _top + 2
            conv._emit_word_value(_tn)            # SCUMM gives the walker N
            conv.emit(OP_STL, _tc)                # frames before it looks
            conv.record_label(_top)
            conv.emit(OP_YIELD)
            for _getop, _thr in ((OP_GETACTX, _tx), (OP_GETACTY, _ty)):
                conv.emit(_getop, _wW)                    # walker - facer
                conv.emit(_getop, _wF)
                conv.emit(OP_SUB)
                conv.emit(OP_STL, _tl)
                conv.emit(OP_LDL, _tl)
                conv._emit_word_value(_thr)
                conv.emit(OP_GE)
                conv.emit(OP_JNZ)
                conv.emit_jump_fixup(_done)
                conv.emit(OP_LDL, _tl)
                conv._emit_word_value(-_thr)
                conv.emit(OP_LE)
                conv.emit(OP_JNZ)
                conv.emit_jump_fixup(_done)
            # The first N ticks always wait (the walk may not have started
            # yet -- LS_207 restarts it whenever the target changes); after
            # that, a walker that has stopped short ends the wait, as SCUMM's
            # would have been standing still at frame N.
            conv.emit(OP_LDL, _tc)
            conv.emit(OP_JZ)
            conv.emit_jump_fixup(_moving)
            conv.emit(OP_LDL, _tc)
            conv._emit_word_value(1)
            conv.emit(OP_SUB)
            conv.emit(OP_STL, _tc)
            conv.emit(OP_JMP)
            conv.emit_jump_fixup(_top)
            conv.record_label(_moving)
            conv.emit(OP_GETACTMOVING, _wW)               # stopped: stop waiting
            conv.emit(OP_JZ)
            conv.emit_jump_fixup(_done)
            conv.emit(OP_JMP)
            conv.emit_jump_fixup(_top)
            conv.record_label(_done)
            continue
        if off in _walk_face_skip:
            continue

        # putActorAtObject(actor, obj) -> putActor(actor, walk_x, walk_y).
        # ScummVM's o5_putActorAtObject calls getObjectXYPos, which for <= v5
        # returns the object's walk-to point (od.walk_x / od.walk_y), and
        # falls back to (240,120) when the object isn't in play.  That
        # geometry is STATIC room data, so it resolves at build time and the
        # normal put_actor path below emits and scales it — no VM opcode
        # needed (bank 17 has no room for one).
        #
        # Nothing handled this opcode at all before, in either the converter
        # or the VM: it was disassembled and then silently dropped.  Room
        # 51's EN does putActorInRoom(ego,51); putActorAtObject(ego,616), so
        # the ego kept whatever coordinates it had in the circus grounds and
        # walked into the tent from the top-left corner instead of appearing
        # at the tent entrance on the right (obj 616 "outside", walk 428,119).
        if itype == 'put_actor_at_object':
            _paao_obj = _var_literal(inst.get('obj', {}))
            if _paao_obj is None:
                # Variable object id — the walk point is only knowable at
                # runtime.  Four sites game-wide (rooms 35 and 39); they stay
                # dropped, but loudly rather than silently.
                print(f"    Warning: putActorAtObject(.., <var obj>) at {off} "
                      f"— object id not known at build time, skipped")
                continue
            _paao_kind, _paao_act = _classify_operand(inst.get('actor', {}))
            if (_paao_obj in _room_moved_objects(dmp_path)
                    and _paao_kind == 'lit' and 0 < _paao_act < 0x80):
                # The object is MOVED by a drawObject in this room, so its
                # static walk point is wrong (room 39's caves all sit at (0,0)
                # until the layout scripts draw them; the baked putActor put
                # the ego in the top-left corner, sealed in whenever the rolled
                # layout left that corner's boxes locked).  Resolve at runtime
                # instead: OP_WALKOBJ with bit 7 of the literal actor byte set
                # = "put, don't walk".  MAIN's walk-to-object drain resolves
                # the live walk point (conv_drawobj.s keeps it in step with
                # every drawObject) and hands it to the PUTACT queue
                # (game.c / drain_putact.s putact_at_resolved).
                conv.emit(OP_WALKOBJ_BASE)
                conv.emit(_paao_act | 0x80)
                conv.emit_word(_remap(_paao_obj))
                print(f"    putActorAtObject({_paao_act}, {_paao_obj}) → runtime "
                      f"(drawObject-moved object) WALKOBJ put")
                continue
            _paao_pos = conv.lookup_object_walk_pos(_paao_obj)
            if _paao_pos is None:
                _paao_pos = (240, 120)
                print(f"    Warning: putActorAtObject(.., {_paao_obj}) — no walk "
                      f"position in rooms_dir; using ScummVM's not-in-play "
                      f"fallback (240,120)")
            inst = dict(inst, type='put_actor',
                        x={'type': 'literal', 'value': _paao_pos[0]},
                        y={'type': 'literal', 'value': _paao_pos[1]})
            itype = 'put_actor'
            print(f"    putActorAtObject(.., {_paao_obj}) → putActor(.., "
                  f"{_scale_x(_paao_pos[0])}, {_scale_y(_paao_pos[1])})")

        # setBoxFlags var-loop unroll: emit a burst of literal SETBOXFLAGS
        # in place of the move/sbf/inc/cond_lt sequence.  See helper
        # find_setboxflags_loop_unrolls() for the recognized shape.
        if off in ls_sbf_unroll:
            for bx, fl in ls_sbf_unroll[off]:
                conv.emit(OP_SETBOXFLAGS)
                conv.emit(bx)
                conv.emit(fl)
            unrolled = ls_sbf_unroll[off]
            print(f"    setBoxFlags var-loop unrolled "
                  f"({len(unrolled)} iter, "
                  f"boxes {unrolled[0][0]}..{unrolled[-1][0]}, "
                  f"flag={unrolled[0][1]:#04x})")
            continue
        if off in ls_sbf_skip:
            # Skip the move/inc/cond_lt that belongs to a recognized
            # var-loop (already unrolled above at the loop-top offset).
            continue

        # Ownership id-walk unroll: literal pickups in place of the
        # move/pickup/setState/inc/cond_lt sequence.
        if off in ls_own_unroll:
            emit_ownership_walk_unroll(conv, ls_own_unroll[off], _remap,
                                       dmp_path.name)
            continue
        if off in ls_own_skip:
            continue

        # Class-probe loop unroll: one literal-class probe per iteration, in
        # place of the seed/classOfIs/move/inc/cond_lt sequence.  Each probe is
        #     <obj>  CLASSOFIS 1,[remap(c)]  JZ skip  LDI c  ST <dst>  skip:
        # so the LAST matching class wins, exactly as the loop did.  The
        # `<dst> = 0` that precedes the loop is NOT part of the recognised span
        # and still runs, so "no class matched" keeps answering 0.
        if off in ls_cls_unroll:
            spec = ls_cls_unroll[off]
            obj_ref = spec['obj']
            obj_lit = _var_literal(obj_ref)
            emitted_any = False
            for cls in spec['classes']:
                if obj_lit is not None:
                    conv._emit_word_value(_remap(obj_lit))
                elif not (_emit_var_load_check(conv, obj_ref)
                          and _emit_var_load(conv, obj_ref)):
                    break
                coi_pos = len(conv.bytecode)
                conv.emit(OP_CLASSOFIS)
                conv.emit(1)
                conv.emit(remap_class_byte(cls) & 0xFF)
                conv.colliding_opcode_sizes[coi_pos] = 3
                conv.emit(OP_JZ)
                patch_pos = len(conv.bytecode)
                conv.emit_word(0)              # back-patched below
                conv.emit(OP_LDI)
                conv.emit_word(cls)
                if not _emit_var_store(conv, spec['dst']):
                    break
                land = len(conv.bytecode)
                conv.bytecode[patch_pos] = land & 0xFF
                conv.bytecode[patch_pos + 1] = (land >> 8) & 0xFF
                conv.self_resolved_jumps.append(patch_pos)
                emitted_any = True
            if emitted_any:
                remap_str = ' '.join(
                    f"{c}->{remap_class_byte(c)}" if remap_class_byte(c) != c
                    else str(c) for c in spec['classes'])
                print(f"    class-probe loop unrolled "
                      f"({len(spec['classes'])} iter, obj={obj_ref}, "
                      f"classes [{remap_str}])")
            continue
        if off in ls_cls_skip:
            continue

        # Dialogue dispatch convergence: emit DROP to clean the choice_id
        # from the stack. If the next instruction is another dispatch check,
        # the chain continues. Otherwise, this is the "else" handler (code
        # that runs when no dispatch check matched). DLG_END is NOT emitted
        # here -- the dialogue closes implicitly via STOP or next DLG_BEGIN.
        if off == dialogue_dispatch_end:
            is_next_choice = (itype == 'cond_eq' and
                              _var_global_id(inst.get('var', {})) == DLG_CLICK_VAR)
            if not is_next_choice:
                conv.emit(OP_DROP)
                dialogue_dispatch_end = -1

        # --- stop ---
        if itype == 'stop':
            conv.emit(OP_STOP)

        # --- jump ---
        elif itype == 'jump':
            # A jump ends the one-shot suppression: the poll closed one branch, and the
            # next break_here is in another.  MI2's SC_48 polls inside a timed loop, and
            # dropping that loop's own yield spun the VM in one tick and froze the game.
            suppress_yield_after_dlg_wait = False
            # If the previous instruction was beginOverride, fold this jump
            # into the BEGINOVERRIDE target address (skip target for ESC).
            # Normal execution falls through to the cutscene content.
            # NOTE: OP_BEGINOVERRIDE == 0x58 == 88 collides with PRINT msg id 88;
            # a `print msg88` + 2-byte op + jump would spuriously fold the target
            # over the preceding op (see oc.py for the SC_056 crash this caused).
            # A real, unpatched BEGINOVERRIDE placeholder is always `58 00 00`,
            # so require the two operand bytes to still be the 0x0000 placeholder.
            if (len(conv.bytecode) >= 3 and
                    conv.bytecode[-3] == OP_BEGINOVERRIDE and
                    conv.bytecode[-2] == 0 and conv.bytecode[-1] == 0):
                conv.fixups.append((len(conv.bytecode) - 2, inst['target']))
            else:
                conv.emit(OP_JMP)
                conv.emit_jump_fixup(inst['target'])

        # --- conditional jumps ---
        elif itype in ('cond_eq', 'cond_ne', 'cond_lt', 'cond_gt',
                       'cond_le', 'cond_ge'):
            var_ref = inst['var']
            val_ref = inst['value']
            # Dialogue dispatch: Var[193] == N → LDG Var[193]; LDI N; EQ; JZ target.
            # Each check is SELF-CONTAINED: it loads Var[193] fresh, pushes the
            # literal, compares, and JZ consumes the result.  Stack-balanced
            # regardless of how we arrived at this point.
            #
            # Older emit was `DUP; LDI; EQ; JZ; DROP`, which relied on the
            # preceding `cond_not_zero Var[193]` poll path re-pushing Var[193]
            # (see the `is_dlg_poll` block below) and assumed every entry into
            # a cond_eq had Var[193] already on the eval stack.  That broke at
            # the post-dispatch page-nav check: SC_77's "verb=120..125" arm
            # ends with `DROP; LDI K; STL Local[1]; JMP common`, leaving the
            # stack empty by the time control reaches the page-nav cond_eq.
            # The VM's OP_DUP/OP_EQ silently no-op on underflow, so the
            # page-nav `DUP; LDI 109; EQ; JZ skip` falls through into the
            # page-prev arm (`Var[237]--; JMP top`) on every insult click —
            # SC_77 never reaches its `STG Var[239]` and never STOPs, so
            # SC_87's IS_SCRIPT_RUNNING #77 wait loops forever and SC_79
            # never spawns.  Hence "ego speaks but pirate never replies."
            if itype == 'cond_eq' and _var_global_id(var_ref) == DLG_CLICK_VAR:
                suppress_yield_after_dlg_wait = False  # Dispatch chain reached
                verb_id = _var_literal(val_ref)
                if verb_id is not None:
                    conv.emit(OP_LDG, DLG_CLICK_VAR & 0xFF)
                    conv.emit(OP_LDI, verb_id & 0xFF, (verb_id >> 8) & 0xFF)
                    conv.emit(OP_EQ)
                    conv.emit(OP_JZ)
                    conv.emit_jump_fixup(inst['target'])
                    # Track the fallthrough target so a trailing DROP+DLG_END
                    # is still emitted when the chain ends without a match-
                    # cond_eq.  The DROP is a no-op against the now-balanced
                    # stack, but the DIALOGUE_END half is still required.
                    dialogue_dispatch_end = inst['target']
                    continue
            # !! DO NOT "FIX" THIS TO IDENTITY MAPPING !!
            # SCUMM comparisons are SWAPPED: isGreater(var,val) checks (val > var),
            # NOT (var > val). See ScummVM o5_isGreater/o5_isLess in script_v5.cpp.
            # The SCUMM64 emit pattern "push var, push val, CMP, JZ" needs the
            # OPPOSITE operator to compensate for the operand swap.
            cond_map = {
                'cond_eq': OP_EQ,
                'cond_ne': OP_NE,
                'cond_lt': OP_GT,   # isLess(var,val): jumpRelative(val < var)
                'cond_gt': OP_LT,   # isGreater(var,val): jumpRelative(val > var)
                'cond_le': OP_GE,   # lessOrEqual(var,val): jumpRelative(val <= var)
                'cond_ge': OP_LE,   # isGreaterEqual(var,val): jumpRelative(val >= var)
            }
            # Remap SCUMM object IDs in comparison values (e.g., 901 → 22).
            # SKIP when the left operand just received a getObjectOwner/getState
            # result — its RHS is an owner/state constant, not an object id (see
            # _owner_state_result_key above).
            rlit = _var_literal(val_ref)
            _cmp_is_owner_state = (
                _prev_owner_state_key is not None
                and _var_cmp_key(var_ref) == _prev_owner_state_key)
            # Local holding a non-object table index (patches.json
            # literal_compare_no_remap) — the literal is a case label, not an
            # object reference.  Remapping it made the case unreachable: SC_082
            # /SC_083's `Local[0] == 15/18/19/32` became `== 58/59/60/61`, so
            # four insults and three pirate responses never loaded and showed
            # as blank dialogue lines.
            _cmp_is_index_local = (
                var_ref.get('type') == 'local'
                and var_ref.get('id') in _no_remap_locals)
            # Local that feeds putActor/walkActorTo as the X operand from
            # inside the loop this branch closes (see _is_loop_scoped_xcoord):
            # a literal compared against it is a SCUMM
            # x-coordinate, never an object id.  Both halves matter — the
            # remap must be suppressed AND the literal must be halved to SCUMM64
            # scale, exactly as the putActor site and the `move Local=lit`
            # pre-pass already do.  Missing this broke room 35's archway
            # slide-through cutscenes: LS_202's `unless (Local[2] < 437)` had
            # 437 remapped to 127 (SCUMM obj 437 = a door in room 33, compact
            # id 127), so the ego slid 104px west out of the arch instead of
            # 12, and LS_204's `unless (Local[2] > 460)` stayed unscaled (460
            # is a POOL id, so the remap correctly skipped it — but nothing
            # scaled it either), sliding the ego off the east edge for
            # hundreds of frames.  Both read as "ego moon-walks on its own".
            _cmp_is_xcoord_local = _is_loop_scoped_xcoord(
                var_ref, inst.get('target'), off)
            # The Y twin: SC_049's door lift `putActor(5,376,Local[0]);
            # Local[0]--; unless (Local[0] < 95)` had 95/90/88 remapped to
            # compact ids 76/73/71, so the first lift ran on to y 76 and the
            # gag played twice before the close-up.  Not scaled (y_scale 1).
            _cmp_is_ycoord_local = _is_loop_scoped_coord(
                var_ref, inst.get('target'), off, ycoord_local_sites)
            # Same thing from the other end: a var that just received a
            # getActorX result (x_coord_vars) holds a COORDINATE, so the
            # literal compared against it is a coordinate too — never an
            # object id.  The scaling half of this was already here (see the
            # _scale_x below), but the remap ran FIRST and won, so a
            # coordinate literal that collided with a compact object id got
            # remapped and then halved.  Latent until an id in the collision
            # range became compact: room 035's LS_212 gate
            # `getActorX(1) < 298` scaled to 149 while 298 was an identity id,
            # then turned into 61 the moment scumm 298 (a banana) took compact
            # id 122.  x only — SCUMM y coordinates stop at 199, below every
            # id that can collide this way.
            # Loop BOUND of an object-id cursor (see objid_cursor_vars): the
            # `> 156` of `drawObject(Local[0]); Local[0]++`.  This is a real
            # object reference, so the POOL suppression below does not apply —
            # without it the seed remaps and the bound does not, and the loop
            # either never runs or runs forever (room 30's safe handle).
            _cmp_is_objid_cursor = (rlit is not None
                                    and _is_objid_cursor_literal(var_ref, rlit))
            _cmp_is_xcoord_var = (((var_ref.get('type'), var_ref.get('id'))
                                   in x_coord_vars
                                   and (var_ref.get('type'), var_ref.get('id'))
                                   in _xtaint_reach.get(off, ()))
                                  or _global_cmp_is_xcoord(
                                      var_ref, inst.get('target'), off))
            # The other side of the cursor rule: a var that DOES drive a seeded
            # object-id walk, compared against a literal far from every seed,
            # is being reused as a plain counter — the literal is a loop bound,
            # not an object.  Room 11's cliff fall reuses Local[0] (the 128..137
            # drawObject cursor) for `Local[0] > 15` elevation loops; 15
            # remapped to 58 (scumm obj 15's compact id), so the ego fell 58
            # steps instead of 15 and ended at elevation -3182 (invisible).
            # The seed side of this was already excluded (see
            # _objid_seed_anchors); the compare side was not.
            _cmp_is_cursor_counter = (
                rlit is not None and not _cmp_is_objid_cursor
                and (var_ref.get('type'), var_ref.get('id'))
                in _objid_seed_anchors)
            if (rlit is not None and not _cmp_is_owner_state
                    and not _cmp_is_index_local and not _cmp_is_xcoord_local
                    and not _cmp_is_ycoord_local
                    and not _cmp_is_xcoord_var and not _cmp_is_cursor_counter
                    and cmp_rhs_is_object_id(var_ref)):
                remapped = _remap(rlit)
                # Suppress POOL remaps of comparison RHS.  A compare against a
                # non-stateful object (POOL id >= POOL_BASE) is never a real
                # object comparison across the whole game — the literal is a
                # verb/key/case/room/timer/counter that merely collides with a
                # non-stateful object's SCUMM id.  Applying it here silently
                # rewrites the constant (e.g. dialogue verbs 120..128 -> 40120..
                # 40128), making the compare unreachable.  This hung dialogue
                # selection: SC_014's ego-echo gate `Local[1] >= 120 && <= 128`
                # became `>= 40120`, so printEgo never ran and the conversation
                # waited forever.  Stateful object compares (901 -> compact 22)
                # map below POOL_BASE and are still remapped normally.
                _cmp_is_pool_object_local = (
                    var_ref.get('type') == 'local'
                    and var_ref.get('id') in _pool_remap_locals)
                # A global declared to hold an object (patches.json
                # objid_globals) is compared against objects, pool ones too:
                # MI2's SC_099 tests Var[522] (the crypt coffin SC_089 picked)
                # against the pool coffins 182..186.
                _cmp_is_pool_object_global = (
                    var_ref.get('type') == 'global'
                    and var_ref.get('id') in _game_config.objid_globals(
                        _room_of_dmp(dmp_path)))
                if remapped != rlit and (remapped < POOL_BASE
                                         or _cmp_is_objid_cursor
                                         or _cmp_is_pool_object_local
                                         or _cmp_is_pool_object_global):
                    val_ref = {'type': 'literal', 'value': remapped}
            # Auto-scale x-coordinate comparison values (getActorX-derived
            # vars, and Locals that feed putActor/walk as the X operand).
            var_key = (var_ref.get('type'), var_ref.get('id'))
            if ((_cmp_is_xcoord_var or _cmp_is_xcoord_local)
                    and val_ref.get('type') == 'literal'):
                effective_val_ref = {'type': 'literal', 'value': _scale_x(val_ref['value'])}
            else:
                effective_val_ref = val_ref
            # PREFLIGHT: validate BOTH operands before emitting either, so a
            # failed second load can't leave the first load stranded on the
            # eval stack with no consumer (corrupts every subsequent op in
            # the script).  Skip the whole comparison if either side fails.
            if not (_emit_var_load_check(conv, var_ref) and
                    _emit_var_load_check(conv, effective_val_ref)):
                warn_dropped(dmp_path.name, off, itype, conv,
                             var_ref, effective_val_ref)
                continue
            if not _emit_var_load(conv, var_ref, as_value=
                    _cmp_operand_as_value(var_ref, effective_val_ref)):
                continue
            if not _emit_var_load(conv, effective_val_ref, as_value=
                    _cmp_operand_as_value(effective_val_ref, var_ref)):
                continue
            conv.emit(cond_map[itype])
            conv.emit(OP_JZ)
            conv.emit_jump_fixup(inst['target'])

        elif itype == 'cond_zero':
            # SCUMM equalZero (0x28): jumpRelative(a == 0).
            # jumpRelative jumps when condition is FALSE, so jumps when a != 0.
            if not _emit_var_load(conv, inst['var']):
                continue
            conv.emit(OP_JNZ)
            conv.emit_jump_fixup(inst['target'])

        elif itype == 'cond_not_zero':
            # Phase 4: Var[193] poll loop — emit natural LDG+JZ instead of DIALOGUE_WAIT.
            # The preceding YIELD (from break_here) stays, creating: YIELD; LDG 193; JZ @poll
            # suppress_yield_after_dlg_wait prevents YIELD between poll exit and dispatch chain.
            is_dlg_poll = dialogue_active and _var_global_id(inst.get('var', {})) == DLG_CLICK_VAR
            if is_dlg_poll and not dialogue_click_wait_injected:
                # Engine-agnostic dialogue:
                # Inject click-wait + startScript(14) in the LS caller. Replaces
                # the C-side $0304 mailbox hack. SC_014 runs normally from PC=0;
                # its cleanup is harmless in SCUMM64 (VERB_OFF/CURSOR_OFF stubs,
                # STA_INDEXED $1DB0 hits scratch), and DLG_PRINT_EGO uses the
                # DLG_SOURCE_BANK set by DIALOGUE_BEGIN (NOT SC_014's bank).
                #
                # After the startScript(14) call, we redirect the break_here
                # label to a new YIELD placed AFTER the click-wait block, and
                # fall through to the default cond_not_zero handler so it emits
                # the Var[193] LDG+JZ naturally — saves ~6 bytes per dialogue.
                dialogue_click_wait_injected = True
                dialogue_active = False
                suppress_yield_after_dlg_wait = True
                # === Click-wait loop: poll MI64_DLG_SLOT (Var[205]) ===
                click_wait_start = len(conv.bytecode)
                conv.emit(OP_YIELD)
                conv.emit(OP_LDG, MI64_DLG_SLOT & 0xFF)
                conv.emit(OP_JZ)
                conv.dialogue_jz_positions.append(len(conv.bytecode))
                conv.emit_word(click_wait_start)
                # === Capture verb_id → Global[21] (SC_014's Local[1]) ===
                conv.emit(OP_LDG, MI64_DLG_SLOT & 0xFF)
                conv.emit(OP_STG, ARG_BASE + 1)
                # Clear MI64_DLG_SLOT so the next dialogue pass doesn't re-fire.
                conv._emit_word_value(0)
                conv.emit(OP_STG, MI64_DLG_SLOT & 0xFF)
                # Arg 0 = 1: SC_014's Local[0] = 1 ("mode 1" — dispatch path).
                conv._emit_word_value(1)
                conv.emit(OP_STG, ARG_BASE)
                # startScript(14): kill duplicate, then start SC_014 as global.
                conv.emit(OP_STOP_SCRIPT, 14)
                conv.emit(OP_START_GLOBAL, 14)
                # === Redirect break_here SCUMM label to here, then fall through
                # so the default cond_not_zero handler emits LDG 193 / JZ @here
                # naturally. SC_014 runs over multiple ticks (~150 cleanup ops);
                # while it runs, Var[193]==0 and the LS caller loops HERE, not
                # back into the click-wait (which cleared Var[190] already).
                poll193_yield = len(conv.bytecode)
                conv.emit(OP_YIELD)
                conv.labels[inst['target']] = poll193_yield
                # Fall through to default cond_not_zero handler (emits LDG 193,
                # JZ @inst['target'] → resolves to poll193_yield, then LDG 193
                # re-push for dispatch).
            if is_dlg_poll:
                # Already injected (second Var[193] poll in this DIALOGUE_BEGIN?
                # Shouldn't happen in practice, but fall back to the old behavior).
                dialogue_active = False
                suppress_yield_after_dlg_wait = True
            if not _emit_var_load(conv, inst['var']):
                continue
            # SCUMM notEqualZero (0xA8): jumpRelative(a != 0).
            # jumpRelative jumps when condition is FALSE, so jumps when a == 0.
            conv.emit(OP_JZ)
            conv.emit_jump_fixup(inst['target'])
            # Older emit re-pushed Var[193] here as a seed for the cond_eq
            # dispatch chain's DUP/EQ pattern.  The chain is now self-contained
            # (each cond_eq Var[193] emits its own LDG), so the seed would
            # leak onto the eval stack.  Intentionally do nothing here.

        # --- variable assignment ---
        elif itype == 'move':
            result_ref = inst.get('result', {})
            # Dialogue bookkeeping: skip non-zero Var[193] writes during active dialogue
            # (the C-side dialogue system handles those). But Var[193]=0 init
            # MUST be emitted — it resets the poll variable before the breakHere loop.
            if dialogue_active and _var_global_id(result_ref) == DLG_CLICK_VAR:
                val = _var_literal(inst.get('value', {}))
                if val is None or val != 0:
                    continue
            if (dialogue_active and result_ref.get('type') == 'indexed'
                    and not result_ref.get('from_literal')
                    and ((result_ref.get('base', 0) & 0x8000)
                         or _var_global_id(result_ref.get('index') or {})
                         == DLG_COMMIT_VAR)):
                # Choice bookkeeping: bit arrays (MI1 Bit[384+N], MI2
                # Bit[16 + Var[100]]) and Var arrays indexed by the commit
                # var (MI1 Var[249 + Var[100]] = 1).  Any other indexed Var
                # write is game state: MI2 room 56's LS_202 stores each
                # choice's score delta, Var[312 + Local[0]] = -4, and LS_201
                # adds it to Var[311]; skipped, the score never reached 50
                # and Elaine's conversation never ended.
                continue
            # Bit variable store: packed into VM globals
            bid = _var_bit_id(result_ref)
            if bid is not None:
                val = _var_literal(inst['value'])
                var_idx, bit_num = bit_to_var_and_bit(bid)
                if var_idx > 255:
                    pass
                elif val is not None:
                    emit_bit_write(conv, var_idx, bit_num, val)
                elif _emit_var_load_check(conv, inst['value']):
                    emit_bit_write_var(
                        conv, var_idx, bit_num,
                        lambda: _emit_var_load(conv, inst['value']))
                else:
                    warn_dropped(dmp_path.name, inst.get('offset'),
                                 itype, conv, inst['value'])
                continue
            # Remap object IDs in SENTENCE_OBJ assignments (Global[108]/[109]).
            # SCUMM scripts like LS_200 do Var[108] = 333 (SCUMM pot ID);
            # SCUMM64 needs the remapped ID (23).
            value_ref = inst['value']
            # Scale a literal moved into an X-coordinate Local from SCUMM
            # (0-319) to SCUMM64 game scale, like a literal X operand at the
            # putActor/walk site — but only if this assignment actually
            # reaches such a site before the local is re-purposed
            # (_literal_move_is_xcoord).
            if (result_ref.get('type') == 'local'
                    and result_ref.get('id') is not None
                    and _literal_move_is_xcoord(result_ref['id'], off)
                    and value_ref.get('type') == 'literal'
                    and isinstance(value_ref.get('value'), int)):
                value_ref = dict(value_ref, value=_scale_x(value_ref['value']))
            # Same for a literal staged in a GLOBAL that reaches an
            # x-coordinate use before it is rewritten (_global_write_is_xcoord).
            elif (value_ref.get('type') == 'literal'
                    and isinstance(value_ref.get('value'), int)
                    and not (dialogue_active and _var_global_id(result_ref) in (
                        DLG_COMMIT_VAR, DLG_ROWCALC_VAR))
                    and _global_write_is_xcoord(result_ref, off)):
                print(f"    move -> Var[{result_ref.get('id')}] is an X coord: "
                      f"{value_ref['value']} -> {_scale_x(value_ref['value'])}")
                value_ref = dict(value_ref, value=_scale_x(value_ref['value']))
            # Object-id cursor seed (see objid_cursor_vars): `Local[0] = 151`
            # feeding drawObject(Local[0]).  Remap POOL ids too — for a cursor
            # the literal really is an object reference.  Exclusive with the
            # branches below so a literal is never remapped twice (a compact id
            # can itself be some other object's SCUMM id).
            cursor_seed = (value_ref.get('type') == 'literal'
                           and isinstance(value_ref.get('value'), int)
                           and _is_objid_cursor_literal(result_ref,
                                                        value_ref['value']))
            if cursor_seed:
                lit_val = value_ref['value']
                remapped = _remap(lit_val)
                if remapped != lit_val:
                    value_ref = dict(value_ref, value=remapped)
                    print(f"  objid cursor: move {result_ref.get('type')}"
                          f"[{result_ref.get('id')}] = {lit_val} → {remapped}")
            target_gid = _var_global_id(result_ref)
            if cursor_seed:
                pass
            elif (value_ref.get('type') == 'literal'
                    and ((target_gid is not None
                          and (value_ref['value'] in
                               _room_global_literal_compares(dmp_path).get(target_gid, ())
                               # patches.json objid_globals: {room: [globals that
                               # hold an object]}, for ones ordered rather than
                               # compared.
                               or target_gid in _game_config.objid_globals(
                                   _room_of_dmp(dmp_path))))
                         # A declared objid global the global map moved to a
                         # RAM array has no table slot (target_gid None): match
                         # its SCUMM id.  Indy4's Var[308] (the credit eraser
                         # object) stored the raw 73 for compact 53.
                         or (target_gid is None
                             and _scumm_gid_of(result_ref) in _game_config.objid_globals(
                                 _room_of_dmp(dmp_path))))
                    and _remap_nonpool(value_ref['value']) != value_ref['value']):
                # This room compares Var[G] against this very literal, and the
                # compare remaps it -- so the store must too (see
                # _room_global_literal_compares).
                lit_val = value_ref['value']
                value_ref = dict(value_ref, value=_remap_nonpool(lit_val))
                print(f"  objid global: move Var[{target_gid}] = {lit_val} → "
                      f"{value_ref['value']} (matches a same-room compare)")
            elif target_gid in (108, 109) and value_ref.get('type') == 'literal':
                lit_val = value_ref['value']
                remapped = _remap(lit_val)
                if remapped != lit_val:
                    value_ref = dict(value_ref, value=remapped)
            # Object-id loop counters in EN scripts.  The comparison handler
            # (see cond_* above) remaps an object-id literal used as a loop
            # *bound* — e.g. room 28's mug-reveal `local0 < 377` becomes
            # `< 28` — but the matching loop *start* (`local0 = 373`) was left
            # un-remapped.  The counter then lived in the wrong id space, so
            # the bound check tripped immediately (373 > 28) and the body's
            # getOwner/setState/setClass(local0) targeted ids 373.. that don't
            # exist in the remapped room object list.  That silently killed
            # the post-trials tankard reveal (mugs stayed owner-mismatched and
            # untouchable).  Remap the start to match the bound, but ONLY in
            # EN (room-entry) scripts and ONLY for high ids (>=256 — never a
            # coordinate, always an object id), so the blast radius is exactly
            # the one affected loop.  A global SC_001 boot path has the same
            # shape but re-enabling it would change boot, so it stays out.
            elif (magic == b'EN' and value_ref.get('type') == 'literal'
                  and isinstance(value_ref.get('value'), int)
                  and value_ref['value'] >= 256):
                lit_val = value_ref['value']
                remapped = _remap(lit_val)
                if remapped != lit_val:
                    value_ref = dict(value_ref, value=remapped)
                    print(f"  EN: move {result_ref.get('type')}"
                          f"[{result_ref.get('id')}] = {lit_val} → remapped "
                          f"object id {remapped} (loop-counter consistency)")
            # VAR_VERB_SCRIPT (SCUMM var 32 → SCUMM64 Global[32]):
            # Just write the SCUMM script_num — engine resolves at dispatch
            # time. ui_send_scumm_input reads Global[32]:
            #   ≥200 → rom_vm_start_local_script_nested  (room LS_X)
            #   1-199 → rom_vm_start_global_script_nested (global SC_X)
            #   0/4 → SC_004 default
            # No converter-side offset lookup needed. Falls through to
            # generic _emit_var_load + _emit_var_store which produces
            # "LDI X; STG 32" for literals and "LDL N; STG 32" for the
            # local-restore pattern.
            # VAR_SENTENCE_SCRIPT (SCUMM var 33 → SCUMM64 Global[33]) is stored
            # as a plain script NUMBER and falls through to the generic path
            # below.  It used to be rewritten to `offset | 0x8000` here, which
            # broke in two ways at once:
            #
            #   1. the offset is meaningful only in the room it was baked for,
            #      but Var[33] is a persistent SCUMM global — room 72 baked
            #      LS_202's offset 479 and room 77 then ran offset 479 of ITS
            #      bundle, 34 bytes into LS_205's infinite loop;
            #   2. the rewrite was ASYMMETRIC — assignments were rewritten,
            #      comparisons were not.  Room 72's exit script guards its
            #      restore with `if (Var[33] == 202)`, which compared a raw
            #      script number against an offset-encoded value, never matched,
            #      and so never restored Var[33].  That is what let room 72's
            #      value escape into room 77 in the first place.
            #
            # PREFLIGHT: see cond_* note above. A failed store after a
            # successful load would leak the loaded value onto the stack.
            if not (_emit_var_load_check(conv, value_ref) and
                    _emit_var_store_check(conv, result_ref)):
                continue
            if not _emit_var_load(conv, value_ref):
                continue
            if not _emit_var_store(conv, result_ref):
                continue

        elif itype == 'add':
            # Dialogue bookkeeping: skip Var[228] += 8
            if dialogue_active and _var_global_id(inst.get('result', {})) == DLG_ROWCALC_VAR:
                continue
            result = inst['result']
            # PREFLIGHT: see cond_* note above. Any failure between the first
            # load and the final store would leak intermediate values.
            if not (_emit_var_load_check(conv, result) and
                    _emit_var_load_check(conv, inst['value']) and
                    _emit_var_store_check(conv, result)):
                continue
            # `Var[140] -= 20` on a global that is an x-coordinate carrier:
            # the literal is SCUMM scale, like every other literal that feeds
            # a walk X.  See _global_write_is_xcoord.
            _val_ref = inst['value']
            if (_val_ref.get('type') == 'literal'
                    and isinstance(_val_ref.get('value'), int)
                    and _global_write_is_xcoord(result, off)):
                print(f"    {itype} -> Var[{result.get('id')}] is an X coord: "
                      f"{_val_ref['value']} -> {_scale_x(_val_ref['value'])}")
                _val_ref = dict(_val_ref, value=_scale_x(_val_ref['value']))
            if not _emit_var_load(conv, result):
                continue
            if not _emit_var_load(conv, _val_ref):
                continue
            conv.emit(OP_ADD)
            if not _emit_var_store(conv, result):
                continue

        elif itype == 'subtract':
            # Dialogue bookkeeping: skip Var[100] -= 120
            if dialogue_active and _var_global_id(inst.get('result', {})) == DLG_COMMIT_VAR:
                continue
            result = inst['result']
            # PREFLIGHT: see cond_* note above.
            if not (_emit_var_load_check(conv, result) and
                    _emit_var_load_check(conv, inst['value']) and
                    _emit_var_store_check(conv, result)):
                continue
            # `Var[140] -= 20` on a global that is an x-coordinate carrier:
            # the literal is SCUMM scale, like every other literal that feeds
            # a walk X.  See _global_write_is_xcoord.
            _val_ref = inst['value']
            if (_val_ref.get('type') == 'literal'
                    and isinstance(_val_ref.get('value'), int)
                    and _global_write_is_xcoord(result, off)):
                print(f"    {itype} -> Var[{result.get('id')}] is an X coord: "
                      f"{_val_ref['value']} -> {_scale_x(_val_ref['value'])}")
                _val_ref = dict(_val_ref, value=_scale_x(_val_ref['value']))
            if not _emit_var_load(conv, result):
                continue
            if not _emit_var_load(conv, _val_ref):
                continue
            conv.emit(OP_SUB)
            if not _emit_var_store(conv, result):
                continue

        elif itype in ('and', 'or'):
            # SCUMM 0x17 / 0x57 `V = V & K` / `V = V | K` (ScummVM o5_and /
            # o5_or).  MI1 never uses them; Loom's draft bit masks do
            # (SC_23..26, SC_34).  OP_BAND/OP_BOR are 16-bit.
            result = inst['result']
            if not (_emit_var_load_check(conv, result) and
                    _emit_var_load_check(conv, inst['value']) and
                    _emit_var_store_check(conv, result)):
                warn_dropped(dmp_path.name, inst.get('offset'), itype, conv,
                             result)
                continue
            _emit_var_load(conv, result)
            _emit_var_load(conv, inst['value'])
            conv.emit(OP_BAND if itype == 'and' else OP_BOR)
            _emit_var_store(conv, result)

        elif itype in ('multiply', 'divide'):
            # SCUMM 0x1B / 0x5B `V = V op K`.  ls.py modelled neither, so both
            # vanished with no diagnostic at all until the catch-all landed.
            #
            # OP_MUL and OP_DIV are SCUMM-exact int16 ops (vm/vm_fetch.s
            # _vm_op_mul / _vm_op_div, 2026-10-02): any operand, variable or
            # literal, signed.  They used to be 8-bit, and this handler dropped
            # every shape that needed more — which flattened room 011's vista
            # parabola (LS_201: d*d / -2 / k) into a straight line.
            result = inst['result']
            val = inst['value']
            lit = _var_literal(val)

            if itype == 'multiply' and lit == 0xFFFF:
                # `V * -1` is SCUMM's abs() idiom: room 035's LS_207 does
                # `d = camera_x - actor_x; if (d > 0) skip; d = d * -1`
                # to pick the camera-pan distance.  OP_MUL would get it right
                # too, but `0 - d` is the same size and skips the 16-step
                # multiply loop.  (OP_SUB computes slot0 - slot1, so the zero
                # goes on first.)
                if not (_emit_var_load_check(conv, result) and
                        _emit_var_store_check(conv, result)):
                    warn_dropped(dmp_path.name, off, itype, conv, result)
                    continue
                conv.emit(OP_LDI, 0, 0)
                if not _emit_var_load(conv, result):
                    continue
                conv.emit(OP_SUB)
                if not _emit_var_store(conv, result):
                    continue
                continue

            # A literal zero divisor is a SCUMM runtime error, never a real
            # script; keep it loud rather than emit a silent `V = 0`.
            if itype == 'divide' and lit == 0:
                print(f"    WARNING: DROPPED divide at {dmp_path.name} offset "
                      f"{off}: literal zero divisor")
                continue

            if not (_emit_var_load_check(conv, result) and
                    _emit_var_load_check(conv, val) and
                    _emit_var_store_check(conv, result)):
                warn_dropped(dmp_path.name, off, itype, conv, result)
                continue
            if not _emit_var_load(conv, result):
                continue
            if not _emit_var_load(conv, val):
                continue
            # OP_DIV computes slot0 / slot1 — dividend pushed first, as above.
            conv.emit(OP_MUL if itype == 'multiply' else OP_DIV)
            if not _emit_var_store(conv, result):
                continue

        elif itype == 'increment':
            # Dialogue bookkeeping: skip Var[229]++
            if dialogue_active and _var_global_id(inst.get('var', {})) == DLG_REPLY_VAR:
                continue
            gid = _var_global_id(inst['var'])
            if gid is not None and gid <= 255:
                conv.emit(OP_INCG, gid)
            else:
                lid = _var_local_id(inst['var'])
                # Same storage rule as OP_LDL/OP_STL (util.local_ok).
                # Was <= 3 before the 4→7 locals expansion; missed updating
                # this site silently dropped Local[4..6]++/-- and turned
                # `for lid=120; lid<=128; lid++` style verb loops into
                # tight infinite spinners (room 38 LS_202).
                if local_ok(conv, lid):
                    conv.emit(OP_LDL, lid)
                    conv._emit_word_value(1)
                    conv.emit(OP_ADD)
                    conv.emit(OP_STL, lid)
                else:
                    emit_var_step(conv, inst['var'], OP_ADD)

        elif itype == 'decrement':
            gid = _var_global_id(inst['var'])
            if gid is not None and gid <= 255:
                conv.emit(OP_DECG, gid)
            else:
                lid = _var_local_id(inst['var'])
                if local_ok(conv, lid):
                    conv.emit(OP_LDL, lid)
                    conv._emit_word_value(1)
                    conv.emit(OP_SUB)
                    conv.emit(OP_STL, lid)
                else:
                    emit_var_step(conv, inst['var'], OP_SUB)

        # --- print ---
        elif itype == 'print_ego':
            slot_color.line_ega(inst.get('parts', []), _var_literal)  # saveDefault
            text = None
            has_dynamic_text = False
            for part in inst.get('parts', []):
                if part.get('sub') == 'text':
                    text = part.get('text', '')
                    # Detect dynamic verb text: {getVerb()} escape produces
                    # empty string in structured reader (escape is silently
                    # consumed). Also check explicit {getVerb( for safety.
                    if '{getVerb(' in text or text == '':
                        has_dynamic_text = True
                    break
            # Slot-0 position parts (text_slot.py; no-op unless
            # game.json "text".position is enabled).
            ts_emit = _text_slot.emitter(conv, inst, _classify_operand)
            if has_dynamic_text:
                # Dynamic verb text (Script 14 Bit[118] path) — emit
                # OP_DLG_PRINT_EGO which reads msg_id from C-side state
                if ts_emit:
                    ts_emit()
                conv.emit(OP_DLG_PRINT_EGO)
            elif text is not None:
                # Split on SCUMM wait markers (chr(0xFF)) into multiple prints
                segments = text.split(chr(0xFF))
                for si, seg in enumerate(segments):
                    seg = seg.strip()  # (a backtick is MI1's quote glyph, not a wrapper)
                    tpl = (_message_template(seg, _parse_text, _var_global_id,
                                             f"printEgo at SCUMM offset 0x{off:04X}")
                           if seg else None)
                    if tpl is not None:
                        # Runtime text in an ego line (MI2's bones song): the
                        # template, the position, then speak it for the ego
                        # (VAR_EGO) through OP_PRINT_DYN_VAR.  §3.
                        _emit_template(conv, tpl, is_print=True)
                        if ts_emit:
                            ts_emit()
                        _emit_var_load(conv, {'type': 'global', 'id': 1})
                        conv.emit(OP_PRINT_DYN_VAR)
                        if si < len(segments) - 1:
                            conv.emit(OP_WAIT)
                            conv.emit(WAIT_MESSAGE)
                        continue
                    if seg:
                        msg_id = conv.add_print_message(_parse_text(seg))
                        if ts_emit:
                            ts_emit()
                        _emit_msghi(conv, msg_id)
                        conv.emit(OP_PRINTEGO_SCUMM)
                        conv.emit(msg_id & 0xFF)
                        if si < len(segments) - 1:
                            conv.emit(OP_WAIT)
                            conv.emit(WAIT_MESSAGE)
            elif ts_emit:
                ts_emit()   # text-less printEgo: saveDefault

        elif itype == 'print':
            actor_ref = inst.get('actor', {})
            # print actor=255: SCUMM uses this for centered/narrator text.
            # With text content → OP_PRINT (display centered).
            # Without text → OP_CLEAR_TEXT (clear display).
            actor_lit = _var_literal(actor_ref)
            # print actor=254: in-bitmap label with explicit Pos(x,y).
            # MI1 uses this for the world-map dance steps (room 63 EN) and
            # similar overlays.  Walk the SCUMM `parts` list to extract
            # xy/color/text; emit OP_PRINT_AT only when both position and
            # text are present (empty-text "position marker" prints — used
            # by the SCUMM source as no-ops between blocks — are skipped).
            if actor_lit == 254 and _game_config.has_label_font():
                _glyph_print.lower_label_print(conv, inst, _classify_operand,
                                               glyph_defaults)
                continue
            if actor_lit == 254:
                pos_x = pos_y = None
                clr = None
                txt = None
                # Centring is sticky across prints, like the narrator row:
                # this print starts from the saved default, its own
                # SO_CENTER / SO_LEFT override it, and a text-less parse
                # saves the result as the new default (SO_TEXTSTRING returns
                # before saveDefault — see the actor-255 branch below).
                # SC_127's end credits rely on it: one text-less
                # print(254,[Center(),At(160,10)]) centres all ~60 lines
                # that follow, none of which carry the flag themselves.
                centered = label_centered
                # Position and colour follow the same loadDefault/saveDefault
                # rule as the centre flag.  SC_127's credits open each block
                # with a text-less print(254,[Color(13),Pos(160,90),Center()])
                # and then print "You Win!", the title, "A Lucasfilm Games
                # Production" and the final "Turn your computer off and go to
                # sleep!" with NO Pos of their own -- all of which were
                # dropped, leaving the last screen black.
                if label_pos is not None:
                    pos_x, pos_y = label_pos
                clr = label_color
                # SCUMM saves the default only when the parse carries NO text
                # part at all — a blank Text(" ") still ends via SO_TEXTSTRING
                # and returns early.  Room 84's recipe card depends on it: its
                # indented ingredient lines are Left()-flagged prints of " ",
                # and treating those as text-less would clear the centring the
                # header set, dropping the two centred footer lines back to
                # left-aligned at x=160 (half off the screen).
                has_text_part = False
                # game.json dialect label_var_pos: a Pos(var, var) label (its
                # x, y go on the eval stack) and a template text (getString /
                # getName, loaded into STRING_LOAD_BUF and drawn as msg $FE).
                # MI2 room 80's bone song places 16 lines with
                # Pos(Local[0], Local[1]) and fills them from strings 47/48.
                var_labels = _game_config.dialect_flag('label_var_pos')
                pos_var = None
                tpl = None
                for part in inst.get('parts', []):
                    sub = part.get('sub')
                    if sub == 'xy':
                        x_lit = _var_literal(part.get('x', {}))
                        y_lit = _var_literal(part.get('y', {}))
                        if x_lit is not None and y_lit is not None:
                            pos_x, pos_y = x_lit, y_lit
                            pos_var = None
                        elif var_labels:
                            pos_var = (part.get('x', {}), part.get('y', {}))
                    elif sub == 'color':
                        clr = _var_literal(part.get('val', {}))
                    elif sub == 'center':
                        centered = True
                    elif sub == 'left':
                        centered = False
                    elif sub == 'text':
                        has_text_part = True
                        t = part.get('text', '')
                        if t and t.strip():
                            # Centred labels keep the literal path: the
                            # template's width is only known at run time.
                            tpl = (_message_template(
                                       t.strip(), _parse_text, _var_global_id,
                                       f"label print at SCUMM offset 0x{off:04X}")
                                   if var_labels and not centered else None)
                            txt = _parse_text(t.strip()) if tpl is None else ''
                if (txt is not None and (pos_var is not None or tpl is not None)
                        and (pos_var is not None
                             or (pos_x is not None and pos_y is not None))):
                    color = EGA_TO_C64[clr & 0x0F] if clr is not None else 1
                    if color == 0:
                        color = 1           # see the literal branch below
                    if centered:
                        print(f"    Warning: centred label at SCUMM offset "
                              f"0x{off:04X} with a variable position: drawn "
                              f"left-aligned at x")
                    _scr = getattr(conv, 'script_num', None)
                    if _scr is None:
                        _scr = Path(dmp_path).stem
                    if (_room_of_dmp(dmp_path), _scr) in _LABEL_NO_BG:
                        color |= LABEL_NO_BG_FLAG
                    if tpl is not None:
                        _emit_template(conv, tpl)
                    else:
                        msg_id = conv.add_message(txt)
                    if pos_var is not None:
                        if not (_emit_var_load(conv, pos_var[0])
                                and _emit_var_load(conv, pos_var[1])):
                            raise ValueError(f"label print at SCUMM offset "
                                             f"0x{off:04X}: position operands "
                                             f"{pos_var} cannot be loaded")
                        col, row = 0xFE, 0
                    else:
                        col = max(0, min(39, pos_x // 8))
                        row = max(0, min(24, (pos_y + 4) // 8))
                    if tpl is None:
                        _emit_msghi(conv, msg_id)
                    conv.emit(OP_PRINT_AT, col, row, color & 0xFF,
                              0xFE if tpl is not None else msg_id & 0xFF)
                elif txt is not None and pos_x is not None and pos_y is not None:
                    # SCUMM coords → SCUMM64 char cells.  SCUMM is 320×200
                    # pixel-addressed; SCUMM64 bitmap is 40 cols × 25 rows of
                    # 8×8 chars.  col = scumm_x // 8, row = scumm_y // 8.
                    #
                    # SO_CENTER makes x the string's CENTRE, not its left
                    # edge, so the left edge is x - width/2.  SCUMM64's font is
                    # a fixed 8px cell (SCUMM's is proportional, so this is
                    # the same anchor, not the same pixels).  Dropping the
                    # flag left every centred label starting where it should
                    # have been centred — roughly double the intended x.
                    # Room 36's "IMPORTANT NOTICE" board is the visible case:
                    # eight lines centred on 154 (the sign's midpoint) all
                    # began at col 19 and ran off the board's right edge,
                    # and the deliberately un-centred "." at x=180 — placed
                    # to sit just past the centred "SLEEPING" — landed inside
                    # the word instead.
                    orig_row = pos_y // 8
                    # UI-font games (game.json "ui_font"): the nearest
                    # row, not the one above.  Flooring put every line 0-7
                    # px above the original (room 36's poodle notice rode up
                    # into its frame).  A row another label of this page
                    # already holds at a different y keeps the floor, so two
                    # lines never merge.
                    ui_font = _game_config.ui_font_advances() is not None
                    if ui_font:
                        near = (pos_y + 4) // 8
                        if label_page_rows.get(near, pos_y) == pos_y:
                            orig_row = near
                    # Word-wrap past 40 columns.  SCUMM's proportional font
                    # fits these in 320 px; SCUMM64's fixed 8 px cells do not and
                    # bmptext_string clips at column 40, so the tail of the
                    # line vanished -- the credits' name lists lost their
                    # last names.  Break at the last space that fits, put the
                    # rest on the next row, and push every LATER label of
                    # this page (until the next full-screen clear) whose row
                    # is below this one down by the rows added.
                    lines = []
                    rest = txt

                    def _too_wide(t):
                        # UI-font games: the drawn width (160 fat px),
                        # else 40 fixed cells
                        w = _game_config.ui_text_width(t)
                        return len(t) > 40 if w is None else w > 160

                    while _too_wide(rest):
                        cut = len(rest)
                        while cut > 0:
                            cut = rest.rfind(' ', 0, cut)
                            if cut > 0 and not _too_wide(rest[:cut].rstrip()):
                                break
                        if cut <= 0:
                            cut = min(40, len(rest))
                        lines.append(rest[:cut].rstrip())
                        rest = rest[cut:].lstrip()
                    lines.append(rest)
                    shift = sum(n for r0, n in label_page_wraps if r0 < orig_row)
                    if len(lines) > 1:
                        label_page_wraps.append((orig_row, len(lines) - 1))
                    # EGA index -> C64; no Color() at all stays C64 white.
                    color = EGA_TO_C64[clr & 0x0F] if clr is not None else 1
                    # bmptext_string replaces whole cells on a BLACK cell
                    # background, so black ink draws solid black blocks.
                    # Room 84's recipe card (sticky Color(0): black ink on
                    # the parchment) is the only such label; draw it white.
                    if color == 0:
                        color = 1
                    for li, line in enumerate(lines):
                        row = max(0, min(24, orig_row + shift + li))
                        width = _game_config.ui_text_width(line)  # fat px
                        if centered and width is not None:
                            # centre on the drawn width (pos_x / 2 = fat px)
                            col = max(0, min(39, (pos_x - width + 4) // 8))
                        elif centered:
                            col = max(0, min(39, (pos_x - len(line) * 4) // 8))
                        else:
                            col = max(0, min(39, pos_x // 8))
                        if width is not None:
                            # A label that would start inside the previous
                            # one on its row (room 36's "." placed just past
                            # the centred "SLEEPING") starts after it: its
                            # cell would otherwise blank the word's tail.
                            if (label_last is not None and label_last[0] == row
                                    and label_last[1] <= col < label_last[2]):
                                col = min(39, label_last[2])
                            label_last = (row, col,
                                          col + max(len(line), (width + 3) // 4))
                            label_page_rows[row] = pos_y
                        msg_id = conv.add_message(line)
                        _emit_msghi(conv, msg_id)
                        _scr = getattr(conv, 'script_num', None)
                        if _scr is None:
                            _scr = Path(dmp_path).stem
                        if (_room_of_dmp(dmp_path), _scr) in _LABEL_NO_BG:
                            color |= LABEL_NO_BG_FLAG
                        conv.emit(OP_PRINT_AT)
                        conv.emit(col & 0xFF)
                        conv.emit(row & 0xFF)
                        conv.emit(color & 0xFF)
                        conv.emit(msg_id & 0xFF)
                elif not has_text_part:
                    # Genuinely text-less parse — SCUMM's saveDefault.
                    label_centered = centered
                    if pos_x is not None and pos_y is not None:
                        label_pos = (pos_x, pos_y)
                    if clr is not None:
                        label_color = clr
                continue
            if actor_lit == 253:
                # Text slot 2: ScummVM decodeParseString sends it to
                # debugMessage(), the debug console -- never the screen.  MI2
                # room 56's LS_201 prints "Guybrush's score: N out of 50."
                # there after every Elaine round, MI1's insult fight its
                # "Player insults with N"; both showed as game text.
                print(f"    print(253) at SCUMM offset 0x{off:04X}: debug "
                      f"message, dropped")
                continue
            if actor_lit == 255:
                # SCUMM's Pos(x, y) on narrator text.  SCUMM64 honours the Y half
                # only: the X half is always screen-centred, which is what
                # every MI1 site asks for anyway (Center() with x=160).
                # scumm_y // 8 is the bitmap row — the same mapping the
                # actor-254 branch above uses.
                #
                # WHY THE ROW IS RESOLVED HERE and not at runtime: SCUMM keeps
                # the position in _string[0], persistent between prints.
                # decodeParseString() (ScummVM script_v5.cpp) opens with
                # loadDefault() and calls saveDefault() only when the parse
                # ends WITHOUT a text part — SO_TEXTSTRING returns early.  So
                # a text-less print(255,[Pos,...]) sets the default and a
                # print WITH text positions only itself.  Modelling that at
                # runtime needs a VM opcode + state byte, and the VM ROM bank
                # is full to within one byte ($BFFE of $BFFF) — so the
                # converter tracks _string[0] statically instead, over the
                # script's instruction order.  MI1's narrator scripts are
                # linear cutscene code, so that reads the same as the runtime
                # rule; a print whose default was set by a DIFFERENT script
                # can't be resolved and keeps the engine default (row 1),
                # which is exactly where SCUMM64 has always drawn it.
                #
                # Rows other than 1 ride the existing OP_PRINT_AT (which
                # already carries col/row/color) with col = 0xFF meaning
                # "centred" — a value the actor-254 branch can never emit,
                # since it clamps col to 0..39.  game.c renders that sentinel
                # through bmptext_message_color (wrap + save/restore + timer)
                # instead of the persistent bmptext_string label.  Row 1 keeps
                # emitting plain OP_PRINT, so the common case stays 2 bytes
                # and byte-identical to before.
                text_255 = None
                pos_row = None
                has_text_part = False
                for part in inst.get('parts', []):
                    sub = part.get('sub')
                    if sub == 'text':
                        has_text_part = True
                        if text_255 is None:
                            text_255 = part.get('text', '')
                    elif sub == 'xy':
                        y_lit = _var_literal(part.get('y', {}))
                        if y_lit is not None:
                            pos_row = max(0, min(24, y_lit // 8))
                # Colour: this print's Color(), else the slot default; a
                # text-less parse saves its Color() as the default.
                ega_255 = slot_color.line_ega(inst.get('parts', []),
                                              _var_literal)
                dyn = (text_255 or '').strip()
                if dyn.startswith('{getString(') and dyn.endswith(')}') \
                        and dyn.count('{') == 1 \
                        and not any(int(x) in STR_STORE_SLOTS
                                    for x in _TPL_STRING.findall(dyn)):
                    # The whole line is a runtime string (room 35's LS_217
                    # prints the squeak it just built in slot 26): speak it
                    # from STRING_LOAD_BUF as the narrator in this colour,
                    # like the actor branch's getString lines.  As literal
                    # text it showed "getString(26)".
                    if _text_slot.enabled():
                        ts_emit = _text_slot.emitter(conv, inst,
                                                     _classify_operand)
                        if ts_emit:
                            ts_emit()
                    conv._emit_word_value(
                        _text_slot.SlotColor.narrator_byte(ega_255))
                    conv.emit(OP_PRINT_DYN_VAR)
                    continue
                if text_255 and 'LOVE' in text_255: print('DBG enabled', _text_slot.enabled(), 'pos_row', pos_row, 'ega', ega_255, 'len', len(conv.bytecode))
                if text_255 and text_255.strip():
                    # This print's own Pos wins; otherwise inherit the default
                    # (SCUMM loadDefault).  Either way the default is NOT
                    # updated — SO_TEXTSTRING returns before saveDefault.
                    row = pos_row if pos_row is not None else narrator_row
                    segments = text_255.split(chr(0xFF))
                    if _text_slot.enabled():
                        # The narrator shares _string[0] with every actor
                        # print: position it through
                        # the runtime slot, as speech of actor 255 (white,
                        # no talk animation, the same message path).
                        # narrator_row is not consulted.
                        ts_emit = _text_slot.emitter(conv, inst,
                                                     _classify_operand)
                        for si, seg in enumerate(segments):
                            seg = seg.strip()
                            tpl = (_message_template(seg, _parse_text, _var_global_id,
                                                     f"narrator print at SCUMM offset 0x{off:04X}")
                                   if seg else None)
                            if tpl is not None:
                                # Runtime text in the line (MI2's map: "the
                                # Forbidden " + getString(41)): LOADSTR the
                                # template, then the position, then speak it
                                # as the narrator in this colour.  §3.
                                _emit_template(conv, tpl, is_print=True)
                                if ts_emit:
                                    ts_emit()
                                conv._emit_word_value(
                                    _text_slot.SlotColor.narrator_byte(ega_255))
                                conv.emit(OP_PRINT_DYN_VAR)
                                if si < len(segments) - 1:
                                    conv.emit(OP_WAIT)
                                    conv.emit(WAIT_MESSAGE)
                                continue
                            if seg:
                                msg_id = conv.add_print_message(_parse_text(seg))
                                if ts_emit:
                                    ts_emit()
                                _emit_msghi(conv, msg_id)
                                conv.emit(OP_PRINT_BASE)
                                conv.emit(_text_slot.SlotColor
                                          .narrator_byte(ega_255))
                                conv.emit(msg_id & 0xFF)
                                if si < len(segments) - 1:
                                    conv.emit(OP_WAIT)
                                    conv.emit(WAIT_MESSAGE)
                        continue
                    for si, seg in enumerate(segments):
                        seg = seg.strip()
                        if seg:
                            msg_id = conv.add_print_message(_parse_text(seg))
                            _emit_msghi(conv, msg_id)
                            c64_255 = _text_slot.SlotColor.c64(ega_255)
                            if (row == NARRATOR_DEFAULT_ROW
                                    and c64_255 == NARRATOR_COLOR):
                                conv.emit(OP_PRINT)
                                conv.emit(msg_id & 0xFF)
                            else:
                                conv.emit(OP_PRINT_AT)
                                conv.emit(PRINT_AT_CENTERED)
                                conv.emit(row & 0xFF)
                                conv.emit(c64_255)
                                conv.emit(msg_id & 0xFF)
                            if si < len(segments) - 1:
                                conv.emit(OP_WAIT)
                                conv.emit(WAIT_MESSAGE)
                else:
                    # Text-less print: SCUMM's saveDefault — the state setter
                    # the intro titles lean on (one Pos(160,150) puts every
                    # following title card at row 18).  SCUMM64 has always ALSO
                    # cleared the text here and scripts lean on that, so keep
                    # the clear and only record the row.
                    # saveDefault only for a genuinely text-less parse; a
                    # blank Text(" ") prints (well, clears) without moving
                    # the default.  Same rule as the actor-254 branch above.
                    if pos_row is not None and not has_text_part:
                        narrator_row = pos_row
                    # The runtime slot-0 record (text_slot.py) gets
                    # the same saveDefault: the narrator shares _string[0]
                    # with every actor print.  Narrator lines WITH text still
                    # ride narrator_row (stage 2 moves them onto the slot).
                    if not has_text_part:
                        ts_emit = _text_slot.emitter(conv, inst,
                                                     _classify_operand)
                        if ts_emit:
                            ts_emit()
                    conv.emit(OP_CLEAR_TEXT)
                continue
            actor_id, is_var, _lid = _resolve_actor(actor_ref)
            slot_color.line_ega(inst.get('parts', []), _var_literal)  # saveDefault
            text = None
            for part in inst.get('parts', []):
                if part.get('sub') == 'text':
                    text = part.get('text', '')
                    break
            ts_emit = _text_slot.emitter(conv, inst, _classify_operand)
            if (text is not None and STR_STORE_SLOTS
                    and any(_message_template(sg, _parse_text, _var_global_id,
                                              f"print at SCUMM offset 0x{off:04X}")
                            for sg in text.split(chr(0xFF)) if sg.strip())):
                # A line naming runtime text (MI2's alley: "The winning
                # number will be " + getString(34)): each segment is a
                # LOADSTR template, Bank 17 expands it into STRING_LOAD_BUF,
                # and OP_PRINT_DYN_VAR speaks it for this actor.  The LOADSTR
                # goes BEFORE the slot-0 text position: OP_TEXT_SLOT stages
                # its record in the name buffer a getName escape also uses.
                segs = [sg.strip() for sg in text.split(chr(0xFF))]
                segs = [sg for sg in segs if sg]
                for si, seg in enumerate(segs):
                    tpl = _message_template(seg, _parse_text, _var_global_id,
                                            f"print at SCUMM offset 0x{off:04X}")
                    if tpl is None:
                        tpl = _parse_text(seg).encode('latin-1', errors='replace')[:95]
                    _emit_template(conv, tpl, is_print=True)
                    if ts_emit:
                        ts_emit()
                    if _emit_var_load(conv, actor_ref):
                        conv.emit(OP_PRINT_DYN_VAR)
                    elif actor_id is not None:
                        conv._emit_word_value(actor_id)
                        conv.emit(OP_PRINT_DYN_VAR)
                    else:
                        print(f"    Warning: print(actor, template) unresolvable "
                              f"actor at SCUMM offset 0x{off:04X}")
                    if si < len(segs) - 1:
                        conv.emit(OP_WAIT)
                        conv.emit(WAIT_MESSAGE)
                continue
            if text is not None and '{getString(' in text:
                # Dynamic-text actor speech — text comes from STRING_LOAD_BUF
                # (set by a prior OP_LOADSTR_LIT).  Used by SC_79's pirate
                # response: `print(Var[269], [Text(getString(VAR_TALK_ACTOR))])`.
                # Emit a runtime-actor push followed by OP_PRINT_DYN_VAR.
                if ts_emit:
                    ts_emit()
                if _emit_var_load(conv, actor_ref):
                    conv.emit(OP_PRINT_DYN_VAR)
                elif actor_id is not None:
                    conv._emit_word_value(actor_id)
                    conv.emit(OP_PRINT_DYN_VAR)
                else:
                    print(f"    Warning: print(actor, getString) unresolvable "
                          f"actor at SCUMM offset 0x{off:04X}")
                continue
            if text is not None:
                # Split on SCUMM wait markers (chr(0xFF)) into multiple prints
                segments = text.split(chr(0xFF))
                if not any(seg.strip() for seg in segments):
                    # Empty Text(): no message, but v3 still saves the
                    # position (Loom's print(1,[Center(),Pos(160,Var[166]),
                    # Text()]) sets where every later line goes).
                    ts_quiet = _text_slot.emitter(conv, inst, _classify_operand,
                                                  consumer=False)
                    if ts_quiet:
                        ts_quiet()
                for si, seg in enumerate(segments):
                    seg = seg.strip()
                    if seg:
                        msg_id = conv.add_print_message(_parse_text(seg))
                        if ts_emit and actor_id is not None:
                            ts_emit()
                        if actor_id is not None and not is_var:
                            _emit_msghi(conv, msg_id)
                            conv.emit(OP_PRINT_BASE)
                            conv.emit(actor_id)
                            conv.emit(msg_id & 0xFF)
                        elif actor_id is not None and is_var:
                            # Global-var actor (print(Var[n], ...)) — emit the
                            # var-encoded form so the VM stages the real
                            # speaker into VM_MSG_ACTOR.  These lines used to
                            # fall back to legacy OP_PRINT, which left a stale
                            # speaker in the mailbox: after an ego line, ego
                            # mouth-flapped the (often off-screen) NPC's reply
                            # (2026-07-23 print-attribution fix).
                            _emit_msghi(conv, msg_id)
                            conv.emit(OP_PRINT_BASE_VAR)
                            conv.emit(actor_id & 0xFF)  # var index lo
                            conv.emit(0)                # var index hi (simple globals)
                            conv.emit(msg_id & 0xFF)
                        else:
                            # Unresolvable actor (local var etc.) — use legacy
                            # OP_PRINT as fallback so text still appears (the
                            # VM stamps VM_MSG_ACTOR = 0xFF, narrator)
                            _emit_msghi(conv, msg_id)
                            conv.emit(OP_PRINT)
                            conv.emit(msg_id & 0xFF)
                        if si < len(segments) - 1:
                            conv.emit(OP_WAIT)
                            conv.emit(WAIT_MESSAGE)
            elif ts_emit:
                # Text-less actor print, e.g. Loom's
                # print(1,[Center(),Pos(160,Var[166])]): saveDefault only.
                ts_emit()

        # --- script calls ---
        elif itype == 'start_script':
            script_ref = inst.get('script', {})
            script_id = _var_literal(script_ref)
            # NOTE: game-specific call drops (MI1's SC_152 dial-a-pirate
            # wheel, the --skip-intro SC_149 experiment) used to be keyed
            # here on script_id — they now live as post-conversion NOP
            # byte-patches in data/<game>/patches.json (applied by
            # build_global_scripts.py).  Do not re-add game-keyed
            # conditionals to this converter; add patch entries there.
            if script_id is None:
                # Var-form startScript(VarN, [args]) — script_num is a runtime
                # value.  Emit OP_START_SCRIPT_V which pops the script_num
                # from the eval stack and routes:
                #   N >= 200 → bundle's LS table (room-local script)
                #   N <  200 → global index (same as OP_START_GLOBAL)
                # Args still go through Global[20..N-1] (SCUMM v5 convention).
                # Duplicate-kill happens inside the opcode at runtime.
                if not _emit_var_load_check(conv, script_ref):
                    print(f"    start_script: var-form script_ref unsupported, skipping")
                    continue
                if inst.get('recursive'):
                    print("    WARNING: recursive var-form startScript — "
                          "OP_START_SCRIPT_V duplicate-kills at runtime, "
                          "instances will collapse")
                args_list = inst.get('args', [])
                if args_list:
                    for ai, arg_inst in enumerate(args_list):
                        if ai >= 5:
                            break
                        arg_val = _var_literal(arg_inst)
                        if arg_val is not None:
                            remapped = _remap_nonpool(arg_val)
                            conv._emit_word_value(remapped)
                            conv.emit(OP_STG, ARG_BASE + ai)
                        elif not _emit_var_load(conv, arg_inst):
                            continue
                        else:
                            conv.emit(OP_STG, ARG_BASE + ai)
                else:
                    conv._emit_word_value(0)
                    conv.emit(OP_STG, ARG_BASE)
                if not _emit_var_load(conv, script_ref):
                    continue
                conv.emit(OP_START_SCRIPT_V)
                continue
            if script_id in CLOSEUP_STARTSCRIPT_TO_ROOM:
                room_id = CLOSEUP_STARTSCRIPT_TO_ROOM[script_id]
                conv.emit(OP_LDROOM)
                conv.emit(room_id)
                conv.emit_word(0)
                conv.emit_word(0)
                conv.emit_word(0xFFFF)  # no entry walk
                conv.emit_word(0xFFFF)
                continue
            # Dialogue: startScript(32,[]) → DIALOGUE_BEGIN
            if script_id == DLG_BEGIN_SCRIPT:
                if conv.entry_hint is None:
                    conv.entry_hint = len(conv.bytecode)
                conv.emit(OP_DIALOGUE_BEGIN)
                if _room_input_menu(dmp_path):
                    # An input menu (_room_input_menu): mark it at once, so
                    # the engine keeps it up with no owning script
                    # (vm/vm_rom.c, OP_DIALOGUE_ADD with choice 0).
                    conv.emit(OP_DIALOGUE_ADD, 0, DLG_MSG_INPUT_MENU)
                # The opcode replaces the script's UI half only — its flag
                # resets have to come with it (_dlg_begin_reset_bits).
                for _bid, _bval in _dlg_begin_reset_bits():
                    _vidx, _bnum = bit_to_var_and_bit(map_bit(_bid))
                    if _vidx <= 255:
                        emit_bit_write(conv, _vidx, _bnum, _bval)
                for _vref, _vval in _dlg_begin_reset_vars:
                    conv._emit_word_value(_vval)
                    _emit_var_store(conv, _vref)
                dialogue_choice_id = 0
                dialogue_active = True
                dlg_menu_open = True
                dialogue_click_wait_injected = False
                conv._auto_choice_id = 0
                conv._dlg_runtime_choice = False
                suppress_yield_after_dlg_wait = False
                continue
            args_list = inst.get('args', [])

            # Inline known global utility scripts (door open/close)
            # before trying OP_START_GLOBAL — avoids classOfIs/cutscene
            # conversion issues in global scripts 25/26.
            if script_id in GLOBAL_SCRIPT_SETSTATE and args_list:
                arg_val = _var_literal(args_list[0])
                if arg_val is not None:
                    remapped = _remap(arg_val)
                    new_state = GLOBAL_SCRIPT_SETSTATE[script_id]
                    conv.emit(OP_SETSTATE, remapped & 0xFF,
                              (remapped >> 8) & 0xFF, new_state)
                    print(f"    Inlined global script {script_id} → setState({remapped}, {new_state})")
                    continue

            # Adopted room-local script (patches.json "global_script_adopt"):
            # it now lives in the global blob under a free global number, so
            # renumber the call site and let the ordinary global path emit it.
            # The VM routes purely on the number, so nothing else changes.
            _adopt = getattr(conv, 'script_num_remap', None)
            if _adopt and script_id in _adopt:
                print(f"    startScript({script_id}) -> adopted global "
                      f"{_adopt[script_id]}")
                script_id = _adopt[script_id]
            _gs = global_script_set or set()
            _kls = getattr(conv, 'known_local_scripts', set())
            is_local = script_id in script_offsets
            is_global = script_id in _gs
            is_forward = (not is_local) and (not is_global) and (script_id in _kls)
            if is_local or is_global or is_forward:
                # SCUMM v5 startScript passes args via Globals 20..20+N-1.
                # Caller emits every provided arg; callee's prologue reads
                # the ones it needs (see build_global_scripts.py for the
                # per-script prologue sizer). The pre-2026-04 version
                # emitted arg0 only to keep bundles small, but that quietly
                # broke any multi-arg call — notably SC_111's chain into
                # SC_110 (5 args) and SC_70 (2 args) for the pirate
                # interception on Melee. If a future bundle overflow
                # recurs, strip only the arg emissions the *callee*
                # doesn't read, not blanket all-but-arg0.
                _coord_kinds = _coord_args_for(_room_of_dmp(dmp_path), script_id)
                if args_list:
                    for ai, arg_inst in enumerate(args_list):
                        # Global[20..24], then the callee's pool slots for a
                        # room-local callee that reads more (arg_stage_global).
                        _ag = arg_stage_global(script_id, ai)
                        if _ag is None:
                            break
                        arg_val = _var_literal(arg_inst)
                        if arg_val is not None:
                            # Coordinate args (patches.json startscript_coord_args)
                            # are scaled, not object-remapped — they feed a
                            # downstream putActor.
                            _ck = _coord_kinds.get(ai)
                            if _ck == 'x':
                                conv._emit_word_value(_scale_x(arg_val))
                            elif _ck == 'dx':
                                conv._emit_word_value(_scale_dx(arg_val))
                            elif _ck == 'y':
                                conv._emit_word_value(_scale_y(arg_val))
                            else:
                                conv._emit_word_value(_arg_remap(script_id, ai, arg_val))
                            conv.emit(OP_STG, _ag)
                        elif not _emit_var_load(conv, arg_inst):
                            continue
                        else:
                            conv.emit(OP_STG, _ag)
                else:
                    # No args — clear Global[20] so called scripts see 0
                    conv._emit_word_value(0)
                    conv.emit(OP_STG, ARG_BASE)
                # Zero-fill up to the callee's prologue size: the prologue
                # copies Global[20..20+N-1] unconditionally, and SCUMM
                # semantics are that unpassed args read as 0 (ScummVM
                # runScript zeroes the locals array before copying args).
                # Without the fill, a site passing fewer args than N would
                # leak the previous caller's stale Global[2x] into the
                # callee's locals. N=1 (the default) never fills — both
                # branches above already stage Global[20].
                _staged = (arg_stage_count(script_id, len(args_list))
                           if args_list else 1)
                for ai in range(_staged,
                                conv.local_prologue_counts.get(script_id, 1)):
                    conv._emit_word_value(0)
                    conv.emit(OP_STG, arg_stage_global(script_id, ai))
                # Prologue-free callee (opcodes.py NO_PROLOGUE_SCRIPT_ARGC):
                # its Global[20..] -> Local[0..] copy is GATED on
                # SCRIPT_ARGS_FLAG, because the engine writes those scripts'
                # locals itself (sentence dispatch) or they inherit them
                # (chainScript).  Zero-fill the args this site does not pass —
                # the gated prologue always copies the script's full arity —
                # then raise the flag so the callee consumes them.  Without
                # this, startScript(2, [verb, objA, objB]) ran the sentence
                # script with Local[0..2] = 0 (room 18: every click answered
                # "I can't reach it.").
                if is_global and script_id in NO_PROLOGUE_SCRIPTS:
                    for ai in range(_staged,
                                    NO_PROLOGUE_SCRIPT_ARGC[script_id]):
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, ARG_BASE + ai)
                    conv._emit_word_value(1)
                    conv.emit(OP_STG, SCRIPT_ARGS_FLAG)
                # NOTE: a non-recursive startScript(N) from inside script N is a
                # SELF-RESTART (SCUMM kills the caller, runs a fresh N from the
                # top). SCUMM64 cannot express this cleanly yet:
                #   - STOP_SCRIPT+START_GLOBAL (below) doesn't halt the caller,
                #     so it falls through with stale per-leg state.
                #   - OP_CHAIN_GLOBAL self-chains double-kill the new instance
                #     (vm_find_and_init_slot's duplicate-kill frees the active
                #     slot, the new instance reuses it, then the chain's deferred
                #     YIELD_STOP kills it). Verified live: SC_064 vanished.
                # The proper fix is in the engine's self-stop/self-restart slot
                # lifecycle.  Until then, keep the legacy STOP_SCRIPT+START_GLOBAL (chase
                # stalls at leg 2 but leg 1 works; chain-to-self regressed it).
                #
                # RECURSIVE startScript (SCUMM opcode bit 0x40): no duplicate
                # kill — multiple instances of the same script id coexist
                # (ScummVM runScript: `if (!recursive) stopScript(script)`).
                # Skip the STOP_SCRIPT prefix AND use the OP_CALL_REC /
                # OP_CALL_BG_REC variants, whose VM arm also skips
                # vm_find_and_init_slot's own duplicate-kill (jail cells x3,
                # hellcliff fires x4, bar patron ping-pongs, mansion dogs).
                recursive = bool(inst.get('recursive'))
                if not recursive:
                    conv.emit(OP_STOP_SCRIPT, script_id & 0xFF)  # Kill duplicate (SCUMM v5)
                # OP_CALL_BG* for background/freeze-proof scripts (SCUMM F flag)
                if recursive:
                    call_op = OP_CALL_BG_REC if inst.get('background') else OP_CALL_REC
                else:
                    call_op = OP_CALL_BG if inst.get('background') else OP_CALL
                if is_local:
                    conv.emit(call_op)
                    conv.emit_word(script_offsets[script_id])
                    conv.emit(script_id)
                elif is_global:
                    if recursive:
                        # No OP_START_GLOBAL_REC yet — the VM duplicate-kill
                        # still collapses instances. No shipped Part-1 room
                        # recursively starts a global (25/26 are inlined
                        # above); warn so a future title can't lose the
                        # semantics silently.
                        print(f"    WARNING: recursive startScript(global {script_id}) "
                              "— OP_START_GLOBAL has no recursive variant, instances "
                              "will collapse")
                    conv.emit(OP_START_GLOBAL)
                    conv.emit(script_id)
                else:
                    # Forward reference — emit placeholder
                    conv.emit(call_op)
                    conv.startscript_fixups.append((len(conv.bytecode), script_id))
                    conv.emit_word(0)
                    conv.emit(script_id)
                    print(f"    Forward ref: startScript({script_id}) — will patch later")
            elif script_id >= 200:
                # global→local startScript: a GLOBAL script (or any unit whose
                # script_offsets table doesn't hold this id) starting a
                # ROOM-LOCAL script (200..255).  These used to be silently
                # dropped — the SC_060 Meathook "walk this way / touch the
                # beast" scene (startScript(201)) and dozens of other scripted
                # set-pieces across rooms never fired.  We can't resolve a
                # room-local offset at global-conversion time (it lives in the
                # room bundle, not this unit), so route the LITERAL id through
                # the same runtime dispatch the var-form uses: push the id and
                # emit OP_START_SCRIPT_V, which scans the CURRENT room's bundle
                # LS table at $0C20 for id>=200 (see vm_rom.c OP_START_SCRIPT_V).
                # Args go through Global[20..N-1] as every startScript variant
                # does; duplicate-kill happens inside the opcode at runtime.
                args_list = inst.get('args', [])
                # Coordinate args (startscript_coord_args) are scaled here
                # too: the callee is the local script of the room this global
                # lives in (its LF_NNN), as for the in-unit path above.  Loom's
                # tower lift (SC_56/57/62/63, room 18 -> 20) passed raw SCUMM
                # x through this path and put Bobbin off-screen.
                _gl_coord = _coord_args_for(_room_of_dmp(dmp_path), script_id)
                if args_list:
                    for ai, arg_inst in enumerate(args_list):
                        if ai >= 5:
                            break
                        arg_val = _var_literal(arg_inst)
                        if arg_val is not None:
                            _ck = _gl_coord.get(ai)
                            if _ck == 'x':
                                conv._emit_word_value(_scale_x(arg_val))
                            elif _ck == 'dx':
                                conv._emit_word_value(_scale_dx(arg_val))
                            elif _ck == 'y':
                                conv._emit_word_value(_scale_y(arg_val))
                            else:
                                conv._emit_word_value(_remap_nonpool(arg_val))
                            conv.emit(OP_STG, ARG_BASE + ai)
                        elif not _emit_var_load(conv, arg_inst):
                            continue
                        else:
                            conv.emit(OP_STG, ARG_BASE + ai)
                else:
                    conv._emit_word_value(0)
                    conv.emit(OP_STG, ARG_BASE)
                if inst.get('recursive'):
                    print(f"    WARNING: recursive startScript({script_id}) routed "
                          "through OP_START_SCRIPT_V (global->local) — runtime "
                          "duplicate-kill collapses instances")
                conv._emit_word_value(script_id)   # push literal script_num
                conv.emit(OP_START_SCRIPT_V)
                print(f"    global→local startScript({script_id}) → OP_START_SCRIPT_V (room LS table)")
            else:
                print(f"    Binary script: startScript({script_id}) offset unknown, skipping")

        # --- actor operations ---
        elif itype == 'put_actor':
            # putActor(actor, x, y). Each operand can be literal, global-var,
            # or local-var (staged into a scratch global before emission).
            a = _classify_operand(inst.get('actor', {}))
            x = _classify_operand(inst.get('x', {}))
            y = _classify_operand(inst.get('y', {}))
            x, y, x_staged = _stage_indexed_xy(x, y, inst)
            if a[0] is None or x[0] is None or y[0] is None:
                print(f"    Warning: put_actor at SCUMM offset 0x{off:04X} dropped: "
                      f"operand not resolvable (actor {a}, x {x}, y {y})")
                continue

            # Guardrail: SCUMM uses high-numbered actor IDs (e.g. 20) as
            # off-screen scratch actors. SCUMM64's actor pool doesn't have
            # those slots; dispatching one corrupts the NPC slot table or
            # reads garbage actor state. Skip at conversion time.
            if a[0] == 'lit' and a[1] >= MAX_ACTOR_ID:
                print(f"    Warning: skipping put_actor(actor={a[1]}, ...) "
                      f"— actor >= MAX_ACTOR_ID ({MAX_ACTOR_ID})")
                continue

            # Stage locals BEFORE composing the opcode (staging emits LDL+STG).
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            if not x_staged:
                x = _stage_x_operand(x, inst.get('x', {}))
            y = _stage_lvar_to_gvar(*y, scratch_global=CONV_SCRATCH_2)
            if a[0] is None or x[0] is None or y[0] is None:
                continue

            opcode = OP_PUTACT_BASE
            if a[0] != 'lit':
                opcode |= 0x80
            if x[0] != 'lit':
                opcode |= 0x40
            if y[0] != 'lit':
                opcode |= 0x20

            # Opcode collisions excluded by VM dispatcher:
            #   0x2E = DELAY (0x0E | 0x20 — var-y-only literal actor)
            #   0xAE = WAIT  (0x0E | 0x80 | 0x20 — var actor + var y, literal x)
            # Promote literal x to var-via-scratch to flip bit 6 and pick a
            # reachable opcode (0x6E or 0xEE).
            # SCALE HERE: this path emits the x literal itself, bypassing the
            # _emit_word_operand(scale_fn=_scale_x) below (which only scales
            # the 'lit' path, and x is a 'gvar' by the time it gets there).
            # Without the scale the actor lands at the raw SCUMM x — room 42's
            # LS_207 staged `putActor(fish, 370, Local[1])` as x=370 in a
            # 240-wide room, so the fish spawned off the right edge.
            if opcode in (OP_DELAY, OP_WAIT) and x[0] == 'lit':
                sx = _scale_x(x[1])
                conv.emit(OP_LDI, sx & 0xFF, (sx >> 8) & 0xFF)
                conv.emit(OP_STG, CONV_SCRATCH_1)
                x = ('gvar', CONV_SCRATCH_1)
                opcode |= 0x40

            conv.emit(opcode)
            _emit_byte_operand(*a)           # actor: byte param
            _emit_word_operand(*x, scale_fn=_scale_x)  # x: word param
            _emit_word_operand(*y, scale_fn=_scale_y)  # y: word param

        elif itype == 'walk_actor_to':
            # walkActorTo(actor, x, y) — same shape as putActor.
            a = _classify_operand(inst.get('actor', {}))
            x = _classify_operand(inst.get('x', {}))
            y = _classify_operand(inst.get('y', {}))
            x, y, x_staged = _stage_indexed_xy(x, y, inst)
            if a[0] is None or x[0] is None or y[0] is None:
                print(f"    Warning: walk_actor_to at SCUMM offset 0x{off:04X} dropped: "
                      f"operand not resolvable (actor {a}, x {x}, y {y})")
                continue

            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            if not x_staged:
                x = _stage_x_operand(x, inst.get('x', {}))
            y = _stage_lvar_to_gvar(*y, scratch_global=CONV_SCRATCH_2)
            if a[0] is None or x[0] is None or y[0] is None:
                continue

            opcode = OP_WALKTO_BASE
            if a[0] != 'lit':
                opcode |= 0x80
            if x[0] != 'lit':
                opcode |= 0x40
            if y[0] != 'lit':
                opcode |= 0x20

            # The VM reserves 0x5E (GETACTROOM) and 0x7E (STR_GETCHAR), which
            # are exactly WALKTO|0x40 (var-x, lit-actor) and WALKTO|0x60
            # (var-x + var-y, lit-actor).  So ANY literal-actor + var-x walk
            # collides and is unrepresentable in the low-actor encoding.
            # Escape by promoting the ACTOR to a var (bit 0x80): the opcode
            # becomes 0xDE / 0xFE, which keep low-5-bits 0x1E and are reachable
            # by the VM's WALKTO dispatcher.
            #
            # The previous code promoted *y* instead (0x5E -> 0x7E), believing
            # 0x7E reachable.  It is not — the VM read the emitted 0x7E as a
            # 1-byte STR_GETCHAR, desynced the PC by 5 bytes, and ran the
            # operands as bogus opcodes until it hit a stray OP_STOP, killing
            # the script.  That is the root cause of both the SC_116 closeup-
            # tail bug and the LS_212 foyer-cutscene hang.
            if opcode in (OP_GETACTROOM, OP_STR_GETCHAR):  # 0x5E, 0x7E
                # actor is necessarily literal here: a var actor would have
                # set bit 0x80, lifting the opcode out of the 0x5E/0x7E range.
                conv.emit(OP_LDI, a[1] & 0xFF, (a[1] >> 8) & 0xFF)
                conv.emit(OP_STG, CONV_SCRATCH_0)
                a = ('gvar', CONV_SCRATCH_0)
                opcode |= 0x80

            # Instruction-size override for adjust_message_ids. Sizes:
            # literal actor → 6, var actor → 7.
            sz = 7 if a[0] != 'lit' else 6
            conv.colliding_opcode_sizes[len(conv.bytecode)] = sz

            # Build-time guard: WALKTO must never resolve to a reserved opcode.
            # The var-actor promotion above is the only escape from the
            # 0x5E/0x7E collision; if this fires, that logic regressed.
            assert opcode not in (OP_GETACTROOM, OP_STR_GETCHAR), (
                f"WALKTO resolved to reserved opcode {opcode:#04x} "
                f"(collides with GETACTROOM 0x5E / STR_GETCHAR 0x7E) — "
                f"var-actor promotion failed")

            conv.emit(opcode)
            _emit_byte_operand(*a)
            _emit_word_operand(*x, scale_fn=_scale_x)
            _emit_word_operand(*y, scale_fn=_scale_y)

        elif itype in ('walk_actor_to_object', 'walk_actor_to_actor'):
            # walkActorToObject(actor, obj). obj is a word param (object IDs
            # are 16-bit). Literal obj is remapped via _remap; a var obj is
            # staged via _emit_var_load / OP_STG to the same scratch slot
            # the legacy code already used (VAR_RESULT / Global[0]).
            #
            # walkActorToActor(actor, to_actor, dist) shares this emit.  SCUMM
            # walks `actor` to within `dist` of `to_actor`'s LIVE position
            # (ScummVM ScummEngine_v5::walkActorToActor, script_v5.cpp:3362).
            # SCUMM64 resolves the target at RUNTIME through the same channel:
            # actors and objects share one id space here, and MAIN's
            # walk-to-object drain resolves the target with
            # resolve_getdist_pos(), which answers for actors (ego + both NPC
            # slots) exactly as getDist does — the very resolver SC_002 then
            # measures its reach gate against, so walk target and distance
            # agree by construction.  faceActor already relies on this
            # (game.c face_actor_apply).
            #
            # This replaces a BUILD-time approximation that resolved the
            # target from conv.actor_positions (the last literal putActor seen
            # in the same script).  That path required both operands to be
            # literals AND the target to have a known static position;
            # measured over the shipped corpus, 46 call sites and NOT ONE is
            # literal->literal (35 are `NPC -> Var[1]`, i.e. "walk to wherever
            # the ego is").  So it emitted nothing, anywhere, silently.
            # SC_002's generic GIVE-to-a-person branch is one of those sites:
            # the ego never approached the target, the following
            # `getDist(ego, objB) >= reach` gate therefore always failed, and
            # every give in the game did nothing.  Room 021's banana is where
            # that got noticed.
            #
            # KNOWN DIVERGENCE: SCUMM offsets the target x by +/-dist so the
            # walker stops BESIDE the target; SCUMM64 walks to the resolved point
            # and lets rom_walk_adjust_pos snap it into the nearest box.  Reach
            # gates are measured with the same resolver, so they are
            # unaffected; two actors can end up overlapping by a few pixels.
            # The offset's sign is only known at runtime (which side the walker
            # is on), so `dist` rides in an OP_WALKDIST prefix emitted right
            # before the WALKOBJ byte; MAIN's walk drain applies +/-dist
            # (game/face_actor.s walkobj_apply_dist) before the box snap.
            # dist 255 ("sum of the half-widths") is NOT staged: SCUMM64 has no
            # getActorWidth, and both 255 sites (SC_002's GIVE, SC_043) gate
            # on getDist right after the walk against a threshold that is not
            # computed faithfully (docs/known_limitations.md) — landing ON the
            # target is what keeps those gates passing.
            a = _classify_operand(inst.get('actor', {}))
            if a[0] is None:
                continue
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            if a[0] is None:
                continue

            if itype == 'walk_actor_to_actor':
                obj_dict = inst.get('to_actor', {})
                # An actor number is ALREADY a SCUMM64 id — the two id spaces are
                # shared and compact object ids start at num_actors — so a
                # literal below that floor must not go through _remap.  Same
                # rule _remap_getdist_operand applies to getDist's operands.
                def _walk_target_remap(oid, _n=_game_config.num_actors()):
                    return oid if isinstance(oid, int) and oid < _n else _remap(oid)
            else:
                obj_dict = inst.get('obj', {})
                _walk_target_remap = _remap

            obj_lit = _var_literal(obj_dict)

            _walk_dist = 0
            if itype == 'walk_actor_to_actor':
                _d = inst.get('dist', 0)
                if _d == 255 and _game_config.dialect_flag('actor_width_default'):
                    # ScummVM o5_walkActorToActor: 255 = the walker's width
                    # plus half the target's, both the default here.
                    _d = ACTOR_WIDTH_DEFAULT + ACTOR_WIDTH_DEFAULT // 2
                if isinstance(_d, int) and 0 < _d < 255:
                    _walk_dist = _scale_dx(_d)
                    # 1..127: bit 7 is the mailbox's EMPTY flag ($FF).
                    assert _walk_dist < 0x80, (
                        f"walkActorToActor dist {_d} -> {_walk_dist}")

            def _emit_walk_dist():
                # Immediately before the WALKOBJ byte: an earlier `continue`
                # would otherwise strand a dist for the next walk to eat.
                if _walk_dist:
                    conv.emit(OP_WALKDIST, _walk_dist)

            if obj_lit is not None:
                opcode = OP_WALKOBJ_BASE
                if a[0] != 'lit':
                    opcode |= 0x80
                _emit_walk_dist()
                conv.emit(opcode)
                _emit_byte_operand(*a)
                conv.emit_word(_walk_target_remap(obj_lit))
            else:
                # Variable obj. Can't use CONV_SCRATCH_0 if actor is already
                # staged there — pick CONV_SCRATCH_1.
                obj_scratch = CONV_SCRATCH_1 if a[0] == 'gvar' and a[1] == CONV_SCRATCH_0 else CONV_SCRATCH_0
                if not _emit_var_load(conv, obj_dict):
                    continue
                conv.emit(OP_STG, obj_scratch)
                opcode = OP_WALKOBJ_BASE | 0x40
                if a[0] != 'lit':
                    opcode |= 0x80
                _emit_walk_dist()
                conv.emit(opcode)
                _emit_byte_operand(*a)
                conv.emit_word(obj_scratch)

        elif itype == 'animate_actor':
            # animateCostume(actor, anim). Both are byte params.
            a = _classify_operand(inst.get('actor', {}))
            n = _classify_operand(inst.get('anim', {}))
            if a[0] is None or n[0] is None:
                continue
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            n = _stage_lvar_to_gvar(*n, scratch_global=CONV_SCRATCH_1)
            if a[0] is None or n[0] is None:
                continue

            opcode = OP_ANIMCOSTUME_BASE
            if a[0] != 'lit':
                opcode |= 0x80
            if n[0] != 'lit':
                opcode |= 0x40
            # Dispatcher excludes OP_GETOWN (0x31) and OP_DIALOGUE_ADD (0xB1).
            # 0x11 | anything won't hit those (bits 4-5 not involved), so no
            # collisions to dodge here.

            conv.emit(opcode)
            _emit_byte_operand(*a)
            _emit_byte_operand(*n)

        elif itype == 'face_actor':
            # faceActor(actor, target) — actor is byte param, target is word param.
            a = _classify_operand(inst.get('actor', {}))
            t = _classify_operand(inst.get('obj', {}))
            if a[0] is None or t[0] is None:
                continue
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            t = _stage_lvar_to_gvar(*t, scratch_global=CONV_SCRATCH_1)
            if a[0] is None or t[0] is None:
                continue

            opcode = OP_FACEACTOR_BASE
            if a[0] != 'lit':
                opcode |= 0x80
            if t[0] != 'lit':
                opcode |= 0x40
            # Dispatcher excludes OP_NEG (0x29 = FACEACTOR | 0x20); we don't
            # emit bit 5 for this opcode, so no collision to dodge.

            conv.emit(opcode)
            _emit_byte_operand(*a)
            _emit_word_operand(*t)

        elif itype == 'actor_ops':
            # SCUMM actor_ops is a single instruction carrying a list of sub-ops
            # terminated by 0xFF. SCUMM64's VM handler processes one sub-op per
            # opcode invocation, so we emit one SCUMM64 ACTOROPS (OP_ACTOROPS_BASE)
            # per SCUMM sub-op. Sub-op layout + payload sizes must exactly
            # mirror ScummVM's o5_actorOps() — see docs of ACTOROPS_* in
            # src/vm/vm_rom.c and _decode_actor_ops() in tools/convert/re/scumm_disasm.py.
            #
            # Fast path: for ego's SO_STEP_DIST (sub 0x02 with all-literal args)
            # we keep using the existing OP_WALKSPEED opcode, which is the only
            # walk-speed code path wired through to the actor runtime. Every
            # other sub-op goes through the generic ACTOROPS pipeline (mostly
            # stubbed in the VM but stream-accurate).
            ops = inst.get('ops', [])
            actor_ref = inst.get('actor', {})
            actor_is_ego = (not _game_config.ego_dynamic() and
                            (_var_global_id(actor_ref) == 1 or
                             _var_literal(actor_ref) == 1))

            if not ops:
                continue

            # Resolve + stage the actor once — it's shared across every sub-op
            # emission inside this SCUMM actor_ops block.
            a = _classify_operand(actor_ref)
            if a[0] is None:
                print(f"    Warning: actor_ops unresolvable actor: {actor_ref}")
                continue
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            if a[0] is None:
                continue

            for op in ops:
                sb = op.get('sub', 0) & 0x1F

                # Costume(Var[n]) where Var[n] is a declared global_constants
                # entry (patches.json): fold it to that literal.  MI1's maze
                # probe walkers (room 39 LS_207, actors 10/11) take
                # Costume(Var[274]/[275]), which SC_001 zeroes at boot and only
                # SC_004's debug key sets (42/3, making the probes visible).
                # v4 drops a variable costume, so they kept a default costume
                # and walked the maze as white figures; Costume(0) hides them,
                # as in the original.
                if sb == 0x01:
                    _cg = _var_global_id(op.get('val', {}))
                    if _cg is not None and _cg in _global_constants:
                        op = dict(op, val={'type': 'literal',
                                           'value': _global_constants[_cg]})

                # v5 IgnoreBoxes/FollowBoxes set ScummVM's Actor::_ignoreBoxes,
                # which SCUMM64 keeps as actor class 22.  The VM's 0-byte arm is a
                # no-op, so MI2's swamp frog (LS_215) was snapped to a box and
                # its getActorX read 0: LS_200's unyielding retry loop never
                # ended.  v3/v4 keep the arm: their games were tuned on it.
                if sb in (0x14, 0x15) and _game_config.scumm_version() >= 5:
                    emit_actor_class(conv, actor_ref, 150 if sb == 0x14 else 22)
                    continue

                # --- Ego WalkSpeed fast-path (uses OP_WALKSPEED, not ACTOROPS) ---
                if sb == 0x02 and actor_is_ego:
                    sx = _var_literal(op.get('a1', {}))
                    sy = _var_literal(op.get('a2', {}))
                    if sx is not None and sy is not None:
                        conv.emit(OP_WALKSPEED, sx & 0xFF, sy & 0xFF)
                        continue

                # --- Pre-resolve sub-op args that need var-encoded staging ---
                # Sub-ops whose VM handler honors var-encoding bits (currently
                # only STEP_DIST) must stage local args to globals BEFORE the
                # ACTOROPS opcode is emitted, otherwise the LDL+STG bytes
                # splice into the middle of the actorOps payload.
                pre_a1 = pre_a2 = None
                pre_skip = False
                if sb in (0x02, 0x05):
                    # STEP_DIST and TALKANIM: two var-aware byte operands.
                    # TalkAnimNr arrives in Locals from SC_046 (the shared NPC
                    # setup: talk chores = base+4 / base+5); the VM stores it
                    # per actor (vm_fetch.s vm_actor_talkanim).
                    pre_a1 = _classify_operand(op.get('a1', {}))
                    pre_a2 = _classify_operand(op.get('a2', {}))
                    if pre_a1[0] is None or pre_a2[0] is None:
                        print(f"    Warning: actor_ops drop sub=0x{sb:02X}: unresolvable a1/a2")
                        pre_skip = True
                    else:
                        pre_a1 = _stage_lvar_to_gvar(*pre_a1, scratch_global=CONV_SCRATCH_1)
                        pre_a2 = _stage_lvar_to_gvar(*pre_a2, scratch_global=CONV_SCRATCH_2)
                        if pre_a1[0] is None or pre_a2[0] is None:
                            print(f"    Warning: actor_ops drop sub=0x{sb:02X}: lvar staging refused")
                            pre_skip = True
                elif sb == 0x0B:
                    # PALETTE(slot, colour): staged exactly like STEP_DIST —
                    # SC_051..054 pass the village pirates' random colour in
                    # a Local.  A game without "actor_palette" drops the op
                    # outright: the VM would only skip it.
                    if not (_game_config.actor_palette()
                            or _game_config.ego_silhouette()):
                        pre_skip = True
                    else:
                        pre_a1 = _classify_operand(op.get('a1', {}))
                        pre_a2 = _classify_operand(op.get('a2', {}))
                        if pre_a1[0] is None or pre_a2[0] is None:
                            print(f"    Warning: actor_ops drop sub=0x{sb:02X}: unresolvable a1/a2")
                            pre_skip = True
                        else:
                            pre_a1 = _stage_lvar_to_gvar(*pre_a1, scratch_global=CONV_SCRATCH_1)
                            pre_a2 = _stage_lvar_to_gvar(*pre_a2, scratch_global=CONV_SCRATCH_2)
                            if pre_a1[0] is None or pre_a2[0] is None:
                                print(f"    Warning: actor_ops drop sub=0x{sb:02X}: lvar staging refused")
                                pre_skip = True
                elif sb == 0x09:
                    # ELEVATION: a variable value (every animated elevation —
                    # room 41's seagull recomputes Elevation(Local[1]) each
                    # frame) is staged into a global BEFORE the opcode, then
                    # emitted as that global's index with sub-op bit 0x80
                    # (PARAM_1).  The VM's vm_fetch_word_param(0x80) reads the
                    # immediate word or the global; 2 payload bytes either way.
                    pre_a1 = _classify_operand(op.get('val', {}))
                    if pre_a1[0] is None:
                        print(f"    Warning: actor_ops drop sub=0x{sb:02X}: unresolvable elevation")
                        pre_skip = True
                    elif pre_a1[0] != 'lit':
                        pre_a1 = _stage_lvar_to_gvar(*pre_a1, scratch_global=CONV_SCRATCH_1)
                        if pre_a1[0] is None:
                            print(f"    Warning: actor_ops drop sub=0x{sb:02X}: lvar staging refused")
                            pre_skip = True
                elif sb == 0x11:
                    # SCALE: same shape as ELEVATION.  A literal stays the v4
                    # pair (x, y = the same byte); a variable (the rock LS_201
                    # moves along its arc, SC_037's circling vulture, SC_104's
                    # cannon flight: Scale(Local[n]) every frame) is staged
                    # into a global and emitted as that global's index with
                    # sub-op bit 0x80.  The VM reads it with
                    # vm_fetch_word_param(0x80) and keeps the quantized size
                    # tier per actor (CONV_FUNC_ACTOR_SCALE); it used to drop
                    # every non-literal scale, so those actors stayed full size.
                    pre_a1 = _classify_operand(op.get('a1', {}))
                    if pre_a1[0] is None:
                        print(f"    Warning: actor_ops drop sub=0x{sb:02X}: unresolvable scale")
                        pre_skip = True
                    elif pre_a1[0] != 'lit':
                        pre_a1 = _stage_lvar_to_gvar(*pre_a1, scratch_global=CONV_SCRATCH_1)
                        if pre_a1[0] is None:
                            print(f"    Warning: actor_ops drop sub=0x{sb:02X}: lvar staging refused")
                            pre_skip = True
                elif (sb == 0x01 and _var_literal(op.get('val', {})) is None
                        and (_game_config.scumm_version() >= 5
                             or _game_config.dialect_flag('actor_costume_var'))):
                    # COSTUME from a variable: a map room's exit restores the ego
                    # with Costume(Var[160]) (MI2 45, 5, 47, ...).  Dropped, he left
                    # wearing the map marker.  The VM reads it with
                    # vm_fetch_byte_param(0x80).  v4 still drops it (MI1 was
                    # tuned on that, see _global_constants above); a v3 game
                    # opts in with dialect.actor_costume_var.
                    pre_a1 = _classify_operand(op.get('val', {}))
                    _cv = op.get('val', {})
                    if (pre_a1[0] is None and isinstance(_cv, dict)
                            and _cv.get('type') == 'indexed'
                            and _emit_var_load_check(conv, _cv)):
                        # Indexed: Zak's long-view rooms swap the kid's costume
                        # with Costume(Var[226 + VAR_EGO (+ 4)]) on entry/exit
                        # (room 27: the small far-away kid outside, the normal
                        # one restored on the way into the hostel).  Load it into
                        # the scratch global right before the ACTOROPS.
                        _emit_var_load(conv, _cv)
                        conv.emit(OP_STG, CONV_SCRATCH_1)
                        pre_a1 = ('gvar', CONV_SCRATCH_1)
                    if pre_a1[0] is None:
                        print(f"    Warning: actor_ops drop sub=0x{sb:02X}: unresolvable costume")
                        pre_skip = True
                    else:
                        pre_a1 = _stage_lvar_to_gvar(*pre_a1, scratch_global=CONV_SCRATCH_1)
                        if pre_a1[0] is None:
                            print(f"    Warning: actor_ops drop sub=0x{sb:02X}: lvar staging refused")
                            pre_skip = True
                if pre_skip:
                    continue

                # --- Generic SCUMM64 ACTOROPS emission ---
                emit_start = len(conv.bytecode)

                opcode = OP_ACTOROPS_BASE
                if a[0] != 'lit':
                    opcode |= 0x80
                conv.emit(opcode)
                _emit_byte_operand(*a)

                # Sub-op byte. For STEP_DIST, fold in PARAM_1/PARAM_2 var bits
                # based on resolved arg kinds (VM checks these against VM_OPCODE
                # in vm_fetch_byte_param). Other sub-ops keep the masked byte —
                # their VM handlers don't honor var bits yet.
                sub_emit = sb
                if sb in (0x02, 0x05, 0x0B):
                    if pre_a1[0] != 'lit':
                        sub_emit |= 0x80
                    if pre_a2[0] != 'lit':
                        sub_emit |= 0x40
                elif sb in (0x09, 0x11) and pre_a1[0] != 'lit':
                    sub_emit |= 0x80
                elif sb == 0x01 and pre_a1 is not None and pre_a1[0] != 'lit':
                    sub_emit |= 0x80
                conv.emit(sub_emit)

                # Payload shape per SCUMM v5 sub-op. Variable-operand payloads
                # aren't wired yet — emit warning and roll back on drop.
                def _bail(reason):
                    print(f"    Warning: actor_ops drop sub=0x{sb:02X}: {reason}")
                    del conv.bytecode[emit_start:]

                dropped = False
                if sb in (0x08, 0x0A, 0x12, 0x14, 0x15):
                    # 0-byte: INIT, ANIM_DEFAULT, NEVER_ZCLIP, IGNORE/FOLLOW_BOXES
                    pass
                elif sb == 0x0D:
                    # NAME: null-terminated ASCII string (SCUMM64 name lookup is
                    # engine-side; here we only stream the bytes so the VM
                    # stays PC-aligned).
                    name = op.get('name', '')
                    name_bytes = name.encode('ascii', errors='replace')
                    if 0 in name_bytes:
                        _bail('embedded NUL would truncate'); dropped = True
                    elif (a[0] == 'lit' and name and _ACTOR_NAMES_AS_OBJ
                          and not getattr(conv, 'is_global_script', False)):
                        # A game with the saved rename table (MI2): the name
                        # becomes setObjectName(actor id, name), so the
                        # sentence line can name an actor actorFromPos found
                        # (room 49's shopkeeper showed a bare "Walk to").  The
                        # table is keyed by the full id; the room's own entry
                        # re-applies it after the room-change prune.  MI1 names
                        # its actors through actor_obj_map objects instead.
                        # Room scripts only: in a global script (SC_1 naming
                        # Guybrush) the Booty cart stalled at boot, black
                        # screen and no menu -- SETOBJNAME had
                        # never run from a streamed global script.
                        del conv.bytecode[emit_start:]
                        msg_id = conv.add_message(_parse_text(name))
                        _emit_msghi(conv, msg_id)
                        conv.emit(OP_SETOBJNAME, a[1] & 0xFF, 0, msg_id & 0xFF)
                        dropped = True      # no ACTOROPS bytes left to size
                    else:
                        for ch in name_bytes:
                            conv.emit(ch)
                        conv.emit(0)
                elif sb == 0x0B:
                    # PALETTE: pre-resolved + staged above (1 B literal or
                    # 2 B global index per operand, per the 0x80/0x40 bits).
                    _emit_byte_operand(*pre_a1)
                    _emit_byte_operand(*pre_a2)
                elif sb == 0x02:
                    # STEP_DIST: pre-resolved + staged above. Emit operands
                    # (1B literal or 2B gvar idx via _emit_byte_operand).
                    #
                    # Saturate literals at 15: the NPC path stores walk speed
                    # in the per-actor cache (gfx/actor_speed.s, $CB46) as
                    # one NIBBLE per axis, so 16 packed to 0 — a zero x speed
                    # that never finishes a walk.  Room 83's part-4 ghost
                    # guard (LS_204, WalkSpeed(16,4)) froze there with
                    # WAIT_ACTOR pending forever.  The ego takes the
                    # OP_WALKSPEED fast path above and is unaffected.
                    def _sat(o):
                        return ('lit', min(o[1], 15)) if o[0] == 'lit' else o
                    _emit_byte_operand(*_sat(pre_a1))
                    _emit_byte_operand(*_sat(pre_a2))
                elif sb == 0x05:
                    # TALKANIM(start, stop): pre-resolved + staged above, 1 B
                    # literal or 2 B global index per operand (0x80/0x40 bits).
                    _emit_byte_operand(*pre_a1)
                    _emit_byte_operand(*pre_a2)
                elif sb == 0x01 and pre_a1 is not None:
                    _emit_byte_operand(*pre_a1)
                elif sb == 0x09:
                    # ELEVATION — word: literal, or a global index (pre-staged
                    # above, var bit already folded into sub_emit).
                    _emit_word_operand(*pre_a1)
                elif sb == 0x11:
                    # SCALE — 2 bytes: a literal as the v4 pair (the byte
                    # twice), a variable as its global index + 0 (pre-staged
                    # above, var bit folded into sub_emit) — the ELEVATION
                    # word shape, read by vm_fetch_word_param(0x80).
                    if pre_a1[0] == 'lit':
                        conv.emit(pre_a1[1] & 0xFF)
                        conv.emit(pre_a1[1] & 0xFF)
                    else:
                        _emit_word_operand(*pre_a1)
                elif sb == 0x07:
                    # ANIMATION — 3 bytes
                    v1 = _var_literal(op.get('a1', {}))
                    v2 = _var_literal(op.get('a2', {}))
                    v3 = _var_literal(op.get('a3', {}))
                    if v1 is None or v2 is None or v3 is None:
                        _bail('non-literal animation'); dropped = True
                    else:
                        conv.emit(v1 & 0xFF)
                        conv.emit(v2 & 0xFF)
                        conv.emit(v3 & 0xFF)
                else:
                    # 1-byte default: DUMMY, COSTUME, SOUND, WALKANIM,
                    # STANDANIM, TALKCOLOR, INIT_ANIM, WIDTH, ALWAYS_ZCLIP,
                    # ANIM_SPEED, SHADOW, and unknown sub-ops.
                    v = _var_literal(op.get('val', {}))
                    if v is None:
                        _bail('non-literal val'); dropped = True
                    else:
                        conv.emit(v & 0xFF)

                if not dropped:
                    # Record emission size for adjust_message_ids (ACTOROPS is
                    # variable-length, so it's not in OPCODE_SIZES).
                    conv.colliding_opcode_sizes[emit_start] = len(conv.bytecode) - emit_start

                # (ScummVM initActor's _ignoreBoxes / _forceClip reset is the
                # VM's: the actorOps Init arm clears them in VM_ACTOR_CLASS.)

        # --- object operations ---
        elif itype == 'set_state':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            state_val = _var_literal(inst.get('state', {}))
            if obj_val is not None and state_val is not None:
                remapped = _remap(obj_val)
                conv.emit(OP_SETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF, state_val)
            elif obj_val is None and state_val is not None:
                if _emit_var_load(conv, obj_ref):
                    if off in objid_expr_xlate:
                        _emit_objid_xlate(objid_expr_xlate[off], off)
                    conv.emit(OP_SETSTATE_VAR, state_val)
            elif obj_val is not None and state_val is None:
                _emit_state_var_chain(obj_val, inst.get('state', {}), off)

        elif itype == 'draw_object':
            # SCUMM v3/v4 drawObject(obj, x, y) — repositions an object's
            # hit-box at runtime. v5 sub-form 0x02 (state-only) is rerouted
            # to SETSTATE. MI1's metaroom forest (room 58) uses this to
            # place path/scenery objects per pseudo-room.
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            if obj_val is None:
                # Variable object id (computed frame id).  The bytecode-driven
                # background animation loops reference the frame-object by a
                # local var: LS_206/208/209 iterate Local[1] over a RANGE of
                # consecutive frame-objects (e.g. the SCUMM Bar pirates),
                # drawObject'ing each in turn for a multi-frame cycle.  drawObject
                # == putState(obj, 1) + draw, so load the obj var and emit
                # SETSTATE_VAR(1): it pops the obj and blits via the object-image
                # setState path, leaving the hotspot put.  (The var-form
                # REPOSITION, x!=255, is handled just below — MI1's hell maze
                # LS_213 uses it to park a piece off-room.)  STATE_DRAWOBJ
                # ($FD) instead of a bare 1:
                # the engine applies state 1 AND clears the same-bbox family, which
                # is what lets `if getState(frame)==0 drawObject(frame)` loops keep
                # cycling (opcodes.py STATE_DRAWOBJ, gfx/conv_drawfamily.s).
                _vx = _var_literal(inst.get('x', {}))
                _vy = _var_literal(inst.get('y', {}))
                if _vx is not None and _vx != 0xFF and _vy is not None:
                    # REPOSITION form with a variable object.  MI1's hell maze
                    # LS_213 is called once per scenery piece with the piece in
                    # Local[0] and parks anything belonging to the other half
                    # with drawObject(Local[0],100,0) — x=100 SCUMM cells is off
                    # the 640-px room.  Lowering that to the draw-in-place path
                    # below would leave the piece at its stamped position, so
                    # the other half's screen keeps a tile it should have given
                    # up.  OP_DRAW_OBJECT_V pops the object and takes x/y inline;
                    # the VM stages the same $02BF-$02C3 comm bytes as the
                    # literal form and runs the same Bank-18 body.  The two
                    # inline obj bytes carry $FFFF — never a valid object id —
                    # which is the sentinel conv_drawobj.s tests to know it
                    # must take the id from VM_GLOBAL_VAL instead.
                    if _emit_var_load(conv, obj_ref):
                        if off in objid_expr_xlate:
                            _emit_objid_xlate(objid_expr_xlate[off], off)
                        _mx = _scale_x(_vx * 8)
                        conv.emit(OP_DRAW_OBJECT_V, 0xFF, 0xFF, _mx & 0xFF,
                                  (_mx >> 8) & 0xFF, (_vy * 8) & 0xFF)
                elif _emit_var_load(conv, obj_ref):
                    if off in objid_expr_xlate:
                        _emit_objid_xlate(objid_expr_xlate[off], off)
                    # drawObject(var, image N): state N, as the literal path
                    # below; only state 1 (or none) is the $FD draw + sweep.
                    _vs = _var_literal(inst.get('state', {})) if 'x' not in inst else None
                    conv.emit(OP_SETSTATE_VAR,
                              _vs if _vs is not None and _vs != 1 else STATE_DRAWOBJ)
            elif 'x' not in inst and 'state' in inst:
                # v5 sub-op 0x02 — state-only. Treat as SETSTATE.
                state_val = _var_literal(inst.get('state', {}))
                if state_val is not None:
                    remapped = _remap(obj_val)
                    conv.emit(OP_SETSTATE, remapped & 0xFF,
                              (remapped >> 8) & 0xFF, state_val)
                else:
                    # drawObject(obj, setImage(<var>)): MI2 room 32's LS_205
                    # shows the picked card's column image this way.
                    _emit_state_var_chain(obj_val, inst.get('state', {}), off)
            elif 'x' not in inst:
                # v5 sub-op 0x1F: plain drawObject(obj) = putState(obj, 1) + draw,
                # the same as the v4 xpos==255 sentinel below.
                remapped = _remap(obj_val)
                conv.emit(OP_SETSTATE, remapped & 0xFF,
                          (remapped >> 8) & 0xFF, STATE_DRAWOBJ)
            else:
                x_val = _var_literal(inst.get('x', {}))
                y_val = _var_literal(inst.get('y', {}))
                if x_val == 0xFF:
                    # ScummVM o5_drawObject: `if (xpos != 0xFF) { reposition }`.
                    # xpos==255 is the "draw in place, keep position" sentinel —
                    # the only effect is putState(obj, 1) + addToDrawQue, i.e. DRAW
                    # the object's image without moving it.  SCUMM64's OP_DRAW_OBJECT
                    # only repositions a hit-box, and emitting it here scaled
                    # 255 -> x=1020, hurling the hotspot off-screen (the Meathook
                    # cage bug), so
                    # this used to be dropped.  The faithful equivalent is exactly
                    # SETSTATE(obj, 1): SCUMM64's setState path already blits the
                    # object image (objimg_draw_object on the setState drain) and
                    # leaves the hotspot put.  This wires the bytecode-driven
                    # background animations (looping local scripts that alternate
                    # drawObject between same-bbox frame-objects, e.g. the SCUMM
                    # Bar pirates LS_206/207) onto the object-image system.
                    # STATE_DRAWOBJ ($FD) = state 1 + ScummVM's same-bbox family
                    # clear; see opcodes.py / gfx/conv_drawfamily.s.
                    remapped = _remap(obj_val)
                    conv.emit(OP_SETSTATE, remapped & 0xFF,
                              (remapped >> 8) & 0xFF, STATE_DRAWOBJ)
                elif x_val is not None and y_val is not None:
                    # Raw word in bytecode = SCUMM cell index.
                    # pixel_x = cell_x * 8; SCUMM64 game x = pixel_x / 2 = cell_x * 4.
                    # pixel_y = cell_y * 8; SCUMM64 keeps SCUMM y scale.
                    mi64_x = max(0, min(0xFFFF, x_val * 4))
                    mi64_y = max(0, min(0xFF, y_val * 8))
                    remapped = _remap(obj_val)
                    conv.emit(OP_DRAW_OBJECT)
                    conv.emit_word(remapped)
                    conv.emit_word(mi64_x)
                    conv.emit(mi64_y)
                elif (_emit_var_load_check(conv, inst['x'])
                        and _emit_var_load_check(conv, inst['y'])):
                    # drawObject(obj, <var x>, <var y>) — MI2 room 32's LS_205
                    # raises the picked card to a computed cell (one
                    # coordinate may be literal: room 66's object 708).  Stage the
                    # SCUMM64 position in the two converter scratch globals
                    # (x = cells * 4 game px, y = cells * 8) and emit the
                    # literal form with x_hi = $FF, the var-position sentinel
                    # gfx/conv_drawobj.s resolves from those globals.  The
                    # stores sit right before the opcode, so nothing between
                    # can reuse the scratch cells.
                    _emit_var_load(conv, inst['x'])
                    conv._emit_word_value(4)
                    conv.emit(OP_MUL)
                    conv.emit(OP_STG, CONV_SCRATCH_1)
                    _emit_var_load(conv, inst['y'])
                    conv._emit_word_value(8)
                    conv.emit(OP_MUL)
                    conv.emit(OP_STG, CONV_SCRATCH_2)
                    remapped = _remap(obj_val)
                    conv.emit(OP_DRAW_OBJECT)
                    conv.emit_word(remapped)
                    conv.emit_word(0xFFFF)
                    conv.emit(0)
                else:
                    print(f"    WARNING: drawObject({obj_val}, x, y) at SCUMM "
                          f"offset 0x{off:04X}: position operand not "
                          f"loadable, dropped")

        elif itype == 'pickup_object':
            # v5 pickupObject(obj, room); the room only says where the object's
            # data lives, which SCUMM64's tables already know.
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            if obj_val is not None:
                remapped = _remap(obj_val)
                if remapped <= 255:
                    conv.emit(OP_PICKUP, remapped & 0xFF)
                else:
                    conv.emit(OP_LDI, remapped & 0xFF, (remapped >> 8) & 0xFF)
                    conv.emit(OP_PICKUP_VAR)
            elif _emit_var_load(conv, obj_ref):
                conv.emit(OP_PICKUP_VAR)

        elif itype == 'get_object_state':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            result_ref = inst.get('result', {})
            if obj_val is not None:
                remapped = _remap(obj_val)
                conv.emit(OP_GETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF)
                if result_ref:
                    _emit_var_store(conv, result_ref)
            else:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_GETSTATE_VAR)
                    if result_ref:
                        _emit_var_store(conv, result_ref)
            # Mark result var so the next comparison keeps its state constant
            # un-remapped.  See _owner_state_result_key.
            if result_ref:
                _owner_state_result_key = _var_cmp_key(result_ref)

        elif itype == 'if_not_state':
            # ifNotState(obj, state, target): jump to target if getState(obj) != state
            # ifNotState(obj, state, target): SCUMM jumps when state MATCHES
            # SCUMM64: GETSTATE; LDI S; NE; JZ → NE=0 when match → JZ jumps
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            state_val = _var_literal(inst.get('state', {}))
            if obj_val is not None and state_val is not None:
                remapped = _remap(obj_val)
                conv.emit(OP_GETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF)
                conv.emit(OP_LDI)
                conv.emit_word(state_val)
                conv.emit(OP_NE)
                conv.emit(OP_JZ)
                conv.emit_jump_fixup(inst['target'])
            elif obj_val is None and state_val is not None:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_GETSTATE_VAR)
                    conv.emit(OP_LDI)
                    conv.emit_word(state_val)
                    conv.emit(OP_NE)
                    conv.emit(OP_JZ)
                    conv.emit_jump_fixup(inst['target'])

        elif itype == 'if_state':
            # ifState(obj, state, target): SCUMM jumps when state does NOT match
            # SCUMM64: GETSTATE; LDI S; EQ; JZ → EQ=0 when mismatch → JZ jumps
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            state_val = _var_literal(inst.get('state', {}))
            if obj_val is not None and state_val is not None:
                remapped = _remap(obj_val)
                conv.emit(OP_GETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF)
                conv.emit(OP_LDI)
                conv.emit_word(state_val)
                conv.emit(OP_EQ)
                conv.emit(OP_JZ)
                conv.emit_jump_fixup(inst['target'])
            elif obj_val is None and state_val is not None:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_GETSTATE_VAR)
                    conv.emit(OP_LDI)
                    conv.emit_word(state_val)
                    conv.emit(OP_EQ)
                    conv.emit(OP_JZ)
                    conv.emit_jump_fixup(inst['target'])

        elif itype == 'set_owner':
            obj_ref = inst.get('obj', {})
            owner_ref = inst.get('owner', {})
            obj_val = _var_literal(obj_ref)
            owner_val = _var_literal(owner_ref)
            # Resolve Var[1] (VAR_EGO) to literal 1
            if owner_val is None and is_fixed_ego(owner_ref):
                owner_val = 1
            if obj_val is not None and owner_val is not None:
                remapped = _remap(obj_val)
                if remapped <= 255:
                    conv.emit(OP_SETOWN)
                    conv.emit(remapped & 0xFF)
                    conv.emit(owner_val)
                else:
                    conv.emit(OP_LDI, remapped & 0xFF, (remapped >> 8) & 0xFF)
                    conv.emit(OP_SETOWN_VAR, owner_val)
            elif obj_val is None and owner_val is not None:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_SETOWN_VAR, owner_val)
            elif (owner_val is None and _game_config.ego_dynamic()
                  and _emit_var_load_check(conv, owner_ref)):
                if _emit_obj_load(conv, obj_ref, _remap):
                    emit_popped_actor(conv, owner_ref, OP_SETOWN_VAR)

        elif itype == 'get_object_owner':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            result_ref = inst.get('result', {})
            if obj_val is not None:
                remapped = _remap(obj_val)
                if remapped <= 255:
                    conv.emit(OP_GETOWN)
                    conv.emit(remapped & 0xFF)
                else:
                    conv.emit(OP_LDI, remapped & 0xFF, (remapped >> 8) & 0xFF)
                    conv.emit(OP_GETOWN_VAR)
                if result_ref:
                    _emit_var_store(conv, result_ref)
            else:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_GETOWN_VAR)
                    if result_ref:
                        _emit_var_store(conv, result_ref)
            # Mark result var so the next comparison keeps its owner constant
            # (OWNER_ROOM=15) un-remapped.  See _owner_state_result_key.
            if result_ref:
                _owner_state_result_key = _var_cmp_key(result_ref)

        elif itype == 'pickup_object2':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            if obj_val is not None:
                remapped = _remap(obj_val)
                if remapped <= 255:
                    conv.emit(OP_PICKUP)
                    conv.emit(remapped & 0xFF)
                else:
                    conv.emit(OP_LDI, remapped & 0xFF, (remapped >> 8) & 0xFF)
                    conv.emit(OP_PICKUP_VAR)
            else:
                if _emit_var_load(conv, obj_ref):
                    conv.emit(OP_PICKUP_VAR)

        elif itype == 'start_object':
            obj_val = _var_literal(inst.get('obj', {}))
            verb_val = _var_literal(inst.get('verb', inst.get('script', {})))
            if obj_val is not None and verb_val is not None:
                # Config-driven inline startObject handlers (per-game rules in
                # patches.json "startobject_inline"; MI1: pieces-of-eight).
                if try_inline_startobject(conv, obj_val, verb_val, inst,
                                          _remap(obj_val), _var_literal):
                    pass
                else:
                    args = inst.get('args', [])
                    if args:
                        # Constant obj+verb but with args → use OP_STARTOBJ_V
                        # so the VM handler can write args to the comm area.
                        remapped = _remap(obj_val)
                        argc = 0
                        for arg in args:
                            if not _emit_var_load(conv, arg):
                                print(f"    startObject: const arg {arg} unresolved, stopping at {argc}")
                                break
                            argc += 1
                        conv._emit_word_value(remapped)
                        conv._emit_word_value(verb_val)
                        conv.emit(OP_STARTOBJ_V, argc)
                    else:
                        remapped = _remap(obj_val)
                        conv.emit(OP_STARTOBJ)
                        conv.emit_word(remapped)
                        conv.emit(verb_val)
            else:
                # Variable verb and/or variable obj (e.g. SC_002's
                # startObject(Local[1], Local[0], ...)). Push args first
                # (bottom of stack), then obj, then verb (top).
                # OP_STARTOBJ_V pops verb, obj, then args and writes args
                # to the comm area ($CFC0-$CFC5) for slot local init.
                obj_ref = inst.get('obj', {})
                verb_ref = inst.get('verb', inst.get('script', {}))
                args = inst.get('args', [])
                argc = 0
                for arg in args:
                    if not _emit_var_load(conv, arg):
                        print(f"    startObject: arg {arg} unresolved, stopping at {argc} args")
                        break
                    argc += 1
                if _emit_obj_load(conv, obj_ref, _remap) and _emit_var_load(conv, verb_ref):
                    conv.emit(OP_STARTOBJ_V, argc)
                else:
                    # Fallback: couldn't resolve one of the operands — emit
                    # DO_SENTENCE (queues via sentence globals). Rare.
                    print(f"    startObject var-ref unresolved → OP_DO_SENTENCE (obj={obj_ref}, verb={verb_ref})")
                    conv.emit(OP_DO_SENTENCE)
                    skip_dead_code = True

        # --- class operations ---
        elif itype == 'class_of_is':
            obj_val = _var_literal(inst.get('obj', {}))
            classes = inst.get('classes', [])
            # Resolve each class arg to a literal SCUMM class byte (with
            # constant-propagation back-scan for the SC_008 Local-iteration
            # pattern), then remap to SCUMM64 class bytes.
            scumm_cls_vals = [_resolve_class_byte(c, insts, _i) for c in classes]
            mi64_cls_vals = [
                remap_class_byte(cv) if cv is not None else None
                for cv in scumm_cls_vals
            ]
            # Corroding-mug dynamic classes (12/18) live in a RAM array, not the
            # static ROM table (util.py, "Corroding-mug dynamic object classes").
            if (len(classes) == 1 and scumm_cls_vals[0] is not None
                    and 'target' in inst):
                cv0 = scumm_cls_vals[0]
                base0 = cv0 & 0x7F
                is_var = obj_val is None
                obj_mi64 = _remap(obj_val) if obj_val is not None else None
                _sh = single_holder_slot(base0)
                if _sh is not None:
                    _ref = inst.get('obj', {})
                    emit_single_holder_read(
                        conv, (lambda: _emit_var_load(conv, _ref)) if is_var
                        else (lambda: conv._emit_word_value(obj_mi64)), _sh)
                    conv.emit(OP_JZ if cv0 & 0x80 else OP_JNZ)
                    conv.emit_jump_fixup(inst['target'])
                    print(f"    classOfIs class {base0} -> holder Var[{_sh}]")
                    continue
                if is_dyn_mug_class(base0, obj_mi64, is_var):
                    obj_ref = inst.get('obj', {})
                    emit_dyn_class_read(conv, obj_ref, obj_mi64, is_var, base0)
                    conv.emit(OP_JZ if dyn_class_branch_is_jz(base0, cv0)
                              else OP_JNZ)
                    conv.emit_jump_fixup(inst['target'])
                    print(f"    mug dyn-class read obj={obj_mi64 if not is_var else obj_ref} class={base0}")
                    continue
            resolved = False
            class_val = None
            if obj_val is not None and classes:
                class_val = scumm_cls_vals[0]
                # An actor class of a literal actor: the engine's per-actor
                # state (VM_ACTOR_CLASS), never a class bit.
                if (class_val is not None and len(classes) == 1
                        and emit_actor_class_query(conv, obj_val, class_val)):
                    resolved = True
                    print(f"    classOfIs({obj_val},[{class_val}]) → "
                          f"OP_ACTOR_CLASS query")
                elif class_val is not None:
                    # SCUMM getClass strips bit 7: both N and (0x80|N) check same class
                    base_class = class_val & 0x7F
                    for try_key in [(obj_val, class_val), (obj_val, base_class),
                                    (obj_val, 0x80 | base_class)]:
                        if try_key in class_bit_map:
                            var_idx, bit_num = class_bit_map[try_key]
                            emit_bit_read(conv, var_idx, bit_num)
                            resolved = True
                            break
            if not resolved:
                # Emit runtime OP_CLASSOFIS if obj can be loaded and classes have values
                obj_ref = inst.get('obj', {})
                if (_emit_var_load_check(conv, obj_ref) and
                        classes and all(cv is not None for cv in mi64_cls_vals)):
                    # push obj_id — a LITERAL obj must be remapped (SCUMM→SCUMM64),
                    # else runtime classOfIs reads the wrong object's class data.
                    # (e.g. LS_201's classOfIs(331,...) must check meat=20, not
                    # garbage object 331.) A var obj loads through _emit_var_load.
                    if obj_val is not None:
                        conv._emit_word_value(_remap(obj_val))
                    else:
                        _emit_var_load(conv, obj_ref)
                    coi_pos = len(conv.bytecode)
                    cnt = min(len(mi64_cls_vals), 5)
                    conv.emit(OP_CLASSOFIS)
                    conv.emit(cnt)
                    for ci in range(cnt):
                        conv.emit(mi64_cls_vals[ci] & 0xFF)
                    conv.colliding_opcode_sizes[coi_pos] = 2 + cnt
                    remap_str = ' '.join(
                        f"{sv}→{mv}" if sv != mv else f"{sv}"
                        for sv, mv in zip(scumm_cls_vals, mi64_cls_vals)
                    )
                    print(f"    classOfIs: runtime OP_CLASSOFIS obj={obj_ref} classes=[{remap_str}]")
                    # A VARIABLE object cannot resolve to a packed
                    # class bit, so the line above just read the STATIC ROM
                    # row — stale for every class class_alloc gave a runtime
                    # bit.  Patch the answer from the bits (the read twin of
                    # emit_var_class_bit_write; see the ghost-ship hatch /
                    # SC_025 case in its docstring).
                    # _remap, not _remap_nonpool: every candidate is a real
                    # object, and a pool one arrives in the variable as its
                    # pool id (MI2's crypt 155 is 16155 on Scabb: compared
                    # with a raw 155, SC_025 kept the boot "locked" answer
                    # after the key cleared the bit).
                    _ov = classofis_bit_override(
                        conv, obj_ref, obj_val, scumm_cls_vals, class_bit_map,
                        _remap, label='LS')
                    if _ov:
                        print(f"      + runtime class-bit override over "
                              f"{_ov} candidate(s)")
                else:
                    conv.emit(OP_LDI)
                    conv.emit_word(0)
                    if classes:
                        cls_str = ','.join(str(cv) if cv is not None else '?'
                                           for cv in scumm_cls_vals)
                        print(f"    classOfIs: unresolved obj/class, defaulting to 0 [{cls_str}]")
            if 'target' in inst:
                # SCUMM classOfIs polarity depends on bit 7 of the class byte:
                #   bit 7 SET (e.g. [152]): body runs when class IS set → JZ
                #   bit 7 CLEAR (e.g. [24]): body runs when class NOT set → JNZ
                # emit_bit_read pushes 1 when the class IS set, 0 when not.
                if resolved and class_val is not None and not (class_val & 0x80):
                    conv.emit(OP_JNZ)
                else:
                    conv.emit(OP_JZ)
                conv.emit_jump_fixup(inst['target'])

        elif itype == 'set_class':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            classes = inst.get('classes', [])
            if obj_val is None and classes:
                # Non-literal object: per-class storage bits (classOfIs reads)
                # need a literal id and stay dropped.  BUT class 24
                # (untouchable) drives a runtime mask the engine maintains
                # through the OP_SETSTATE $FE/$FF sentinels, and that path
                # takes the obj id off the eval stack (OP_SETSTATE_VAR) — so
                # it works for a var object too.  MI1's room-28 hide/show
                # loops are exactly this shape: a `for L0 in id-range`
                # walking `setState(L0, s); setClass(L0, ±24)`.  Dropping the
                # var-obj setClass left the bar's pirate hotspots clickable
                # and the mug/tankard hotspots suppressed after the three
                # trials (the static room-entry seed is the pre-trials
                # config and nothing flipped it).  Emit the sentinel here so
                # the post-trials transition lands; other classes on a var
                # object still have no storage path and are dropped below.
                non24 = []
                for cls_ref in classes:
                    class_val = _var_literal(cls_ref)
                    if class_val is None:
                        # Variable class too: only an actor class has a
                        # runtime path (OP_ACTOR_CLASS VAR form; the VM
                        # ignores other classes and non-actor ids).
                        if emit_actor_class(conv, obj_ref, cls_ref):
                            print(f"    setClass(var-obj {obj_ref}, var-class "
                                  f"{cls_ref}) → OP_ACTOR_CLASS (var); other "
                                  f"classes DROPPED")
                        else:
                            print(f"    WARNING: setClass(var-obj {obj_ref}, "
                                  f"var-class {cls_ref}) DROPPED")
                        continue
                    _sh = single_holder_slot(class_val & 0x7F)
                    if _sh is not None:
                        emit_single_holder_write(
                            conv, lambda: _emit_var_load(conv, obj_ref), _sh,
                            1 if class_val & 0x80 else 0)
                        print(f"    setClass(var-obj,[{class_val}]) -> holder Var[{_sh}]")
                        continue
                    # Actor classes (0, 20-22) on whichever actor the
                    # variable names: per-actor engine state, no candidate
                    # list needed (VM_ACTOR_CLASS).  Class 0 on a
                    # NON-actor object stays dropped, as before.
                    if is_actor_class_byte(class_val):
                        if emit_actor_class(conv, obj_ref, class_val):
                            print(f"    setClass(var-obj {obj_ref},"
                                  f"[{class_val}]) → OP_ACTOR_CLASS")
                            continue
                    # Corroding-mug dynamic classes (12/18) on a variable mug →
                    # RAM array (was dropped).
                    if is_dyn_mug_class(class_val & 0x7F, None, True):
                        emit_dyn_class_write(conv, obj_ref, None, True,
                                             class_val & 0x7F, class_val)
                        print(f"    mug dyn-class write (var) class={class_val & 0x7F} "
                              f"{'SET' if class_val & 0x80 else 'CLEAR'}")
                        continue
                    if (class_val & 0x7F) == 24:
                        set_val = 1 if (class_val & 0x80) else 0
                        sentinel = 0xFE if set_val else 0xFF
                        if _emit_var_load(conv, obj_ref):
                            conv.emit(OP_SETSTATE_VAR, sentinel)
                            print(f"    setClass(var-obj,[{class_val}]) → "
                                  f"SETSTATE_VAR(0x{sentinel:02X}) "
                                  f"{'SET' if set_val else 'CLEAR'} untouchable")
                        else:
                            print(f"    WARNING: setClass(var-obj {obj_ref}, "
                                  f"[{class_val}]) class-24 DROPPED — could not "
                                  f"stage var object onto eval stack")
                    else:
                        non24.append(class_val)
                # Variable object, class WITH runtime storage: SCUMM's
                # _classData is a real per-object array, so the write is
                # observable on whichever object the variable names.  The room
                # can only observe it on the objects it TESTS with that class
                # (conv.var_class_candidates, from
                # script_scan.scan_room_class_tests), so emit one conditional
                # bit write per candidate — equivalent, and small.  Room 18's
                # LS_202 `setClass(Local[1], [6])` is the forcing case: it is
                # what CLEARS the crack's climb gate when a rope is tied, and
                # dropping it left the whole descent unreachable.
                still_dropped = []
                for class_val in non24:
                    base = class_val & 0x7F
                    cands = [o for o in conv.var_class_candidates.get(base, [])
                             if (o, base) in class_bit_map]
                    if not cands:
                        still_dropped.append(class_val)
                        continue
                    set_val = 1 if (class_val & 0x80) else 0
                    for cand in cands:
                        var_idx, bit_num = class_bit_map[(cand, base)]
                        emit_var_class_bit_write(
                            conv, lambda: _emit_var_load(conv, obj_ref),
                            _remap(cand), var_idx, bit_num, set_val)
                    print(f"    setClass(var-obj {obj_ref}, [{class_val}]) → "
                          f"conditional class-bit write on {cands} "
                          f"{'SET' if set_val else 'CLEAR'}")
                non24 = still_dropped
                if non24:
                    print(f"    WARNING: setClass(var-obj {obj_ref}, "
                          f"{non24}) DROPPED — non-literal object, no storage "
                          f"path (only literal objects get class bits)")
            if obj_val is not None and classes:
                remapped_obj = _remap(obj_val)
                _lit_actor = is_actor_target(obj_ref)
                for cls_ref in classes:
                    class_val = _var_literal(cls_ref)
                    if class_val is None:
                        if _lit_actor and emit_actor_class(conv, obj_ref,
                                                           cls_ref):
                            print(f"    setClass({obj_val}, var-class "
                                  f"{cls_ref}) → OP_ACTOR_CLASS (var); other "
                                  f"classes DROPPED")
                            continue
                        print(f"    WARNING: setClass({obj_val}, var-class "
                              f"{cls_ref}) DROPPED — non-literal class, no "
                              f"storage path")
                        continue
                    # Actor class (0, 20-22) on a literal actor: the engine's
                    # per-actor state (VM_ACTOR_CLASS), in
                    # addition to any class bit handled below.
                    _actor_op = (_lit_actor and is_actor_class_byte(class_val)
                                 and emit_actor_class(conv, obj_ref, class_val))
                    if _actor_op:
                        print(f"    setClass({obj_val},[{class_val}]) → "
                              f"OP_ACTOR_CLASS")
                    if class_val == 0:
                        # Class 0 = clear all class data (ScummVM o5_setClass;
                        # resets a v3/v4 actor's ignore-boxes too).
                        _is_actor = obj_val < _game_config.num_actors()
                        cleared = emit_class_clear_all(
                            conv, obj_val, remapped_obj, class_bit_map,
                            _is_actor)
                        print(f"    setClass({obj_val},[0]) → clear all: "
                              f"bits {cleared}"
                              + ("" if _is_actor else " + untouchable clear"))
                        continue
                    base_class = class_val & 0x7F
                    set_val = 1 if (class_val & 0x80) else 0
                    # Corroding-mug dynamic classes (12/18) on a literal mug →
                    # RAM array (keeps literal + variable mug access consistent).
                    if is_dyn_mug_class(base_class, remapped_obj, False):
                        emit_dyn_class_write(conv, obj_ref, remapped_obj, False,
                                             base_class, class_val)
                        print(f"    mug dyn-class write (lit {remapped_obj}) "
                              f"class={base_class} {'SET' if set_val else 'CLEAR'}")
                        continue
                    # Sentence-preposition tier (SCUMM classes 1..4): the
                    # static answer is in class_table.bin (ROM), the runtime
                    # delta in the overlay global scumm2mi64.prep_overlay
                    # assigned.  Checked BEFORE class_bit_map so the tier has
                    # exactly one storage; class_alloc defers these bases
                    # (_SYNTHETIC_BASES) and never allocates a bit for them.
                    # eval_classofis applies the delta, so classOfIs needs no
                    # converter support on either reader shape (SC_008's
                    # variable object, the galley OCs' VAR_ME).
                    _sh = single_holder_slot(base_class)
                    if _sh is not None:
                        emit_single_holder_write(
                            conv, lambda: conv._emit_word_value(remapped_obj), _sh,
                            set_val)
                        print(f"    setClass({obj_val},[{class_val}]) -> holder Var[{_sh}]")
                        continue
                    if is_prep_class(base_class, obj_val):
                        slot = emit_prep_class_write(conv, obj_val, base_class,
                                                     set_val)
                        print(f"    setClass({obj_val},[{class_val}]) → "
                              f"preposition overlay slot {slot} class "
                              f"{base_class} {'SET' if set_val else 'CLEAR'}")
                        continue
                    # (Actor classes 20/21/22 never have a bit: OP_ACTOR_CLASS
                    # above carried them — class_alloc skips those pairs.)
                    # Check class_bit_map first (covers all classes including 24)
                    bit_found = False
                    for try_key in [(obj_val, class_val), (obj_val, base_class),
                                    (obj_val, 0x80 | base_class)]:
                        if try_key in class_bit_map:
                            var_idx, bit_num = class_bit_map[try_key]
                            emit_bit_write(conv, var_idx, bit_num, set_val)
                            bit_found = True
                            break
                    # Class 24 (untouchable) ALSO needs the SETSTATE sentinel
                    # so the engine's runtime touchability mask tracks the
                    # toggle — the class-bit-map var only feeds classOfIs
                    # reads.  Without the dual emit, a bit-mapped class-24
                    # object (e.g. the troll, 636.24:36.0) would stay
                    # untouchable in obj_get_at forever once the room-entry
                    # seed marks it from static class data.
                    if base_class == 24:
                        sentinel = 0xFE if set_val else 0xFF
                        conv.emit(OP_SETSTATE, remapped_obj & 0xFF,
                                  (remapped_obj >> 8) & 0xFF, sentinel)
                        print(f"    setClass({obj_val},[{class_val}]) → SETSTATE({remapped_obj}, 0x{sentinel:02X}) {'SET' if set_val else 'CLEAR'} untouchable"
                              + (" (+class-bit write)" if bit_found else ""))
                        continue
                    if bit_found or _actor_op:
                        continue
                    # Synthetic high classes (129..136 → SCUMM64 25..30) are
                    # populated at build time from object_defs.json. The VM
                    # has no runtime opcode to mutate them, so dynamic
                    # setClass calls into this range are silently dropped.
                    # Log so the operator can spot regressions.
                    if class_val in CLASS_REMAP:
                        print(f"    setClass({obj_val},[{class_val}]) → DROP "
                              f"(synthetic class, build-time only; {class_val}→SCUMM64 {CLASS_REMAP[class_val]})")
                        continue
                    # Fail loud: a non-synthetic class with no storage bit is
                    # the drugged-meat failure shape — the write is silently
                    # lost and every later classOfIs reads stale static data.
                    # class_alloc.py allocates bits for every mutable+tested
                    # pair; a set-only pair landing here may be benign, but
                    # say so in the build log either way.
                    print(f"    WARNING: setClass({obj_val},[{class_val}]) "
                          f"DROPPED — class {base_class} has no storage bit "
                          f"(not synthetic/24/mapped; run scumm2mi64."
                          f"class_alloc and check its report)")

        # --- room transitions ---
        elif itype == 'load_room':
            room_val = _var_literal(inst.get('room', {}))
            if room_val is not None:
                # Guardrail: SCUMM uses scratch rooms (e.g. MI1 room 111)
                # for off-screen staging. SCUMM64 has no bundle for those,
                # so LDROOM would decode garbage as bitmap/mask. Skip at
                # conversion time.
                # Exception: room 0 is SCUMM's "blank screen" sentinel —
                # the VM's OP_LDROOM handler special-cases it (clear screen
                # RAM, hide sprites, set VM_BLANK_SCREEN=1).  SC_001 uses
                # load_room(0) before the intro to blank the screen.
                if room_val != 0 and room_val not in conv.known_room_ids():
                    print(f"    Warning: skipping load_room({room_val}) "
                          f"— room not in rooms_dir")
                    continue
                assert room_val != LDROOM_ROOM_VAR, \
                    f"load_room({room_val}) collides with LDROOM_ROOM_VAR"
                conv.emit(OP_LDROOM)
                conv.emit(room_val)
                # SCUMM-faithful spawn sentinel for plain o5_loadRoom:
                # 0xFFFF/0xFFFF tells the engine "preserve actor _room and
                # actor x/y across the scene swap" — matches ScummVM's
                # startScene(room, NULL, 0) path. Subsequent followCamera()
                # then detects "actor lives elsewhere" and switches back.
                conv.emit_word(0xFFFF)
                conv.emit_word(0xFFFF)
            else:
                # VARIABLE room (SCUMM 0xF2).  The room operand is an inline
                # immediate, so stage the value into a scratch global and let
                # the Bank-18 body resolve LDROOM_ROOM_VAR — no new opcode and
                # no Bank-17 growth.  Stage and consume are adjacent, which is
                # what makes the shared scratch safe.
                #
                # This branch did not exist before 2026-09-16: the `if` simply
                # fell through and the whole loadRoom vanished with no warning.
                # SC_106 (the hell maze's wrong-cave re-roll) is
                # `loadRoom(0); breakHere(); endCutscene(); loadRoom(Local[0])`
                # — so the blank happened and the return trip did not, leaving
                # a permanent black screen.
                if not _emit_var_load(conv, inst.get('room', {})):
                    warn_dropped(dmp_path.name, inst.get('offset', -1),
                                 'load_room(var)', conv, inst.get('room', {}))
                    continue
                conv.emit(OP_STG, LDROOM_VAR_SCRATCH)
                conv.emit(OP_LDROOM)
                conv.emit(LDROOM_ROOM_VAR)
                conv.emit_word(0xFFFF)
                conv.emit_word(0xFFFF)
                print(f"    load_room(var) -> LDROOM_ROOM_VAR via "
                      f"Global[{LDROOM_VAR_SCRATCH}]")

        elif itype == 'load_room_with_ego':
            room_val = _var_literal(inst.get('room', {}))
            x_val_r = _var_literal(inst.get('x', {}))
            y_val_r = _var_literal(inst.get('y', {}))
            obj_val = _var_literal(inst.get('obj', {}))
            if room_val is not None:
                if room_val not in conv.known_room_ids():
                    print(f"    Warning: skipping load_room_with_ego(..., room={room_val}) "
                          f"— room not in rooms_dir")
                    continue
                # Spawn at the OBJECT's walk position (not x,y which is the walk dest)
                walk_pos = conv.lookup_object_walk_pos(obj_val) if obj_val else None
                if walk_pos:
                    sx = _scale_x(walk_pos[0])
                    sy = _scale_y(walk_pos[1])
                else:
                    sx, sy = 80, 60
                # Store walk destination to $CFA3-$CFA6 BEFORE OP_LDROOM
                # (OP_LDROOM does YIELD_STOP, so these must come first)
                if x_val_r is not None and x_val_r >= 0 and y_val_r is not None and y_val_r >= 0:
                    wx = _scale_x(x_val_r)
                    wy = _scale_y(y_val_r)
                    # One opcode straight into the engine's walk mailbox.
                    # This used to be `LDI wx; STG 252` + `LDI wy; STG 253`,
                    # writing SCUMM globals 252/253 for game.c to read back.
                    # Both are _global_remap TARGETS (SCUMM Var[142] -> 252,
                    # Var[144] -> 253), so the mailbox sat on live game state
                    # — and Var[144] is MI1's banana counter, which SC_043
                    # gates the monkey's follow-the-ego behaviour on and which
                    # rooms 002-006's entry scripts read.  Every
                    # loadRoomWithEgo stamped a spawn-Y over it and
                    # handle_room_change() then zeroed it, so the count reset
                    # on every room change.
                    conv.emit(OP_SET_EGO_WALKTO)
                    conv.emit_word(wx)
                    conv.emit_word(wy)
                conv.emit(OP_LDROOM)
                conv.emit(room_val)
                # Spawn-from-obj sentinel: 0xFFFE in spawn_x tells the
                # engine to defer ego positioning to AFTER the entry
                # script runs. See oc.py for full rationale (metaroom
                # drawObject-relocated objects need runtime walk_x).
                if obj_val is not None and obj_val != 0:
                    conv.emit_word(0xFFFE)        # sentinel
                    # Remap to the SCUMM64 id the TARGET room's bundle stores (the
                    # whole-game compaction moves doors, e.g. 322 -> 113; an
                    # un-remapped arg no longer matches -> room won't load).
                    # See oc.py for the full rationale.
                    conv.emit_word(_remap(obj_val))
                else:
                    conv.emit_word(sx)
                    conv.emit_word(sy)
            else:
                # Variable room id — only known at runtime (e.g. SC_118's
                # loadRoomWithEgo(Local[0], Local[1]) that returns the player
                # to the room they were in before the recruit cutscene).  The
                # literal LDROOM path above can't be used (room id isn't a
                # build-time constant).  Express it with the engine's existing
                # "actor lives elsewhere → switch scene" idiom (the same one
                # oc.py uses for dock edge-exits): put ego in the target room,
                # then follow the camera to it.  OP_FOLLOWCAM (vm_rom.c) queues
                # VM_PENDING_ROOM = actor_room[ego] and preserves ego's x/y —
                # which is exactly "return to where the player was".  This is a
                # faithful subset of o5_loadRoomWithEgo for obj==0 (the only
                # runtime case in MI1); a non-zero obj would also walk ego in
                # from that object, which this idiom does not reproduce.
                r = _classify_operand(inst.get('room', {}))
                if r[0] is None:
                    print(f"    Warning: skipping load_room_with_ego — "
                          f"unsupported variable room operand {inst.get('room')}")
                    continue
                r = _stage_lvar_to_gvar(*r, scratch_global=CONV_SCRATCH_0)
                if r[0] is None:
                    print(f"    Warning: skipping load_room_with_ego — "
                          f"room local out of range {inst.get('room')}")
                    continue
                if _game_config.ego_dynamic():
                    # putActorInRoom(Var[1], room); actorFollowCamera(Var[1])
                    if r[0] == 'lit':
                        conv.emit(OP_PUTACTINROOM_V, 1, 0, r[1])
                    else:
                        conv.emit(OP_PUTACTINROOM_VV, 1, 0, r[1] & 0xFF, 0)
                    emit_popped_actor(conv, {'type': 'global', 'id': 1},
                                      OP_FOLLOWCAM)
                    continue
                # putActorInRoom(VAR_EGO, room): ego is literal actor 1.
                if r[0] == 'lit':
                    conv.emit(OP_PUTACTINROOM, 1, r[1])
                else:  # 'gvar'
                    conv.emit(OP_PUTACTINROOM_LV, 1, r[1] & 0xFF, 0)
                # followCamera(VAR_EGO): triggers the scene switch to room.
                conv.emit(OP_FOLLOWCAM, 1)

        # --- camera/scroll ---
        elif itype in ('pan_camera', 'set_camera'):
            # panCameraTo(x) / setCameraAt(x): instant reposition is VM op
            # 0x38 (SCUMM64 renumber from SCUMM 0x32 to avoid OP_SETOWN).  A
            # variable x (room 53's LS_220 pans to its Local[0]) goes through
            # the eval stack; it used to be dropped without a word, so the
            # foyer cutscene never panned to the stair door.
            cam_op = OP_PANCAMERA if itype == 'pan_camera' else OP_SETCAMERA
            x_ref = inst.get('x', {})
            x_val = _var_literal(x_ref)
            if x_val is not None:
                conv.emit(cam_op)
                conv.emit_word(_scale_x(x_val))
            elif not emit_camera_x_var(
                    conv, cam_op, x_ref,
                    scumm_units=((_room_of_dmp(dmp_path),
                                  getattr(conv, 'script_num', None))
                                 in _SCUMM_X_SCRIPTS
                                 or copied_from_scumm_scale_x(insts, _i, x_ref))):
                raise ValueError(f"{itype}: unsupported x operand {x_ref}")


        elif itype == 'set_screen':
            # setScreen(top, bottom): VM op 0x74.  SCUMM64 only honors the
            # fullscreen/game-area distinction (bottom>=200 → fullscreen).
            # ls.py's build-time fullscreen heuristic (line ~365) covers
            # the room-flag side; this opcode lets runtime cutscenes flip
            # the mode mid-room (SC_001 boot: (0,200) for intro, (0,144)
            # for normal gameplay).
            top_val = _var_literal(inst.get('top', {}))
            bot_val = _var_literal(inst.get('bottom', {}))
            if top_val is not None and bot_val is not None:
                conv.emit(OP_SETSCREEN, top_val & 0xFF, bot_val & 0xFF)

        elif itype == 'room_ops':
            sub = inst.get('sub')
            if (sub & 0x1F) == 1:  # roomScroll(min_x, max_x) — sub-op 0x01
                a = _var_literal(inst.get('a', {}))
                b = _var_literal(inst.get('b', {}))
                if a is not None and b is not None:
                    conv.emit(OP_ROOMSCROLL)
                    conv.emit_word(_scale_x(a))
                    conv.emit_word(_scale_x(b))
            elif (sub & 0x1F) == 3:  # setScreen(top, bottom) — sub-op 0x03
                a = _var_literal(inst.get('a', {}))
                b = _var_literal(inst.get('b', {}))
                if a is not None and b is not None:
                    conv.emit(OP_SETSCREEN, a & 0xFF, b & 0xFF)

        # --- waits ---
        elif itype == 'wait_message':
            conv.emit(OP_WAIT)
            conv.emit(WAIT_MESSAGE)

        elif itype == 'wait_for_actor' and not _WAIT_FOR_ACTOR_WAITS:
            pass    # v3 0x3B is a NOP in this game (ScummVM o3_waitForActor: Loom)

        elif itype in ('wait_actor', 'wait_for_actor'):
            # wait_actor: the 0xAE sub-op; wait_for_actor: v3's own 0x3B,
            # which waits while the actor moves (game.json dialect
            # wait_for_actor_waits; Indy3) — the same VM wait.
            actor_id, is_var, _lid = _resolve_actor(inst.get('actor', {}))
            if emit_popped_actor(conv, inst.get('actor', {}), OP_WAIT, WAIT_ACTOR):
                pass
            elif actor_id is not None:
                conv.emit(OP_WAIT)
                conv.emit(WAIT_ACTOR)
                conv.emit(actor_id)
            elif _lid is not None:
                # Local-var actor reference. The SCUMM64 WAIT_ACTOR opcode
                # only supports a literal byte, but SCUMM v5 sentence
                # scripts (notably SC_002) routinely use a local that
                # was just staged from VAR_EGO at the top of the script
                # (`Local[3] = Var[1]`). Without this branch the
                # wait_actor was silently dropped, the GETDIST that
                # followed walkActorToObject ran before ego had moved,
                # and SC_002 fell into the "I can't reach it" branch
                # for every verb dispatched through doSentence.
                #
                # Assumption: Local[N] for wait_actor purposes is
                # VAR_EGO (=1) in every SCUMM v5 sentence script we've
                # seen. If a future game uses a non-ego local actor
                # here this will silently behave as "wait for ego",
                # which is usually still the right wait — the alterna-
                # tive is dropping the wait and breaking dispatch.
                conv.emit(OP_WAIT)
                conv.emit(WAIT_ACTOR)
                conv.emit(1)  # VAR_EGO actor id

        elif itype == 'wait_camera':
            conv.emit(OP_WAIT)
            conv.emit(WAIT_CAMERA)

        elif itype in ('wait_sentence', 'wait_for_sentence'):
            # Block until the dispatched sentence (SC_002) completes — paired
            # with OP_DO_SENTENCE_ARGS above. Without this, the
            # `doSentence(WALKTO,pole); waitForSentence; startScript(203)`
            # crossing idiom (LS_207) ran startScript before ego reached the
            # cable mount. (ScummVM o5_wait SO_WAIT_FOR_SENTENCE; v3's own
            # 0x4C o3_waitForSentence is the same wait — Indy3 SC_073.)
            conv.emit(OP_WAIT)
            conv.emit(WAIT_SENTENCE)

        elif itype == 'stop_object_script':
            # stopObjectScript(obj): kill the object's running verb script
            # (ScummVM stopObjectScript).  No VM op yet — SCUMM64 object scripts
            # carry no object id a stop could match on.  Indy3 has 7 sites
            # (rooms 37/54 OC handlers stopping a sibling's script, SC_049);
            # MI1 and Loom none.  Dropped LOUDLY (plan_indy3_ega_v3.md M2).
            print(f"    WARNING: DROPPED stop_object_script at "
                  f"{dmp_path.name} offset {inst.get('offset')}: no VM op "
                  f"(obj {_var_literal(inst.get('obj', {}))})")

        elif itype == 'follow_camera':
            # actorFollowCamera(actor) — sets the camera follow target AND
            # (per ScummVM setCameraFollows in camera.cpp:62-86) triggers a
            # scene change to the followed actor's room when it differs from
            # the displayed room.  The room-switch logic lives VM-side in
            # OP_FOLLOWCAM (vm_rom.c); here we just emit the literal-actor
            # form.  VAR_EGO is fast-pathed to literal 1 by _classify_operand.
            a = _classify_operand(inst.get('actor', {}))
            if a[0] == 'lit' and a[1] is not None:
                conv.emit(OP_FOLLOWCAM, a[1] & 0xFF)
            elif emit_popped_actor(conv, inst.get('actor', {}), OP_FOLLOWCAM):
                pass
            else:
                # Var-actor follow_camera (anything other than literal/VAR_EGO)
                # — would need OP_FOLLOWCAM_V analogous to OP_PUTACTINROOM_V.
                # Not seen in MI1; warn so we notice if it appears in v5 ports.
                print(f"    Warning: skipping follow_camera(actor={a}) "
                      f"— var-actor form not implemented")

        elif itype == 'break_here':
            if suppress_yield_after_dlg_wait:
                # One-shot suppression: the engine-agnostic click-wait block
                # (see cond_not_zero Var[193] above) emits its own YIELDs and
                # leaves a dialogue value on the eval stack that the next
                # break_here would clobber.  We suppress *exactly* the
                # break_here that sits between the click-wait block and the
                # dispatch chain, then re-enable normal yields.
                #
                # Without the consume-on-use here, the flag stayed True for
                # the rest of the script: scripts that don't use the canonical
                # `cond_eq Var[193]` dispatch pattern (LS_207 / Fettuccini
                # bros, which dispatches via `STG VAR_VERB_SCRIPT = 14;
                # stop_script 205; ...; call_script 208; break_here;
                # isScriptRunning(208) wait loop`) never hit the reset at
                # line 891 and silently dropped every subsequent break_here
                # — making `while isScriptRunning { breakHere }` a tight,
                # non-yielding spin that froze the whole VM scheduler.
                suppress_yield_after_dlg_wait = False
            elif off in _anim_marks:
                # Pure animation loop: pace it in wall-clock ticks instead of
                # once per main-loop pass.  See scumm2mi64/anim_throttle.py.
                conv.emit(OP_DELAY)
                conv.emit_word(_anim_marks[off])
            else:
                conv.emit(OP_YIELD)

        elif itype == 'delay':
            frames_val = _var_literal(inst.get('frames', {}))
            if frames_val is not None:
                # Animation-controller dial: a literal delay scales at BUILD
                # time, so it costs nothing at runtime.
                conv.emit(OP_DELAY)
                conv.emit_word(min(frames_val * _anim_spawn_scale, 0xFFFF))

        # --- cutscene --- (arg staged into Global[20] for the SC_018/
        # SC_019 begin/end hook scripts — see emit_cutscene_begin in
        # opcodes.py for the cutSceneData rationale)
        elif itype == 'cutscene':
            emit_cutscene_begin(conv, inst)

        elif itype == 'end_cutscene':
            emit_cutscene_end(conv)

        elif itype == 'begin_override':
            conv.emit(OP_BEGINOVERRIDE)
            conv.emit_word(0)

        elif itype == 'end_override':
            conv.emit(OP_ENDOVERRIDE)

        # --- bit variables ---
        elif itype == 'set_bit':
            bit_val = _var_literal(inst.get('bit', {}))
            set_val = _var_literal(inst.get('value', {}))
            if bit_val is not None and set_val is not None:
                var_idx, bit_num = bit_to_var_and_bit(map_bit(bit_val))
                if var_idx <= 255:
                    emit_bit_write(conv, var_idx, bit_num, set_val)

        # --- expression ---
        elif itype == 'expression':
            result = inst.get('result', {})
            ops = inst.get('ops', [])

            # An expression that computes a putActor/walkActorTo X operand is
            # in SCUMM units and must be halved, exactly as a literal `move`
            # into the same Local already is.  Same two-tier "is this Local
            # really a coordinate here" gate (_literal_move_is_xcoord), so a
            # re-purposed scratch Local (room 42's chore counter) is left
            # alone.  See _scale_x_expr_ops.
            # Globals carry the same idiom (SC_103's `Var[140] = (540 - 28)`
            # feeding walkActorTo, SC_101's `Var[140] = VAR_CAMERA_POS_X - 175`
            # feeding a getActorX wait) — see _global_write_is_xcoord for why
            # the live-range test is stricter there.  The dialogue bookkeeping
            # below owns Var[100]/Var[228] while a menu is open and reads these
            # ops as a verb id, so never rescale under it.
            _dlg_bookkeeping = dialogue_active and _var_global_id(result) in (
                DLG_COMMIT_VAR, DLG_ROWCALC_VAR)
            _is_x = False
            if result.get('type') == 'local' and result.get('id') is not None:
                _is_x = _literal_move_is_xcoord(result['id'], off)
                _what = f"Local[{result['id']}]"
            elif not _dlg_bookkeeping:
                _is_x = _global_write_is_xcoord(result, off)
                _what = f"Var[{result.get('id')}]"
            if _is_x:
                scaled_ops = _scale_x_expr_ops(ops)
                if scaled_ops is not ops:
                    print(f"    expr -> {_what} is an X coord: "
                          f"scaled to SCUMM64 units")
                ops = scaled_ops

            # Dialogue bookkeeping: skip Var[228] = ... (Y position calc)
            if dialogue_active and _var_global_id(result) == DLG_ROWCALC_VAR:
                continue

            # Dialogue: detect Var[100] = (120 + N) - 1 pattern
            if _var_global_id(result) == DLG_COMMIT_VAR:
                # Try to statically evaluate: should be (120 + N) - 1 = 119 + N
                vals = []
                for eop in ops:
                    if eop['op'] == 'load':
                        v = _var_literal(eop['val'])
                        if v is not None:
                            vals.append(v)
                        else:
                            vals = None; break
                    elif eop['op'] == 'add' and len(vals) >= 2:
                        vals.append(vals.pop() + vals.pop())
                    elif eop['op'] == 'sub' and len(vals) >= 2:
                        b = vals.pop(); a = vals.pop()
                        vals.append(a - b)
                    else:
                        vals = None; break
                if vals and len(vals) == 1:
                    conv._dlg_runtime_choice = False
                    if dialogue_active:
                        verb_id = vals[0]  # Should be 119 + N
                        dialogue_choice_id = verb_id - (DLG_CHOICE_VERB_BASE - 1)  # Convert to 1-based
                        continue  # Skip — bookkeeping only
                else:
                    # Not static (MI2 room 56 LS_202: (120 + Local[0]) - 1,
                    # the first one before the dialogue is open): the store
                    # is emitted below and the next choice takes its id from
                    # it at run time (the verb_ops legacy path).
                    conv._dlg_runtime_choice = True

            # Check if store is possible before emitting expression code
            if not _emit_var_store_check(conv, result):
                warn_dropped(dmp_path.name, off, itype, conv, result)
                continue
            stack = []
            ok = True
            for eop in ops:
                if eop['op'] == 'load':
                    stack.append(eop['val'])
                elif eop['op'] == 'embedded':
                    # Embedded opcode inside expression (sub-op 0x06)
                    emb_inst = eop.get('inst', {})
                    emb_type = emb_inst.get('type', '')
                    if emb_type == 'get_random':
                        max_ref = emb_inst.get('max', {})
                        max_val = _var_literal(max_ref)
                        if max_val is not None:
                            # Literal max: OP_RAND reads it from the bytecode.
                            # The trailing LDI(N+1)+OP_MOD is a historical no-op
                            # (kept for back-compat — OP_RAND now does mod max
                            # internally, see vm_rom.c's OP_RAND handler).
                            conv.emit(OP_RAND, max_val & 0xFF, (max_val >> 8) & 0xFF)
                            mod_val = max_val + 1
                            conv.emit(OP_LDI, mod_val & 0xFF, (mod_val >> 8) & 0xFF)
                            conv.emit(OP_MOD)
                            stack.append('__on_stack__')
                        else:
                            # Variable max (e.g. random(Var[105])):
                            # Push max onto eval stack, then OP_RAND_V pops it,
                            # runs the LCG, mods, and pushes the result.
                            # Pre-2026-05-19: this branch was `ok = False; break`
                            # which silently dropped the whole expression —
                            # broke SC_80 (pirate insult selection always 16),
                            # SC_71 random ego-give-up always "Where did my
                            # sword go?", and ~98 sites across 37 files.
                            if not _emit_var_load(conv, max_ref):
                                ok = False; break
                            conv.emit(OP_RAND_V)
                            stack.append('__on_stack__')
                    elif (emb_type in ('get_actor_x', 'get_actor_y')
                          and _object_xy_literal(dmp_path, emb_inst.get('actor', {}),
                                                 emb_type) is not None):
                        stack.append({'type': 'literal', 'value': _object_xy_literal(
                            dmp_path, emb_inst.get('actor', {}), emb_type)})
                    elif emb_type in ('get_actor_x', 'get_actor_y'):
                        # getActorX/Y inside an expression (e.g. room 42 LS_206's
                        # swim-target loop: Local[3] = (getActorX(Local[0]) -
                        # Local[1]) / 30).  Pre-2026-06-03 these were dropped here
                        # ("unsupported embedded opcode"), so the store never
                        # emitted, the loop guard stayed 0, and LS_206 spun
                        # forever — freezing room 42.
                        #
                        # OP_GETACTX/Y yield and push the 16-bit result on resume.
                        # Safe only with an empty eval stack at the yield (nothing
                        # to preserve across it).  In practice getActorX is the
                        # deepest (first) operand, so the stack is empty here.
                        op_lit = OP_GETACTX if emb_type == 'get_actor_x' else OP_GETACTY
                        op_var = OP_GETACTX_V if emb_type == 'get_actor_x' else OP_GETACTY_V
                        if stack:
                            print(f"    Warning: {emb_type} in expression with "
                                  f"non-empty eval stack — dropped")
                            ok = False; break
                        actor_id, is_var_global, lid = _resolve_actor(emb_inst.get('actor', {}))
                        if actor_id is not None and not is_var_global:
                            conv.emit(op_lit, actor_id & 0xFF)      # literal / ego
                        elif actor_id is not None and is_var_global:
                            conv.emit(op_var, actor_id & 0xFF, 0)   # global var actor
                        elif lid is not None:
                            # Local var actor: stage Local[lid] → Global[0], then
                            # var-form (reads Global[0]).  Keep stage+consume
                            # adjacent — Global[0] is shared scratch.
                            if not _stage_local_as_global_scratch(conv, lid, CONV_SCRATCH_0):
                                ok = False; break
                            conv.emit(op_var, CONV_SCRATCH_0, 0)
                        else:
                            print(f"    Warning: {emb_type} unresolvable actor — dropped")
                            ok = False; break
                        stack.append('__on_stack__')
                    elif emb_type == 'get_actor_elevation':
                        # Same encoding as the statement form above (actor |
                        # 0x80 on OP_GETACTFACING).  Room 29's LS_203/LS_204:
                        # Var[100] = getActorElevation(12) +/- 1.  Like
                        # getActorX here it must be the deepest operand.
                        actor_id, is_var_global, lid = _resolve_actor(emb_inst.get('actor', {}))
                        if stack or actor_id is None or is_var_global or actor_id >= 0x80:
                            print(f"    Warning: {emb_type} in expression not representable — dropped")
                            ok = False; break
                        conv.emit(OP_GETACTFACING, (actor_id | 0x80) & 0xFF)
                        stack.append('__on_stack__')
                    elif (emb_type == 'get_actor_width'
                          and _game_config.dialect_flag('actor_width_default')):
                        conv._emit_word_value(ACTOR_WIDTH_DEFAULT)
                        stack.append('__on_stack__')
                    elif emb_type == 'get_inventory_count':
                        # MI2 SC_9: ((getInventoryCount(VAR_EGO) - 1) / 4), its
                        # page count.  As the statement form, operand on the
                        # stack; like getActorX here, the deepest operand.
                        if stack or not _emit_var_load(conv, emb_inst.get('actor', {})):
                            print(f"    Warning: {emb_type} in expression not representable — dropped")
                            ok = False; break
                        conv.emit(OP_GETINVCOUNT, INV_OPERAND_POP)
                        stack.append('__on_stack__')
                    else:
                        print(f"    Warning: unsupported embedded opcode in expression: {emb_type}")
                        ok = False; break
                elif eop['op'] == 'xscale':
                    # Runtime _scale_x on the value just pushed — inserted by
                    # _scale_x_expr_ops for a VAR_CAMERA_POS_X leaf, the one
                    # operand the engine hands the script in SCUMM units.
                    # Materialise it first: everything else in this loop loads
                    # lazily, and OP_XSCALE works on the VM eval stack.
                    if not stack:
                        ok = False; break
                    top = stack.pop()
                    if top not in ('__on_stack__', '__result__'):
                        if not _emit_var_load(conv, top, as_value=True):
                            ok = False; break
                    conv.emit(OP_XSCALE)
                    stack.append('__result__')
                elif eop['op'] in ('add', 'sub', 'mul', 'div'):
                    if len(stack) >= 2:
                        right = stack.pop()
                        left = stack.pop()
                        # Stack-ordering trap for non-commutative ops:
                        # SCUMM64 OP_SUB/OP_DIV compute `slot0 - slot1` (bottom -
                        # top).  When `left` is fresh and `right` is already on
                        # the VM eval stack (from a prior __result__), a naive
                        # `LD left; OP` would push left ON TOP of right, so the
                        # binop runs `right - left`.  r035's LS_202 hit this:
                        # SCUMM `Local[2] = Local[2] - (Local[1]/255 * 8)` has
                        # the (.../255 * 8) result on the VM stack at SUB time,
                        # and `Local[2]` arrives as the fresh left operand —
                        # wrong-order SUB underflowed Local[2] and the loop's
                        # `Local[2] >= 437` test (unsigned compare) never
                        # exited, hanging the EN's IS_SCRIPT_RUNNING poll.
                        # Fix: stash `right` to a scratch global, load `left`,
                        # reload `right` from scratch.  ADD/MUL are commutative
                        # so the original path is fine.
                        op_map = {'add': OP_ADD, 'sub': OP_SUB,
                                  'mul': OP_MUL, 'div': OP_DIV}
                        non_commutative = eop['op'] in ('sub', 'div')
                        right_on_stack = right in ('__on_stack__', '__result__')
                        left_fresh = left not in ('__on_stack__', '__result__')
                        if non_commutative and right_on_stack and left_fresh:
                            conv.emit(OP_STG, CONV_SCRATCH_2)  # stash right
                            if not _emit_var_load(conv, left, as_value=True):
                                ok = False; break
                            conv.emit(OP_LDG, CONV_SCRATCH_2)  # reload right
                        else:
                            if left_fresh:
                                if not _emit_var_load(conv, left, as_value=True):
                                    ok = False; break
                            if not right_on_stack:
                                if not _emit_var_load(conv, right, as_value=True):
                                    ok = False; break
                        conv.emit(op_map[eop['op']])
                        stack.append('__result__')
                    else:
                        ok = False; break
            if ok and stack:
                # A lone embedded query is already on the eval stack: MI2's LS_200
                # `Local[7] = <getActorX(..)>` lost its store and spun forever.
                if stack[-1] not in ('__result__', '__on_stack__'):
                    if not _emit_var_load(conv, stack[-1], as_value=True):
                        continue
                _emit_var_store(conv, result)

        # --- get_actor_x / get_actor_y ---
        # All three actor forms are emitted (literal/ego, global var, local
        # var), matching the EMBEDDED-in-expression path below and the
        # getActorMoving handler further down.
        #
        # HISTORY: the local/global-var forms used to be DROPPED here, on the
        # theory that OP_GETACTX_V's yield re-broke the "room 35 load
        # explosion".  That drop was added in the *WIP* commit that
        # only diagnosed the room-35 crash — and the very next commit
        # found the real cause: B5_EX_SLOT aliased
        # VM_GETDIST_RESULT at $030F, which is exactly where getActorX lands
        # its result.  The band-aid outlived its reason and was never removed,
        # and the claim that "the standalone result is not load-bearing" was
        # wrong for room 35's LS_204: it drops `Var[100] = getActorX(Local[0])`
        # while keeping the `Local[2] = Var[100]` that consumes it, so the
        # archway walk-out slide started from a stale global — the ego
        # teleported to a random x before sliding to the exit.
        elif (itype in ('get_actor_x', 'get_actor_y')
              and _object_xy_literal(dmp_path, inst.get('actor', {}), itype) is not None):
            if _emit_var_store_check(conv, inst.get('result', {})):
                emitted = True
                conv._emit_word_value(_object_xy_literal(dmp_path, inst.get('actor', {}), itype))
                _emit_var_store(conv, inst['result'])
        elif itype in ('get_actor_x', 'get_actor_y'):
            op_lit = OP_GETACTX if itype == 'get_actor_x' else OP_GETACTY
            op_var = OP_GETACTX_V if itype == 'get_actor_x' else OP_GETACTY_V
            actor_id, is_var_global, lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                emitted = True
                if actor_id is not None and not is_var_global:
                    conv.emit(op_lit, actor_id & 0xFF)     # literal actor / ego
                elif actor_id is not None and is_var_global:
                    conv.emit(op_var, actor_id & 0xFF, 0)  # actor via Global[id]
                elif lid is not None:
                    # Local var actor: stage Local[lid] → Global[0], then the
                    # var form (reads Global[0]).  Keep stage+consume adjacent
                    # — Global[0] is shared scratch.
                    emitted = _stage_local_as_global_scratch(
                        conv, lid, CONV_SCRATCH_0)
                    if emitted:
                        conv.emit(op_var, CONV_SCRATCH_0, 0)
                else:
                    print(f"    Warning: {itype} unresolvable actor — dropped")
                    emitted = False
                if emitted:
                    _emit_var_store(conv, result_ref)
                    if itype == 'get_actor_x':
                        # Track that this variable now holds an x-coordinate
                        x_coord_vars.add((result_ref.get('type'), result_ref.get('id')))

        # --- get_actor_costume → OP_GETACTCOSTUME ---
        # ScummVM Actor::_costume.  Was dropped outright (SCUMM64 had no opcode),
        # which left every `if (getActorCostume(a) == N)` gate comparing a
        # STALE VAR_RESULT: room 021's LS_204 read whatever LS_200's wander
        # loop last left in Var[0] (0..3 from its rand), so the gate never saw
        # 6 and giving the banana to the monkey always fell through to "Not
        # until he comes down."  Same three actor forms as get_actor_x.
        elif itype == 'get_actor_costume':
            actor_id, is_var_global, lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                emitted = True
                if actor_id is not None and not is_var_global:
                    conv.emit(OP_GETACTCOSTUME, actor_id & 0xFF)
                elif actor_id is not None and is_var_global:
                    conv.emit(OP_GETACTCOSTUME_V, actor_id & 0xFF, 0)
                elif lid is not None:
                    emitted = _stage_local_as_global_scratch(
                        conv, lid, CONV_SCRATCH_0)
                    if emitted:
                        conv.emit(OP_GETACTCOSTUME_V, CONV_SCRATCH_0, 0)
                else:
                    print(f"    Warning: {itype} unresolvable actor — dropped")
                    emitted = False
                if emitted:
                    _emit_var_store(conv, result_ref)

        # --- get_actor_facing → OP_GETACTFACING ---
        # ScummVM o5_getActorFacing returns newDirToOldDir(Actor::_facing) —
        # an OLD-style direction 0..3 (0=west, 1=east, 2=south, 3=north), not
        # the stored angle.  svc_getactor (game/vm_queries.s, query 7) does
        # that conversion from SCUMM64's own facing codes; the converter just
        # picks the actor form, exactly as get_actor_costume does.
        #
        # Was in the unsupported-ops list, so every site dropped: room 39's
        # LS_207 stores the guide's facing in Var[273] and branches on it, and
        # SC_060/SC_061/SC_120 gate on the ego's via the var form.
        elif itype == 'get_actor_facing':
            actor_id, is_var_global, lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                emitted = True
                if actor_id is not None and not is_var_global:
                    conv.emit(OP_GETACTFACING, actor_id & 0xFF)
                elif actor_id is not None and is_var_global:
                    conv.emit(OP_GETACTFACING_V, actor_id & 0xFF, 0)
                elif lid is not None:
                    emitted = _stage_local_as_global_scratch(
                        conv, lid, CONV_SCRATCH_0)
                    if emitted:
                        conv.emit(OP_GETACTFACING_V, CONV_SCRATCH_0, 0)
                else:
                    print(f"    Warning: {itype} unresolvable actor — dropped")
                    emitted = False
                if emitted:
                    _emit_var_store(conv, result_ref)
            else:
                warn_dropped(dmp_path.name, inst.get('offset'), itype, conv,
                             result_ref)

        # --- get_actor_elevation → OP_GETACTFACING with actor | 0x80 ---
        # ScummVM Actor::_elevation.  No opcode number is left, so it rides on
        # getActorFacing's LITERAL form with bit 7 of the actor byte set
        # (actor ids are < 16); vm/vm_getactor.s turns that into GETACTOR
        # query 8.  Literal actors only — the var form's operand is a global
        # index with no spare bit, and no MI1 site needs it (rooms 29 and 41
        # use actors 12 and 7).
        elif itype == 'get_actor_elevation':
            actor_id, is_var_global, lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if (result_ref and actor_id is not None and not is_var_global
                    and actor_id < 0x80 and _emit_var_store_check(conv, result_ref)):
                conv.emit(OP_GETACTFACING, (actor_id | 0x80) & 0xFF)
                _emit_var_store(conv, result_ref)
            else:
                warn_dropped(dmp_path.name, inst.get('offset'), itype, conv,
                             result_ref)

        # --- getActorMoving → OP_GETACTMOVING (wait-for-result) ---
        # Previously stubbed to constant-0, which made SCUMM's
        # "while actor_moving { break_here }" wait loops exit immediately —
        # e.g. room 85 LS_202 despawned the pirate after one frame of walking.
        elif itype == 'get_actor_moving':
            actor_id, is_var_global, lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                if actor_id is not None and not is_var_global:
                    # Literal actor id (or Var[1]=ego fast path)
                    conv.emit(OP_GETACTMOVING, actor_id)
                    _emit_var_store(conv, result_ref)
                elif actor_id is not None and is_var_global:
                    # Global var actor: use var form reading Global[actor_id]
                    conv.emit(OP_GETACTMOVING_V, actor_id & 0xFF, 0)
                    _emit_var_store(conv, result_ref)
                elif lid is not None:
                    # Local var actor: stage Local[lid] → Global[0], then var form
                    if _stage_local_as_global_scratch(conv, lid, CONV_SCRATCH_0):
                        conv.emit(OP_GETACTMOVING_V, CONV_SCRATCH_0, 0)
                        _emit_var_store(conv, result_ref)

        # --- verb_ops (verb-table definitions + dialogue choices) ---
        elif itype == 'verb_ops':
            ops_list = inst.get('ops', [])
            # --- Multi-page dialogue scroll arrows (insult swordfight) ---
            # MI1 convention: verb 109 = page-up arrow, verb 110 = page-down.
            # SC_72 turns these On/Off in the verb table to show/hide the scroll
            # arrows for the learned-insult pool (which can hold 16, far more
            # than the 6-slot dialogue page). SCUMM64's dialogue UI can't click
            # verb-table verbs, so the page arrows were dead and the player was
            # stuck on page 1.  Register them with the engine's page-nav channel
            # instead: emit OP_DIALOGUE_ADD with a sentinel msg_id (choice_id =
            # the verb to post on click, or 0 to disable the arrow).  The engine
            # (game.c CMD=2 handler) stores the verb id and, on arrow click,
            # posts it to the click channel so SC_77 advances its page index and
            # SC_72 repopulates.  The 109/110 ids are game data and live only
            # here — the engine never names them.  See src/game/dialogue.h.
            # ONLY the On (register) form emits the sentinel.  The Off form
            # used to emit OP_DIALOGUE_ADD(0, sentinel) too, but that injected
            # two YIELDING opcodes into SC_14's shared click-resolution path
            # (verbOps 109/110 Off sits mid-flow in the generic dialogue
            # handler).  The nested dispatch (vm_run_slot_until_idle) runs the
            # callee only to its FIRST yield, so the extra yields handed
            # control back to the conversation script with SC_14's click work
            # half-done — a timing race that collapsed the next dialogue round
            # (dlg_mode up, zero choices) in every normal conversation (bar
            # pirates regression).  Off is redundant anyway:
            # game.c resets both page-verb registrations on DLG_BEGIN, and the
            # insult fight re-registers per repopulate.  Off now falls through
            # to the plain verb-table emission (the pre-2026-06-08 behavior).
            _pg_verb = _var_literal(inst.get('verb', {}))
            if _pg_verb in (DLG_PAGE_UP_VERB, DLG_PAGE_DOWN_VERB) and len(ops_list) == 1 and \
               ops_list[0].get('on'):
                _pg_sentinel = 0xFA if _pg_verb == DLG_PAGE_UP_VERB else 0xFB  # UP / DOWN
                conv.emit(OP_DIALOGUE_ADD, _pg_verb & 0xFF, _pg_sentinel)
                continue
            # Decide between the legacy dialogue-choice path (emits
            # OP_VERB_SETNAME for a choice label, no verb_table mutation)
            # and the new OP_VERB_OPS path that drives the SC_022 verb_table.
            #
            #   SC_022 verb defs ALWAYS include a `new` sub-op  → new path.
            #   SC_014 dialogue choices include only `name`     → legacy.
            #   SC_018 cursor-hover sets `color` on Var[182]    → new path
            #     (no `name`, no `new`; mutates an existing slot).
            #
            # Gate: legacy only when `name` is present, `new` is not, AND the
            # verb id is a *variable* (a runtime-computed conversation choice).
            #
            # The variable-verb requirement is the fix for
            # the governor's-mansion-foyer (room 53) crash: SC_012 sets the
            # sentence-line verb 100's name (to blanks) + colour with a LITERAL
            # verb id and no `new`, and SC_009 does the same for the inventory
            # verbs 101-106.  The old `has_name and not has_new` gate
            # misclassified these verb_table writes as dialogue choices and
            # emitted a spurious OP_DIALOGUE_BEGIN + OP_VERB_SETNAME.  Then ANY
            # verb interaction in the foyer (e.g. Open on the door) ran SC_012,
            # wrongly entered dialogue mode, and the dialogue machinery
            # corrupted VM slot state (SCRIPT_BASE→$0000) → wild jump into
            # bitmap RAM.  Real conversation choices (325 across the corpus)
            # always carry a VARIABLE verb id — the choice slot is indexed by a
            # loop variable — whereas verb_table writes use literal verb ids
            # that map to a real slot via vm_verb_slot_index.  Routing literal
            # verbs to the verb_table path (below) sets the name/colour
            # correctly and never opens a dialogue.
            # --- Input-menu room (_room_input_menu): the dialogue choices are
            # verbs the ROOM switches on and off, with no script waiting on a
            # click.  The engine's menu is what draws verbs 120..128, so a
            # literal choice verb's Text+On becomes a menu ADD (template text
            # and all) and its Off a menu REMOVE: OP_DIALOGUE_ADD with the
            # DLG_MSG_REMOVE sentinel $F9 (game/dlg_cmd.s).  MI2 room 32's
            # verb 122, "Hmmm. `<book>.` I'll have to remember that.", is
            # switched on per picked card (LS_205) and off again (LS_200).
            _im_verb = _var_literal(inst.get('verb', {}))
            if (DLG_CHOICE_VERB_BASE != _NO_DLG and _im_verb is not None
                    and DLG_CHOICE_VERB_BASE <= _im_verb <= DLG_CHOICE_VERB_BASE + 8
                    and _room_input_menu(dmp_path)):
                _im_name = next((v['name'] for v in ops_list
                                 if v.get('name')), None)
                _im_on = any(v.get('on') for v in ops_list)
                _im_off = any(v.get('off') for v in ops_list)
                if _im_off and not _im_on:
                    conv.emit(OP_DIALOGUE_ADD, _im_verb & 0xFF, DLG_MSG_REMOVE)
                    continue
                if _im_on and _im_name:
                    tpl = _message_template(_im_name, _parse_text, _var_global_id,
                                            f"menu verb at SCUMM offset 0x{off:04X}")
                    if tpl is not None:
                        _emit_template(conv, tpl)
                        conv._emit_word_value(_im_verb)
                        conv.emit(OP_DIALOGUE_ADD_DYN)
                    else:
                        msg_id = conv.add_message(_parse_text(_im_name))
                        _emit_msghi(conv, msg_id)
                        conv.emit(OP_VERB_SETNAME, _im_verb & 0xFF, msg_id & 0xFF)
                    continue
            has_name = any('name' in vop and vop['name'] for vop in ops_list)
            has_new = any(vop.get('new') for vop in ops_list)
            _verb_ref = inst.get('verb', {})
            verb_is_literal = (isinstance(_verb_ref, dict)
                               and _verb_ref.get('type') == 'literal')
            use_legacy_dialogue = has_name and not has_new and not verb_is_literal

            if use_legacy_dialogue:
                # --- Legacy dialogue-choice path (unchanged) ---
                vop_name = None
                for vop in ops_list:
                    if 'name' in vop and vop['name']:
                        vop_name = vop['name']
                        break
                if vop_name:
                    runtime_choice = (dialogue_choice_id <= 0
                                      and getattr(conv, '_dlg_runtime_choice', False)
                                      and _var_global_id(inst.get('verb', {})) == DLG_COMMIT_VAR)
                    if not dialogue_active:
                        # A choice numbered at run time is a choice BUILDER
                        # called inside an open dialogue (MI2 room 56: LS_201
                        # runs SC_32 -> BEGIN, then LS_202 adds the round's
                        # choices and ends).  An auto BEGIN at its first text
                        # site (a branch taken only for one random line)
                        # wiped the choices added before it and made LS_202
                        # the owner, so the menu closed when it ended and
                        # LS_201 waited for a click forever.
                        if not runtime_choice:
                            conv.emit(OP_DIALOGUE_BEGIN)
                        dialogue_active = True
                        dlg_menu_open = True
                        dialogue_click_wait_injected = False
                        dialogue_choice_id = 0
                        suppress_yield_after_dlg_wait = False
                        print(f"    Auto-detected dialogue from verb_ops at SCUMM offset 0x{off:04X}")
                    if runtime_choice:
                        # The choice verb was computed at run time into the
                        # commit var: its id is that var, not a guess.  The
                        # auto id below numbered every text site (MI2 room
                        # 56's Elaine choices came out 135/158/150), and
                        # SC_14 only posts 120..128, so a pick hid the cursor
                        # and LS_201 waited for Var[175] forever.
                        # Text -> STRING_LOAD_BUF, id from the var, ADD_DYN.
                        tpl = _message_template(vop_name, _parse_text, _var_global_id,
                                                f"dialogue choice at SCUMM offset 0x{off:04X}")
                        if tpl is None:
                            tpl = _parse_text(vop_name).encode('latin-1', errors='replace')
                            if any(MSG_TPL_GETVERB <= ch <= MSG_TPL_GETSTRING for ch in tpl):
                                raise ValueError(f"dialogue choice at SCUMM offset "
                                                 f"0x{off:04X}: a literal byte reads as "
                                                 f"a template escape")
                        if len(tpl) > 63:
                            raise ValueError(f"dialogue choice at SCUMM offset 0x{off:04X}: "
                                             f"{len(tpl)} B, over the 63-byte DLG_DYN_TEXT slot")
                        _emit_template(conv, tpl)
                        _emit_var_load(conv, inst.get('verb', {}))
                        conv.emit(OP_DIALOGUE_ADD_DYN)
                        print(f"    dialogue choice at SCUMM offset 0x{off:04X}: "
                              f"id from the commit var at run time")
                        continue
                    if dialogue_choice_id <= 0:
                        dialogue_choice_id = getattr(conv, '_auto_choice_id', 0) + 1
                        conv._auto_choice_id = dialogue_choice_id
                    scumm_verb_id = 119 + dialogue_choice_id
                    tpl = _message_template(vop_name, _parse_text, _var_global_id,
                                            f"dialogue choice at SCUMM offset 0x{off:04X}")
                    if tpl is not None:
                        # A choice whose text names something at run time
                        # ("I have this " + getName(Var[300]) + ".", MI2's
                        # voodoo lady): the template rides in OP_LOADSTR_LIT,
                        # Bank 17 expands it into STRING_LOAD_BUF, and
                        # OP_DIALOGUE_ADD_DYN makes it a choice, whose echo
                        # reads the same DLG_DYN_TEXT.  The choice id is the
                        # one VERB_SETNAME would carry (both land in
                        # VM_DIALOGUE_CHOICE_ID).
                        _emit_template(conv, tpl)
                        conv._emit_word_value(scumm_verb_id)
                        conv.emit(OP_DIALOGUE_ADD_DYN)
                    else:
                        text = _parse_text(vop_name)
                        msg_id = conv.add_message(text)
                        _emit_msghi(conv, msg_id)
                        conv.emit(OP_VERB_SETNAME, scumm_verb_id & 0xFF, msg_id & 0xFF)
                    dialogue_choice_id = 0
            else:
                # --- SC_001 native boot Phase 3: SC_022-style verb_ops ---
                # Emit one OP_VERB_OPS (0x7A) per sub-op, each preceded by
                # a push of the verb_id (literal or variable).  Verb-table
                # storage lives at $1460+; the VM dispatcher maps verb_id
                # → slot via vm_verb_slot_index.
                verb_ref = inst.get('verb', {})
                # Off-only fast path: preserve 1-byte OP_VERB_OFF emission to
                # avoid shifting jump offsets in dialogue scripts that disable
                # a single verb between dialogue rounds.
                _off_lit = _var_literal(verb_ref)
                if (len(ops_list) == 1 and ops_list[0].get('off')
                        and not _game_config.has_image_verbs()
                        and not (_off_lit is not None and _game_config.has_verb_slot(
                            SCUMM_TO_MI64_VERB.get(_off_lit, _off_lit)))):
                    # (Image-verb games skip this: OP_VERB_OFF only posts the
                    # MI1 dialogue verb mailbox and never reaches the verb
                    # table, so an image verb would stay drawn — Loom's
                    # SC_19 hides the distaff with lone Off()s.  So does a
                    # literal verb that HAS a slot: MI1 SC_009 hides the
                    # inventory arrows 107/108 this way, and room 42's
                    # game-over gag hides six grid verbs.)
                    if not _emit_var_load(conv, verb_ref):
                        verb_val = _var_literal(verb_ref)
                        if verb_val is not None:
                            conv._emit_word_value(verb_val)
                    conv.emit(OP_VERB_OFF)
                    continue
                verb_lit = _var_literal(verb_ref)
                # MI1's "Talk to" is SCUMM verb 13 but SCUMM64 verb 12 — the
                # rest of the engine (UI, verb-dispatch tables, sentence
                # rendering) is built around the MI64 numbering, so map
                # at emit time to keep the verb_table indexed consistently.
                if verb_lit is not None and verb_lit in SCUMM_TO_MI64_VERB:
                    verb_lit = SCUMM_TO_MI64_VERB[verb_lit]

                def _emit_verb_id_push():
                    """Push the verb_id (literal or var) onto the eval stack."""
                    if verb_lit is not None:
                        conv._emit_word_value(verb_lit)
                        return True
                    return _emit_var_load(conv, verb_ref)

                def _verb_label_template(name, verb):
                    """A kept verb label's text: literal pieces, plus
                    VERB_LABEL_GETVERB/GETNAME escapes followed by the SCUMM64
                    global index for each getVerb(Var[n]) / getName(Var[n])
                    (ui_sentence.s expands them at draw time).  The label
                    store holds 15 bytes.  '@' is SCUMM's padding (a label
                    reserves room for a longer rename: Zak's SC_007 New()s
                    verb 31 as 16 '@'); ScummVM's charset renderers skip it
                    (charset.cpp), so it is dropped here."""
                    name = name.replace('@', '')
                    out = ''
                    for piece in re.split(
                            r'(\{get(?:Name|Verb)Var\([^)]*\)\})', name):
                        m = re.fullmatch(
                            r'\{get(Name|Verb)Var\(global:(\d+)\)\}', piece)
                        if m:
                            gid = _var_global_id({'type': 'global',
                                                  'id': int(m.group(2))})
                            if gid is None or not 0 < gid <= 255:
                                raise ValueError(
                                    f"verb {verb} label {piece}: the var must "
                                    "map to 1..255")
                            out += chr(VERB_LABEL_GETNAME if m.group(1) == 'Name'
                                       else VERB_LABEL_GETVERB) + chr(gid)
                        elif piece.startswith('{getNameVar') or \
                                piece.startswith('{getVerbVar'):
                            raise ValueError(f"verb {verb} label {piece}: only "
                                             "global vars are supported")
                        elif piece.strip():
                            body = piece.rstrip()
                            out += _parse_text(body) + piece[len(body):]
                        else:
                            out += piece
                    if not out:
                        out = ' '
                    if len(out) > 15:
                        raise ValueError(f"verb {verb} label {out!r}: over the "
                                         "15-byte label store")
                    return out

                def _verb_color(ref):
                    """A literal verb colour, EGA -> C64 for text verbs: SCUMM64
                    draws their labels with the colour as-is (talk colours
                    are mapped the same way, vm_rom.c).  Image-verb games
                    (Loom) keep the EGA index — ui_verbimg.s maps at draw."""
                    c = _var_literal(ref)
                    if c is None or (_game_config.has_image_verbs()
                                     and not _game_config.mixed_verbs()):
                        return c
                    return EGA_TO_C64[c & 0x0F]

                def _stage_verb_operand(ref, scratch):
                    """Store a literal/variable operand into Var[scratch] (stack-
                    neutral), for the var-form sub-ops.  Emit it BEFORE the verb
                    id push: OP_VERB_OPS pops the verb id."""
                    lit = _var_literal(ref)
                    if lit is not None:
                        conv._emit_word_value(lit)
                    elif not _emit_var_load(conv, ref):
                        return False
                    conv.emit(OP_STG, scratch)
                    return True

                # SCUMM64 keeps one label per verb, so a saved verb's text does not come
                # back with restoreVerbs.  MI2's LS_214 deletes the rowing "Row to"
                # and restores the saved verb 11: patches.json verb_delete_text.
                _vdt = _game_config.int_keyed('verb_delete_text').get(verb_lit)
                if _vdt and any(v.get('delete') for v in ops_list):
                    ops_list = list(ops_list) + [{'sub': 2, 'name': _vdt}]
                for vop in ops_list:
                    raw_sub = vop.get('sub', 0)
                    sb = raw_sub & 0x1F
                    # ---- 1-byte sub-ops (no payload) ----
                    if vop.get('new'):
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_NEW)
                    elif vop.get('on'):
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_ON)
                    elif vop.get('off'):
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_OFF_SUB)
                    elif vop.get('center'):
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_CENTER)
                    # ---- 1-byte payload sub-ops ----
                    elif 'name' in vop and vop['name'] is not None and \
                            re.fullmatch(r'\{getNameVar\(global:(\d+)\)\}', vop['name']):
                        # Text(getName(Var[n])): the label is the name of the
                        # object in Var[n], resolved at draw time as ScummVM's
                        # drawVerb does (MI1 SC_009 / SC_022: the inventory
                        # verbs 101..106).
                        gid = _var_global_id({'type': 'global', 'id': int(
                            re.fullmatch(r'\{getNameVar\(global:(\d+)\)\}',
                                         vop['name']).group(1))})
                        if gid is None or gid > 255:
                            raise ValueError(f"verb label getName(Var[{gid}]): "
                                             "the var must map below 256")
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_TEXT_NAMEVAR, gid)
                    elif 'name' in vop and vop['name'] is not None:
                        label_idx = (_game_config.verb_label_index(verb_lit)
                                     if verb_lit is not None else None)
                        if label_idx is not None:
                            # A kept label (game.json verb_slots.labels): the text
                            # inline, which Bank 17 copies into the label store
                            # within the opcode — instant, as ScummVM's VerbOps
                            # Name is.  (It went through setObjectName's
                            # one-frame mailbox; SC_012 then parked inside the
                            # nested cutscene-start chain SC_018 runs, and the
                            # room-35 arrival cutscene never ended.)
                            # getVerb/getName parts become template escapes the
                            # renderer expands at draw time, as ScummVM's
                            # drawVerb does (step 5: SC_012's sentence verb
                            # 100).  A-Z are shifted to the PETSCII-indexed
                            # font here (dlg_petscii.s does it at run time for
                            # dialogue); an escape's operand is a var index.
                            text = _verb_label_template(vop['name'], verb_lit)
                            data, esc = [], False
                            for ch in text.encode('latin-1'):
                                if esc:
                                    esc = False
                                elif ch in (VERB_LABEL_GETVERB, VERB_LABEL_GETNAME):
                                    esc = True
                                elif 0x41 <= ch <= 0x5A:
                                    ch |= 0x80
                                data.append(ch)
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_TEXT_INLINE,
                                          label_idx, len(data), *data)
                        else:
                            # Text: store msg_id pointing at the verb label.
                            # getVerb/getName parts are dropped, as the reader
                            # always did before it exposed them for verb names.
                            text = _parse_text(re.sub(
                                r'\{get(?:Name|Verb)Var\([^)]*\)\}', '',
                                vop['name']))
                            msg_id = conv.add_message(text)
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_TEXT, msg_id & 0xFF)
                    elif 'color' in vop:
                        c = _verb_color(vop['color'])
                        if c is not None and _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_COLOR, c & 0xFF)
                    elif 'hicolor' in vop:
                        c = _verb_color(vop['hicolor'])
                        if c is not None and _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_HICOLOR, c & 0xFF)
                    elif 'dimcolor' in vop:
                        c = _verb_color(vop['dimcolor'])
                        if c is not None and _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_DIMCOLOR, c & 0xFF)
                    elif 'key' in vop:
                        k = _var_literal(vop['key'])
                        if k is not None and _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_KEY, k & 0xFF)
                    # ---- 2-byte payload (SetXY) ----
                    elif 'x' in vop and 'y' in vop:
                        x_ref = vop['x']
                        y_ref = vop['y']
                        x_lit = _var_literal(x_ref)
                        y_lit = _var_literal(y_ref)
                        if x_lit is not None and y_lit is not None:
                            # VERB_TABLE_X is a byte of SCUMM x.  A text-verb
                            # grid's last column sits at x 256 (Zak SC_036,
                            # Indy3 SC_096): & 0xFF wrapped it onto column 1.
                            # Saturate to 255: cell 31 instead of 32, one cell
                            # left of the original, and the labels still fit.
                            if x_lit > 255:
                                print(f"    note: verb SetXY x {x_lit} saturated "
                                      f"to 255 (one-byte verb table)")
                                x_lit = 255
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_SETXY,
                                          x_lit & 0xFF, y_lit & 0xFF)
                        else:
                            # Var-form: SetXY reads two globals at VM time.
                            # Used by inventory verbs 101-106 with Var[119+N].
                            x_gid = _var_global_id(x_ref)
                            y_gid = _var_global_id(y_ref)
                            if (x_gid is not None and x_gid <= 255 and
                                y_gid is not None and y_gid <= 255):
                                if _emit_verb_id_push():
                                    conv.emit(OP_VERB_OPS, VERB_SETXY_VAR,
                                              x_gid & 0xFF, y_gid & 0xFF)
                            elif _stage_verb_operand(x_ref, CONV_SCRATCH_1) and \
                                    _stage_verb_operand(y_ref, CONV_SCRATCH_2):
                                # Local / mixed operands (Loom SC_18, SC_31,
                                # LS_211: SetXY(lit, Local[4])): stage both
                                # through the conversion scratch globals and
                                # use the var form (plan M5.1).
                                if _emit_verb_id_push():
                                    conv.emit(OP_VERB_OPS, VERB_SETXY_VAR,
                                              CONV_SCRATCH_1, CONV_SCRATCH_2)
                            else:
                                print(f"    Warning: verb_ops drop SetXY: "
                                      f"unresolvable x/y refs ({x_ref}, {y_ref})")
                    elif 'image' in vop:
                        # SO_VERB_IMAGE (plan M5.1): literal object, or the
                        # object in a variable (Loom SC_8 Image(Var[104]),
                        # SC_31 Image(Local[5]) - staged through a scratch
                        # global).  The engine binds it only when the object
                        # belongs to the current room, like ScummVM's
                        # setVerbObject; MI1 has no image verbs.
                        img_ref = vop['image']
                        img_lit = _var_literal(img_ref)
                        img_gid = _var_global_id(img_ref)
                        if img_lit is not None:
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_IMAGE,
                                          img_lit & 0xFF, (img_lit >> 8) & 0xFF)
                        elif img_gid is not None and img_gid <= 255:
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_IMAGE_VAR,
                                          img_gid & 0xFF, 0)
                        elif _stage_verb_operand(img_ref, CONV_SCRATCH_1):
                            if _emit_verb_id_push():
                                conv.emit(OP_VERB_OPS, VERB_IMAGE_VAR,
                                          CONV_SCRATCH_1, 0)
                        else:
                            print(f"    Warning: verb_ops drop Image: "
                                  f"unresolvable object ref {img_ref}")
                    elif 'set_to_obj' in vop:
                        # SCUMM verb_ops sub-op 0x14.  scumm_disasm.py labels
                        # this "set_to_obj" but ScummVM (engines/scumm/
                        # script_v5.cpp o5_verbOps) treats 0x14 as setToString
                        # — the operand is a String[N] slot whose contents
                        # were loaded by an earlier OP_LOADSTR_LIT.  Used by
                        # the insult sword-fight populators (SC_72, SC_87).
                        # Emit OP_DIALOGUE_ADD_DYN so the engine routes
                        # STRING_LOAD_BUF text into a dynamic dialog choice.
                        if _emit_verb_id_push():
                            conv.emit(OP_DIALOGUE_ADD_DYN)
                    elif vop.get('dim'):
                        # Dim (ScummVM SO_VERB_DIM, curmode 2): shown in the
                        # dim colour and not clickable.  Indy3's SC_096 /
                        # SC_113 dim Talk and Travel until Var[50]/[51] allow
                        # them; MI1 and Loom never use it.
                        if _emit_verb_id_push():
                            conv.emit(OP_VERB_OPS, VERB_ON
                                      if _game_config.mixed_verbs() else VERB_DIM)
                    elif sb in (0x01, 0x08, 0x16):
                        # Image/Delete/BkColor: not used by MI1 corpus
                        # for verbs we render.  Silently skip.
                        pass
                    else:
                        # Unknown / unsupported sub-op — drop with diagnostic.
                        print(f"    Warning: verb_ops drop sub=0x{raw_sub:02X} "
                              f"at SCUMM offset 0x{off:04X}")

        # --- getScriptRunning → OP_IS_SCRIPT_RUNNING / OP_IS_SCRIPT_RUNNING_V ---
        elif itype == 'get_script_running':
            script_ref = inst.get('script', {})
            result_ref = inst.get('result', {})
            if not (result_ref and _emit_var_store_check(conv, result_ref)):
                continue
            script_id = _var_literal(script_ref)
            if script_id is not None:
                conv.emit(OP_IS_SCRIPT_RUNNING, script_id & 0xFF)
                _emit_var_store(conv, result_ref)
            else:
                # Var-form: push script_num, pop via OP_IS_SCRIPT_RUNNING_V.
                # SCUMM SC_70 uses `Global[0] = isScriptRunning(Local[1])` to
                # poll the dialogue child; skipping it (old behaviour) leaves
                # Global[0] stale and the poll loop hangs forever.
                if not _emit_var_load_check(conv, script_ref):
                    continue
                if not _emit_var_load(conv, script_ref):
                    continue
                conv.emit(OP_IS_SCRIPT_RUNNING_V)
                _emit_var_store(conv, result_ref)

        # --- chainScript → OP_CHAIN_LOCAL / OP_CHAIN_GLOBAL / OP_DO_SENTENCE ---
        elif itype == 'chain_script':
            script_ref = inst.get('script', {})
            script_id = _var_literal(script_ref)
            if script_id is not None:
                _gs = global_script_set or set()
                _kls = getattr(conv, 'known_local_scripts', set())
                if script_id == 4:
                    # chainScript(4, [args]) = chain to SC_004 (the SCUMM input
                    # handler). Verb-script LS scripts (LS_200, LS_202, etc.)
                    # use this to delegate sentence-building back to SC_004
                    # after their own pre-checks. Locals (the input args) are
                    # preserved by OP_CHAIN_GLOBAL via vm_chain_save_locals/
                    # restore_locals.
                    #
                    # Pre-fix this was emitted as OP_DO_SENTENCE — fine when
                    # the engine bypassed Var[32] redirects (LS_200/202 never
                    # ran), but breaks the SCUMM-faithful verb-script flow
                    # because SC_004 never gets called to build the sentence.
                    _emit_chain4_with_arg_restore(conv)
                elif script_id in script_offsets:
                    # Args → Global[20..] for the target's prologue (see
                    # _stage_chain_local_args; no-op for zero-arg sites).
                    _stage_chain_local_args(conv, script_id,
                                            inst.get('args', []), _remap)
                    conv.emit(OP_CHAIN_LOCAL)
                    conv.emit_word(script_offsets[script_id])
                elif script_id in _gs:
                    # chainScript(N, [args]) to a GLOBAL script. SCUMM passes
                    # the args as the target's Local[0..]. SCUMM64's CHAIN_GLOBAL
                    # copies the caller's locals into the new slot
                    # (vm_chain_save/restore_locals) and the target's prologue
                    # reloads Local[0..K-1] from Global[20..]. Deliver each arg
                    # through BOTH paths so it lands in the target's Local[i]
                    # regardless of the (possibly short, IR-undersized) prologue:
                    #   - Global[20+i]   → picked up by the prologue (LDG;STL)
                    #   - caller Local[i] → carried by the inheritance copy for
                    #     any index the prologue doesn't cover.
                    # These args were previously DROPPED (bare CHAIN_GLOBAL), so
                    # the target read stale inherited locals — e.g. SC_066
                    # chainScript(67,[mug,414]) lost the canonical 414/415 and
                    # SC_067 saw the raw jail-object id, freeing the rat for
                    # every jail object except the cell (whose raw id == 414).
                    for ai, arg_inst in enumerate(inst.get('args', [])):
                        _ag = arg_stage_global(script_id, ai)
                        if _ag is None:
                            break
                        arg_val = _var_literal(arg_inst)
                        if arg_val is not None:
                            conv._emit_word_value(_arg_remap(script_id, ai, arg_val))
                        elif not _emit_var_load(conv, arg_inst):
                            continue
                        conv.emit(OP_STG, _ag)   # for the target prologue
                        conv.emit(OP_LDG, _ag)
                        conv.emit(OP_STL, ai)        # for the inheritance copy
                    # Zero-fill the args this site does not pass, up to the
                    # target's prologue size, as the start_script path does:
                    # ScummVM's runScript zeroes the locals before copying the
                    # args.  Without it the prologue read a stale Global[2x] —
                    # SC_004's chainScript(9, []) after an inventory-arrow
                    # click handed SC_009 Local[0] = 1 (the click's AREA), its
                    # "scroll to the new item" flag, so the window jumped back
                    # to the end on every scroll.
                    for ai in range(arg_stage_count(script_id,
                                                    len(inst.get('args', []))),
                                    conv.local_prologue_counts.get(script_id, 1)):
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, arg_stage_global(script_id, ai))
                    conv.emit(OP_CHAIN_GLOBAL)
                    conv.emit(script_id)
                elif script_id in _kls:
                    # Forward ref — same arg staging as the resolved branch.
                    _stage_chain_local_args(conv, script_id,
                                            inst.get('args', []), _remap)
                    conv.emit(OP_CHAIN_LOCAL)
                    conv.startscript_fixups.append((len(conv.bytecode), script_id))
                    conv.emit_word(0)
                    print(f"    Forward ref: chainScript({script_id}) — will patch later")
                elif script_id >= 200:
                    # global→local chainScript: a GLOBAL script chaining to a
                    # ROOM-LOCAL script (200..255), whose offset isn't known at
                    # global-conversion time (it lives in the room bundle).
                    # Same drop bug as startScript(200+) — see that handler.
                    # SCUMM chainScript == stop-caller-then-start-target, so emit
                    # the args + literal id through OP_START_SCRIPT_V (which
                    # resolves N>=200 against the CURRENT room's LS table) and
                    # then OP_STOP to halt the caller — matching chain's
                    # terminal semantics. Args go via Global[20..N-1] as usual.
                    args_list = inst.get('args', [])
                    if args_list:
                        for ai, arg_inst in enumerate(args_list):
                            if ai >= 5:
                                break
                            arg_val = _var_literal(arg_inst)
                            if arg_val is not None:
                                conv._emit_word_value(_remap_nonpool(arg_val))
                                conv.emit(OP_STG, ARG_BASE + ai)
                            elif not _emit_var_load(conv, arg_inst):
                                continue
                            else:
                                conv.emit(OP_STG, ARG_BASE + ai)
                    else:
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, ARG_BASE)
                    conv._emit_word_value(script_id)   # push literal script_num
                    conv.emit(OP_START_SCRIPT_V)
                    conv.emit(OP_STOP)
                    print(f"    global→local chainScript({script_id}) → OP_START_SCRIPT_V + STOP (room LS table)")
                else:
                    print(f"    Binary script: chainScript({script_id}) offset unknown, skipping")

        # --- doSentence → OP_DO_SENTENCE / OP_DO_SENTENCE_ARGS ---
        elif itype == 'do_sentence':
            verb_ref = inst.get('verb', {})
            verb_val = _var_literal(verb_ref)
            obj_a_val = _var_literal(inst.get('obj_a', {}))
            obj_b_val = _var_literal(inst.get('obj_b', {}))
            if verb_val == 0xFE:
                emit_sentence_stop(conv)    # see opcodes.py
            elif verb_val == 0xFF:
                pass  # doSentence($FF): left a no-op, as before
            elif verb_val is not None and obj_a_val is not None and obj_b_val is not None:
                # doSentence(verb, objA, objB) with explicit literal args.
                # Bare OP_DO_SENTENCE re-dispatches the CURRENT sentence vars
                # AND stops the calling slot — it loses the explicit operands
                # and breaks the `doSentence(...); waitForSentence; ...` idiom
                # (room-48 cable crossing LS_207 walks ego onto the cable mount
                # this way). OP_DO_SENTENCE_ARGS sets Var[107/108/109] + the
                # pending-sentence flag and CONTINUES (does not stop), mirroring
                # ScummVM's doSentence() which queues and returns.
                oa = _remap(obj_a_val) & 0xFFFF
                ob = (_remap(obj_b_val) & 0xFFFF) if obj_b_val else 0
                conv.emit(OP_DO_SENTENCE_ARGS, verb_val & 0xFF,
                          oa & 0xFF, (oa >> 8) & 0xFF,
                          ob & 0xFF, (ob >> 8) & 0xFF)
            elif emit_sentence_push(conv, verb_ref, inst.get('obj_a', {}),
                                    inst.get('obj_b', {}), _remap):
                pass
            elif _game_config.sentence_var('verb') is None:
                # Bare OP_DO_SENTENCE re-dispatches the game's live sentence
                # globals (game.json "sentence_vars"); this game has none.
                print(f"    WARNING: DROPPED do_sentence(var) at {dmp_path.name} "
                      f"offset {inst.get('offset')}: game.json sentence_vars "
                      "declares no live verb/obj1/obj2 globals")
            else:
                # Bare OP_DO_SENTENCE dispatches the live sentence globals, so
                # variable operands must land there first, as in oc.py.  MI2's
                # SC_33 map click, doSentence(11,Local[2],0), lost its location:
                # the ego walked and no room loaded.  v3/v4 keep the old bytes.
                if _game_config.scumm_version() >= 5:
                    for _sref, _sname, _sload in (
                            (inst.get('verb', {}), 'verb', False),
                            (inst.get('obj_a', {}), 'obj1', True),
                            (inst.get('obj_b', {}), 'obj2', True)):
                        _sg = _game_config.sentence_var(_sname)
                        if _var_global_id(_sref) == _sg:
                            continue
                        if _emit_obj_load(conv, _sref, _remap) if _sload else _emit_var_load(conv, _sref):
                            conv.emit(OP_STG, _sg)
                conv.emit(OP_DO_SENTENCE)


        # --- saveVerbs / restoreVerbs / deleteVerbs -> OP_SAVE_VERBS ---
        elif itype == 'save_restore_verbs':
            # ScummVM o5_saveRestoreVerbs: save (sub 1) tags every verb a..b
            # that is not already saved with save id c and hides it; restore
            # (sub 2) un-tags the ones tagged c; delete (sub 3) kills them.
            # SCUMM64 keeps the save id in the slot's hi-colour byte, high
            # nibble (VERB_TABLE_HICOLOR; text-verb games), and the
            # personality treats a tagged verb as hidden.  Indy3's SC_021 /
            # SC_022 / SC_023 hide and restore the interface around every
            # cutscene with it.  Gated per game (game.json
            # verb_slots.save_restore): MI1's nine sites stay dropped
            # until its replays gate them.
            _sv_sub = inst.get('sub'); _sv_a = _var_literal(inst.get('a', {}))
            _sv_b = _var_literal(inst.get('b', {})); _sv_c = _var_literal(inst.get('c', {}))
            if not _game_config.verb_save_restore():
                print(f"    WARNING: DROPPED save_restore_verbs at {dmp_path.name} offset "
                      f"{inst.get('offset')}: patches.json verb_save_restore disabled")
            elif _sv_sub not in (1, 2, 3) or None in (_sv_a, _sv_b, _sv_c) \
                    or not (0 < _sv_c <= 15):
                print(f"    WARNING: DROPPED save_restore_verbs at {dmp_path.name} offset "
                      f"{inst.get('offset')}: needs literal a/b/c with save id 1..15 "
                      f"(sub {_sv_sub}, {_sv_a}, {_sv_b}, {_sv_c})")
            else:
                conv.emit(OP_SAVE_VERBS, _sv_sub, _sv_a & 0xFF, _sv_b & 0xFF, _sv_c & 0xFF)

        # --- getVerbEntrypoint → OP_GET_VERB_ENTRY ---
        elif itype == 'get_verb_entrypoint':
            obj_ref = inst.get('obj', {})
            verb_ref = inst.get('verb', {})
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                if _emit_obj_load(conv, obj_ref, _remap) and _emit_var_load(conv, verb_ref):
                    conv.emit(OP_GET_VERB_ENTRY)
                    _emit_var_store(conv, result_ref)

        # --- getActorWidth: a constant in a game with no actorOps Width ---
        elif (itype == 'get_actor_width'
              and _game_config.dialect_flag('actor_width_default')):
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                conv._emit_word_value(ACTOR_WIDTH_DEFAULT)
                _emit_var_store(conv, result_ref)

        # --- getActorRoom → OP_GETACTROOM ---
        elif itype == 'get_actor_room':
            actor_id, is_var, _lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            _gar_room = _room_of_dmp(dmp_path)
            _gar_pop = (dmp_path.stem in _GETACTROOM_POP
                        or (_gar_room is not None and
                            f"LF_{_gar_room:03d}/{dmp_path.stem}" in _GETACTROOM_POP))
            if (_gar_pop and result_ref and _var_literal(inst.get('actor', {})) is None
                    and not is_fixed_ego(inst.get('actor', {}))):
                # patches.json get_actor_room_pop: a Local / non-ego global actor
                if (_emit_var_store_check(conv, result_ref)
                        and emit_popped_actor(conv, inst.get('actor', {}),
                                              OP_GETACTROOM, opt_in=True)):
                    _emit_var_store(conv, result_ref)
            elif actor_id is not None and result_ref:
                if _emit_var_store_check(conv, result_ref):
                    if not emit_popped_actor(conv, inst.get('actor', {}),
                                             OP_GETACTROOM):
                        conv.emit(OP_GETACTROOM, actor_id)
                    _emit_var_store(conv, result_ref)

        # --- getActorWalkBox → OP_GETACTWALKBOX ---
        elif itype == 'get_actor_walkbox':
            actor_id, is_var, _lid = _resolve_actor(inst.get('actor', {}))
            result_ref = inst.get('result', {})
            if actor_id is not None and result_ref:
                if _emit_var_store_check(conv, result_ref):
                    if not emit_popped_actor(conv, inst.get('actor', {}),
                                             OP_GETACTWALKBOX):
                        conv.emit(OP_GETACTWALKBOX, actor_id)
                    _emit_var_store(conv, result_ref)

        # --- getDist → OP_GETDIST (stack-based: push both args, then opcode) ---
        elif itype == 'get_dist':
            result_ref = inst.get('result', {})
            a_ref = inst.get('a', {})
            b_ref = inst.get('b', {})

            # Either operand may be an ACTOR or an OBJECT — SCUMM tells them
            # apart by magnitude (ScummVM getObjActToObjActDist / objIsActor:
            # ids below num_actors are actors), and SCUMM64's resolver
            # (game/resolve_getdist_pos.s) uses the same rule on SCUMM64 ids.
            # So an OBJECT literal has to be remapped into SCUMM64's id space,
            # exactly like every other object-taking opcode.
            #
            # It wasn't, and that is why walking to the fort did nothing:
            # room 3's LS_200 polls `getDist(VAR_EGO, 44) <= 2` and then
            # loadRoom(80).  Object 44 is the fort, SCUMM64 pool id 40044 — but
            # 44 was emitted raw, and 44 is a perfectly valid COMPACT id for
            # an unrelated object, so the poll measured the distance to the
            # wrong thing and never fired.  No error, no warning: the label
            # showed and the click just did nothing.
            #
            # _remap (not _remap_nonpool) is right here: unlike a startScript
            # argument, a getDist operand is never a coordinate — it is always
            # an actor or an object — so a literal that maps into the pool IS
            # a real object reference.
            def _remap_getdist_operand(ref):
                if ref.get('type') != 'literal':
                    return ref
                v = ref.get('value')
                if not isinstance(v, int) or v < _game_config.num_actors():
                    return ref          # actor id (or not an id at all)
                return {'type': 'literal', 'value': _remap(v)}

            a_ref = _remap_getdist_operand(a_ref)
            b_ref = _remap_getdist_operand(b_ref)
            if result_ref and _emit_var_store_check(conv, result_ref):
                if _emit_var_load(conv, a_ref) and _emit_var_load(conv, b_ref):
                    conv.emit(OP_GETDIST)
                    _emit_var_store(conv, result_ref)

        # --- putActorInRoom → OP_PUTACTINROOM / _V / _LV / _VV ---
        elif itype == 'put_actor_in_room':
            # Both actor and room can be literal, global var, or local var.
            # Previously dropped any call with a non-literal room
            # arg, which silently broke SC_110's putActorInRoom(Var[269],
            # Local[4]) — the begging-pirate intercept could load room 49
            # but never placed the actors in it, leaving the conversation
            # invisible (actor 8 in room 0).  Now we have four opcode forms
            # covering every actor/room kind combination.
            a = _classify_operand(inst.get('actor', {}))
            r = _classify_operand(inst.get('room', {}))
            if a[0] is None or r[0] is None:
                continue

            # Guardrails: skip out-of-range literal actors; for literal rooms
            # also skip if the room isn't in the rooms_dir (off-screen-only
            # SCUMM idiom that SCUMM64 has no machinery for).  Var rooms can't
            # be pre-validated and are passed through to the VM.
            if a[0] == 'lit' and a[1] >= MAX_ACTOR_ID:
                print(f"    Warning: skipping put_actor_in_room(actor={a[1]}, "
                      f"room={r[1] if r[0] == 'lit' else r}) — actor >= "
                      f"MAX_ACTOR_ID ({MAX_ACTOR_ID})")
                continue
            if r[0] == 'lit' and r[1] != 0 and r[1] not in conv.known_room_ids():
                print(f"    Warning: skipping put_actor_in_room(actor={a[1]}, "
                      f"room={r[1]}) — room not in rooms_dir")
                continue

            # Stage locals → globals.  Actor and room can't share a scratch.
            a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
            r = _stage_lvar_to_gvar(*r, scratch_global=CONV_SCRATCH_1)
            if a[0] is None or r[0] is None:
                continue

            if a[0] == 'lit' and r[0] == 'lit':
                conv.emit(OP_PUTACTINROOM, a[1], r[1])
            elif a[0] == 'gvar' and r[0] == 'lit':
                # 4 bytes: op, actor_var_lo, actor_var_hi, room_lit
                conv.emit(OP_PUTACTINROOM_V, a[1] & 0xFF, 0, r[1])
            elif a[0] == 'lit' and r[0] == 'gvar':
                # 4 bytes: op, actor_lit, room_var_lo, room_var_hi
                conv.emit(OP_PUTACTINROOM_LV, a[1], r[1] & 0xFF, 0)
            else:  # both gvar
                # 5 bytes: op, actor_var_lo, actor_var_hi, room_var_lo, room_var_hi
                conv.emit(OP_PUTACTINROOM_VV, a[1] & 0xFF, 0, r[1] & 0xFF, 0)

        # --- stopScript → OP_STOP_SCRIPT / OP_STOP ---
        elif itype == 'stop_script':
            script_ref = inst.get('script', {})
            script_id = _var_literal(script_ref)
            if script_id is not None:
                script_id = getattr(conv, 'script_num_remap', {}).get(
                    script_id, script_id)
                if script_id == 0:
                    conv.emit(OP_STOP)
                else:
                    conv.emit(OP_STOP_SCRIPT, script_id & 0xFF)

        # --- getRandomNr → OP_RAND + MOD ---
        elif itype == 'get_random':
            result_ref = inst.get('result', {})
            max_ref = inst.get('max', {})
            max_val = _var_literal(max_ref)
            if max_val is not None and result_ref:
                if _emit_var_store_check(conv, result_ref):
                    # RAND pushes 0-255; MOD by (N+1) gives 0..N
                    conv.emit(OP_RAND, max_val & 0xFF, (max_val >> 8) & 0xFF)
                    mod_val = max_val + 1
                    conv.emit(OP_LDI, mod_val & 0xFF, (mod_val >> 8) & 0xFF)
                    conv.emit(OP_MOD)
                    _emit_var_store(conv, result_ref)
            elif result_ref:
                # Variable max, e.g. Local[1] = getRandomNr(Var[163]) — the
                # bar's LS_210 patron dispatcher. Same OP_RAND_V recipe as the
                # embedded-expression path (which got this fix 2026-05-19;
                # this standalone handler was missed then — the silent drop
                # left Local[1]=0, so only the FIRST of the bar's nine patron
                # animations ever played). _emit_var_load applies the global
                # remap (163→183 here), matching the EN's remapped store.
                if (_emit_var_store_check(conv, result_ref)
                        and _emit_var_load(conv, max_ref)):
                    conv.emit(OP_RAND_V)
                    _emit_var_store(conv, result_ref)
                    print(f"    getRandomNr(var) -> RAND_V (result "
                          f"{result_ref.get('type')}[{result_ref.get('id')}])")

        # --- delayVariable → OP_DELAY_VAR (push var to stack, then opcode) ---
        elif itype == 'delay_variable':
            var_ref = inst.get('var', {})
            # The delay is whatever the script computed — typically an ambient
            # `Local[0] = (random(N) + K) * 60`.  Until 2026-10-02 called
            # scripts' delayVariable(Local[0]) was swapped for an inline
            # RAND + 1800, because the 8-bit OP_MUL truncated that product;
            # OP_MUL is int16 now, so the script's own timing runs.
            if _emit_var_load(conv, var_ref):
                if _anim_spawn_scale > 1:
                    emit_scale_on_stack(conv, _anim_spawn_scale, OP_DUP, OP_ADD)
                conv.emit(OP_DELAY_VAR)

        elif itype == 'set_box_flags':
            box_ref = inst.get('box', {})
            val_ref = inst.get('val', {})
            box_val = _var_literal(box_ref)
            flags_val = _var_literal(val_ref)
            if box_val is not None and flags_val is not None:
                conv.emit(OP_SETBOXFLAGS)
                conv.emit(box_val & 0xFF)
                conv.emit(flags_val & 0xFF)
                print(f"    setBoxFlags({box_val}, {flags_val})")

        # --- setObjectName → OP_SETOBJNAME ---
        elif itype == 'set_object_name':
            obj_ref = inst.get('obj', {})
            obj_val = _var_literal(obj_ref)
            name_str = inst.get('name', '')
            if obj_val is not None and name_str:
                remapped = _remap(obj_val)
                msg_id = conv.add_message(_parse_text(name_str))
                _emit_msghi(conv, msg_id)
                conv.emit(OP_SETOBJNAME, remapped & 0xFF,
                          (remapped >> 8) & 0xFF, msg_id & 0xFF)
            elif name_str and _emit_var_load(conv, obj_ref):
                # Variable object (the corroding-mug renames:
                # setObjectName(Local[0], "mug o' grog"/...)): push the
                # runtime id, then the $FFFF obj sentinel tells the VM
                # handler to pop it.  Same 4-byte encoding as the literal
                # form.  Previously these were silently DROPPED, so the
                # inventory never showed the mug corrosion stages.
                msg_id = conv.add_message(_parse_text(name_str))
                _emit_msghi(conv, msg_id)
                conv.emit(OP_SETOBJNAME, 0xFF, 0xFF, msg_id & 0xFF)
                print(f"    setObjectName(var, msg[{msg_id}]) → sentinel form")

        # --- findObject: emitted as OP_FINDOBJ_V ---
        # SCUMM: findObject(x, y) → pushes obj_id to stack → pops via result.
        # One shape: OP_FINDOBJ_V (0x72) reads both coordinates from globals
        # (the common MI1 pattern findObject(VAR_VIRT_MOUSE_X,
        # VAR_VIRT_MOUSE_Y) for the room verb script).  A literal coordinate
        # stages through LDI+STG into a scratch global; no game has one.
        elif itype == 'actor_from_pos':
            # SCUMM o5_actorFromPos: "which ACTOR is at this screen position",
            # the counterpart to find_object.  Room 002's LS_203 — the map's
            # verb script while on foot — is how you follow the monkey into
            # room 021: `Local[2] = actorFromPos(mouse)` then
            # `if (Local[2] == 2)`.  Dropping it left Local[2] unwritten, both
            # branches dead, and room 021 unreachable for the whole game.
            #
            # Var-coords only: every call site in MI1 passes
            # VAR_VIRT_MOUSE_X/Y, so literals stage through the scratch
            # globals rather than justifying a second opcode.
            result_ref = inst.get('result', {})
            if not result_ref or not _emit_var_store_check(conv, result_ref):
                continue
            x_kind, x_val = _classify_operand(inst.get('x', {}))
            y_kind, y_val = _classify_operand(inst.get('y', {}))
            if x_kind is not None and y_kind is not None:
                x_kind, x_val = _stage_lvar_to_gvar(x_kind, x_val, CONV_SCRATCH_1)
                y_kind, y_val = _stage_lvar_to_gvar(y_kind, y_val, CONV_SCRATCH_2)
            if x_kind is None or y_kind is None:
                warn_dropped(conv, inst, itype,
                             'coordinate operand not representable')
                conv.emit(OP_LDI, 0, 0)
                _emit_var_store(conv, result_ref)
                continue
            if x_kind == 'lit':
                conv.emit(OP_LDI, x_val & 0xFF, (x_val >> 8) & 0xFF)
                conv.emit(OP_STG, CONV_SCRATCH_1)
                x_idx = CONV_SCRATCH_1
            else:
                x_idx = x_val
            if y_kind == 'lit':
                conv.emit(OP_LDI, y_val & 0xFF, 0)
                conv.emit(OP_STG, CONV_SCRATCH_2)
                y_idx = CONV_SCRATCH_2
            else:
                y_idx = y_val
            conv.emit(OP_ACTORFROMPOS_V)
            conv.emit(x_idx & 0xFF)
            conv.emit(0)               # var-idx hi (ignored by the VM)
            conv.emit(y_idx & 0xFF)
            conv.emit(0)
            _emit_var_store(conv, result_ref)

        elif itype == 'find_object':
            result_ref = inst.get('result', {})
            if not result_ref or not _emit_var_store_check(conv, result_ref):
                continue
            x_ref = inst.get('x', {})
            y_ref = inst.get('y', {})
            x_kind, x_val = _classify_operand(x_ref)
            y_kind, y_val = _classify_operand(y_ref)
            if x_kind is None or y_kind is None:
                # Unresolvable operand — fall back to stub so the result var
                # is still written (scripts use `if result == obj_id` later).
                print(f"    Warning: find_object unresolvable coord, stubbing 0: {inst}")
                conv.emit(OP_LDI, 0, 0)
                _emit_var_store(conv, result_ref)
                continue

            x_kind, x_val = _stage_lvar_to_gvar(x_kind, x_val, CONV_SCRATCH_1)
            y_kind, y_val = _stage_lvar_to_gvar(y_kind, y_val, CONV_SCRATCH_2)
            if x_kind is None or y_kind is None:
                print(f"    Warning: find_object stage failed, stubbing 0: {inst}")
                conv.emit(OP_LDI, 0, 0)
                _emit_var_store(conv, result_ref)
                continue

            if x_kind == 'lit':
                conv.emit(OP_LDI, x_val & 0xFF, (x_val >> 8) & 0xFF)
                conv.emit(OP_STG, CONV_SCRATCH_1)
                x_idx = CONV_SCRATCH_1
            else:
                x_idx = x_val
            if y_kind == 'lit':
                conv.emit(OP_LDI, y_val & 0xFF, 0)
                conv.emit(OP_STG, CONV_SCRATCH_2)
                y_idx = CONV_SCRATCH_2
            else:
                y_idx = y_val
            conv.emit(OP_FINDOBJ_V)
            conv.emit(x_idx & 0xFF)
            conv.emit(0)               # var-idx hi (ignored by VM)
            conv.emit(y_idx & 0xFF)
            conv.emit(0)
            _emit_var_store(conv, result_ref)

        # --- findInventory: still stubbed — SCUMM64's inventory lookup is
        # engine-side and not yet wired to the SCUMM script contract.
        # A real find_inventory emission needs the Var[134..139] inventory
        # sync first. For now keep
        # the LDI 0 stub so dependent conditionals (`if result == obj`) fail
        # cleanly instead of leaving result_var uninitialised.
        elif itype in ('find_inventory', 'get_inventory_count'):
            # OP_FINDINV / OP_GETINVCOUNT with every operand on the eval stack
            # ($FF operand bytes): findInventory(VAR_EGO, Local[1]) is MI1
            # SC_009's slot fill.  The
            # owner is pushed first, the 1-based index last.
            result_ref = inst.get('result', {})
            refs = ([inst.get('owner', {}), inst.get('idx', {})]
                    if itype == 'find_inventory' else [inst.get('actor', {})])

            def _push_operand(ref):
                lit = _var_literal(ref)
                if lit is not None:
                    conv._emit_word_value(lit)
                    return True
                return _emit_var_load(conv, ref)

            if result_ref and _emit_var_store_check(conv, result_ref):
                if all(_push_operand(r) for r in refs):
                    if itype == 'find_inventory':
                        conv.emit(OP_FINDINV, INV_OPERAND_POP, INV_OPERAND_POP)
                    else:
                        conv.emit(OP_GETINVCOUNT, INV_OPERAND_POP)
                    _emit_var_store(conv, result_ref)
                else:
                    raise ValueError(f"{itype}: unsupported operand {refs}")

        # --- isSoundRunning → OP_SOUND_QUERY (M2) ---
        elif itype == 'is_sound_running':
            # $3F flags id_lo id_hi: the VM reads the driver's status block
            # (music/SFX id + running flags, plus pending mailbox STARTs)
            # and pushes 0/1; the standard var store follows.  Ids the
            # sound table doesn't know (unshipped tracks, SFX until M3)
            # report 0 — same observable behavior as the old constant-0
            # stub, so the historical no-DELAY note still holds (metaroom
            # entry scripts must reach drawObject before the bounded
            # entry_loop in game_change_room.s times out).
            result_ref = inst.get('result', {})
            if result_ref and _emit_var_store_check(conv, result_ref):
                kind, val = _classify_operand(inst.get('sound', {}))
                kind, val = _stage_lvar_to_gvar(kind, val, CONV_SCRATCH_1)
                if kind == 'lit':
                    val = _game_config.sound_id(val)
                    conv.emit(OP_SOUND_QUERY, 0x00,
                              val & 0xFF, (val >> 8) & 0xFF)
                elif kind == 'gvar':
                    conv.emit(OP_SOUND_QUERY, 0x80, val & 0xFF, 0)
                else:
                    # unresolvable ref (e.g. SC_149's junk Var[768] site):
                    # keep the stub's constant 0
                    conv.emit(OP_LDI, 0, 0)
                _emit_var_store(conv, result_ref)

        # --- startSound/startMusic/stopSound/stopMusic → OP_SOUND_CMD (M2) ---
        elif itype in ('start_sound', 'start_music', 'stop_sound',
                       'stop_music'):
            # v4 startMusic ≡ startSound (ScummVM o5_startMusic — every
            # resource rides the same sound queue; byte 2 of the payload
            # discriminates music/SFX, not the opcode).  stopMusic (0x20)
            # is stopAllSounds (o5_stopMusic → _sound->stopAllSounds()).
            if itype == 'stop_music':
                conv.emit(OP_SOUND_CMD, SND_CMD_STOPALL, 0, 0)
            else:
                snd_cmd = (SND_CMD_STOP if itype == 'stop_sound'
                           else SND_CMD_START)
                kind, val = _classify_operand(
                    inst.get('sound') or inst.get('music') or {})
                kind, val = _stage_lvar_to_gvar(kind, val, CONV_SCRATCH_1)
                if kind == 'lit':
                    val = _game_config.sound_id(val)
                    conv.emit(OP_SOUND_CMD, snd_cmd,
                              val & 0xFF, (val >> 8) & 0xFF)
                elif kind == 'gvar':
                    conv.emit(OP_SOUND_CMD, 0x80 | snd_cmd, val & 0xFF, 0)
                else:
                    import sys as _sys
                    print(f"    Warning: {itype} id unresolvable "
                          f"({inst.get('sound') or inst.get('music')}); "
                          f"dropped", file=_sys.stderr)

        # --- set_var_range: unroll into individual stores ---
        elif itype == 'set_var_range':
            result_ref = inst.get('result', {})
            count = inst.get('count', 0)
            values = inst.get('values', [])
            rtype = result_ref.get('type')

            if rtype == 'global':
                start_id = result_ref.get('id', 0)
                # Check if this base routes through a RAM array (e.g., base 249)
                arr_addr = _indexed_array_addr(start_id)
                if start_id in _game_config.array_members():
                    arr_addr = None     # per element: the span may leave the array
                if arr_addr is not None and arr_addr != -1:
                    # Store through indexed array (e.g., Var[249+0..8] → $1DB0)
                    for i in range(count):
                        val = values[i] if i < len(values) else 0
                        conv._emit_word_value(val)
                        conv._emit_word_value(i)
                        conv.emit(OP_STA_INDEXED, arr_addr & 0xFF, (arr_addr >> 8) & 0xFF)
                else:
                    # Direct global stores.  Each (start_id + i) must go
                    # through the same remap that _var_global_id applies, so
                    # the bit-pack-range collision (game.json global_space
                    # bit_vars window; MI1 Var[140..175]) is avoided.  Skip
                    # indices not in the remap that would land inside the
                    # window — silently dropping is safer than corrupting
                    # bits, but we warn so the remap can be extended.
                    # A base-0 game (v3: Bit[n] IS bit n&15 of Var[n>>4])
                    # has no collision: writing the var is writing its bits.
                    import sys as _sys
                    from scumm2mi64.global_space import (
                        BIT_BASE as _BB, BIT_WINDOW as _BW)
                    for i in range(count):
                        scumm_gid = start_id + i
                        _member = array_member_ref(scumm_gid)
                        if _member is not None:
                            conv._emit_word_value(values[i] if i < len(values) else 0)
                            _emit_var_store(conv, _member)
                            continue
                        if scumm_gid in _global_remap:
                            mi64_gid = _global_remap[scumm_gid]
                        elif _BB != 0 and scumm_gid in _BW:
                            print(f"    Warning: set_var_range index {scumm_gid} "
                                  f"in bit-pack range; add to _global_remap "
                                  f"to avoid silently dropping",
                                  file=_sys.stderr)
                            continue
                        else:
                            mi64_gid = scumm_gid
                        if mi64_gid > 255:
                            break  # Can't store beyond globals[255]
                        val = values[i] if i < len(values) else 0
                        conv._emit_word_value(val)
                        conv.emit(OP_STG, mi64_gid)

            elif rtype == 'local' and off in _const_fill_offsets:
                # Fill of a CONSTANT local array: every read of it is an
                # inline OP_LDTAB table, so the fill itself emits nothing.
                pass

            elif rtype == 'local':
                # setVarRange(Local[n], k, [...]) — how SCUMM fills a local
                # ARRAY that Local[n + i] reads index (plan M2.9b; Loom: 91
                # sites, MI1: room 75 LS_200's hull-noise colours).  Dropped
                # with no warning until 2026-10-05.  high_locals counts the
                # whole span, so Local[7+] members give the script a frame.
                start_id = result_ref.get('id', 0)
                for i in range(count):
                    ref = {'type': 'local', 'id': start_id + i}
                    if not _emit_var_store_check(conv, ref):
                        warn_dropped(dmp_path.name, inst.get('offset'),
                                     itype, conv, ref)
                        continue
                    conv._emit_word_value(values[i] if i < len(values) else 0)
                    _emit_var_store(conv, ref)

            elif rtype == 'bit':
                start_bit = result_ref.get('id', 0)
                for i in range(count):
                    val = values[i] if i < len(values) else 0
                    bit_id = map_bit(start_bit + i)
                    var_idx, bit_num = bit_to_var_and_bit(bit_id)
                    if var_idx > 255:
                        continue
                    emit_bit_write(conv, var_idx, bit_num, 1 if val else 0)

        # --- cursor_command → OP_CURSOR_ON / OP_CURSOR_OFF ---
        elif itype == 'cursor_command':
            # Low 5 bits select the sub-op; high bits (0x20/0x40/0x80) are
            # var/literal operand flags only meaningful for subs 9-14.
            sub = inst.get('sub', 0) & 0x1F
            # SCUMM v4/v5 cursorCommand sub-ops:
            #   1=CursorShow     2=CursorHide     3=UserputOn     4=UserputOff
            #   5=CursorSoftOn   6=CursorSoftOff  7=UserputSoftOn 8=UserputSoftOff
            # The four cursor
            # opcodes touch VAR_CURSORSTATE ONLY.  The userput sub-ops (3,4,7,8)
            # drive their OWN refcount (emit_userput -> global_space.userput),
            # which handle_input's cutscene click gate reads.  They must NOT
            # route through the cursor opcodes: scripts like SC_018/SC_019
            # issue BOTH a cursor- and a userput-variant, so collapsing them
            # double-counts CURSORSTATE (1→0→255) and inverts cursor visibility.
            #
            # CLOSING THE DIALOGUE.  SCUMM64's dlg_mode is an engine construct with
            # no SCUMM counterpart: SCUMM draws conversation lines as ordinary
            # verbs, so "the menu is gone" is implicit in the script turning the
            # verbs back off.  SCUMM64 needs an explicit close, and the only
            # game-agnostic marker for it is the script handing control back to
            # the player — CursorShow (1) / UserputOn (3).  You cannot be in a
            # modal choice list while the player has the cursor and userput.
            #
            # Without this, dlg_mode came down only on OP_DIALOGUE_END (which no
            # script ever emitted) or the owning slot dying.  That covered every
            # conversation whose script STOPs at the end, and soft-locked the one
            # that does not: room 51's LS_207 keeps running after the Fettuccini
            # conversation to wait for the helmet, so dlg_mode stayed 1 with
            # dlg_count 0 and handle_input swallowed every click — no way to
            # give them the pot.  (Before 2026-07-21 committing a choice dropped
            # dlg_mode, which hid the hole.)
            #
            # Safe corpus-wide: across all 45 scripts that open a dialogue there
            # is no cursor-show/userput-on whose preceding DIALOGUE_BEGIN has not
            # already had its choice dispatched — i.e. this never tears down a
            # menu that is still on screen.  The flag makes the second half of
            # the usual cursor+userput pair a no-op, and re-arms on the next
            # DIALOGUE_BEGIN (LS_207 and SC_060 both close, reopen and close
            # again within one script).
            if sub in (1, 3) and dlg_menu_open:
                conv.emit(OP_DIALOGUE_END)
                dlg_menu_open = False
            if sub == 1:     # CursorShow — hard on
                conv.emit(OP_CURSOR_ON)
            elif sub == 2:   # CursorHide — hard off
                conv.emit(OP_CURSOR_OFF)
            elif sub == 5:   # CursorSoftOn — refcount up
                conv.emit(OP_CURSOR_SOFT_ON)
            elif sub == 6:   # CursorSoftOff — refcount down
                conv.emit(OP_CURSOR_SOFT_OFF)
            elif sub in (3, 4, 7, 8):   # Userput* — its own refcount
                emit_userput(conv, sub)
            # Sub-ops 9-14 (cursor image/hotspot/charset) ignored — MI1 EGA
            # never issues them; see plan Open question 2.

        # --- string_ops (loadString + other sub-ops) ---
        elif itype == 'string_ops':
            # SCUMM string_ops drives the runtime-string subsystem used by
            # MI1's insult sword fight (SC_82, SC_87, etc.).  Sub-ops:
            #   1 = putCodeInString slot, literal "text"  ← loadString
            #   2 = copyString
            #   3 = setStringChar
            #   4 = getStringChar
            #   5 = createString
            # The high bits 0x20/0x40/0x80 in the raw sub byte encode
            # variable vs literal operand forms (e.g. 0x44 = sub=4 with
            # the result-var bit set).  ScummV5Reader resolves these into
            # typed refs in inst, so we only need to dispatch on the low
            # 5 bits here.
            sub = inst.get('sub', 0)
            sb = sub & 0x1F
            if (sb == 0x01 and STR_CHOICE_SLOT is not None
                    and _var_literal(inst.get('idx', {})) == STR_CHOICE_SLOT):
                from scumm2mi64.global_space import STRING_CHOICE
                text = _parse_text(inst.get('text', ''))
                n = (STR_CHOICE_VALUES.index(text) + 1
                     if text in STR_CHOICE_VALUES else 0)
                if not n:
                    print(f"    Note: loadString({STR_CHOICE_SLOT}, {text!r}) at "
                          f"SCUMM offset 0x{off:04X} is none of string_slots."
                          f"choice: the slot reads as empty (selector 0)")
                conv.emit(OP_LDI, n, 0)
                conv.emit(OP_STG, STRING_CHOICE)
            elif sb == 0x01:
                slot = _var_literal(inst.get('idx', {}))
                if slot is None:
                    print(f"    Warning: string_ops loadString with var slot at "
                          f"SCUMM offset 0x{off:04X} — skipping (var-slot unsupported)")
                else:
                    # Engine contract: ONE STRING_LOAD_BUF shared by all
                    # slots, last-load-wins — safe because SCUMM scripts
                    # consume a loaded string immediately after loading
                    # it (MI1 loads slots 4/28/24 this way). Surface the
                    # slot set so a game that breaks the pattern is
                    # noticed at conversion time.
                    if slot not in _loadstr_slots_seen:
                        _loadstr_slots_seen.add(slot)
                        if len(_loadstr_slots_seen) > 1:
                            print(f"    Note: loadString slots "
                                  f"{sorted(_loadstr_slots_seen)} share the "
                                  f"engine's single STRING_LOAD_BUF "
                                  f"(last-load-wins; consumers must read "
                                  f"immediately after their load)")
                    _raw = inst.get('text', '')
                    _tpl = _message_template(_raw, _parse_text, _var_global_id,
                                             f"loadString at SCUMM offset 0x{off:04X}")
                    text = _parse_text(_raw) if _tpl is None else ''
                    text_bytes = (text.encode('latin-1', errors='replace')
                                  if _tpl is None else b'')
                    # $02-$05 are template escapes in LOADSTR text now
                    # (see _message_template): a literal one would
                    # be expanded at run time as a var reference.
                    _esc = [b for b in text_bytes
                            if b in (MSG_TPL_GETVERB, MSG_TPL_GETNAME, MSG_TPL_GETINT,
                                     MSG_TPL_GETSTRING)]
                    if _esc:
                        raise ValueError(
                            f"loadString text at SCUMM offset 0x{off:04X} holds "
                            f"byte(s) {sorted(set(_esc))}, which LOADSTR_LIT "
                            f"reads as template escapes: {text!r}")
                    # Cap at 95 bytes to leave room for the engine's NUL
                    # terminator in STRING_LOAD_BUF (96 bytes total).  No MI1
                    # EGA insult/response exceeds this; warn if we hit it.
                    if _tpl is not None:
                        # A string built from strings / names (MI2's SC_128:
                        # "RECIPE FOR " + getString(43) + ":"): Bank 17
                        # expands the template, then keeps it as this slot.
                        text_bytes = _tpl
                    if len(text_bytes) > 95:
                        print(f"    Warning: string_ops loadString text "
                              f"({len(text_bytes)} B) exceeds 95 B at SCUMM "
                              f"offset 0x{off:04X} — truncating")
                        text_bytes = text_bytes[:95]
                    # A string-store game keeps the store's slots (the
                    # engine stores any non-zero slot); 0 elsewhere.
                    if STR_STORE_SLOTS:
                        slot = slot if slot in STR_STORE_SLOTS else 0
                    conv.emit(OP_LOADSTR_LIT, slot & 0xFF, len(text_bytes) & 0xFF)
                    for ch in text_bytes:
                        conv.emit(ch)
            elif sb == 0x02 and STR_STORE_SLOTS:
                # copyString(dst, src) between two store slots.
                dst = _var_literal(inst.get('idx', {}))
                src = _var_literal(inst.get('src', inst.get('idx2', {})))
                if dst in STR_STORE_SLOTS and src in STR_STORE_SLOTS:
                    conv.emit(OP_STR_COPY, dst & 0xFF, src & 0xFF)
                else:
                    print(f"    Warning: copyString({dst}, {src}) at SCUMM offset "
                          f"0x{off:04X} dropped: not two string_slots.store slots")
            elif sb == 0x03:
                # setStringChar: writes one byte into the SCUMM string
                # buffer at runtime offset.  Only the game's configured
                # byte-array slot is supported — backed by the engine's
                # single 256-byte buffer (patches.json "string_slots";
                # MI1: slot 29, the insult-fight reply lookup table).
                # Other slots route to nothing (no such storage).
                slot = _var_literal(inst.get('idx', {}))
                if slot != STR_BYTE_ARRAY_SLOT:
                    continue
                # Push VALUE first, then OFFSET (OP_STR_SETCHAR pops in
                # reverse: offset on top, value below).
                if not (_emit_var_load_check(conv, inst.get('ch', {})) and
                        _emit_var_load_check(conv, inst.get('char_offset', {}))):
                    continue
                if not _emit_var_load(conv, inst.get('ch', {})):
                    continue
                if not _emit_var_load(conv, inst.get('char_offset', {})):
                    continue
                conv.emit(OP_STR_SETCHAR)
            elif sb == 0x04:
                # getStringChar: result_var = string[idx][char_offset].
                # Same byte-array-slot scoping as setStringChar.
                slot = _var_literal(inst.get('idx', {}))
                choice = STR_CHOICE_SLOT is not None and slot == STR_CHOICE_SLOT
                if slot != STR_BYTE_ARRAY_SLOT and not choice:
                    continue
                result_ref = inst.get('result_var', {})
                if not _emit_var_load_check(conv, inst.get('char_offset', {})):
                    continue
                if not _emit_var_store_check(conv, result_ref):
                    continue
                if choice:
                    # The fixed-choice slot: selector below the offset.
                    from scumm2mi64.global_space import STRING_CHOICE
                    conv.emit(OP_LDG, STRING_CHOICE)
                if not _emit_var_load(conv, inst.get('char_offset', {})):
                    continue
                conv.emit(OP_STR_GETCHAR)
                if not _emit_var_store(conv, result_ref):
                    # Should not happen — checked above — but if the store
                    # fails after the push, drop the value to keep the stack
                    # balanced.
                    conv.emit(OP_DROP)
            elif sb == 0x05:
                # createString: SCUMM resizes / re-creates a string slot.
                # SCUMM64's _str29_buf is fixed at 256 B (covers MI1's max
                # SCUMM size of 200).  Nothing to do here — the buffer is
                # always live and the size operand is ignored.  Skip.
                pass
            # Other sub-ops (copyString=2): not used by MI1 EGA's corpus.

        # --- full-screen black drawBox = clear the screen ---
        # SCUMM64 has no box primitive.  drawBox(0,0,319,199,0) is SCUMM's
        # "wipe everything", which is exactly what LDROOM 0's blank handler
        # does (zero screen + colour RAM, hide sprites; no room change, so it
        # is safe to repeat).  SC_127's end credits clear between every page
        # with it -- dropped, the pages piled on top of each other.  Any
        # other box shape is still skipped below.
        elif itype == 'draw_box' and _game_config.has_label_font():
            _glyph_print.lower_draw_box(conv, inst, _classify_operand)
        elif (itype == 'draw_box'
              and [_var_literal(inst.get(k, {})) for k in
                   ('x1', 'y1', 'x2', 'y2', 'color')] == [0, 0, 319, 199, 0]):
            conv.emit(OP_LDROOM)
            conv.emit(0)
            conv.emit_word(0xFFFF)
            conv.emit_word(0xFFFF)
            label_page_wraps = []
            label_page_rows = {}
            label_last = None

        # game.json dialect.draw_box_cells: a black partial box clears the
        # text cells it covers (bmptext_string replaces whole cells on black).
        # MI2's credits erase text with a palette fade the C64 cannot do; its
        # source patches turn the fades' CursorCommand slots into these boxes.
        elif (itype == 'draw_box' and _game_config.dialect_flag('draw_box_cells')
              and _var_literal(inst.get('color', {})) == 0
              and None not in [_var_literal(inst.get(k, {}))
                               for k in ('x1', 'y1', 'x2', 'y2')]):
            col0 = _var_literal(inst['x1']) // 8
            col1 = min(39, _var_literal(inst['x2']) // 8)
            msg_id = conv.add_message(' ' * (col1 - col0 + 1))
            for row in range(_var_literal(inst['y1']) // 8,
                             min(24, _var_literal(inst['y2']) // 8) + 1):
                _emit_msghi(conv, msg_id)
                conv.emit(OP_PRINT_AT)
                conv.emit(col0 & 0xFF)
                conv.emit(row & 0xFF)
                conv.emit(1)
                conv.emit(msg_id & 0xFF)

        # --- soundKludge, for games declaring dialect.sound_kludge ---
        elif itype == 'sound_kludge_4c' and _game_config.sound_kludge_mode():
            emit_sound_kludge(conv, inst)

        # --- lights: Var[9] store, for games declaring game.json "lights" ---
        elif itype == 'lights' and _game_config.lights():
            emit_lights(conv, inst, dmp_path.name)

        # --- misc skipped ops ---
        elif itype in (
                       'resource',
                       'freeze_scripts',
                       'draw_box',
                       'pseudo_room', 'unknown',
                       'get_actor_width', 'sound_kludge_4c',
                       'lights', 'old_room_effect',
                       'save_load_game', 'save_load_vars',
                       'get_anim_counter', 'get_actor_scale',
                       'system_ops'):
            # Skip unsupported ops.  If the op WRITES a variable, say so —
            # see the catch-all below.
            if isinstance(inst.get('result'), dict):
                warn_dropped(dmp_path.name, inst.get('offset'), itype, conv,
                             inst.get('result'))

        elif isinstance(inst.get('result'), dict):
            # Unhandled op that writes a variable.  oc.py has had this
            # catch-all since the cooking-pot Var[259] bug; ls.py did not, so
            # opcodes it does not model at all vanished with NO diagnostic —
            # `multiply` (SCUMM 0x1B) and `divide` (0x5B) among them, 21 sites
            # across local and global scripts.  Every later read of the var
            # then sees a stale value, which is invisible at build time.
            warn_dropped(dmp_path.name, inst.get('offset'), itype, conv,
                         inst.get('result'))

    # Safety: if dispatch was still active when loop ended, emit DROP + DIALOGUE_END
    if dialogue_dispatch_end >= 0:
        conv.emit(OP_DROP)
        conv.emit(OP_DIALOGUE_END)
        dlg_menu_open = False
    # NOT closed here when dlg_menu_open is still set.  A script that opens a
    # menu and never hands control back ends by terminating (room 49's LS_200
    # runs to STOP), and game.c already clears dlg_mode when the owning slot
    # goes INACTIVE — the path every conversation relied on before this change.
    # Appending an END past the terminator only buys an unreachable byte.

    # Workaround for disassembler desync: the disassembler can desync after
    # certain opcodes (e.g., 0x43 misidentified as getActorX instead of
    # getActorRoom), causing it to miss subsequent instructions like
    # chainScript(4). Scan the raw bytecode for chainScript(4) patterns
    # (0x42 0x04) and ensure CHAIN_GLOBAL 4 is emitted at the correct
    # position so that jump targets resolve to it.
    if bytecode:
        chain4_offset = None
        for bi in range(len(bytecode) - 1):
            if bytecode[bi] in (0x42, 0xC2) and bytecode[bi + 1] == SENTENCE_CHAIN_SCRIPT:
                chain4_offset = bi
                break
        if chain4_offset is not None:
            # Remove trailing OP_STOP if present, add CHAIN_GLOBAL 4.
            if conv.bytecode and conv.bytecode[-1] == OP_STOP:
                conv.bytecode.pop()
            # Register a label at the chainScript(4) SCUMM offset so that
            # jump fixups targeting this offset resolve to CHAIN_GLOBAL 4.
            # Always emit so the safety net works even when the IR path
            # missed (or duplicated) the chain — duplicates are harmless
            # since CHAIN_GLOBAL stops the slot before the next byte runs.
            conv.labels[chain4_offset] = len(conv.bytecode)
            _emit_chain4_with_arg_restore(conv)
            print(f"    Raw scan: chainScript(4) at SCUMM offset {chain4_offset}, emitting OP_CHAIN_GLOBAL 4")

    # Resolve jump fixups and add trailing OP_STOP
    conv.resolve_fixups()
    return True
