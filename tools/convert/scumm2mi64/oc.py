"""Convert SCUMM OC (object code) scripts to MI64 bytecode.

Parses OC.dmp binary verb tables and converts each handler to MI64 opcodes.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import json
import re
import struct
import sys
from pathlib import Path
from typing import List, Dict, Optional, Tuple

from scumm2mi64 import game_config as _game_config
from scumm2mi64 import glyph_print as _glyph_print
from scumm2mi64 import text_slot as _text_slot
from source_patches import dmp_bytes  # noqa: E402  (patches.json source_patches)
from scumm_reader import dialect as _reader_dialect  # noqa: E402
# game.json dialect print_getname: getName tokens reach OC text (ls.py).
_PRINT_GETNAME = 'print_getname' in _reader_dialect()
from .opcodes import *

# {target_script: {arg_index: 'x'|'dx'|'y'}} — patches.json
# startscript_coord_args.  Mirrors ls.py: these args are coordinates (or, for
# 'dx', relative offsets) feeding a downstream putActor, so they get scaled
# rather than object-remapped.  oc.py had never been brought to parity, which
# is how the island-map Walk-to handlers shipped unscaled x deltas to SC_034.
# Keys are "<script>" or "<room>:<script>" — see ls.py's copy for why local
# scripts MUST be room-scoped.  An OC handler's room is the LF_NNN of its
# .dmp path, as for ls.py's callers: Loom room 17's graves start the room's
# LS_206 with SCUMM coordinates (startScript(206,[46,66])).
# v3's own 0x3B waitForActor: waits in Indy3, a NOP in Loom (see ls.py).
_WAIT_FOR_ACTOR_WAITS = _game_config.dialect_flag('wait_for_actor_waits')
_STARTSCRIPT_COORD_ARGS = {}
for _k, _v in _game_config.section('startscript_coord_args').items():
    if _k == '_comment':
        continue
    _room, _, _scr = _k.rpartition(':')
    _STARTSCRIPT_COORD_ARGS[(int(_room) if _room else None, int(_scr))] = \
        {int(ai): kind for ai, kind in _v.items()}


def _coord_args_for(oc_path, script_id):
    """startscript_coord_args for a call from the OC at oc_path: the
    room-scoped entry of its room first, then the unscoped one."""
    room = next((int(p[3:]) for p in Path(oc_path).parts
                 if p.startswith('LF_') and p[3:].isdigit()), None)
    return (_STARTSCRIPT_COORD_ARGS.get((room, script_id))
            or _STARTSCRIPT_COORD_ARGS.get((None, script_id), {}))
from .util import lower_array_literals
from .util import emit_lights, resolve_getint, drop_int_stores
from .util import (
    is_fixed_ego, emit_popped_actor, emit_sentence_push,
    callee_object_arg_indices,
    callee_room_arg_indices,
    arg_stage_global, arg_stage_count,
    local_ok, emit_var_step,
    ScriptConverter, _emit_var_load, _emit_var_store, _emit_obj_load,
    _emit_var_load_check, _emit_var_store_check,
    emit_sound_kludge,
    _stage_local_as_global_scratch,
    warn_dropped,
    _var_literal, _var_global_id, _var_local_id, _var_bit_id,
    _cmp_operand_as_value,
    is_scumm_scale_x_ref, emit_scumm_x_to_mi64, emit_camera_x_var,
    copied_from_scumm_scale_x, emit_userput,
    _eval_constant_expression,
    remap_class_byte, CLASS_REMAP,
    is_actor_class_byte, is_actor_target, emit_actor_class,
    emit_actor_class_query,
    find_setboxflags_loop_unrolls,
    find_ownership_walk_unrolls,
    emit_ownership_walk_unroll,
    is_dyn_mug_class, emit_dyn_class_read, emit_dyn_class_write,
    is_prep_class, emit_prep_class_write,
    classofis_bit_override,
    try_inline_startobject,
    dyn_class_branch_is_jz,
    POOL_BASE,
)

# Instruction types the per-op chain in convert_oc_binary deliberately has no
# branch for (consumed by a pre-pass, or meaningless in an OC handler).  Any
# OTHER unmatched type is reported by the chain's catch-all (plan M2.10).
_OC_HANDLED_ELSEWHERE = frozenset()

# SCUMM VAR_ME — the reserved global that, inside an object's verb code,
# refers to that object itself (see tools/convert/re/scumm_disasm.py var name table:
# global 7 = VAR_ME). Used by the var-form classOfIs/setClass opcodes (0x9D).
VAR_ME_GID = 7


def _is_var_me(ref) -> bool:
    """True if a ScummV5Reader variable dict is VAR_ME (global 7)."""
    return (isinstance(ref, dict) and ref.get('type') == 'global'
            and ref.get('id') == VAR_ME_GID)


def find_sentence_runs(insts, jump_targets):
    """Find runs of 2+ back-to-back doSentence(lit, lit, lit) that end the
    handler (next op is a jump or stopObjectCode).

    SCUMM's sentence queue is a STACK: o5_doSentence pushes and returns,
    checkAndRunSentenceScript pops the TOP once the sentence script is idle.
    So `doSentence(A); doSentence(B); stop` runs B, then A.  MI1 relies on it:
    the pot's Use pushes Use-nozzle then light-the-fuse, so the fuse is lit
    BEFORE Guybrush climbs in.  SCUMM64's bare OP_DO_SENTENCE has a one-entry
    mailbox and STOPS its caller, so only A ever ran — the nozzle, with the
    fuse unlit: "It's much too dangerous to climb out there for no reason."

    Returns ({start_offset: [sentence insts in SOURCE order]}, {offsets to
    skip}).  The caller emits each run in reverse as OP_DO_SENTENCE_ARGS with
    waitForSentence between (wait/yield/wait — see the emitter), which
    serialises them the way SCUMM's pop loop does.  Only safe when nothing but the handler's exit follows the run
    (in SCUMM the caller finishes before any queued sentence runs).
    """
    runs, skip = {}, set()
    i = 0
    while i < len(insts):
        j = i
        while (j < len(insts) and insts[j]['type'] == 'do_sentence'
               and all(_var_literal(insts[j].get(k, {})) is not None
                       or _is_var_me(insts[j].get(k, {}))
                       for k in ('verb', 'obj_a', 'obj_b'))
               and _var_literal(insts[j].get('verb', {})) not in (0xFE, 0xFF)
               and (j == i or insts[j]['offset'] not in jump_targets)):
            j += 1
        if (j - i >= 2 and j < len(insts)
                and insts[j]['type'] in ('jump', 'stop')):
            runs[insts[i]['offset']] = insts[i:j]
            skip.update(x['offset'] for x in insts[i + 1:j])
            i = j
        else:
            i += 1
    return runs, skip


def convert_oc_binary(oc_path: Path, mi64_obj_id: int, scumm_id: int,
                      x_scale: float, y_scale: float,
                      id_map: Dict[int, int],
                      script_offsets: Dict[int, int],
                      class_bit_map: Dict,
                      rooms_dir: Optional[Path] = None,
                      global_script_set: Optional[set] = None,
                      local_prologue_counts: Optional[Dict[int, int]] = None,
                      script_num_remap: Optional[Dict[int, int]] = None,
                      var_class_candidates: Optional[Dict[int, list]] = None,
                      oc_portable: bool = False) -> Optional[List[dict]]:
    """Convert OC.dmp binary directly to MI64 bytecode without descumm.

    Parses the OC chunk header and verb event table from binary, then uses
    ScummV5Reader to disassemble each verb handler's bytecode and converts
    to MI64 opcodes directly.

    oc_portable: this object can be carried (it is `pickupable` in
    object_defs.json), so its verb handlers can execute while ANY room is
    loaded.  That makes a build-time-resolved startScript(N>=200) unsound —
    see the `_portable_ls` comment in the start_script branch below.

    Returns list of handler dicts:
        [{'verbs': [(scumm_verb, mi64_verb), ...],
          'bytecode': list[int],
          'messages': list[str],
          'disasm': list[str]}]
    Or None on failure.
    """
    import sys as _sys
    _sys.path.insert(0, str(TOOLS / 'convert/re'))
    from scumm_reader import make_reader

    data = dmp_bytes(oc_path)
    if len(data) < 19:
        return None

    # Parse header
    magic = data[4:6]
    if magic != b'OC':
        print(f"  Binary OC: bad magic {magic!r}", file=_sys.stderr)
        return None

    obj_id_in_file = struct.unpack('<H', data[6:8])[0]
    name_offset = data[18]

    # Parse verb table
    verbs_raw = []  # (verb_id, bytecode_offset)
    ptr = 19
    while ptr < name_offset and ptr < len(data) - 2:
        verb_id = data[ptr]
        if verb_id == 0:
            break
        offset = struct.unpack('<H', data[ptr+1:ptr+3])[0]
        verbs_raw.append((verb_id, offset))
        ptr += 3

    if not verbs_raw:
        return None

    # Group verbs by handler offset.
    # Player-visible verbs (< 0x20) are remapped via SCUMM_TO_MI64_VERB.
    # Internal verbs (>= 0x20, e.g. verb 80 "receive gift") are preserved
    # with their SCUMM verb ID so scripts can invoke them via startObject.
    from collections import OrderedDict
    offset_groups = OrderedDict()
    for verb_id, offset in verbs_raw:
        if verb_id in SCUMM_TO_MI64_VERB:
            mi64_verb = SCUMM_TO_MI64_VERB[verb_id]
        elif verb_id >= (1 if _game_config.scumm_version() >= 5 else 0x20) and verb_id != 0xFF:
            # Internal verb: pass through SCUMM ID.  v5 scripts use them below
            # 0x20 too: MI2's door 123 runs its bucket scene on verb 30, reached
            # by doSentence(30, door, bucket).  v5 verb ids are identity.
            mi64_verb = verb_id
        else:
            continue  # Unknown player-visible verb: skip
        if offset not in offset_groups:
            offset_groups[offset] = []
        offset_groups[offset].append((verb_id, mi64_verb))

    if not offset_groups:
        return None

    # Sort all verb offsets for boundary detection
    all_offsets_sorted = sorted(set(o for _, o in verbs_raw))

    results = []

    for handler_offset in offset_groups:
        verbs = offset_groups[handler_offset]

        # Find end offset (next handler or end of file)
        end_offset = len(data)
        for off in all_offsets_sorted:
            if off > handler_offset:
                end_offset = off
                break

        # SCUMM verb handlers in one OC block can share code: a handler may
        # end in `goto` into another verb's handler (Zak room 1 obj 19: verb
        # 14 jumps into verb 8's code at 0x31), or jump back into code above
        # its own entry.  Cutting at the next handler clamped those jumps
        # onto the wrong instruction.  Widen the slice until every jump
        # target lies inside it; if it now starts above the handler's own
        # entry, the converted blob opens with a JMP to that entry.  Only
        # handlers that jump out change.  Per game (dialect oc_shared_code):
        # Zak's 18 handlers; MI1 (room 75's glowing crate, verb 8) and Indy3
        # (10) have candidates too, left as they were until a replay checks
        # them.
        slice_start, slice_end = handler_offset, end_offset
        for _ in range(8 if _game_config.dialect_flag('oc_shared_code') else 0):
            _ins = make_reader(data[slice_start:slice_end]).disasm_all()
            _lo, _hi = slice_start, slice_end
            for _i in _ins:
                for _k in ('target', 'jump_target'):
                    _t = _i.get(_k)
                    if isinstance(_t, int):
                        _t = _t - 0x10000 if _t >= 0x8000 else _t
                        _abs = slice_start + _t
                        if _abs < _lo:
                            _lo = _abs
                        if _abs >= _hi:
                            _hi = len(data)
            if (_lo, _hi) == (slice_start, slice_end) or _lo < 0:
                break
            slice_start, slice_end = _lo, _hi
        entry_rel = handler_offset - slice_start
        handler_bytes = data[slice_start:slice_end]
        if not handler_bytes:
            continue

        reader = make_reader(handler_bytes)
        insts = lower_array_literals(reader.disasm_all())
        if not insts:
            continue

        # Create a converter for this handler
        conv = ScriptConverter(x_scale=x_scale, y_scale=y_scale,
                               rooms_dir=rooms_dir, id_map=id_map,
                               script_offsets=script_offsets,
                               class_bit_map=class_bit_map,
                               global_script_set=global_script_set,
                               local_prologue_counts=local_prologue_counts,
                               script_num_remap=script_num_remap,
                               var_class_candidates=var_class_candidates)
        conv.is_verb_script = True  # Used for Var[7]→remapped ID optimization
        if entry_rel > 0:
            # The slice starts above this verb's entry (shared code it jumps
            # back into): enter at the handler's own first instruction.
            conv.emit(OP_JMP)
            conv.emit_jump_fixup(entry_rel)

        # Label used by warn_dropped() so a dropped construct names its site.
        _oc_where = (f"{oc_path.parent.name} obj {scumm_id} verb "
                     + "/".join(str(sv) for sv, _ in verbs))

        # Local[0] is set by the engine's startObject arg passing (comm area
        # $CFC0 → write_startobj_args copies to slot locals after dispatch).
        # No prologue needed — args arrive via locals directly.

        # Collect jump targets for label recording
        jump_targets = set()
        for inst in insts:
            for key in ('target', 'jump_target'):
                t = inst.get(key)
                if t is not None:
                    jump_targets.add(t)

        # Detect canonical var-box setBoxFlags counted loops and unroll
        # them to literal SETBOXFLAGS bursts.  See helper docstring.
        oc_sbf_unroll, oc_sbf_skip = find_setboxflags_loop_unrolls(insts)

        # Detect counted object-id walks that PICK UP their cursor and unroll
        # them to literal pickups, so each id can hold a compact slot (and so
        # be carryable at all).  See the helper's docstring.
        oc_own_unroll, oc_own_skip = find_ownership_walk_unrolls(insts)

        # Back-to-back doSentences: emit in SCUMM's LIFO order.
        oc_sent_runs, oc_sent_skip = find_sentence_runs(insts, jump_targets)
        if _game_config.dialect_flag('sentence_stack'):
            oc_sent_runs, oc_sent_skip = {}, set()   # the engine has the stack

        def _remap(oid):
            """Remap SCUMM object ID to SCUMM64 object ID."""
            return id_map.get(oid, oid)

        def _remap_nonpool(oid):
            """Like _remap, but leave POOL ids (>= POOL_BASE) unmapped — a
            literal that maps into the pool is a coordinate/value colliding
            with a non-stateful object id, not a real object reference.  Used
            for startScript/chainScript literal args.  See ls.py."""
            r = id_map.get(oid, oid)
            return oid if r >= POOL_BASE else r

        def _scale_dx(val):
            """Scale a RELATIVE x delta.  NOT _scale_x: that clamps a negative
            result to 0 (an absolute walk target cannot be off-screen left),
            but a delta is added to getActorX downstream and negative deltas
            are how the island-map screens carry the ego leftwards across a
            screen boundary.  Sign-extend, scale, re-encode 16-bit.  See
            ls._scale_dx."""
            if x_scale == 1.0 or not isinstance(val, int):
                return val
            v = val - 0x10000 if val >= 0x8000 else val
            return int(v * x_scale) & 0xFFFF

        def _scale_x(val):
            if x_scale != 1.0 and isinstance(val, (int, float)):
                # Sign-extend signed-16-bit X (walk-offscreen idiom), scale,
                # then clamp to >=0 (SCUMM64 has no negative room coords) — see
                # util.scale_x / ls._scale_x.
                if isinstance(val, int) and val >= 0x8000:
                    val -= 0x10000
                scaled = int(val * x_scale)
                return 0 if scaled < 0 else scaled
            return val

        def _scale_y(val):
            if y_scale != 1.0 and isinstance(val, (int, float)):
                return int(val * y_scale)
            return val

        def _coord_ref_key(ref):
            """('local', id) / ('global', gid) for a variable reference, else
            None.  GLOBALS count: the island-map beach exits stage the arrival
            x in a scratch global, not a local."""
            if not isinstance(ref, dict):
                return None
            lid = _var_local_id(ref)
            if lid is not None:
                return ('local', lid)
            gid = _var_global_id(ref)
            if gid is not None:
                return ('global', gid)
            return None

        # Variables this handler feeds to a put_actor / walk_actor_to as the Y
        # operand.  A variable used on BOTH axes is not safely an x carrier.
        _oc_y_coord_refs = set()
        for _pi in insts:
            if _pi.get('type') in ('put_actor', 'walk_actor_to'):
                _k = _coord_ref_key(_pi.get('y', {}))
                if _k is not None:
                    _oc_y_coord_refs.add(_k)

        def _expr_tree(ops):
            """RPN op list -> ('lit'|'var'|'emb'|binop) tree, or None."""
            st = []
            for eop in ops:
                o = eop.get('op')
                if o == 'load':
                    v = eop.get('val', {})
                    if v.get('type') == 'literal' and isinstance(v.get('value'), int):
                        st.append(('lit', v))
                    else:
                        st.append(('var', v))
                elif o == 'embedded':
                    st.append(('emb', eop.get('inst', {})))
                elif o in ('add', 'sub', 'mul', 'div'):
                    if len(st) < 2:
                        return None
                    r = st.pop(); l = st.pop()
                    st.append((o, l, r))
                else:
                    return None
            return st[0] if len(st) == 1 else None

        def _tree_absorbs(node):
            """True if the subtree reads getActorX — a leaf the engine already
            returns in SCUMM64 (halved) units, so routing the halving INTO this
            subtree is free.  getActorY does NOT absorb: y is unscaled."""
            k = node[0]
            if k == 'emb':
                return node[1].get('type') == 'get_actor_x'
            if k in ('add', 'sub', 'mul', 'div'):
                return _tree_absorbs(node[1]) or _tree_absorbs(node[2])
            return False

        def _halve_pick(node):
            """For mul, which side carries the halving.  A side holding a
            pre-halved getActorX must take it — halving the OTHER side would
            leave that leaf's own halving unaccounted for (room 002's
            `(getActorX(ego) - 128) * 10` must become `(x - 64) * 10`, NOT
            `(x - 128) * 5`).  Otherwise prefer the literal, as ls.py does."""
            l, r = node[1], node[2]
            la, ra = _tree_absorbs(l), _tree_absorbs(r)
            if la != ra:
                return 1 if la else 2
            if r[0] == 'lit':
                return 2
            if l[0] == 'lit':
                return 1
            return 1

        def _halve_tree(node, propagate, apply_it):
            """Halve `node` in place (apply_it) or just test feasibility.
            Var leaves cannot be halved here — they are propagated to whatever
            statement last defined them, which is what makes a multi-statement
            coordinate chain scale as one expression.  Returns True on success.
            """
            k = node[0]
            if k == 'lit':
                if apply_it:
                    node[1]['value'] = _scale_x(node[1]['value'])
                return True
            if k == 'var':
                key = _coord_ref_key(node[1])
                if key is None:
                    return False
                if apply_it:
                    propagate.add(key)
                return True
            if k == 'emb':
                t = node[1].get('type')
                if t == 'get_actor_x':
                    return True          # already SCUMM64 units: absorbs the halving
                if t == 'get_random':
                    m = node[1].get('max', {})
                    if m.get('type') == 'literal' and isinstance(m.get('value'), int):
                        if apply_it:
                            m['value'] = max(1, _scale_x(m['value']))
                        return True
                return False             # getActorY etc: not halvable in place
            if k in ('add', 'sub'):
                return (_halve_tree(node[1], propagate, apply_it)
                        and _halve_tree(node[2], propagate, apply_it))
            if k == 'mul':
                return _halve_tree(node[_halve_pick(node)], propagate, apply_it)
            if k == 'div':
                return _halve_tree(node[1], propagate, apply_it)
            return False

        def _prev_def_absorbs(insts_, upto, key):
            """Does the statement that last assigned `key` before index `upto`
            read getActorX?  Decides whether a `V = V * K` hands the halving
            back up the chain or just halves K."""
            for j in range(upto - 1, -1, -1):
                ins_j = insts_[j]
                if _coord_ref_key(ins_j.get('result', {})) != key:
                    continue
                if ins_j.get('type') == 'expression':
                    t = _expr_tree(ins_j.get('ops', []))
                    return t is not None and _tree_absorbs(t)
                return False
            return False

        def _scale_x_chains(insts_):
            """Halve the SCUMM-scale X that each putActor/walkActorTo consumes,
            propagating BACKWARD through the straight-line assignment chain
            that builds it.

            oc.py used to do none of this, and ls.py's version
            (_scale_x_expr_ops) only ever looks at a single statement.  The
            island-map exits need the chain: room 006's beach is
                Var[100] = getActorY(ego) - 112
                Var[100] = Var[100] * 4
                Var[100] = 320 - Var[100]
                putActor(ego, Var[100], 112)
            and the correct SCUMM64 form halves the 320 and the 4 but must leave
            the 112 alone (it is a Y offset, not an X literal).  Scaling each
            statement independently gets every one of those wrong.

            Walks backwards: a putActor's X operand marks its variable
            "pending"; the statement that last assigned it is halved, and any
            variable leaf the halving reaches becomes pending in turn.
            A statement it cannot express is left alone, loudly.
            """
            if x_scale == 1.0:
                return
            scaled_stmts = set()
            pending = set()
            for i in range(len(insts_) - 1, -1, -1):
                ins = insts_[i]
                ity = ins.get('type')
                if ity in ('put_actor', 'walk_actor_to'):
                    k = _coord_ref_key(ins.get('x', {}))
                    if k is not None and k not in _oc_y_coord_refs:
                        pending.add(k)
                    continue
                key = _coord_ref_key(ins.get('result', {}))
                if key is None or key not in pending:
                    continue
                pending.discard(key)
                prop = set()
                okx = False
                if ity == 'expression':
                    tree = _expr_tree(ins.get('ops', []))
                    if tree is not None and _halve_tree(tree, prop, False):
                        _halve_tree(tree, prop, True)
                        okx = True
                elif ity == 'multiply':
                    # V = V * K.  Hand the halving back up the chain when the
                    # producer reads getActorX (its leaf absorbs it); else
                    # halve K.
                    val = ins.get('value', {})
                    if _prev_def_absorbs(insts_, i, key):
                        prop.add(key); okx = True
                    elif (val.get('type') == 'literal'
                            and isinstance(val.get('value'), int)
                            and val['value'] % 2 == 0):
                        val['value'] //= 2
                        okx = True
                    else:
                        prop.add(key); okx = True
                elif ity in ('add', 'subtract'):
                    # V = V +/- K: both operands are X magnitudes.
                    val = ins.get('value', {})
                    if val.get('type') == 'literal' and isinstance(val.get('value'), int):
                        val['value'] = _scale_x(val['value'])
                        prop.add(key)
                        okx = True
                elif ity == 'move':
                    val = ins.get('value', {})
                    if val.get('type') == 'literal' and isinstance(val.get('value'), int):
                        val['value'] = _scale_x(val['value'])
                        okx = True
                    else:
                        k2 = _coord_ref_key(val)
                        if k2 is not None:
                            prop.add(k2)
                            okx = True
                if okx:
                    scaled_stmts.add(i)
                    print(f"    x-chain: {ity} -> {key[0]}[{key[1]}] scaled to "
                          f"SCUMM64 units")
                    pending |= prop
                else:
                    print(f"    WARNING: x-coord chain at {_oc_where} offset "
                          f"{ins.get('offset')}: cannot scale {ity} -> "
                          f"{key[0]}[{key[1]}] — left in SCUMM units")

            # Unit consistency, independent of any consumer: a literal ADDED to
            # (or subtracted from) a getActorX result is in the same space as
            # that result, and the engine hands getActorX back already halved.
            # Room 025's `Var[250] = getActorX(ego) - Var[2] + 160` is the
            # screen-centre idiom — 160 is SCUMM's half-width, SCUMM64's is 80.
            # Only reaches statements the chain pass did not already rewrite.
            def _halve_additive_literals(node):
                k = node[0]
                if k in ('add', 'sub'):
                    l, r = node[1], node[2]
                    if _tree_absorbs(l) and r[0] == 'lit':
                        r[1]['value'] = _scale_x(r[1]['value'])
                    elif _tree_absorbs(r) and l[0] == 'lit':
                        l[1]['value'] = _scale_x(l[1]['value'])
                    _halve_additive_literals(l)
                    _halve_additive_literals(r)
                elif k in ('mul', 'div'):
                    _halve_additive_literals(node[1])
                    _halve_additive_literals(node[2])

            for i, ins in enumerate(insts_):
                if i in scaled_stmts or ins.get('type') != 'expression':
                    continue
                tree = _expr_tree(ins.get('ops', []))
                if tree is None or not _tree_absorbs(tree):
                    continue
                before = json.dumps(ins.get('ops', []))
                _halve_additive_literals(tree)
                if json.dumps(ins.get('ops', [])) != before:
                    continue

                # Nothing said "this is SCUMM64 space", and the shape is the
                # ratio idiom `getActorX(a) op literal` — a SCUMM-space
                # magnitude.  getActorX comes back HALVED, so the result is
                # half what SCUMM computed.  Room 001's jungle exit is
                #     Var[100] = getActorX(ego) / 5
                #     Local[1] = 186 - Var[100]      <- a Y operand
                # and the y it lands on drifts by up to 32 px, which is enough
                # to pick the wrong walkbox (hence the wrong map mode) on
                # arrival.  Restore SCUMM units by doubling the leaf; the
                # emitter expands it.
                if tree[0] == 'div' and tree[1][0] == 'emb' \
                        and tree[1][1].get('type') == 'get_actor_x' \
                        and tree[2][0] == 'lit':
                    k = tree[2][1]['value']
                    if k % 2 == 0 and k >= 2:
                        # x_scumm/K == x_mi64/(K/2), exactly.
                        tree[2][1]['value'] = k // 2
                        how = f"divisor {k} -> {k // 2}"
                    else:
                        # Odd K: (x_mi64/K)*2, off by at most 1 from SCUMM.
                        # Written when OP_MUL/OP_DIV were 8-bit and doubling
                        # first overflowed; both are int16 now (2026-10-02),
                        # so (2*x_mi64)/K would be exact if it ever matters.
                        ins['ops'] = list(ins.get('ops', [])) + [
                            {'op': 'load', 'val': {'type': 'literal', 'value': 2}},
                            {'op': 'mul'}]
                        how = "x2 after the divide"
                    print(f"    x-unit: getActorX feeds a non-X value at offset "
                          f"{ins.get('offset')} — {how} (getActorX is halved)")

        def _classify_operand(ref):
            """Classify a SCUMM var reference for var-encoded opcode emission.
            OC twin of ls._classify_operand — see there for the full contract.
            Returns ('lit', N) / ('gvar', gid) / ('lvar', lid) / (None, None).
            """
            lit = _var_literal(ref)
            if lit is not None:
                return ('lit', lit)
            gid = _var_global_id(ref)
            if is_fixed_ego(ref):  # Var[1] = VAR_EGO (a fixed ego is actor 1)
                return ('lit', 1)
            if gid is not None:
                return (None, None) if gid > 255 else ('gvar', gid)
            lid = _var_local_id(ref)
            if lid is not None:
                return ('lvar', lid) if local_ok(conv, lid) else (None, None)
            return (None, None)

        def _stage_lvar_to_gvar(kind, value, scratch_global):
            """Promote 'lvar' to 'gvar' by emitting LDL+STG into scratch_global."""
            if kind == 'lvar':
                if not _stage_local_as_global_scratch(conv, value, scratch_global):
                    return (None, None)
                return ('gvar', scratch_global)
            return (kind, value)

        def _stage_x_operand(x_op, x_ref, scratch_global=CONV_SCRATCH_1):
            """Stage a walkActorTo/putActor X operand.

            Same as _stage_lvar_to_gvar, except that an engine global holding
            a SCUMM-scale X (VAR_CAMERA_POS_X, VAR_VIRT_MOUSE_X) is converted
            with a runtime OP_XSCALE first: the VM reads this operand as a
            plain global INDEX and hands the walker whatever is in it, with
            no scaling of its own.  See util.is_scumm_scale_x_ref.
            """
            if is_scumm_scale_x_ref(x_ref):
                return emit_scumm_x_to_mi64(conv, x_ref, scratch_global)
            return _stage_lvar_to_gvar(*x_op, scratch_global=scratch_global)

        def _emit_byte_operand(kind, value):
            if kind == 'gvar':
                conv.emit(value & 0xFF)
                conv.emit(0)
            else:
                conv.emit(value & 0xFF)

        def _emit_word_operand(kind, value, scale_fn=None):
            if kind == 'gvar':
                conv.emit(value & 0xFF)
                conv.emit(0)
            else:
                v = scale_fn(value) if scale_fn else value
                conv.emit_word(v)

        def _parse_text(text_raw: str) -> str:
            """Process raw SCUMM text for SCUMM64."""
            text = text_raw
            # dialect print_getname keeps getName tokens; plain text has no
            # runtime name, so drop them as the reader used to (ls.py).
            if _PRINT_GETNAME:
                text = re.sub(r'\{getNameVar\(\w+:\d+\)\}', '', text)
            text = text.replace('^', chr(NEWLINE_MARKER))
            text = re.sub(r'\\x8[89a]', 'e', text)
            text = re.sub(r'\\x82', 'e', text)
            text = re.sub(r'\\x85', 'a', text)
            text = re.sub(r'\\x0[fF]', '', text)
            text = re.sub(r'\\x[0-9a-fA-F]{2}', '', text)
            text = text.rstrip()
            if not text:
                text = ' '
            # last: the escape operand is any byte, which the rewrites above
            # would take for text (util.resolve_getint)
            text = resolve_getint(text)
            return text

        # Tracks the var (as a comparable key) that the IMMEDIATELY PRECEDING
        # instruction filled with a getObjectOwner / getObjectState result, so
        # the comparison handler below can suppress the object-id remap of the
        # comparison's RHS: an owner (OWNER_ROOM=15, actor 1..13) or state
        # (0..N) is a semantic constant, NOT an object id, so remapping it
        # (e.g. 15->58 because SCUMM obj 15 moved to SCUMM64 58) silently rewrites
        # the constant and breaks the compare.  This is the OC-script twin of
        # ls.py's carve-out (SC_004's `getObjectOwner(obj) != 15` gate); without
        # it the kitchen's meat/pot pickup verbs (`getObjectOwner(x) == 15` ->
        # `== 58`) never fire, so the pot can't be picked up.
        _owner_state_result_key = None
        glyph_defaults = _glyph_print.LabelDefaults()   # label_font games
        slot_color = _text_slot.SlotColor()   # _string[0].color (narrator)

        # Variables that hold a getActorX result, i.e. an X COORDINATE in SCUMM64
        # units — so a literal compared against one is a coordinate too, and
        # must be halved (and never object-id-remapped).  ls.py has had this
        # since the ghost-ship "Yikes!" hang; oc.py never did, which is the
        # second half of the Scumm Bar curtain bug: `getActorX(ego) < 320` kept
        # the SCUMM-scale 320, and SCUMM64 x tops out at 319 in that room, so the
        # test was true for EVERY position on the floor.
        #
        # Untainting is deliberately WIDER here than in ls.py, which only
        # drops the taint for three named queries and so still halves, say, an
        # owner constant compared against a VAR_RESULT that getActorX touched
        # earlier.  SCUMM reuses VAR_RESULT as the universal scratch, so the
        # safe rule is: any write to a tainted var clears it unless the write
        # is arithmetic ON that coordinate (x +/- delta is still an x).
        _x_coord_vars = set()
        _X_TAINT_KEEP = ('add', 'subtract', 'multiply', 'divide', 'expression')

        def _var_cmp_key(ref):
            if not isinstance(ref, dict):
                return None
            return (ref.get('type'), ref.get('id'), ref.get('name'))

        # Rewrite the IR's X-coordinate literals to SCUMM64 scale before emission.
        _scale_x_chains(insts)

        # dialect.oc_chain_script: chainScript(N, args) with a literal N in an
        # object handler is ScummVM's o5_chainScript -- run N now with the
        # args, end this script.  Lowered to the start_script path below plus
        # a STOP.  Off by default: it used to be dropped silently ("misc
        # skipped ops"), which lost Indy4's figurine handlers' chain to room
        # 7's LS_201 (the opening's way out); other games keep the old output
        # until their replays have run with it.
        if _game_config.dialect_flag('oc_chain_script'):
            _exp = []
            for _ci in insts:
                _sr = _ci.get('script') or {}
                if (_ci.get('type') == 'chain_script'
                        and _sr.get('type') == 'literal'):
                    _exp.append(dict(_ci, type='start_script'))
                    _exp.append({'type': 'stop', 'offset': _ci['offset'],
                                 'length': 0, '_synthetic': True})
                    print(f"    chainScript({_sr.get('value')}) in OC -> "
                          f"startScript + stop")
                else:
                    _exp.append(_ci)
            insts = _exp

        for inst in insts:
            off = inst['offset']
            itype = inst['type']
            drop_int_stores(f"before SCUMM offset 0x{off:04X}")
            # Drop a stale getActorX taint before this instruction's own
            # handling: whatever this writes into the var is no longer an x
            # coordinate unless it is arithmetic on one (see _x_coord_vars).
            if _x_coord_vars and itype not in _X_TAINT_KEEP \
                    and itype != 'get_actor_x':
                _res = inst.get('result')
                if isinstance(_res, dict):
                    _x_coord_vars.discard((_res.get('type'), _res.get('id')))
            # Capture (and clear) the owner/state-result marker from the
            # previous iteration so it applies to exactly this one instruction.
            _prev_owner_state_key = _owner_state_result_key
            _owner_state_result_key = None

            # Skip dead code (from unresolved classOfIs optimization)
            skip_until = getattr(conv, '_skip_until_scumm_offset', None)
            if skip_until is not None:
                if off < skip_until:
                    continue
                conv._skip_until_scumm_offset = None

            # Record label if this is a jump target (not for a synthetic
            # instruction sharing its predecessor's offset: the label must
            # stay on the first one).
            if not inst.get('_synthetic'):
                if off in jump_targets:
                    conv.record_label(off)
                conv.record_label(off)

            # putActorAtObject -> putActor at the object's walk point, or a
            # runtime WALKOBJ "put" for an object some room script moves with
            # drawObject.  Port of ls.py's handler (plan_loom_ega_v3.md M2.10:
            # Loom has 15 OC sites; oc.py dropped them SILENTLY).
            if itype == 'put_actor_at_object':
                _paao_obj = _var_literal(inst.get('obj', {}))
                if _paao_obj is None:
                    print(f"    WARNING: DROPPED putActorAtObject(.., <var obj>) "
                          f"at {_oc_where} offset {off} — object id not known "
                          f"at build time")
                    continue
                _paao_kind, _paao_act = _classify_operand(inst.get('actor', {}))
                from scumm2mi64.ls import _room_moved_objects
                _scripts_dir = oc_path.parents[2] / 'scripts' / 'EN.dmp'
                if (_paao_obj in _room_moved_objects(_scripts_dir)
                        and _paao_kind == 'lit' and 0 < _paao_act < 0x80):
                    conv.emit(OP_WALKOBJ_BASE)
                    conv.emit(_paao_act | 0x80)
                    conv.emit_word(_remap(_paao_obj))
                    continue
                _paao_pos = conv.lookup_object_walk_pos(_paao_obj)
                if _paao_pos is None:
                    _paao_pos = (240, 120)
                    print(f"    Warning: putActorAtObject(.., {_paao_obj}) in OC "
                          f"— no walk position in rooms_dir; using ScummVM's "
                          f"not-in-play fallback (240,120)")
                inst = dict(inst, type='put_actor',
                            x={'type': 'literal', 'value': _paao_pos[0]},
                            y={'type': 'literal', 'value': _paao_pos[1]})
                itype = 'put_actor'

            # setBoxFlags var-loop unroll: emit a burst of literal SETBOXFLAGS
            # in place of the move/sbf/inc/cond_lt sequence.
            if off in oc_sbf_unroll:
                for bx, fl in oc_sbf_unroll[off]:
                    conv.emit(OP_SETBOXFLAGS)
                    conv.emit(bx)
                    conv.emit(fl)
                unrolled = oc_sbf_unroll[off]
                print(f"    setBoxFlags var-loop unrolled "
                      f"({len(unrolled)} iter, "
                      f"boxes {unrolled[0][0]}..{unrolled[-1][0]}, "
                      f"flag={unrolled[0][1]:#04x})")
                continue
            if off in oc_sbf_skip:
                # Skip the move/inc/cond_lt that belongs to a recognized
                # var-loop (already unrolled above at the loop-top offset).
                continue

            # Ownership id-walk unroll: literal pickups in place of the
            # move/pickup/setState/inc/cond_lt sequence.
            if off in oc_own_unroll:
                emit_ownership_walk_unroll(conv, oc_own_unroll[off], _remap,
                                           _oc_where)
                continue
            if off in oc_own_skip:
                continue

            # Sentence-stack run: last pushed runs first, each one drained
            # before the next is queued (see find_sentence_runs).
            if off in oc_sent_runs:
                run = oc_sent_runs[off][::-1]
                for k, s in enumerate(run):
                    vals = []
                    for key in ('verb', 'obj_a', 'obj_b'):
                        ref = s.get(key, {})
                        v = (mi64_obj_id if _is_var_me(ref)
                             else _var_literal(ref))
                        if key != 'verb' and v:
                            v = _remap(v)
                        vals.append(v & 0xFFFF)
                    verb, oa, ob = vals
                    conv.emit(OP_DO_SENTENCE_ARGS, verb & 0xFF,
                              oa & 0xFF, oa >> 8, ob & 0xFF, ob >> 8)
                    if k < len(run) - 1:
                        # wait / yield / wait: SC_002's startObject is
                        # deferred to the main loop, so the handler it
                        # starts gets its first quantum a tick AFTER the
                        # sentence script ends.  In SCUMM that quantum runs
                        # nested inside SC_002, so a doSentence the handler
                        # issues there (the flaming mass forwards to the
                        # fuse) is queued before waitForSentence can pass.
                        # One wait alone passed in that gap, queued the
                        # next sentence, and the handler's forward then
                        # overwrote it in the one-deep mailbox.
                        conv.emit(OP_WAIT)
                        conv.emit(WAIT_SENTENCE)
                        conv.emit(OP_YIELD)
                        conv.emit(OP_WAIT)
                        conv.emit(WAIT_SENTENCE)
                print(f"    {_oc_where}: {len(run)} doSentences emitted "
                      f"in SCUMM stack order")
                continue
            if off in oc_sent_skip:
                continue

            # --- stop ---
            if itype == 'stop':
                conv.emit(OP_STOP)

            # --- jump ---
            elif itype == 'jump':
                # If previous instruction was beginOverride, fold jump target
                # into the BEGINOVERRIDE skip address (ESC key handler).
                # NOTE: OP_BEGINOVERRIDE == 0x58 == 88, which is ALSO a valid
                # PRINT message id. A `print msg88 (14 03 58)` followed by a
                # 2-byte op (e.g. wait_message AE 01) and then a jump would make
                # bytecode[-3] == 0x58 spuriously true, folding the jump target
                # over the preceding op's bytes (SC_056 haggle crash: the
                # wait_message became 0xFB = unhandled opcode). A real, unpatched
                # BEGINOVERRIDE placeholder is always `58 00 00`, so require the
                # two operand bytes to still be the 0x0000 placeholder.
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

                # Emit: load var, load value, comparison, JZ
                # SCUMM semantics: jump when condition is FALSE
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
                # Suppress POOL remaps (>= POOL_BASE): a compare against a
                # non-stateful object id is never a real object comparison —
                # the literal is a verb/key/case/timer constant that collides
                # numerically with a non-stateful object's SCUMM id.  Remapping
                # it silently rewrites the constant and breaks the compare.
                # Stateful object compares (901 -> compact 22) stay below
                # POOL_BASE and remap normally.  See ls.py's cond_* handler.
                # SKIP the remap when the left operand just received a
                # getObjectOwner/getObjectState result — its RHS is an
                # owner/state constant, not an object id (see
                # _owner_state_result_key above).
                rlit = _var_literal(val_ref)
                _cmp_is_owner_state = (
                    _prev_owner_state_key is not None
                    and _var_cmp_key(var_ref) == _prev_owner_state_key)
                # EXCEPTION to the POOL suppression: Local[0] of an OC verb
                # handler.  SC_002 dispatches `startObject(objA, verb,
                # [objB, verb])`, so Local[0] IS objB by construction and a
                # literal compared against it is ALWAYS an object id — even
                # one that maps into the pool.  Without this, "use feather pen
                # with the red hot fire" compared Local[0] (= 40179) against
                # the raw SCUMM 179, fell through to "I have nothing important
                # to write." and never reached the fire's handler.  7 sites,
                # including obj 951's (the flaming mass) compares against the
                # pot and the fire, which gate the cannon.  The cases the
                # suppression exists for are all GLOBAL/LS scripts comparing
                # some OTHER local (SC_014's Local[1] dialogue verbs, room
                # 35's LS_202 Local[2] x-coords), so they are unaffected.
                _cmp_is_objb = (var_ref.get('type') == 'local'
                                and var_ref.get('id') == 0)
                # Likewise a global patches.json objid_globals declares to
                # hold an object: Zak's SC_015 passes the active sentence's
                # objects in Var[50]/[51], so OC 55 (blue crystal) tests
                # `Var[51] == 169` (the drop slot, a pool object): raw, it
                # never matched the clicked 40169 and the crystal fell
                # through to its teleport.
                _oc_room = next((int(p[3:]) for p in Path(oc_path).parts
                                 if p.startswith('LF_') and p[3:].isdigit()),
                                None)
                _cmp_is_objb = _cmp_is_objb or (
                    var_ref.get('type') == 'global'
                    and var_ref.get('id') in _game_config.objid_globals(_oc_room))
                # A var holding a getActorX result compares against a
                # COORDINATE, never an object id: skip the remap (which would
                # win over the scaling below, exactly as it did in ls.py
                # before the same carve-out landed there) and halve instead.
                _cmp_is_xcoord_var = (var_ref.get('type'),
                                      var_ref.get('id')) in _x_coord_vars
                # An engine var that cannot hold an object id (VAR_ROOM &c —
                # see opcodes.NON_OBJECT_ENGINE_VARS) keeps its RHS literal.
                if (rlit is not None and not _cmp_is_owner_state
                        and not _cmp_is_xcoord_var
                        and cmp_rhs_is_object_id(var_ref)):
                    remapped = _remap(rlit)
                    if remapped != rlit and (remapped < POOL_BASE
                                             or _cmp_is_objb):
                        val_ref = {'type': 'literal', 'value': remapped}
                if _cmp_is_xcoord_var and val_ref.get('type') == 'literal':
                    scaled = _scale_x(val_ref['value'])
                    if scaled != val_ref['value']:
                        print(f"    x-compare: {itype} vs {val_ref['value']}"
                              f" -> {scaled} (SCUMM64 units)")
                    val_ref = {'type': 'literal', 'value': scaled}
                # PREFLIGHT: validate BOTH operands before emitting either,
                # so a failed second load can't strand the first load on the
                # eval stack with no consumer.  See parallel fix in ls.py.
                if not (_emit_var_load_check(conv, var_ref) and
                        _emit_var_load_check(conv, val_ref)):
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 var_ref, val_ref)
                    continue
                if not _emit_var_load(conv, var_ref, as_value=
                        _cmp_operand_as_value(var_ref, val_ref)):
                    continue
                if not _emit_var_load(conv, val_ref, as_value=
                        _cmp_operand_as_value(val_ref, var_ref)):
                    continue
                conv.emit(cond_map[itype])
                conv.emit(OP_JZ)
                conv.emit_jump_fixup(inst['target'])

            elif itype == 'cond_zero':
                # SCUMM equalZero (opcode 0x28): jumpRelative(a == 0).
                # jumpRelative jumps when condition is FALSE, so jumps when a != 0.
                if not _emit_var_load(conv, inst['var']):
                    continue
                conv.emit(OP_JNZ)
                conv.emit_jump_fixup(inst['target'])

            elif itype == 'cond_not_zero':
                # SCUMM notEqualZero (opcode 0xA8): jumpRelative(a != 0).
                # jumpRelative jumps when condition is FALSE, so jumps when a == 0.
                if not _emit_var_load(conv, inst['var']):
                    continue
                conv.emit(OP_JZ)
                conv.emit_jump_fixup(inst['target'])

            # --- variable assignment ---
            elif itype == 'move':
                val = inst['value']
                result = inst['result']
                # Bit variable store: map to VM global (avoids ROM streaming issues)
                bid = _var_bit_id(result)
                if bid is not None:
                    set_val = _var_literal(val)
                    var_idx, bit_num = bit_to_var_and_bit(bid)
                    if var_idx > 255:
                        pass
                    elif set_val is not None:
                        emit_bit_write(conv, var_idx, bit_num, set_val)
                    elif _emit_var_load_check(conv, val):
                        emit_bit_write_var(conv, var_idx, bit_num,
                                           lambda: _emit_var_load(conv, val))
                    else:
                        print(f"    WARNING: Bit[{bid}] = {val} DROPPED — "
                              f"value not loadable")
                    continue
                # PREFLIGHT: see cond_* note above.
                if not (_emit_var_load_check(conv, val) and
                        _emit_var_store_check(conv, result)):
                    continue
                if not _emit_var_load(conv, val):
                    continue
                if not _emit_var_store(conv, result):
                    continue

            elif itype == 'add':
                result = inst['result']
                val = inst['value']
                # PREFLIGHT: see cond_* note above.
                if not (_emit_var_load_check(conv, result) and
                        _emit_var_load_check(conv, val) and
                        _emit_var_store_check(conv, result)):
                    continue
                if not _emit_var_load(conv, result):
                    continue
                if not _emit_var_load(conv, val):
                    continue
                conv.emit(OP_ADD)
                if not _emit_var_store(conv, result):
                    continue

            elif itype == 'subtract':
                result = inst['result']
                val = inst['value']
                # PREFLIGHT: see cond_* note above.
                if not (_emit_var_load_check(conv, result) and
                        _emit_var_load_check(conv, val) and
                        _emit_var_store_check(conv, result)):
                    continue
                if not _emit_var_load(conv, result):
                    continue
                if not _emit_var_load(conv, val):
                    continue
                conv.emit(OP_SUB)
                if not _emit_var_store(conv, result):
                    continue

            elif itype in ('and', 'or'):
                # SCUMM 0x17/0x57 `V = V & K` / `V = V | K`; see the ls.py twin.
                result = inst['result']
                if not (_emit_var_load_check(conv, result) and
                        _emit_var_load_check(conv, inst['value']) and
                        _emit_var_store_check(conv, result)):
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result)
                    continue
                _emit_var_load(conv, result)
                _emit_var_load(conv, inst['value'])
                conv.emit(OP_BAND if itype == 'and' else OP_BOR)
                _emit_var_store(conv, result)

            elif itype in ('multiply', 'divide'):
                # SCUMM 0x1B/0x5B `V = V op K`.  oc.py modelled neither, so
                # warn_dropped fired and the statement vanished — which is half
                # of every island-map beach exit's arrival-x formula
                # (`Var[100] = Var[100] * 4`).  Same shape as 'add'/'subtract'.
                #
                # OP_MUL/OP_DIV are SCUMM-exact int16 ops (vm/vm_fetch.s,
                # 2026-10-02); this used to guard against their old 8-bit
                # forms.  Only a literal zero divisor is still refused.
                result = inst['result']
                val = inst['value']
                _lit = _var_literal(val)
                if itype == 'multiply' and _lit == 0xFFFF:
                    # `V * -1` = SCUMM's abs() idiom; `0 - V` is exact and
                    # OP_SUB is a real 16-bit subtract.  See the ls.py twin.
                    if not (_emit_var_load_check(conv, result) and
                            _emit_var_store_check(conv, result)):
                        warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                     result)
                        continue
                    conv.emit(OP_LDI, 0, 0)
                    if not _emit_var_load(conv, result):
                        continue
                    conv.emit(OP_SUB)
                    if not _emit_var_store(conv, result):
                        continue
                    continue
                if itype == 'divide' and _lit == 0:
                    print(f"    WARNING: DROPPED divide at {_oc_where} offset "
                          f"{inst.get('offset')}: literal zero divisor")
                    continue
                if not (_emit_var_load_check(conv, result) and
                        _emit_var_load_check(conv, val) and
                        _emit_var_store_check(conv, result)):
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result)
                    continue
                if not _emit_var_load(conv, result):
                    continue
                if not _emit_var_load(conv, val):
                    continue
                conv.emit(OP_MUL if itype == 'multiply' else OP_DIV)
                if not _emit_var_store(conv, result):
                    continue

            elif itype == 'increment':
                gid = _var_global_id(inst['var'])
                if gid is not None and gid <= 255:
                    conv.emit(OP_INCG, gid)
                else:
                    lid = _var_local_id(inst['var'])
                    # Same storage rule as OP_LDL/OP_STL (util.local_ok).
                    # See ls.py increment for context — the old hardcoded cap
                    # silently dropped Local[4..6]++ in object verb scripts.
                    if local_ok(conv, lid):
                        conv.emit(OP_LDL, lid)
                        conv._emit_word_value(1)
                        conv.emit(OP_ADD)
                        conv.emit(OP_STL, lid)
                    elif not emit_var_step(conv, inst['var'], OP_ADD):
                        continue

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
                    elif not emit_var_step(conv, inst['var'], OP_SUB):
                        continue

            # --- print ---
            elif itype == 'print_ego':
                slot_color.line_ega(inst.get('parts', []), _var_literal)  # saveDefault
                text = None
                for part in inst.get('parts', []):
                    if part.get('sub') == 'text':
                        text = part.get('text', '')
                        break
                ts_emit = _text_slot.emitter(conv, inst, _classify_operand)
                if text is not None:
                    # Split on SCUMM wait markers (chr(0xFF))
                    segments = text.split(chr(0xFF))
                    for si, seg in enumerate(segments):
                        seg = seg.strip('`').strip()
                        if seg:
                            msg_id = conv.add_print_message(_parse_text(seg))
                            if ts_emit:
                                ts_emit()
                            if msg_id >= 256 or conv.wide_msg:
                                conv.emit(OP_MSGHI, (msg_id >> 8) & 0xFF)
                            conv.emit(OP_PRINTEGO_SCUMM)
                            conv.emit(msg_id & 0xFF)
                            if si < len(segments) - 1:
                                conv.emit(OP_WAIT)
                                conv.emit(WAIT_MESSAGE)
                elif ts_emit:
                    ts_emit()   # text-less: saveDefault

            elif (itype == 'print' and _game_config.has_label_font()
                  and _var_literal(inst.get('actor', {})) == 254):
                _glyph_print.lower_label_print(conv, inst, _classify_operand,
                                               glyph_defaults)
            elif itype == 'draw_box' and _game_config.has_label_font():
                _glyph_print.lower_draw_box(conv, inst, _classify_operand)
            elif itype == 'print':
                actor_ref = inst.get('actor', {})
                # Actor resolution mirrors ls._resolve_actor: VAR_EGO (Var[1])
                # is literal actor 1; another global rides OP_PRINT_BASE_VAR.
                # Variable actors used to be dropped here, silencing all 15
                # print(VAR_EGO, ...) OC lines game-wide -- e.g. part 4's
                # village exits, whose "That's not the church." preceded a
                # doSentence walk back toward the church path.
                actor_var = None
                actor_id = _var_literal(actor_ref)
                if actor_id is None:
                    gid = _var_global_id(actor_ref)
                    if is_fixed_ego(actor_ref):
                        actor_id = 1
                    elif gid is not None and gid <= 255:
                        actor_var = gid
                    else:
                        continue
                # Narrator colour (text_slot.SlotColor; ls.py twin).
                ega = slot_color.line_ega(inst.get('parts', []), _var_literal)
                if actor_id == 0xFF:
                    actor_id = _text_slot.SlotColor.narrator_byte(ega)
                text = None
                for part in inst.get('parts', []):
                    if part.get('sub') == 'text':
                        text = part.get('text', '')
                        break
                # Slot-0 position parts (ls.py twin; text_slot.py)
                ts_emit = _text_slot.emitter(conv, inst, _classify_operand)
                if text is not None:
                    # Split on SCUMM wait markers (chr(0xFF))
                    segments = text.split(chr(0xFF))
                    if not any(seg.strip('`').strip() for seg in segments):
                        # Empty Text(): v3 still saves the position (ls.py).
                        ts_quiet = _text_slot.emitter(
                            conv, inst, _classify_operand, consumer=False)
                        if ts_quiet:
                            ts_quiet()
                    for si, seg in enumerate(segments):
                        seg = seg.strip('`').strip()
                        if seg:
                            msg_id = conv.add_print_message(_parse_text(seg))
                            if ts_emit:
                                ts_emit()
                            if msg_id >= 256 or conv.wide_msg:
                                conv.emit(OP_MSGHI, (msg_id >> 8) & 0xFF)
                            if actor_var is None:
                                conv.emit(OP_PRINT_BASE)
                                conv.emit(actor_id)
                            else:
                                conv.emit(OP_PRINT_BASE_VAR)
                                conv.emit(actor_var)
                                conv.emit(0)    # var index hi
                            conv.emit(msg_id & 0xFF)
                            if si < len(segments) - 1:
                                conv.emit(OP_WAIT)
                                conv.emit(WAIT_MESSAGE)
                elif ts_emit:
                    ts_emit()   # text-less: saveDefault

            # --- script calls ---
            elif itype == 'start_script':
                script_ref = inst.get('script', {})
                script_id = _var_literal(script_ref)
                if script_id is None:
                    # Var-form startScript(VarN, [args]) — the script number
                    # is a runtime value.  Same arm as ls.py: stage args in
                    # Global[20..], push VarN, OP_START_SCRIPT_V routes
                    # N>=200 to the room LS table and N<200 to the global
                    # index.  This used to be a silent `continue`, which
                    # killed MI1's spyglass hint: the spyglass OC (Use /
                    # Look-at) runs `startScript(Var[242],[Local[0]])` and
                    # room 16's entry sets Var[242]=154.
                    if not _emit_var_load_check(conv, script_ref):
                        print(f"    WARNING: DROPPED var-form startScript in "
                              f"OC — unsupported script ref {script_ref}")
                        continue
                    if inst.get('recursive'):
                        print("    WARNING: recursive var-form startScript in "
                              "OC — OP_START_SCRIPT_V duplicate-kills at "
                              "runtime, instances will collapse")
                    args_list = inst.get('args', [])
                    if args_list:
                        for ai, arg_inst in enumerate(args_list):
                            if ai >= 5:
                                break
                            arg_val = _var_literal(arg_inst)
                            if arg_val is not None:
                                conv._emit_word_value(_remap_nonpool(arg_val))
                                conv.emit(OP_STG, ARG_BASE + ai)
                            elif _is_var_me(arg_inst):
                                conv._emit_word_value(mi64_obj_id)
                                conv.emit(OP_STG, ARG_BASE + ai)
                            elif _emit_var_load(conv, arg_inst):
                                conv.emit(OP_STG, ARG_BASE + ai)
                    else:
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, ARG_BASE)
                    _emit_var_load(conv, script_ref)
                    conv.emit(OP_START_SCRIPT_V)
                    print(f"    var-form startScript({script_ref}) → "
                          f"OP_START_SCRIPT_V")
                    continue
                if script_id in CLOSEUP_STARTSCRIPT_TO_ROOM:
                    room_id = CLOSEUP_STARTSCRIPT_TO_ROOM[script_id]
                    conv.emit(OP_LDROOM)
                    conv.emit(room_id)
                    conv.emit_word(0)
                    conv.emit_word(0)
                    continue
                args = inst.get('args', [])

                # Inline known global utility scripts (door open/close)
                # before trying OP_START_GLOBAL — avoids classOfIs/cutscene
                # conversion issues in global scripts 25/26.
                if script_id in GLOBAL_SCRIPT_SETSTATE and args:
                    arg_val = _var_literal(args[0])
                    if arg_val is not None:
                        remapped = _remap(arg_val)
                        new_state = GLOBAL_SCRIPT_SETSTATE[script_id]
                        conv.emit(OP_SETSTATE, remapped & 0xFF,
                                  (remapped >> 8) & 0xFF, new_state)
                        print(f"    Inlined global script {script_id} → setState({remapped}, {new_state})")
                        continue

                # Adopted room-local script — see ls.py / patches.json
                # "global_script_adopt".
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
                # PORTABLE OBJECT -> RUNTIME LS LOOKUP.
                # In SCUMM v5 script numbers >= 200 are ROOM-LOCAL: startScript(N)
                # means "LS_N of whatever room is loaded right now".  Baking the
                # home room's LS offset into OP_CALL is only sound when the handler
                # can only ever run in that room.  A pickupable object travels in
                # the inventory, so its handlers run wherever the player happens to
                # be — and OP_CALL's offset is interpreted against the CURRENT
                # room's script base (vm_rom.c OP_CALL: PC = the literal operand,
                # bank/rom_off = ROOM_SCRIPT_BANK).  The result is a jump to an
                # arbitrary offset in a foreign script image.
                #
                # Live example: the ghost feather (SCUMM 780, home room 75) does
                # startScript(200) to tickle the sleeping ghost's feet, but LS_200
                # runs in room 73.  Room 75 also has an LS_200, so is_local was
                # True and the OC baked CALL $004C — which in room 73 lands in the
                # middle of the ENTRY script.  Tickling did nothing.
                #
                # Route these through OP_START_SCRIPT_V instead, which scans the
                # CURRENT room's bundle LS table at runtime — exactly SCUMM's
                # semantics.  (Same fallback ls.py uses for global->local starts,
                # and the same one the `elif script_id >= 200` arm below already
                # used for OCs whose home room happened to lack the LS.)
                if is_local and script_id >= 200 and oc_portable:
                    print(f"    portable OC: startScript({script_id}) -> runtime "
                          f"room LS lookup (home-room offset would be wrong "
                          f"outside room of origin)")
                    is_local = False
                    is_forward = False
                if is_local or is_global or is_forward:
                    # SCUMM v5 startScript passes args via Globals 20..20+N-1.
                    # Emit EVERY provided arg (mirrors ls.py) — the callee's
                    # prologue (build_global_scripts.py) copies G20..→Local[0]..
                    # for the locals it reads. Emitting arg0 only silently broke
                    # multi-arg OC calls — notably the corroding-mug transfer:
                    # the mug OC verb-8 does startScript(66,[VAR_ME, Local[0]]),
                    # and script 66 needs Local[1] (the destination mug) or it
                    # prints "That wouldn't hold this stuff!". oc.py had never
                    # been brought to parity with ls.py here (same gap as the
                    # var-object classOfIs fix).
                    _coord_kinds = _coord_args_for(oc_path, script_id)
                    if args:
                        for ai, arg_inst in enumerate(args):
                            # Global[20..24], then the callee's arg_overflow
                            # slots (util.arg_stage_global); None = not passable.
                            _ag = arg_stage_global(script_id, ai)
                            if _ag is None:
                                break
                            arg_val = _var_literal(arg_inst)
                            # VAR_ME (global 7) inside an OC unambiguously
                            # means "this object" — substitute the OC's own
                            # id, like class_of_is/pickup_object2/do_sentence
                            # already do.  Reading Var[7] at runtime is a
                            # RACE: SCUMM64's deferred startObject dispatch runs
                            # the OC 1+ ticks after SC_002 sets Var[7]=objA,
                            # and SC_023's per-tick hover refresh rewrites
                            # Var[7] with the hovered object in between (in
                            # original SCUMM runObjectScript is nested-
                            # immediate, so nothing intervenes).  Symptom:
                            # mug→mug grog transfer passed (objB,objB) to
                            # SC_066 → always "They're both empty."
                            _arg_is_me = False
                            if arg_val is None and _is_var_me(arg_inst):
                                arg_val = scumm_id
                                _arg_is_me = True
                            if arg_val is not None:
                                # VAR_ME is a real object ref (full remap);
                                # a plain literal may be a coordinate/value
                                # colliding with a pool object id (skip pool).
                                # Coordinate/delta args (patches.json
                                # startscript_coord_args) are scaled instead —
                                # oc.py was never brought to parity with ls.py
                                # here, which is why the island-map screen
                                # transitions (object Walk-to handlers calling
                                # SC_034) shipped unscaled x deltas.
                                _ck = _coord_kinds.get(ai)
                                if _ck == 'x' and not _arg_is_me:
                                    conv._emit_word_value(_scale_x(arg_val))
                                elif _ck == 'dx' and not _arg_is_me:
                                    conv._emit_word_value(_scale_dx(arg_val))
                                elif _ck == 'y' and not _arg_is_me:
                                    conv._emit_word_value(_scale_y(arg_val))
                                else:
                                    remapped = (_remap(arg_val)
                                                if (_arg_is_me or ai in
                                                    callee_object_arg_indices(script_id))
                                                else (arg_val if ai in callee_room_arg_indices(script_id)
                                                      else _remap_nonpool(arg_val)))
                                    conv._emit_word_value(remapped)
                                conv.emit(OP_STG, _ag)
                            elif not _emit_var_load(conv, arg_inst):
                                continue
                            else:
                                conv.emit(OP_STG, _ag)
                    else:
                        # No args — clear Global[20] so called scripts see 0
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, ARG_BASE)
                    # Zero-fill up to the callee's prologue size — mirrors
                    # ls.py's start_script path: the prologue copies
                    # Global[20..20+N-1] unconditionally, and SCUMM treats
                    # unpassed args as 0; without the fill a short-staged
                    # site leaks stale Global[2x] into the callee's locals.
                    _staged = arg_stage_count(script_id, len(args)) if args else 1
                    for ai in range(_staged,
                                    conv.local_prologue_counts.get(script_id, 1)):
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, arg_stage_global(script_id, ai))
                    # Prologue-free callee — gated Global[20..] -> Local[0..]
                    # copy; see the same block in ls.py and the rationale in
                    # opcodes.py NO_PROLOGUE_SCRIPT_ARGC.
                    if is_global and script_id in NO_PROLOGUE_SCRIPTS:
                        for ai in range(_staged,
                                        NO_PROLOGUE_SCRIPT_ARGC[script_id]):
                            conv._emit_word_value(0)
                            conv.emit(OP_STG, ARG_BASE + ai)
                        conv._emit_word_value(1)
                        conv.emit(OP_STG, SCRIPT_ARGS_FLAG)
                    # RECURSIVE startScript (bit 0x40): skip the duplicate
                    # kill so same-id instances coexist — mirrors ls.py.
                    recursive = bool(inst.get('recursive'))
                    if not recursive:
                        conv.emit(OP_STOP_SCRIPT, script_id & 0xFF)  # Kill duplicate (SCUMM v5)
                    # NOTE: the non-recursive OC path has always emitted plain
                    # OP_CALL (never OP_CALL_BG) — keep that byte-identical;
                    # only recursive starts pick the new REC variants.
                    if recursive:
                        call_op = OP_CALL_BG_REC if inst.get('background') else OP_CALL_REC
                    else:
                        call_op = OP_CALL
                    if is_local:
                        conv.emit(call_op)
                        conv.emit_word(script_offsets[script_id])
                        conv.emit(script_id)
                    elif is_global:
                        if recursive:
                            print(f"    WARNING: recursive startScript(global "
                                  f"{script_id}) — instances will collapse "
                                  "(no OP_START_GLOBAL_REC)")
                        conv.emit(OP_START_GLOBAL)
                        conv.emit(script_id)
                    else:
                        conv.emit(call_op)
                        conv.startscript_fixups.append((len(conv.bytecode), script_id))
                        conv.emit_word(0)
                        conv.emit(script_id)
                        print(f"    Forward ref: startScript({script_id}) — will patch later")
                elif script_id >= 200:
                    # object->local startScript: an OC starting a ROOM-LOCAL
                    # script (200..255) that is NOT in THIS room's
                    # script_offsets, because it belongs to a DIFFERENT room.
                    # These were silently dropped.  The rope (SCUMM 95, room 8)
                    # installs the cannon fuse with startScript(250) — LS_250
                    # lives in room 19 — so "use rope with cannon" only renamed
                    # the rope and the fuse never appeared, blocking the cannon
                    # and all of part 2.
                    #
                    # Route the LITERAL id through the same runtime dispatch the
                    # var-form uses: push it and emit OP_START_SCRIPT_V, which
                    # scans the CURRENT room's bundle LS table at $0C20 for
                    # id >= 200 (vm_rom.c OP_START_SCRIPT_V).  Args travel via
                    # Global[20..] as every startScript variant does;
                    # duplicate-kill happens inside the opcode at runtime.
                    # This is the exact fallback ls.py has had since the SC_060
                    # Meathook scene — oc.py was never brought to parity (same
                    # gap as the multi-arg and var-object classOfIs fixes).
                    args_list = inst.get('args', [])
                    _coord_kinds = _coord_args_for(oc_path, script_id)
                    if args_list:
                        for ai, arg_inst in enumerate(args_list):
                            _ag = arg_stage_global(script_id, ai)
                            if _ag is None:
                                break
                            arg_val = _var_literal(arg_inst)
                            if arg_val is not None:
                                _ck = _coord_kinds.get(ai)
                                if _ck == 'x':
                                    conv._emit_word_value(_scale_x(arg_val))
                                elif _ck == 'dx':
                                    conv._emit_word_value(_scale_dx(arg_val))
                                elif _ck == 'y':
                                    conv._emit_word_value(_scale_y(arg_val))
                                elif ai in callee_room_arg_indices(script_id):
                                    conv._emit_word_value(arg_val)   # a room id travels raw
                                elif ai in callee_object_arg_indices(script_id):
                                    conv._emit_word_value(_remap(arg_val))
                                else:
                                    conv._emit_word_value(_remap_nonpool(arg_val))
                                conv.emit(OP_STG, _ag)
                            elif _is_var_me(arg_inst):
                                conv._emit_word_value(mi64_obj_id)
                                conv.emit(OP_STG, _ag)
                            elif _emit_var_load(conv, arg_inst):
                                conv.emit(OP_STG, _ag)
                    else:
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, ARG_BASE)
                    # Zero-fill up to the callee's prologue size — same reason as
                    # the is_local arm above: the callee's prologue (and the
                    # engine's vm_copy_args_to_locals) copy Global[20..] into
                    # Local[0..] unconditionally, so a short-staged site would
                    # leak stale Global[2x] into the callee's locals.  Only the
                    # home room's prologue table is known here; for the portable
                    # sites routed in from is_local that IS the right table, and
                    # for a genuinely foreign LS .get() falls back to 1 (no fill),
                    # which is what this arm did before.
                    _staged200 = (arg_stage_count(script_id, len(args_list))
                                  if args_list else 1)
                    for ai in range(_staged200,
                                    conv.local_prologue_counts.get(script_id, 1)):
                        conv._emit_word_value(0)
                        conv.emit(OP_STG, arg_stage_global(script_id, ai))
                    if inst.get('recursive'):
                        print(f"    WARNING: recursive startScript({script_id}) "
                              "routed through OP_START_SCRIPT_V (object->local) "
                              "— runtime duplicate-kill collapses instances")
                    conv._emit_word_value(script_id)   # push literal script_num
                    conv.emit(OP_START_SCRIPT_V)
                    print(f"    object→local startScript({script_id}) → "
                          f"OP_START_SCRIPT_V (runtime room LS table)")
                else:
                    print(f"    WARNING: DROPPED startScript({script_id}) in OC — "
                          f"not a global, not in this room's LS table, and < 200 "
                          f"so it cannot be a room-local id either")

            # --- actor operations ---
            elif itype == 'put_actor':
                actor_ref = inst.get('actor', {})
                x_ref = inst.get('x', {})
                y_ref = inst.get('y', {})
                actor_id = _var_literal(actor_ref)
                # VAR_EGO fast-path (mirror walk_actor_to below): SCUMM uses
                # Global[1] (VAR_EGO) for the player.  Without this, the
                # actor=Var[1] form falls out and the put_actor is dropped —
                # which broke the dock edge-exit's arrival placement
                # (`put_actor_in_room(ego,33); put_actor(ego, x, 132)`): the
                # transition fired but the ego kept its pre-exit position
                # instead of landing at the intended spot in room 33.
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1
                # x/y may be literal, global-var or local-var.  Requiring
                # literals here SILENTLY dropped the whole putActor whenever
                # SCUMM computed the arrival point — which is how every island
                # map screen enters: room 020's jungle OC is
                #   Var[100] = getActorX(ego)/10 ; Local[0] = 115 + Var[100]
                #   Var[100] = getActorX(ego)/24 ; Local[1] = 150 - Var[100]
                #   putActorInRoom(ego,2) ; putActor(ego, Local[0], Local[1])
                # With the putActor gone the ego kept its room-020 position on
                # arrival, landed in room 2's sea boxes, and the entry script's
                # `getActorWalkBox(ego) > 8` picked BOAT mode on foot — which
                # makes the village/clearing/fort hotspots untouchable.
                # Mirrors ls.py's operand handling exactly.
                a_op = _classify_operand(actor_ref)
                x_op = _classify_operand(x_ref)
                y_op = _classify_operand(y_ref)
                if a_op[0] is None or x_op[0] is None or y_op[0] is None:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 actor_ref)
                    continue
                # Guardrail: skip SCUMM scratch actors (see ls.py).
                if a_op[0] == 'lit' and a_op[1] >= MAX_ACTOR_ID:
                    print(f"    Warning: skipping put_actor(actor={a_op[1]}, ...) "
                          f"in OC — actor >= MAX_ACTOR_ID ({MAX_ACTOR_ID})")
                    continue
                # Stage locals BEFORE composing the opcode (staging emits LDL+STG).
                a_op = _stage_lvar_to_gvar(*a_op, scratch_global=CONV_SCRATCH_0)
                x_op = _stage_x_operand(x_op, x_ref)
                y_op = _stage_lvar_to_gvar(*y_op, scratch_global=CONV_SCRATCH_2)
                if a_op[0] is None or x_op[0] is None or y_op[0] is None:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 actor_ref)
                    continue

                opcode = OP_PUTACT_BASE
                if a_op[0] != 'lit':
                    opcode |= 0x80
                if x_op[0] != 'lit':
                    opcode |= 0x40
                if y_op[0] != 'lit':
                    opcode |= 0x20
                # 0x2E = DELAY and 0xAE = WAIT are reserved by the VM
                # dispatcher; promote a literal x to a scratch global so bit 6
                # flips to a reachable encoding.  See the ls.py twin.
                if opcode in (OP_DELAY, OP_WAIT) and x_op[0] == 'lit':
                    sx = _scale_x(x_op[1])
                    conv.emit(OP_LDI, sx & 0xFF, (sx >> 8) & 0xFF)
                    conv.emit(OP_STG, CONV_SCRATCH_1)
                    x_op = ('gvar', CONV_SCRATCH_1)
                    opcode |= 0x40

                conv.emit(opcode)
                _emit_byte_operand(*a_op)
                _emit_word_operand(*x_op, scale_fn=_scale_x)
                _emit_word_operand(*y_op, scale_fn=_scale_y)

            elif itype == 'put_actor_in_room':
                # Edge-exit idiom: `put_actor_in_room(ego, dest); follow_camera(ego)`
                # is how SCUMM rooms exit when you walk off-screen — SCUMM64's
                # FOLLOWCAM (vm_rom.c) queues a room change to the followed
                # actor's room when it differs from the current one.  oc.py
                # used to DROP this op, so object-based edge exits silently
                # died (room 83 cu-dock → room 33 in Part 1: FOLLOWCAM saw
                # ego still in room 83 and did nothing).  Mirror ls.py's four
                # opcode forms; actor/room may each be literal or global var.
                actor_ref = inst.get('actor', {})
                room_ref = inst.get('room', {})
                a_lit = _var_literal(actor_ref)
                a_gid = _var_global_id(actor_ref)
                r_lit = _var_literal(room_ref)
                r_gid = _var_global_id(room_ref)
                if a_lit is not None and a_lit >= MAX_ACTOR_ID:
                    print(f"    Warning: skipping put_actor_in_room(actor={a_lit}, ...) "
                          f"in OC — actor >= MAX_ACTOR_ID ({MAX_ACTOR_ID})")
                    continue
                if r_lit is not None and r_lit != 0 and r_lit not in conv.known_room_ids():
                    print(f"    Warning: skipping put_actor_in_room(..., room={r_lit}) "
                          f"in OC — room not in rooms_dir")
                    continue
                if a_lit is not None and r_lit is not None:
                    conv.emit(OP_PUTACTINROOM, a_lit, r_lit)
                elif a_gid is not None and r_lit is not None:
                    conv.emit(OP_PUTACTINROOM_V, a_gid & 0xFF, 0, r_lit)
                elif a_lit is not None and r_gid is not None:
                    conv.emit(OP_PUTACTINROOM_LV, a_lit, r_gid & 0xFF, 0)
                elif a_gid is not None and r_gid is not None:
                    conv.emit(OP_PUTACTINROOM_VV, a_gid & 0xFF, 0, r_gid & 0xFF, 0)
                else:
                    print(f"    Warning: skipping put_actor_in_room — unsupported "
                          f"operands (actor={actor_ref}, room={room_ref})")
                    continue

            elif itype == 'walk_actor_to':
                actor_ref = inst.get('actor', {})
                x_ref = inst.get('x', {})
                y_ref = inst.get('y', {})
                actor_id = _var_literal(actor_ref)
                # VAR_EGO fast-path: SCUMM uses Global[1] (VAR_EGO) for ego
                # references, e.g. obj 445's archway-pan cutscene in r034.
                # Without this, the actor=Var[1] form falls out of conversion
                # and the walk is silently dropped.
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1
                # Same operand shape as put_actor: literal / global / local.
                a_op = _classify_operand(actor_ref)
                x_op = _classify_operand(x_ref)
                y_op = _classify_operand(y_ref)
                if a_op[0] is None or x_op[0] is None or y_op[0] is None:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 actor_ref)
                    continue
                a_op = _stage_lvar_to_gvar(*a_op, scratch_global=CONV_SCRATCH_0)
                x_op = _stage_x_operand(x_op, x_ref)
                y_op = _stage_lvar_to_gvar(*y_op, scratch_global=CONV_SCRATCH_2)
                if a_op[0] is None or x_op[0] is None or y_op[0] is None:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 actor_ref)
                    continue

                opcode = OP_WALKTO_BASE
                if a_op[0] != 'lit':
                    opcode |= 0x80
                if x_op[0] != 'lit':
                    opcode |= 0x40
                if y_op[0] != 'lit':
                    opcode |= 0x20
                # 0x5E (GETACTROOM) and 0x7E (STR_GETCHAR) are reserved, and
                # they are exactly WALKTO with a literal actor + var x.  Escape
                # by promoting the ACTOR to a var (0xDE / 0xFE).  Promoting y
                # instead lands on 0x7E, which the VM reads as a 1-byte opcode
                # and the PC desyncs — see the long ls.py comment.
                if opcode in (OP_GETACTROOM, OP_STR_GETCHAR):  # 0x5E, 0x7E
                    # actor is necessarily literal here: a var actor would have
                    # set bit 0x80, lifting the opcode out of that range.
                    conv.emit(OP_LDI, a_op[1] & 0xFF, (a_op[1] >> 8) & 0xFF)
                    conv.emit(OP_STG, CONV_SCRATCH_0)
                    a_op = ('gvar', CONV_SCRATCH_0)
                    opcode |= 0x80

                # Instruction-size override for adjust_message_ids:
                # literal actor -> 6 bytes, var actor -> 7.
                conv.colliding_opcode_sizes[len(conv.bytecode)] = (
                    7 if a_op[0] != 'lit' else 6)
                assert opcode not in (OP_GETACTROOM, OP_STR_GETCHAR), (
                    f"WALKTO resolved to reserved opcode {opcode:#04x} — "
                    f"var-actor promotion failed")
                conv.emit(opcode)
                _emit_byte_operand(*a_op)
                _emit_word_operand(*x_op, scale_fn=_scale_x)
                _emit_word_operand(*y_op, scale_fn=_scale_y)

            elif itype == 'animate_actor':
                # animateCostume(actor, anim) — port of ls.py's emit, var
                # forms included (0x80 = var actor, 0x40 = var anim).  The
                # literal/literal bytes are unchanged.  MI1's 77 OC
                # animateCostume(VAR_EGO, n) sites take the var-actor form
                # (plan M2.10): turn commands
                # 244-251 set the ego's facing; chores < 244 (reach/stand)
                # post VM_ANIM_PENDING, which the sprite ego ignores until its
                # costume bakes them (sprite_rom.s), so they are inert today.
                a = _classify_operand(inst.get('actor', {}))
                n = _classify_operand(inst.get('anim', {}))
                if a[0] is not None:
                    a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
                if n[0] is not None:
                    n = _stage_lvar_to_gvar(*n, scratch_global=CONV_SCRATCH_1)
                if a[0] is None or n[0] is None:
                    print(f"    WARNING: DROPPED animateCostume at {_oc_where} "
                          f"offset {off} — operand not representable")
                else:
                    opcode = OP_ANIMCOSTUME_BASE
                    if a[0] != 'lit':
                        opcode |= 0x80
                    if n[0] != 'lit':
                        opcode |= 0x40
                    conv.emit(opcode)
                    _emit_byte_operand(*a)
                    _emit_byte_operand(*n)

            elif itype == 'actor_ops':
                ops = inst.get('ops', [])
                unhandled = []
                actor_ref = inst.get('actor', {})
                actor_is_ego = (not _game_config.ego_dynamic() and
                                (_var_global_id(actor_ref) == 1 or
                                 _var_literal(actor_ref) == 1))
                for op in ops:
                    sb = op.get('sub', 0) & 0x1F
                    if sb == 2 and actor_is_ego:
                        sx = _var_literal(op.get('a1', {}))
                        sy = _var_literal(op.get('a2', {}))
                        if sx is not None and sy is not None:
                            conv.emit(OP_WALKSPEED, sx & 0xFF, sy & 0xFF)
                            print(f"    actor_ops setWalkSpeed(ego, {sx}, {sy})")
                            continue
                    if sb == 0x01 and (_game_config.scumm_version() >= 5 or
                                       _game_config.dialect_flag('oc_actor_costume')):
                        # Costume(n): ls.py's emit, literal or variable (the
                        # VM reads it with vm_fetch_byte_param(0x80)).  v5, and
                        # v3/v4 games declaring dialect.oc_actor_costume (Loom:
                        # room 12's log, object 322, dresses the ego in CO_019).
                        # MI1 has 12 of these skipped and its replays pass on that.
                        ta = _stage_lvar_to_gvar(*_classify_operand(actor_ref),
                                                 scratch_global=CONV_SCRATCH_0)
                        t1 = _stage_lvar_to_gvar(*_classify_operand(op.get('val', {})),
                                                 scratch_global=CONV_SCRATCH_1)
                        if None not in (ta[0], t1[0]):
                            emit_start = len(conv.bytecode)
                            conv.emit(OP_ACTOROPS_BASE | (0x80 if ta[0] != 'lit' else 0))
                            _emit_byte_operand(*ta)
                            conv.emit(0x01 | (0x80 if t1[0] != 'lit' else 0))
                            _emit_byte_operand(*t1)
                            conv.colliding_opcode_sizes[emit_start] = \
                                len(conv.bytecode) - emit_start
                            print(f"    actor_ops Costume({op.get('val')})")
                            continue
                    if sb == 0x05:
                        # TalkAnimNr(start, stop) — ls.py's TALKANIM emit:
                        # ACTOROPS actor, sub 5 (| 0x80 / 0x40 per var
                        # operand), then one byte operand each (1 B literal,
                        # 2 B global index).  The VM stores the pair per actor
                        # (vm_fetch.s vm_actor_talkanim); the message pump
                        # posts them as talk chores (plan_planted_chore_
                        # sequences.md §4.3).  Locals are staged first, so
                        # the LDL/STG bytes precede the opcode.
                        ta = _stage_lvar_to_gvar(*_classify_operand(actor_ref),
                                                 scratch_global=CONV_SCRATCH_0)
                        t1 = _stage_lvar_to_gvar(*_classify_operand(op.get('a1', {})),
                                                 scratch_global=CONV_SCRATCH_1)
                        t2 = _stage_lvar_to_gvar(*_classify_operand(op.get('a2', {})),
                                                 scratch_global=CONV_SCRATCH_2)
                        if None not in (ta[0], t1[0], t2[0]):
                            emit_start = len(conv.bytecode)
                            conv.emit(OP_ACTOROPS_BASE | (0x80 if ta[0] != 'lit' else 0))
                            _emit_byte_operand(*ta)
                            conv.emit(0x05 | (0x80 if t1[0] != 'lit' else 0)
                                      | (0x40 if t2[0] != 'lit' else 0))
                            _emit_byte_operand(*t1)
                            _emit_byte_operand(*t2)
                            # ACTOROPS is variable-length: size it for
                            # adjust_message_ids (CONTRIBUTING.md converter invariant).
                            conv.colliding_opcode_sizes[emit_start] = \
                                len(conv.bytecode) - emit_start
                            print(f"    actor_ops TalkAnimNr({op.get('a1')}, {op.get('a2')})")
                            continue
                    unhandled.append(op)
                if unhandled:
                    ops_str = ', '.join(str(o) for o in unhandled)
                    print(f"    Warning: actor_ops skipped in OC: {ops_str}")

            # --- object operations ---
            elif itype == 'set_state':
                obj_ref = inst.get('obj', {})
                state_ref = inst.get('state', {})
                obj_val = _var_literal(obj_ref)
                state_val = _var_literal(state_ref)
                # VAR_ME (global 7) inside an OC unambiguously means "this
                # object" — substitute the OC's own SCUMM id (same rationale
                # as class_of_is / pickup_object2 / start_script args: the OC
                # runs DEFERRED, and SC_023's hover refresh rewrites Var[7]
                # before it executes).  The live victim: the bar mugs' PickUp
                # `pickupObject(n); setState(VAR_ME, 0)` — the hide missed its
                # mug and stray-stomped whatever id Var[7] held (the
                # deserted-bar "mugs appear on pickup" inversion).
                if obj_val is None and _is_var_me(obj_ref):
                    obj_val = scumm_id
                if obj_val is not None and state_val is not None:
                    remapped = _remap(obj_val)
                    conv.emit(OP_SETSTATE, remapped & 0xFF, (remapped >> 8) & 0xFF, state_val)
                elif obj_val is None and state_val is not None:
                    if _emit_var_load(conv, obj_ref):
                        conv.emit(OP_SETSTATE_VAR, state_val)

            elif itype == 'draw_object':
                # SCUMM v3/v4 drawObject(obj, x, y) — repositions an object's
                # hit-box at runtime. v5 sub-form 0x02 (state-only) is rerouted
                # to SETSTATE. MI1's metaroom forest (room 58) uses this to
                # place path/scenery objects per pseudo-room.
                obj_ref = inst.get('obj', {})
                obj_val = _var_literal(obj_ref)
                if obj_val is None:
                    # Variable object id (computed frame id) — animation loops
                    # reference the frame-object by a local var.  drawObject ==
                    # putState(obj,1) + draw, so load the obj var and emit
                    # SETSTATE_VAR(STATE_DRAWOBJ) — $FD applies state 1 AND clears
                    # the same-bbox frame family the way ScummVM's o5_drawObject
                    # does.  See ls.py / gfx/conv_drawfamily.s for the rationale.
                    #
                    # The var-form REPOSITION (x != 255) goes through
                    # OP_DRAW_OBJECT_V instead — kept in lockstep with ls.py's
                    # copy of this branch.  No shipped OC uses it today, but a
                    # missing ls/oc parity arm is this converter's most common
                    # bug shape (walkActorToObject, getDist, putActor, the
                    # cannon fuse's startScript...), so it is emitted here too
                    # rather than left as a silent drop for the next metaroom.
                    _vx = _var_literal(inst.get('x', {}))
                    _vy = _var_literal(inst.get('y', {}))
                    if _vx is not None and _vx != 0xFF and _vy is not None:
                        if _emit_var_load(conv, obj_ref):
                            _mx = _scale_x(_vx * 8)
                            conv.emit(OP_DRAW_OBJECT_V, 0xFF, 0xFF, _mx & 0xFF,
                                      (_mx >> 8) & 0xFF, (_vy * 8) & 0xFF)
                    elif _emit_var_load(conv, obj_ref):
                        # drawObject(VAR_ME, image N) opens a door/panel to
                        # state N (MI2 room 72's bone panels: Push draws state
                        # 2, Walk to needs 2).  Only state 1 (or none) is the
                        # $FD draw + sweep; it set 1 whatever N was.
                        _vs = (_var_literal(inst.get('state', {}))
                               if 'x' not in inst else None)
                        conv.emit(OP_SETSTATE_VAR,
                                  _vs if _vs is not None and _vs != 1
                                  else STATE_DRAWOBJ)
                elif 'x' not in inst and 'state' in inst:
                    # v5 sub-op 0x02 — state-only. Treat as SETSTATE.
                    state_val = _var_literal(inst.get('state', {}))
                    if state_val is not None:
                        remapped = _remap(obj_val)
                        conv.emit(OP_SETSTATE, remapped & 0xFF,
                                  (remapped >> 8) & 0xFF, state_val)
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
                        # xpos==255 = "draw in place, keep position": putState(obj,1)
                        # + addToDrawQue (DRAW the image, don't move it).  Emitting a
                        # reposition scaled 255 -> x=1020 (the Meathook cage bug), so
                        # this used to be dropped.  The faithful equivalent is
                        # SETSTATE(obj, 1): SCUMM64's setState path blits the object
                        # image (objimg_draw_object) and leaves the hotspot put —
                        # wiring bytecode-driven background animations onto the
                        # object-image system.  See ls.py.
                        # STATE_DRAWOBJ ($FD) = state 1 + same-bbox family clear
                        # (opcodes.py / gfx/conv_drawfamily.s).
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

            elif itype == 'get_object_state':
                # getObjectState as a standalone push (used in conditions)
                obj_ref = inst.get('obj', {})
                result_ref = inst.get('result', {})
                obj_val = _var_literal(obj_ref)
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
                # Mark result var so the next comparison keeps its state
                # constant un-remapped.
                if result_ref:
                    _owner_state_result_key = _var_cmp_key(result_ref)

            elif itype == 'if_not_state':
                # ifNotState(obj, state, target): jump to target if getState(obj) != state
                obj_ref = inst.get('obj', {})
                state_ref = inst.get('state', {})
                obj_val = _var_literal(obj_ref)
                state_val = _var_literal(state_ref)
                # ifNotState(obj, state, target): SCUMM jumps when state MATCHES
                # SCUMM64: GETSTATE; LDI S; NE; JZ → NE=0 when match → JZ jumps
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
                state_ref = inst.get('state', {})
                obj_val = _var_literal(obj_ref)
                state_val = _var_literal(state_ref)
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
                result_ref = inst.get('result', {})
                obj_val = _var_literal(obj_ref)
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
                # Mark result var so the next comparison keeps its owner
                # constant (OWNER_ROOM=15) un-remapped.
                if result_ref:
                    _owner_state_result_key = _var_cmp_key(result_ref)

            elif itype in ('pickup_object2', 'pickup_object'):   # v4 0x50 / v5 0x25 (+room, unused)
                obj_ref = inst.get('obj', {})
                obj_val = _var_literal(obj_ref)
                # In verb handlers, Var[7] holds the active object (SCUMM ID).
                # Use the known SCUMM64 remapped ID instead of reading at runtime,
                # since VM_VERB_OBJECT contains the SCUMM ID (not remapped).
                if obj_val is None and _var_global_id(obj_ref) == 7 and conv.is_verb_script:
                    remapped = _remap(scumm_id)
                    if remapped <= 255:
                        conv.emit(OP_PICKUP)
                        conv.emit(remapped & 0xFF)
                    else:
                        conv.emit(OP_LDI, remapped & 0xFF, (remapped >> 8) & 0xFF)
                        conv.emit(OP_PICKUP_VAR)
                elif obj_val is not None:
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
                obj_ref = inst.get('obj', {})
                # ScummV5Reader uses 'script' for the verb/entry type
                verb_ref = inst.get('verb', inst.get('script', {}))
                obj_val = _var_literal(obj_ref)
                verb_val = _var_literal(verb_ref)
                # VAR_ME is this object (as classOfIs below).  MI2's wharf
                # paths 257/262 run their own verb 29 (SC_078, Kate's arrest)
                # as startObject(VAR_ME, 29); a variable object fell through
                # every branch and the call vanished with no warning.
                if obj_val is None and _is_var_me(obj_ref):
                    obj_val = scumm_id
                if obj_val is None:
                    # Variable object (rooms 14/15: startObject(Local[0], v),
                    # also silently dropped until 2026-11-22): args, obj, verb
                    # on the stack -> OP_STARTOBJ_V, as ls.py does.
                    args = inst.get('args', [])
                    argc = 0
                    for arg in args:
                        if not _emit_var_load(conv, arg):
                            break
                        argc += 1
                    if (argc == len(args) and _emit_obj_load(conv, obj_ref, _remap)
                            and _emit_var_load(conv, verb_ref)):
                        conv.emit(OP_STARTOBJ_V, argc)
                    else:
                        print(f"    WARNING: startObject({obj_ref}, {verb_ref}) in "
                              f"obj {scumm_id}: unresolved, dropped")
                elif obj_val is not None and verb_val is not None:
                    # Config-driven inline startObject handlers (per-game
                    # rules in patches.json "startobject_inline").
                    if try_inline_startobject(conv, obj_val, verb_val, inst,
                                              _remap(obj_val), _var_literal):
                        pass
                    else:
                        remapped = _remap(obj_val)
                        args = inst.get('args', [])
                        if args:
                            # startObject WITH args → OP_STARTOBJ_V so the VM
                            # writes the args to the comm area ($CFC0-$CFC5) for
                            # the started slot's local init.  Mirrors ls.py.
                            # Object-id args must be remapped (e.g. the meat
                            # 331→20 that the dogs' verb-80 forwards to LS_201's
                            # Local[0]); without this the bare OP_STARTOBJ form
                            # dropped the arg entirely and LS_201 saw garbage.
                            argc = 0
                            for arg in args:
                                lit = _var_literal(arg)
                                if lit is not None:
                                    conv._emit_word_value(_remap(lit))
                                    argc += 1
                                elif _emit_var_load(conv, arg):
                                    argc += 1
                                else:
                                    print(f"    startObject({obj_val},{verb_val}): "
                                          f"arg {arg} unresolved, stopping at {argc}")
                                    break
                            conv._emit_word_value(remapped)
                            conv._emit_word_value(verb_val)
                            conv.emit(OP_STARTOBJ_V, argc)
                        else:
                            conv.emit(OP_STARTOBJ)
                            conv.emit_word(remapped)
                            conv.emit(verb_val)
                elif obj_val is not None and verb_ref:
                    # startObject(obj_literal, VAR_verb, [args]) — forward with a
                    # VARIABLE verb. Cable 604/605's 0xFF default forwards to
                    # cable 602 as startObject(602, Local[1]=verb, [Local[0],
                    # Local[1]]); the verb is a Local, so the literal-only path
                    # above dropped the whole call → STOP → "use chicken with
                    # cable <right segment>" did nothing. Emit OP_STARTOBJ_V with
                    # args + obj + verb pushed (verb on top of stack).
                    remapped = _remap(obj_val)
                    args = inst.get('args', [])
                    argc = 0
                    ok = True
                    for arg in args:
                        lit = _var_literal(arg)
                        if lit is not None:
                            conv._emit_word_value(_remap(lit))
                            argc += 1
                        elif _emit_var_load(conv, arg):
                            argc += 1
                        else:
                            ok = False
                            print(f"    startObject({obj_val}, var-verb): "
                                  f"arg {arg} unresolved, dropping")
                            break
                    if ok:
                        conv._emit_word_value(remapped)      # obj
                        if _emit_var_load(conv, verb_ref):   # variable verb (top)
                            conv.emit(OP_STARTOBJ_V, argc)
                            print(f"    startObject({obj_val}, var-verb, "
                                  f"{argc} args) → OP_STARTOBJ_V")
                        else:
                            print(f"    startObject({obj_val}, var-verb): "
                                  f"verb unresolved, dropped")

            # --- class operations ---
            elif itype == 'class_of_is':
                obj_ref = inst.get('obj', {})
                classes = inst.get('classes', [])
                obj_val = _var_literal(obj_ref)
                # VAR_ME (global 7) inside an OC unambiguously means "this
                # object" — substitute the OC's own SCUMM id. Without this,
                # classOfIs(VAR_ME,...) (the var-form opcode 0x9D, e.g. the
                # cake's OPEN) leaves obj_val=None and the true branch gets
                # dropped as dead code below.
                if obj_val is None and _is_var_me(obj_ref):
                    obj_val = scumm_id
                resolved = False
                class_val = None
                # All OC class args observed in MI1 are literals — no
                # need for the SC_008-style backscan helper here.
                scumm_cls_vals = [_var_literal(c) for c in classes]
                mi64_cls_vals = [
                    remap_class_byte(cv) if cv is not None else None
                    for cv in scumm_cls_vals
                ]
                # Corroding-mug dynamic classes (12/18) live in a RAM array, not
                # the static ROM table (util.py, "Corroding-mug dynamic object classes").
                # In an OC, route ONLY a LITERAL mug (e.g. the mug's own LookAt,
                # classOfIs(VAR_ME→24,[12])) to the array.  A VARIABLE classOfIs
                # in an OC tests an ARBITRARY second object — the mug verb-8 and
                # barrel verb-8 do classOfIs(Local[0],[140]) = "is the OTHER
                # object an intact mug?", and Local[0] can be a barrel/pot/vase.
                # Reading the 5-entry mug array at (other_obj - 24) would be an
                # out-of-bounds read for a non-mug (USE mug WITH barrel → array
                # index 356 → garbage → false "that wouldn't hold this stuff").
                # So variables fall through to the runtime OP_CLASSOFIS (static
                # ROM) "is it a mug" gate; the corrosion-aware checks happen in
                # SC_066/067 (ls.py), where the variable is a KNOWN mug.
                obj_mi64 = _remap(obj_val) if obj_val is not None else None
                if (len(classes) == 1 and scumm_cls_vals[0] is not None
                        and 'target' in inst):
                    cv0 = scumm_cls_vals[0]
                    base0 = cv0 & 0x7F
                    if is_dyn_mug_class(base0, obj_mi64, is_var=False):
                        emit_dyn_class_read(conv, obj_ref, obj_mi64, False, base0)
                        conv.emit(OP_JZ if dyn_class_branch_is_jz(base0, cv0)
                                  else OP_JNZ)
                        conv.emit_jump_fixup(inst['target'])
                        print(f"    Binary OC: mug dyn-class read (literal) obj={obj_mi64} class={base0}")
                        continue
                if obj_val is not None and classes:
                    class_val = scumm_cls_vals[0]
                    # Actor class of a literal actor (mirrors ls.py).
                    if (class_val is not None and len(classes) == 1
                            and emit_actor_class_query(conv, obj_val,
                                                       class_val)):
                        resolved = True
                        print(f"    Binary OC: classOfIs({obj_val},"
                              f"[{class_val}]) → OP_ACTOR_CLASS query")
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
                            print(f"    Binary OC: classOfIs({obj_val},[{class_val}]) no bit mapping")
                if not resolved:
                    # Try runtime OP_CLASSOFIS when the class values are known
                    # and we can push the object id — either a literal, or a
                    # variable (e.g. the corroding-mug puzzle's barrel, which
                    # does classOfIs(Local[0],[140]); Local[0] is the mug passed
                    # in via doSentence). OP_CLASSOFIS pops the object id from the
                    # stack, so a variable works as well as a literal. Before
                    # this branch existed, a var-object classOfIs left obj_val
                    # None and the true branch was dropped as "always false",
                    # silently killing USE-mug-WITH-barrel. NOTE: eval_classofis
                    # reads the STATIC ROM class table — a setClass on a variable
                    # object (script 65's setClass(Local[0],[12]) corrosion) is
                    # NOT observed at runtime.
                    classes_ok = bool(classes) and all(cv is not None for cv in mi64_cls_vals)
                    obj_pushed = False
                    if classes_ok:
                        if obj_val is not None:
                            # A LITERAL obj must be remapped (SCUMM→SCUMM64): the
                            # class table is keyed by SCUMM64 ids, so pushing the
                            # raw id asks about a different object entirely.
                            # ls.py has always done this; the OC twin had not.
                            conv._emit_word_value(obj_mi64)  # push literal obj_id
                            obj_pushed = True
                        elif _emit_var_load(conv, obj_ref):
                            obj_pushed = True   # push variable obj_id
                    if obj_pushed:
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
                        if obj_val is None:
                            obj_desc = obj_ref
                        elif obj_val != obj_mi64:
                            obj_desc = f"{obj_val}→{obj_mi64}"
                        else:
                            obj_desc = obj_val
                        print(f"    Binary OC: runtime OP_CLASSOFIS obj={obj_desc} classes=[{remap_str}]")
                        # ls.py parity: a VARIABLE object cannot resolve
                        # to a packed class bit, so the opcode above read the
                        # STATIC ROM row — stale for every class class_alloc
                        # gave a runtime bit.  Patch it from the bits.
                        _ov = classofis_bit_override(
                            conv, obj_ref, obj_val, scumm_cls_vals,
                            class_bit_map, _remap, label='Binary OC')
                        if _ov:
                            print(f"      + runtime class-bit override over "
                                  f"{_ov} candidate(s)")
                    elif 'target' in inst:
                        # Fallback: skip true branch entirely (always false)
                        conv.emit(OP_JMP)
                        conv.emit_jump_fixup(inst['target'])
                        conv._skip_until_scumm_offset = inst['target']
                        continue
                    else:
                        conv.emit(OP_LDI)
                        conv.emit_word(0)
                if 'target' in inst:
                    # Polarity (mirrors ls.py): for the bit-map (resolved) path,
                    # emit_bit_read pushes 1 when the class IS set, so a "is NOT
                    # class N" check (class byte bit 7 clear, e.g. [6]) must take
                    # its branch when the bit is set → JNZ; "is class N" (bit 7
                    # set, e.g. [134]) branches when clear → JZ. The runtime
                    # OP_CLASSOFIS path bakes polarity into the class byte itself
                    # and always returns the truth value, so it uses JZ.
                    if resolved and class_val is not None and not (class_val & 0x80):
                        conv.emit(OP_JNZ)
                    else:
                        conv.emit(OP_JZ)
                    conv.emit_jump_fixup(inst['target'])

            elif itype == 'set_class':
                obj_ref = inst.get('obj', {})
                classes = inst.get('classes', [])
                obj_val = _var_literal(obj_ref)
                # VAR_ME → this object's SCUMM id (same rationale as class_of_is).
                if obj_val is None and _is_var_me(obj_ref):
                    obj_val = scumm_id
                is_var = obj_val is None
                obj_mi64 = _remap(obj_val) if obj_val is not None else None
                # An actor target: a literal actor id or a variable (VAR_ME
                # resolved above is this OC's object, never an actor).
                _actor_tgt = (is_actor_target(obj_ref) if obj_val is None
                              else obj_val < _game_config.num_actors())
                if classes:
                    for cls_ref in classes:
                        class_val = _var_literal(cls_ref)
                        if class_val is None:
                            if _actor_tgt and emit_actor_class(conv, obj_ref,
                                                               cls_ref):
                                print(f"    Binary OC: setClass({obj_ref}, "
                                      f"var-class {cls_ref}) → OP_ACTOR_CLASS "
                                      f"(var); other classes DROPPED")
                                continue
                            print(f"    WARNING: Binary OC setClass({obj_val}, "
                                  f"var-class {cls_ref}) DROPPED — non-literal "
                                  f"class, no storage path")
                            continue
                        # Actor classes 0/20-22 (mirrors ls.py): the engine's
                        # per-actor state (VM_ACTOR_CLASS).
                        _actor_op = (_actor_tgt and is_actor_class_byte(class_val)
                                     and emit_actor_class(conv, obj_ref,
                                                          class_val))
                        if _actor_op:
                            print(f"    Binary OC: setClass({obj_ref},"
                                  f"[{class_val}]) → OP_ACTOR_CLASS")
                            if obj_val is None:
                                continue
                        if class_val == 0 and obj_val is not None:
                            # Class 0 = clear all class data (mirrors ls.py).
                            _is_actor = obj_val < _game_config.num_actors()
                            cleared = emit_class_clear_all(
                                conv, obj_val, obj_mi64, class_bit_map,
                                _is_actor)
                            print(f"    Binary OC: setClass({obj_val},[0]) → "
                                  f"clear all: bits {cleared}"
                                  + ("" if _is_actor else " + untouchable clear"))
                            continue
                        # SCUMM: class >= 0x80 = SET, class < 0x80 = CLEAR
                        base_class = class_val & 0x7F
                        set_val = 1 if (class_val & 0x80) else 0
                        # Corroding-mug dynamic classes (12/18) → RAM array;
                        # handles BOTH the variable mug (was dropped) and a
                        # literal mug.
                        if is_dyn_mug_class(base_class, obj_mi64, is_var):
                            emit_dyn_class_write(conv, obj_ref, obj_mi64,
                                                 is_var, base_class, class_val)
                            print(f"    Binary OC: mug dyn-class write "
                                  f"class={base_class} {'SET' if set_val else 'CLEAR'}")
                            continue
                        # Sentence-preposition tier (SCUMM classes 1..4) —
                        # mirrors ls.py.  The OC twin matters here: the
                        # spyglass (OC 80/843) and the cake (OC 31/893) earn
                        # their tier in an object script, not a room script,
                        # and this is exactly the "check the other converter"
                        # parity gap that has bitten repeatedly.
                        if is_prep_class(base_class, obj_val):
                            slot = emit_prep_class_write(conv, obj_val,
                                                         base_class, set_val)
                            print(f"    Binary OC: setClass({obj_val},"
                                  f"[{class_val}]) → preposition overlay slot "
                                  f"{slot} class {base_class} "
                                  f"{'SET' if set_val else 'CLEAR'}")
                            continue
                        if obj_val is None:
                            # Variable object with a bit-mapped class: emit one
                            # conditional bit write per object this room TESTS
                            # with the class (mirrors ls.py — see
                            # opcodes.emit_var_class_bit_write).
                            cands = [o for o in conv.var_class_candidates.get(
                                         base_class, [])
                                     if (o, base_class) in class_bit_map]
                            if cands:
                                for cand in cands:
                                    var_idx, bit_num = class_bit_map[(cand, base_class)]
                                    emit_var_class_bit_write(
                                        conv,
                                        lambda: _emit_var_load(conv, obj_ref),
                                        _remap(cand), var_idx, bit_num,
                                        set_val)
                                print(f"    Binary OC: setClass(var-obj "
                                      f"{obj_ref}, [{class_val}]) → conditional "
                                      f"class-bit write on {cands} "
                                      f"{'SET' if set_val else 'CLEAR'}")
                                continue
                            print(f"    WARNING: Binary OC setClass(var-obj "
                                  f"{obj_ref}, [{class_val}]) DROPPED — non-literal "
                                  f"object, no storage path")
                            continue
                        # (Actor classes 20/21/22 never have a bit: the
                        # OP_ACTOR_CLASS above carried them, as in ls.py.)
                        bit_found = False
                        for try_key in [(obj_val, class_val), (obj_val, base_class),
                                        (obj_val, 0x80 | base_class)]:
                            if try_key in class_bit_map:
                                var_idx, bit_num = class_bit_map[try_key]
                                emit_bit_write(conv, var_idx, bit_num, set_val)
                                bit_found = True
                                break
                        # Class 24 (untouchable) ALSO needs the SETSTATE
                        # sentinel so the engine's runtime touchability mask
                        # tracks the toggle (mirrors ls.py — the bit only
                        # feeds classOfIs reads). Was missing here until
                        # 2026-06-11: OC-side untouchable toggles (e.g.
                        # obj 602 room 48) were silently dropped.
                        if base_class == 24:
                            remapped = _remap(obj_val)
                            sentinel = 0xFE if set_val else 0xFF
                            conv.emit(OP_SETSTATE, remapped & 0xFF,
                                      (remapped >> 8) & 0xFF, sentinel)
                            print(f"    Binary OC: setClass({obj_val},[{class_val}]) → "
                                  f"SETSTATE({remapped}, 0x{sentinel:02X}) "
                                  f"{'SET' if set_val else 'CLEAR'} untouchable"
                                  + (" (+class-bit write)" if bit_found else ""))
                            continue
                        if bit_found or _actor_op:
                            continue
                        if class_val in CLASS_REMAP:
                            print(f"    Binary OC: setClass({obj_val},[{class_val}]) → DROP "
                                  f"(synthetic class, build-time only; "
                                  f"{class_val}→SCUMM64 {CLASS_REMAP[class_val]})")
                            continue
                        # Fail loud: a non-synthetic class with no storage bit
                        # is the drugged-meat failure shape — the write is
                        # silently lost and every later classOfIs reads stale
                        # static data. class_alloc.py should have allocated
                        # this pair; if it's set-only it may be benign, but
                        # say so in the build log either way.
                        print(f"    WARNING: Binary OC setClass({obj_val},"
                              f"[{class_val}]) DROPPED — class {base_class} "
                              f"has no storage bit (not synthetic/24/mapped; "
                              f"run scumm2mi64.class_alloc and check its "
                              f"report)")

            # --- room transitions ---
            elif itype == 'load_room':
                room_ref = inst.get('room', {})
                room_val = _var_literal(room_ref)
                if room_val is not None:
                    # Room 0 is SCUMM's blank-screen sentinel and is NOT in
                    # known_room_ids() — ls.py has always excepted it, oc.py
                    # did not, so an OC's loadRoom(0) was dropped here.
                    if room_val != 0 and room_val not in conv.known_room_ids():
                        print(f"    Warning: skipping load_room({room_val}) in OC "
                              f"— room not in rooms_dir")
                        continue
                    assert room_val != LDROOM_ROOM_VAR, \
                        f"load_room({room_val}) collides with LDROOM_ROOM_VAR"
                    conv.emit(OP_LDROOM)
                    conv.emit(room_val)
                    # Sentinel = "preserve actor state" (see ls.py for rationale).
                    conv.emit_word(0xFFFF)
                    conv.emit_word(0xFFFF)
                else:
                    # VARIABLE room — ls.py parity, see its load_room branch.
                    # Stage the value into a scratch global and let the Bank-18
                    # body resolve LDROOM_ROOM_VAR.
                    if not _emit_var_load(conv, room_ref):
                        print(f"    WARNING: DROPPED load_room(var) in OC — "
                              f"operand not representable in MI64 bytecode")
                        continue
                    conv.emit(OP_STG, LDROOM_VAR_SCRATCH)
                    conv.emit(OP_LDROOM)
                    conv.emit(LDROOM_ROOM_VAR)
                    conv.emit_word(0xFFFF)
                    conv.emit_word(0xFFFF)
                    print(f"    load_room(var) in OC -> LDROOM_ROOM_VAR via "
                          f"Global[{LDROOM_VAR_SCRATCH}]")

            elif itype == 'load_room_with_ego':
                obj_ref = inst.get('obj', {})
                room_ref = inst.get('room', {})
                x_ref = inst.get('x', {})
                y_ref = inst.get('y', {})
                room_val = _var_literal(room_ref)
                x_val = _var_literal(x_ref)
                y_val = _var_literal(y_ref)
                if room_val is not None:
                    if room_val not in conv.known_room_ids():
                        print(f"    Warning: skipping load_room_with_ego(..., room={room_val}) "
                              f"in OC — room not in rooms_dir")
                        continue
                    # SCUMM loadRoomWithEgo: spawn at object's walk position,
                    # then walk ego to (x, y).  Match ls.py's correct handling.
                    obj_val = _var_literal(obj_ref)
                    walk_pos = conv.lookup_object_walk_pos(obj_val) if obj_val else None
                    if walk_pos:
                        sx = _scale_x(walk_pos[0])
                        sy = _scale_y(walk_pos[1])
                    else:
                        sx, sy = 80, 60  # fallback
                    # Stage the walk destination for the LDROOM below.  This
                    # used to write SCUMM globals 252/253 for game.c to read
                    # back; both are _global_remap TARGETS (SCUMM Var[142] ->
                    # 252, Var[144] -> 253), so the mailbox aliased live game
                    # state — Var[144] being MI1's banana counter.  See the
                    # ls.py twin and vm_rom.c's OP_SET_EGO_WALKTO.
                    if x_val is not None and x_val >= 0 and y_val is not None and y_val >= 0:
                        wx = _scale_x(x_val)
                        wy = _scale_y(y_val)
                        conv.emit(OP_SET_EGO_WALKTO)
                        conv.emit_word(wx)
                        conv.emit_word(wy)
                    conv.emit(OP_LDROOM)
                    conv.emit(room_val)
                    # Spawn-from-obj sentinel: 0xFFFE in spawn_x tells the
                    # engine to defer ego positioning to AFTER the entry
                    # script runs (matching ScummVM's getObjectXYPos call
                    # at the end of o5_loadRoomWithEgo). Critical for
                    # metarooms: e.g. forest pseudo-room 218 moves path 668
                    # to game x=148 via drawObject; the static OBHD walk_x
                    # (21) is the wrong place to spawn ego.
                    if obj_val is not None and obj_val != 0:
                        conv.emit_word(0xFFFE)        # sentinel
                        # Remap: the engine resolves this arrival object in the
                        # TARGET room's bundle, which stores SCUMM64 (remapped) ids.
                        # Was latent when doors were identity-mapped (>= old
                        # MAX_OBJECTS); the whole-game compaction (2026-07-26)
                        # moves them (e.g. door 322 -> 113), so an un-remapped
                        # arg no longer matches the bundle -> loadRoomWithEgo
                        # fails and the room won't load.
                        conv.emit_word(_remap(obj_val))
                    else:
                        conv.emit_word(sx)
                        conv.emit_word(sy)

            # --- waits ---
            elif itype == 'wait_message':
                conv.emit(OP_WAIT)
                conv.emit(WAIT_MESSAGE)

            elif itype == 'wait_for_actor' and not _WAIT_FOR_ACTOR_WAITS:
                pass    # v3 0x3B is a NOP in this game (ScummVM o3_waitForActor: Loom)

            elif itype in ('wait_actor', 'wait_for_actor'):
                # wait_actor: the 0xAE sub-op; wait_for_actor: v3's own 0x3B
                # (game.json dialect wait_for_actor_waits; Indy3) — same wait.
                actor_ref = inst.get('actor', {})
                actor_id = _var_literal(actor_ref)
                # VAR_EGO fast-path (Global[1]) — same rationale as walk_actor_to.
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1
                if actor_id is not None:
                    conv.emit(OP_WAIT)
                    conv.emit(WAIT_ACTOR)
                    conv.emit(actor_id)
                else:
                    emit_popped_actor(conv, actor_ref, OP_WAIT, WAIT_ACTOR)

            elif itype == 'wait_camera':
                conv.emit(OP_WAIT)
                conv.emit(WAIT_CAMERA)

            elif itype in ('wait_sentence', 'wait_for_sentence'):
                # ScummVM o5_wait SO_WAIT_FOR_SENTENCE / v3 o3_waitForSentence:
                # block until the dispatched sentence completes (see ls.py).
                conv.emit(OP_WAIT)
                conv.emit(WAIT_SENTENCE)

            elif itype == 'stop_object_script':
                # No VM op yet (see ls.py); dropped loudly.
                print(f"    WARNING: DROPPED stop_object_script at {_oc_where} "
                      f"offset {inst.get('offset')}: no VM op "
                      f"(obj {_var_literal(inst.get('obj', {}))})")

            # --- camera ops (e.g. obj 445 archway-pan cutscene in r034) ---
            elif itype in ('pan_camera', 'set_camera'):
                # setCameraAt(x): instant camera reposition (SCUMM 0x32,
                # SCUMM64 0x38 to avoid OP_SETOWN collision).  VM handler
                # writes VM_SETCAMERA_X + sets VM_PENDING_SETCAMERA for the
                # next game-loop tick.  A variable x goes through the eval
                # stack (see ls.py twin); it used to be dropped silently.
                cam_op = OP_PANCAMERA if itype == 'pan_camera' else OP_SETCAMERA
                x_ref = inst.get('x', {})
                x_val = _var_literal(x_ref)
                if x_val is not None:
                    conv.emit(cam_op)
                    conv.emit_word(_scale_x(x_val))
                elif not emit_camera_x_var(
                        conv, cam_op, x_ref,
                        scumm_units=copied_from_scumm_scale_x(
                            insts, next(k for k, i in enumerate(insts)
                                        if i is inst), x_ref)):
                    raise ValueError(f"{itype}: unsupported x operand {x_ref}")

            elif itype == 'set_screen':
                # setScreen(top, bottom): VM op 0x74.  See ls.py twin
                # for the rationale (SCUMM64 toggles only room_fullscreen).
                top_val = _var_literal(inst.get('top', {}))
                bot_val = _var_literal(inst.get('bottom', {}))
                if top_val is not None and bot_val is not None:
                    conv.emit(OP_SETSCREEN, top_val & 0xFF, bot_val & 0xFF)

            elif itype == 'follow_camera':
                actor_ref = inst.get('actor', {})
                actor_id = _var_literal(actor_ref)
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1
                if actor_id is not None:
                    conv.emit(OP_FOLLOWCAM, actor_id & 0xFF)
                else:
                    emit_popped_actor(conv, actor_ref, OP_FOLLOWCAM)

            elif itype == 'room_ops':
                # Supported sub-ops: 1 = roomScroll(min_x, max_x), 3 = setScreen
                # (top, bottom).  Other sub-ops (palette, etc.) silently skipped.
                sub = inst.get('sub')
                if (sub & 0x1F) == 1:
                    a = _var_literal(inst.get('a', {}))
                    b = _var_literal(inst.get('b', {}))
                    if a is not None and b is not None:
                        conv.emit(OP_ROOMSCROLL)
                        conv.emit_word(_scale_x(a))
                        conv.emit_word(_scale_x(b))
                elif (sub & 0x1F) == 3:
                    a = _var_literal(inst.get('a', {}))
                    b = _var_literal(inst.get('b', {}))
                    if a is not None and b is not None:
                        conv.emit(OP_SETSCREEN, a & 0xFF, b & 0xFF)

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

            elif itype == 'break_here':
                conv.emit(OP_YIELD)

            elif itype == 'delay':
                frames_ref = inst.get('frames', {})
                frames_val = _var_literal(frames_ref)
                if frames_val is not None:
                    conv.emit(OP_DELAY)
                    conv.emit_word(frames_val)

            # --- cutscene --- (arg staged into Global[20]; see
            # emit_cutscene_begin in opcodes.py)
            elif itype == 'cutscene':
                emit_cutscene_begin(conv, inst)

            elif itype == 'end_cutscene':
                emit_cutscene_end(conv)

            elif itype == 'begin_override':
                conv.emit(OP_BEGINOVERRIDE)
                conv.emit_word(0)  # placeholder, filled by following jump

            elif itype == 'end_override':
                conv.emit(OP_ENDOVERRIDE)

            # --- bit variables ---
            elif itype == 'set_bit':
                bit_ref = inst.get('bit', {})
                val_ref = inst.get('value', {})
                bit_val = _var_literal(bit_ref)
                set_val = _var_literal(val_ref)
                if bit_val is not None and set_val is not None:
                    var_idx, bit_num = bit_to_var_and_bit(map_bit(bit_val))
                    if var_idx <= 255:
                        emit_bit_write(conv, var_idx, bit_num, set_val)

            # --- expression ---
            elif itype == 'expression':
                result = inst.get('result', {})
                ops = inst.get('ops', [])
                # PREFLIGHT the store before emitting any operand code.
                # Without it, a store this converter cannot express (an
                # unmapped SCUMM global > 255) still emitted the whole
                # arithmetic chain and then dropped only _emit_var_store —
                # leaving the computed value stranded on the eval stack with
                # no consumer.  ls.py has had this check since the same class
                # of bug bit local scripts.
                if not _emit_var_store_check(conv, result):
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result)
                    continue

                # X-coordinate scaling already applied by _scale_x_chains().

                # Simple expression: push operands, apply op, store
                stack = []
                ok = True
                for eop in ops:
                    if eop['op'] == 'load':
                        stack.append(eop['val'])
                    elif eop['op'] == 'embedded':
                        # Embedded opcode inside expression (sub-op 0x06)
                        # Execute the opcode and push VAR_RESULT
                        emb_inst = eop.get('inst', {})
                        emb_type = emb_inst.get('type', '')
                        if emb_type == 'get_random':
                            max_ref = emb_inst.get('max', {})
                            max_val = _var_literal(max_ref)
                            if max_val is not None:
                                # Emit OP_RAND + OP_LDI(N+1) + OP_MOD for proper 0..N range
                                conv.emit(OP_RAND, max_val & 0xFF, (max_val >> 8) & 0xFF)
                                mod_val = max_val + 1
                                conv.emit(OP_LDI, mod_val & 0xFF, (mod_val >> 8) & 0xFF)
                                conv.emit(OP_MOD)
                                stack.append('__on_stack__')
                            else:
                                ok = False; break
                        elif emb_type in ('get_actor_x', 'get_actor_y'):
                            # getActorX/Y inside an expression.  ls.py has had
                            # this since 2026-06-03 (room 42's swim loop); oc.py
                            # did not, so every island-map arrival coordinate
                            # was dropped: room 020's jungle OC computes
                            # `Var[100] = getActorX(ego)/10` before building the
                            # room-2 landing point, and without it the ego was
                            # placed from a stale Var[100].
                            #
                            # OP_GETACTX/Y yield and push the 16-bit result on
                            # resume — safe only with an empty eval stack at the
                            # yield.  In practice getActorX is the deepest
                            # (first) operand, so the stack is empty here.
                            op_lit = (OP_GETACTX if emb_type == 'get_actor_x'
                                      else OP_GETACTY)
                            op_var = (OP_GETACTX_V if emb_type == 'get_actor_x'
                                      else OP_GETACTY_V)
                            if stack:
                                print(f"    Warning: {emb_type} in expression with "
                                      f"non-empty eval stack — dropped")
                                ok = False; break
                            a_emb = _classify_operand(emb_inst.get('actor', {}))
                            if a_emb[0] == 'lit':
                                conv.emit(op_lit, a_emb[1] & 0xFF)
                            elif a_emb[0] == 'gvar':
                                conv.emit(op_var, a_emb[1] & 0xFF, 0)
                            elif a_emb[0] == 'lvar':
                                # Stage Local -> Global[0], then var-form.
                                # Keep stage+consume adjacent (shared scratch).
                                if not _stage_local_as_global_scratch(
                                        conv, a_emb[1], CONV_SCRATCH_0):
                                    ok = False; break
                                conv.emit(op_var, CONV_SCRATCH_0, 0)
                            else:
                                print(f"    Warning: {emb_type} unresolvable actor — dropped")
                                ok = False; break
                            stack.append('__on_stack__')
                        else:
                            print(f"    Warning: unsupported embedded opcode in expression: {emb_type}")
                            ok = False; break
                    elif eop['op'] in ('add', 'sub', 'mul', 'div'):
                        if len(stack) >= 2:
                            right = stack.pop()
                            left = stack.pop()
                            # Non-commutative stack-ordering fix: see the long
                            # comment in ls.py's expression handler.
                            op_map = {'add': OP_ADD, 'sub': OP_SUB,
                                      'mul': OP_MUL, 'div': OP_DIV}
                            non_commutative = eop['op'] in ('sub', 'div')
                            right_on_stack = right in ('__on_stack__', '__result__')
                            left_fresh = left not in ('__on_stack__', '__result__')
                            if non_commutative and right_on_stack and left_fresh:
                                conv.emit(OP_STG, CONV_SCRATCH_2)
                                if not _emit_var_load(conv, left, as_value=True):
                                    ok = False; break
                                conv.emit(OP_LDG, CONV_SCRATCH_2)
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
                    if stack[-1] not in ('__result__', '__on_stack__'):
                        if not _emit_var_load(conv, stack[-1], as_value=True):
                            continue
                    _emit_var_store(conv, result)

            # --- get_actor_x / get_actor_y ---
            # The actor is a VARIABLE at every OC call site in MI1
            # (`getActorX(VAR_EGO)`), and the literal-only guard that used to
            # stand here dropped the whole query with no warning — so the
            # compare that follows read whatever the SENTENCE SCRIPT last left
            # in VAR_RESULT.  The Scumm Bar curtain (obj 334) is exactly that
            # shape: its Walk-to handler picks which side of the curtain to
            # step to from `getActorX(ego) < 320`, and with the query gone it
            # tested VAR_RESULT = 15 (OWNER_ROOM, left by SC_002), always took
            # the "coming from the left" branch, and walked the ego back
            # RIGHT across the camera-pan threshold the click had just carried
            # it over — the bar scrolled left and then straight back right.
            # Three actor forms, same as the embedded-expression path above
            # and as ls.py's handler.  3 OC sites game-wide (r028 curtain,
            # r085 bridge, r002 crack).
            elif itype in ('get_actor_x', 'get_actor_y'):
                op_lit = OP_GETACTX if itype == 'get_actor_x' else OP_GETACTY
                op_var = (OP_GETACTX_V if itype == 'get_actor_x'
                          else OP_GETACTY_V)
                actor_ref = inst.get('actor', {})
                result_ref = inst.get('result', {})
                kind, aval = _classify_operand(actor_ref)
                emitted = bool(result_ref) and _emit_var_store_check(conv, result_ref)
                if emitted:
                    if kind == 'lit':
                        conv.emit(op_lit, aval & 0xFF)
                    elif kind == 'gvar':
                        conv.emit(op_var, aval & 0xFF, 0)
                    elif kind == 'lvar':
                        # Stage Local -> Global[0], then the var form.  Keep
                        # stage and consume adjacent: shared scratch.
                        emitted = _stage_local_as_global_scratch(
                            conv, aval, CONV_SCRATCH_0)
                        if emitted:
                            conv.emit(op_var, CONV_SCRATCH_0, 0)
                    else:
                        emitted = False
                if emitted:
                    _emit_var_store(conv, result_ref)
                    if itype == 'get_actor_x':
                        # This var now holds an X COORDINATE in SCUMM64 units —
                        # see _x_coord_vars.
                        _x_coord_vars.add((result_ref.get('type'),
                                           result_ref.get('id')))
                else:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result_ref, actor_ref)

            # --- get_actor_costume → OP_GETACTCOSTUME (ls.py parity) ---
            # ls.py gained this on 2026-09-11; oc.py never did, so the query was
            # dropped (only a warn_dropped) and the compare after it read a
            # STALE VAR_RESULT.  The Monkey Island map's four beach Walk-to
            # handlers (rooms 2/3/5/6) are that shape — `if
            # (getActorCostume(VAR_EGO) == 4)` tells "rowed here" (boat
            # costume) from "walked here", and only the rowed branch records
            # the boat's beach in Var[142].  With the query gone the boat was
            # parked wherever Var[0] happened to say, so room 1's EN (`Var[142]
            # == VAR_ROOM`) left the rowboat untouchable on the beach you
            # landed on.  Same three actor forms as get_actor_x above.
            elif itype == 'get_actor_costume':
                actor_ref = inst.get('actor', {})
                result_ref = inst.get('result', {})
                kind, aval = _classify_operand(actor_ref)
                emitted = bool(result_ref) and _emit_var_store_check(conv, result_ref)
                if emitted:
                    if kind == 'lit':
                        conv.emit(OP_GETACTCOSTUME, aval & 0xFF)
                    elif kind == 'gvar':
                        conv.emit(OP_GETACTCOSTUME_V, aval & 0xFF, 0)
                    elif kind == 'lvar':
                        emitted = _stage_local_as_global_scratch(
                            conv, aval, CONV_SCRATCH_0)
                        if emitted:
                            conv.emit(OP_GETACTCOSTUME_V, CONV_SCRATCH_0, 0)
                    else:
                        emitted = False
                if emitted:
                    _emit_var_store(conv, result_ref)
                else:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result_ref, actor_ref)

            # --- getActorMoving → OP_GETACTMOVING (wait-for-result).
            # Was constant-0 stub; see ls.py for context.
            # --- getActorWalkBox → OP_GETACTWALKBOX (5th ls/oc parity gap).
            # oc.py listed this under "misc skipped ops", so an OC handler
            # that opens `getActorWalkbox(VAR_EGO) -> Var[0]` and branches on
            # it read whatever the SENTENCE SCRIPT last left in VAR_RESULT.
            # Room 18's strong branch and sturdy stump are exactly that shape
            # (`if (Var[0] <= 4) tie the rope else "I can't reach that from
            # here."`), so tying a rope worked or not depending on which
            # getObjectOwner SC_002 happened to run last.
            elif itype == 'get_actor_walkbox':
                actor_ref = inst.get('actor', {})
                result_ref = inst.get('result', {})
                actor_id = _var_literal(actor_ref)
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1          # Var[1] = VAR_EGO
                if actor_id is not None and result_ref:
                    conv.emit(OP_GETACTWALKBOX, actor_id)
                    _emit_var_store(conv, result_ref)
                elif result_ref and emit_popped_actor(conv, actor_ref,
                                                      OP_GETACTWALKBOX):
                    _emit_var_store(conv, result_ref)
                else:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result_ref, actor_ref)

            # --- get_actor_facing → OP_GETACTFACING (ls.py parity).
            # See ls.py's handler for the SCUMM old-direction semantics; the
            # conversion itself is svc_getactor query 7.  OC handlers reach
            # this for `getActorFacing(<literal>)`; a var actor uses the
            # 0xC5 form via the global index, matching get_actor_moving's
            # shape here (OC handlers have no local-staging helper).
            elif itype == 'get_actor_facing':
                actor_ref = inst.get('actor', {})
                result_ref = inst.get('result', {})
                actor_id = _var_literal(actor_ref)
                gid = _var_global_id(actor_ref)
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1              # Var[1] = VAR_EGO
                if result_ref and actor_id is not None:
                    conv.emit(OP_GETACTFACING, actor_id & 0xFF)
                    _emit_var_store(conv, result_ref)
                elif result_ref and gid is not None:
                    conv.emit(OP_GETACTFACING_V, gid & 0xFF, 0)
                    _emit_var_store(conv, result_ref)
                else:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result_ref, actor_ref)

            elif itype == 'get_actor_moving':
                actor_ref = inst.get('actor', {})
                result_ref = inst.get('result', {})
                actor_id = _var_literal(actor_ref)
                if actor_id is not None and result_ref:
                    conv.emit(OP_GETACTMOVING, actor_id)
                    _emit_var_store(conv, result_ref)

            # --- getScriptRunning → OP_IS_SCRIPT_RUNNING ---
            elif itype == 'get_script_running':
                script_ref = inst.get('script', {})
                result_ref = inst.get('result', {})
                script_id = _var_literal(script_ref)
                if script_id is not None and result_ref:
                    conv.emit(OP_IS_SCRIPT_RUNNING, script_id & 0xFF)
                    _emit_var_store(conv, result_ref)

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

            # --- getVerbEntrypoint → OP_GET_VERB_ENTRY (mirrors ls.py) ---
            # Critical for the inventory "use X with Y" swap-bounce idiom: an
            # object's USE handler does getVerbEntrypoint(otherObj, 8) and, if
            # the other object has a handler, re-dispatches via doSentence so
            # the TARGET object's verb script runs.  Room 48's rubber chicken
            # (391) uses exactly this to reach the cable's crossing handler —
            # previously dropped here, collapsing the handler to a bare STOP so
            # "use chicken with cable" did nothing.
            elif itype == 'get_verb_entrypoint':
                obj_ref = inst.get('obj', {})
                verb_ref = inst.get('verb', {})
                result_ref = inst.get('result', {})
                if result_ref and _emit_var_store_check(conv, result_ref):
                    if _emit_obj_load(conv, obj_ref, _remap) and _emit_var_load(conv, verb_ref):
                        conv.emit(OP_GET_VERB_ENTRY)
                        _emit_var_store(conv, result_ref)


            # --- saveVerbs / restoreVerbs / deleteVerbs -> OP_SAVE_VERBS ---
            elif itype == 'save_restore_verbs':
                # ScummVM o5_saveRestoreVerbs: save (sub 1) tags every verb a..b
                # that is not already saved with save id c and hides it; restore
                # (sub 2) un-tags the ones tagged c; delete (sub 3) kills them.
                # SCUMM64 keeps the save id in the slot's hi-colour byte, high
                # nibble (VERB_TABLE_HICOLOR; text-verb games), and the
                # personality treats a tagged verb as hidden.  Indy3's SC_021 /
                # SC_022 / SC_023 hide and restore the interface around every
                # cutscene with it.  Gated per game (patches.json
                # verb_save_restore.enabled): MI1's nine sites stay dropped
                # until its replays gate them.
                _sv_sub = inst.get('sub'); _sv_a = _var_literal(inst.get('a', {}))
                _sv_b = _var_literal(inst.get('b', {})); _sv_c = _var_literal(inst.get('c', {}))
                if not _game_config.verb_save_restore():
                    print(f"    WARNING: DROPPED save_restore_verbs at {_oc_where} offset "
                          f"{inst.get('offset')}: patches.json verb_save_restore disabled")
                elif _sv_sub not in (1, 2, 3) or None in (_sv_a, _sv_b, _sv_c) \
                        or not (0 < _sv_c <= 15):
                    print(f"    WARNING: DROPPED save_restore_verbs at {_oc_where} offset "
                          f"{inst.get('offset')}: needs literal a/b/c with save id 1..15 "
                          f"(sub {_sv_sub}, {_sv_a}, {_sv_b}, {_sv_c})")
                else:
                    conv.emit(OP_SAVE_VERBS, _sv_sub, _sv_a & 0xFF, _sv_b & 0xFF, _sv_c & 0xFF)

            # --- do_sentence: queue a sentence for the sentence processor ---
            elif itype == 'do_sentence' and \
                    _var_literal(inst.get('verb', {})) == 0xFE:
                emit_sentence_stop(conv)    # keeps Var[107]; see opcodes.py
            elif itype == 'do_sentence':
                verb_ref = inst.get('verb', {})
                obj_a_ref = inst.get('obj_a', {})
                obj_b_ref = inst.get('obj_b', {})
                # Remap literal object IDs
                obj_a_lit = _var_literal(obj_a_ref)
                if obj_a_lit is not None:
                    obj_a_ref = {'type': 'literal', 'value': _remap(obj_a_lit)}
                obj_b_lit = _var_literal(obj_b_ref)
                if obj_b_lit is not None:
                    obj_b_ref = {'type': 'literal', 'value': _remap(obj_b_lit)}
                # In SCUMM, doSentence obj_b is often Var[7] = VAR_ME, which in
                # an OBJECT verb handler is *this object*.  We previously mapped
                # it to Global[22] (VM_VERB_OBJECT), but that register is VOLATILE
                # — any intervening verb dispatch overwrites it.  The rubber
                # chicken's USE swap-bounce, `doSentence(8, cable, VAR_ME)`, reads
                # it AFTER a getVerbEntrypoint yield, during which a
                # startObject(cable,90) clobbers $CC4C to the cable — so obj2
                # arrived as the cable, not the chicken, and cable 602's
                # `obj2==chicken` gate failed ("I don't think that will get me
                # anywhere").  Since VAR_ME in this handler is statically known,
                # emit the handler's own object id as a literal.
                gid_b = _var_global_id(obj_b_ref)
                if gid_b == 7:
                    obj_b_ref = {'type': 'literal', 'value': mi64_obj_id}
                # Set the game's live sentence globals (game.json
                # "sentence_vars": MI1 Var[107..109], Indy3 Var[59..61]);
                # bare OP_DO_SENTENCE re-dispatches them (vm_rom.c).
                _sv = [_game_config.sentence_var(k)
                       for k in ('verb', 'obj1', 'obj2')]
                if _is_var_me(obj_a_ref):
                    _oa = {'type': 'literal', 'value': mi64_obj_id}
                else:
                    _oa = obj_a_ref
                # (the literals are remapped already)
                if emit_sentence_push(conv, verb_ref, _oa, obj_b_ref,
                                      lambda v: v):
                    pass
                elif None in _sv:
                    print(f"    WARNING: DROPPED do_sentence(var) at {_oc_where} "
                          f"offset {inst.get('offset')}: game.json sentence_vars "
                          "declares no live verb/obj1/obj2 globals")
                else:
                    if _emit_var_load(conv, verb_ref):
                        conv.emit(OP_STG, _sv[0])
                    if _emit_var_load(conv, obj_a_ref):
                        conv.emit(OP_STG, _sv[1])
                    if _emit_var_load(conv, obj_b_ref):
                        conv.emit(OP_STG, _sv[2])
                    conv.emit(OP_DO_SENTENCE)

            # --- setObjectName → OP_SETOBJNAME ---
            elif itype == 'set_object_name':
                obj_ref = inst.get('obj', {})
                obj_val = _var_literal(obj_ref)
                name_str = resolve_getint(inst.get('name', ''), 'setObjectName')
                # VAR_ME inside an OC means "this object" — substitute the
                # literal id (same rule as class_of_is / pickup_object2 /
                # start_script args; Var[7] at runtime is hover-racy).
                if obj_val is None and _is_var_me(obj_ref):
                    obj_val = scumm_id
                if obj_val is not None and name_str:
                    remapped = _remap(obj_val)
                    msg_id = conv.add_message(name_str)
                    if msg_id >= 256 or conv.wide_msg:
                        conv.emit(OP_MSGHI, (msg_id >> 8) & 0xFF)
                    conv.emit(OP_SETOBJNAME, remapped & 0xFF,
                              (remapped >> 8) & 0xFF, msg_id & 0xFF)
                elif name_str and _emit_var_load(conv, obj_ref):
                    # Variable object → $FFFF sentinel form (VM pops the id
                    # from the eval stack; see ls.py twin + vm_rom.c).
                    msg_id = conv.add_message(name_str)
                    if msg_id >= 256 or conv.wide_msg:
                        conv.emit(OP_MSGHI, (msg_id >> 8) & 0xFF)
                    conv.emit(OP_SETOBJNAME, 0xFF, 0xFF, msg_id & 0xFF)
                    print(f"    setObjectName(var, msg[{msg_id}]) → sentinel form")

            # --- isSoundRunning → OP_SOUND_QUERY (M2; mirrors ls.py) ---
            # OC corpus uses only literal + plain-global sound refs — no
            # local staging needed here (verified).
            elif itype == 'is_sound_running':
                result_ref = inst.get('result', {})
                if result_ref:
                    snd_ref = inst.get('sound', {})
                    snd_lit = _var_literal(snd_ref)
                    snd_gid = _var_global_id(snd_ref)
                    if snd_lit is not None:
                        snd_lit = _game_config.sound_id(snd_lit)
                        conv.emit(OP_SOUND_QUERY, 0x00,
                                  snd_lit & 0xFF, (snd_lit >> 8) & 0xFF)
                    elif snd_gid is not None and snd_gid <= 255:
                        conv.emit(OP_SOUND_QUERY, 0x80, snd_gid & 0xFF, 0)
                    else:
                        conv.emit(OP_LDI, 0, 0)  # unresolvable: stub 0
                    _emit_var_store(conv, result_ref)

            # --- startSound/startMusic/stopSound/stopMusic → OP_SOUND_CMD ---
            # (M2; see ls.py for the v4 semantics notes: startMusic ≡
            # startSound, stopMusic = stopAllSounds.)
            elif itype in ('start_sound', 'start_music', 'stop_sound',
                           'stop_music'):
                if itype == 'stop_music':
                    conv.emit(OP_SOUND_CMD, SND_CMD_STOPALL, 0, 0)
                else:
                    snd_cmd = (SND_CMD_STOP if itype == 'stop_sound'
                               else SND_CMD_START)
                    snd_ref = inst.get('sound') or inst.get('music') or {}
                    snd_lit = _var_literal(snd_ref)
                    snd_gid = _var_global_id(snd_ref)
                    if snd_lit is not None:
                        snd_lit = _game_config.sound_id(snd_lit)
                        conv.emit(OP_SOUND_CMD, snd_cmd,
                                  snd_lit & 0xFF, (snd_lit >> 8) & 0xFF)
                    elif snd_gid is not None and snd_gid <= 255:
                        conv.emit(OP_SOUND_CMD, 0x80 | snd_cmd,
                                  snd_gid & 0xFF, 0)
                    else:
                        print(f"    Warning: OC {itype} id unresolvable "
                              f"({snd_ref}); dropped", file=sys.stderr)

            # --- soundKludge, for games declaring dialect.sound_kludge ---
            elif itype == 'sound_kludge_4c' and _game_config.sound_kludge_mode():
                emit_sound_kludge(conv, inst)

            # --- string_ops (loadString + other sub-ops) ---
            # Mirrors ls.py.  OC scripts in MI1 EGA don't actually invoke
            # loadString, but keep parity so future corpora aren't surprised.
            elif itype == 'string_ops':
                sub = inst.get('sub', 0)
                sb = sub & 0x1F
                if sb == 0x01:
                    slot = _var_literal(inst.get('idx', {}))
                    if slot is None:
                        pass  # var-slot unsupported; silently skip
                    else:
                        text = _parse_text(inst.get('text', ''))
                        text_bytes = text.encode('latin-1', errors='replace')
                        if any(b in (MSG_TPL_GETVERB, MSG_TPL_GETNAME, MSG_TPL_GETINT,
                                     MSG_TPL_GETSTRING) for b in text_bytes):
                            # template escapes in LOADSTR text (ls.py, same check)
                            raise ValueError(f"loadString text holds a template "
                                             f"escape byte ($02-$04): {text!r}")
                        if len(text_bytes) > 95:
                            text_bytes = text_bytes[:95]
                        _store = set(_game_config.section('string_slots').get('store') or [])
                        if _store:          # string-store game: ls.py's rule
                            slot = slot if slot in _store else 0
                        conv.emit(OP_LOADSTR_LIT, slot & 0xFF, len(text_bytes) & 0xFF)
                        for ch in text_bytes:
                            conv.emit(ch)

            # --- getDist(a, b) — ported from ls.py (see its handler for the
            # operand-remap rationale).  oc.py implemented NEITHER this nor
            # get_actor_costume, so both were dropped with no warning at all:
            # they fell off the end of the if/elif chain, not even reaching the
            # "misc skipped ops" list.  Room 15's flint OC is the visible case
            # — `Var[0] = getDist(VAR_EGO, dam); if (Var[0] <= 5)` lost its
            # producer, so the proximity gate that detonates the dam compared a
            # STALE Var[0].  4th instance of the ls.py/oc.py parity gap.
            elif itype == 'get_dist':
                result_ref = inst.get('result', {})
                a_ref = inst.get('a', {})
                b_ref = inst.get('b', {})

                def _remap_getdist_operand(ref):
                    # SCUMM tells actors from objects by magnitude (ScummVM
                    # objIsActor: ids below num_actors are actors) and SCUMM64's
                    # resolver uses the same rule, so an OBJECT literal must be
                    # remapped into SCUMM64's id space.  _remap (not
                    # _remap_nonpool): a getDist operand is never a coordinate,
                    # so a literal that maps into the pool IS a real object.
                    if not isinstance(ref, dict) or ref.get('type') != 'literal':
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
                        # A distance is a scalar, never an object id — mark the
                        # result so the following `Var[0] <= 5` keeps its
                        # threshold un-remapped.
                        _owner_state_result_key = _var_cmp_key(result_ref)
                else:
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 result_ref, a_ref, b_ref)

            # --- cursor_command → OP_CURSOR_* (same mapping as ls.py) ---
            elif itype == 'cursor_command':
                # An interactive cutscene inside a verb handler raises
                # CURSORSTATE so handle_input lets clicks reach its staged
                # VAR_VERB_SCRIPT.  obj 91 (the recipe's Look-at) does
                # cutscene + override + CursorSoftOn, then polls Var[193]
                # for SC_063; with the op dropped the click gate stayed shut
                # and room 84 never returned.  Userput sub-ops drive their
                # own refcount (emit_userput), never the cursor's — same
                # reason as in ls.py; subs 9-14 are never issued by MI1.
                sub = inst.get('sub', 0) & 0x1F
                if sub == 1:
                    conv.emit(OP_CURSOR_ON)
                elif sub == 2:
                    conv.emit(OP_CURSOR_OFF)
                elif sub == 5:
                    conv.emit(OP_CURSOR_SOFT_ON)
                elif sub == 6:
                    conv.emit(OP_CURSOR_SOFT_OFF)
                elif sub in (3, 4, 7, 8):
                    emit_userput(conv, sub)

            elif itype == 'walk_actor_to_object':
                # walkActorToObject(actor, obj) — port of ls.py's emit (its
                # walk_actor_to_actor half has no OC sites in either game).
                # MI1: room 77's squeaky-door cutscene (ghost 6 walks to the
                # door); Loom: 2 sites.  Dropped SILENTLY until M2.10.
                a = _classify_operand(inst.get('actor', {}))
                if a[0] is not None:
                    a = _stage_lvar_to_gvar(*a, scratch_global=CONV_SCRATCH_0)
                obj_dict = inst.get('obj', {})
                obj_lit = _var_literal(obj_dict)
                if a[0] is None:
                    print(f"    WARNING: DROPPED walkActorToObject at "
                          f"{_oc_where} offset {off} — actor not representable")
                elif obj_lit is not None:
                    opcode = OP_WALKOBJ_BASE | (0x80 if a[0] != 'lit' else 0)
                    conv.emit(opcode)
                    _emit_byte_operand(*a)
                    conv.emit_word(_remap(obj_lit))
                else:
                    obj_scratch = (CONV_SCRATCH_1 if a[0] == 'gvar'
                                   and a[1] == CONV_SCRATCH_0 else CONV_SCRATCH_0)
                    if not _emit_var_load(conv, obj_dict):
                        print(f"    WARNING: DROPPED walkActorToObject at "
                              f"{_oc_where} offset {off} — object not loadable")
                    else:
                        conv.emit(OP_STG, obj_scratch)
                        opcode = OP_WALKOBJ_BASE | 0x40 | (
                            0x80 if a[0] != 'lit' else 0)
                        conv.emit(opcode)
                        _emit_byte_operand(*a)
                        conv.emit_word(obj_scratch)

            elif itype == 'get_random':
                # Standalone getRandomNr — port of ls.py (the embedded-
                # expression form was already handled here).  0..N inclusive.
                result_ref = inst.get('result', {})
                max_ref = inst.get('max', {})
                max_val = _var_literal(max_ref)
                if not _emit_var_store_check(conv, result_ref):
                    warn_dropped(_oc_where, off, itype, conv, result_ref)
                elif max_val is not None:
                    conv.emit(OP_RAND, max_val & 0xFF, (max_val >> 8) & 0xFF)
                    mod_val = max_val + 1
                    conv.emit(OP_LDI, mod_val & 0xFF, (mod_val >> 8) & 0xFF)
                    conv.emit(OP_MOD)
                    _emit_var_store(conv, result_ref)
                elif _emit_var_load(conv, max_ref):
                    conv.emit(OP_RAND_V)
                    _emit_var_store(conv, result_ref)
                else:
                    warn_dropped(_oc_where, off, itype, conv, result_ref)

            elif itype == 'get_actor_room':
                # VAR_RESULT = getActorRoom(actor) — was in the skip list, so
                # the result kept a stale value.  MI1: room 30's register
                # handle asks whether the storekeeper (actor 11) is in the
                # store before scolding or letting you use it.  OP_GETACTROOM
                # takes a literal actor byte; VAR_EGO is actor 1 (as ls.py).
                result_ref = inst.get('result', {})
                actor_ref = inst.get('actor', {})
                actor_id = _var_literal(actor_ref)
                if actor_id is None and is_fixed_ego(actor_ref):
                    actor_id = 1
                if actor_id is None and _emit_var_store_check(conv, result_ref) \
                        and emit_popped_actor(conv, actor_ref, OP_GETACTROOM):
                    _emit_var_store(conv, result_ref)
                elif actor_id is None or not _emit_var_store_check(conv, result_ref):
                    warn_dropped(_oc_where, off, itype, conv, result_ref)
                else:
                    conv.emit(OP_GETACTROOM, actor_id & 0xFF)
                    _emit_var_store(conv, result_ref)

            elif itype == 'matrix_ops' and inst.get('sub') == 4:
                # createBoxMatrix: data-driven — extract_box_matrix_rooms.py
                # lists the rooms whose scripts call it (MI1: 7, 39) and the
                # engine's BFS gates on locks there.  Nothing to emit.
                pass

            elif itype == 'lights':
                # Var[9] store for games declaring game.json "lights"
                # (docs/archive/plan_lights.md §4.1); dropped otherwise (MI1), as ls.py.
                if _game_config.lights():
                    emit_lights(conv, inst, _oc_where)

            # --- misc skipped ops ---
            elif itype in (
                           'resource', 'chain_script',
                           'freeze_scripts',
                           'set_var_range', 'draw_box',
                           'pseudo_room', 'verb_ops', 'unknown',
                           'save_load_game', 'save_load_vars',
                           'get_anim_counter', 'get_actor_scale',
                           'sound_kludge_4c', 'old_room_effect',
                           'system_ops'):
                # Skip unsupported ops in OC handlers.  If the op WRITES a
                # variable, say so: a dropped producer leaves every later read
                # of that var holding a stale value, which is invisible at
                # build time and reads as "the verb does nothing" in play.
                if isinstance(inst.get('result'), dict):
                    warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                                 inst.get('result'))

            elif isinstance(inst.get('result'), dict):
                # Unhandled op that writes a variable — same reasoning as
                # above, but for opcodes oc.py does not model at all (e.g.
                # get_actor_costume before oc.py's handler existed).  Loud by
                # design: silent producer drops are the bug family that ate
                # room 15's flint handler and the cooking pot's Var[259]
                # guards.
                warn_dropped(_oc_where, inst.get('offset'), itype, conv,
                             inst.get('result'))

            elif itype not in _OC_HANDLED_ELSEWHERE:
                # An op oc.py does not model and that writes no variable used
                # to vanish with NO diagnostic (putActorAtObject,
                # walkActorToObject, lights, createBoxMatrix all did — plan
                # M2.10).  Say so; the M2.13 census collects these lines.
                print(f"    WARNING: DROPPED {itype} at {_oc_where} offset "
                      f"{inst.get('offset')} — not modelled in OC handlers")

        # Resolve jump fixups and add trailing OP_STOP
        conv.resolve_fixups()

        if len(conv.bytecode) > 1:
            results.append({
                'verbs': verbs,
                'bytecode': conv.bytecode,
                'messages': conv.messages,
                'disasm': conv.disasm,
                'fixups': conv.fixups,
                # Variable-size opcodes (e.g. classOfIs 0x70 = 2+count bytes)
                # record their true size here keyed by byte offset.  Without
                # passing these to adjust_message_ids, its message-id scan
                # desyncs after the opcode and corrupts later message indices
                # (silently if the bad byte stays <256, as a build-breaking
                # out-of-range value otherwise).  Positions are relative to
                # this handler's bytecode; the caller re-bases them.
                'colliding_opcode_sizes': dict(conv.colliding_opcode_sizes),
            })

    return results if results else None


