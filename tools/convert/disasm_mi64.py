#!/usr/bin/env python3
"""MI64 Bytecode Disassembler.

Reads a compiled scripts.json and produces human-readable disassembly
of all SCUMM64 VM bytecodes with script boundaries, labels, and message text.

Usage:
    python3 tools/convert/disasm_mi64.py data/rooms/room_028_bar/scripts.json
    python3 tools/convert/disasm_mi64.py data/rooms/room_028_bar/scripts.json --script LS_211
    python3 tools/convert/disasm_mi64.py data/rooms/room_028_bar/scripts.json --offset 833
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import sys
from typing import Dict, List, Optional, Tuple

# =============================================================================
# Opcode definitions (from convert_scripts.py, authoritative)
# =============================================================================

# Exact-match opcodes: value -> (name, size, operand_format)
# operand_format is a string describing operands for display
OPCODES = {
    0x00: ("NOP",             1, ""),
    0x01: ("BAND",            1, ""),
    0x02: ("BOR",             1, ""),
    0x03: ("JZ",              3, "addr"),
    0x04: ("JNZ",             3, "addr"),
    0x05: ("DRAW_OBJECT",     6, "drawobj"),      # obj_lo obj_hi x_lo x_hi y
    0x06: ("STL",             2, "local"),
    0x07: ("SETSTATE",        4, "obj16,u8"),     # obj_lo obj_hi state
                                                  # state $FD = drawObject
                                                  # (STATE_DRAWOBJ), $FE/$FF =
                                                  # class-24 untouchable
    0x0A: ("LDG",             2, "var"),
    0x0B: ("LDL",             2, "local"),
    0x0C: ("DUP",             1, ""),
    0x0D: ("DROP",            1, ""),
    0x0F: ("GETSTATE",        3, "obj16"),        # obj_lo obj_hi
    0x10: ("LDI",             3, "imm16"),
    0x12: ("PANCAMERA",       3, "imm16"),
    0x15: ("STG",             2, "var"),
    0x16: ("RAND",            3, "imm16"),
    0x17: ("INCG",            2, "var"),
    0x18: ("JMP",             3, "addr"),
    0x19: ("DECG",            2, "var"),
    0x1A: ("DIV",             1, ""),
    0x1B: ("ADD",             1, ""),
    0x1C: ("SOUND_CMD",       4, "sound"),        # subop id_lo id_hi (M2)
    0x1D: ("MUL",             1, ""),
    0x1F: ("MOD",             1, ""),
    0x08: ("XSCALE",          1, ""),          # SCUMM x -> SCUMM64 x (runtime _scale_x)
    0x3F: ("SOUND_QUERY",     4, "sound"),        # flags id_lo id_hi → push
    0x20: ("EQ",              1, ""),
    0x21: ("NE",              1, ""),
    0x22: ("LT",              1, ""),
    0x23: ("GT",              1, ""),
    0x24: ("LE",              1, ""),
    0x25: ("GE",              1, ""),
    0x26: ("AND",             1, ""),
    0x27: ("OR",              1, ""),
    0x28: ("NOT",             1, ""),
    0x29: ("NEG",             1, ""),
    0x2A: ("CALL",            4, "call"),         # off_lo off_hi script_num
    0x2B: ("START_GLOBAL",    2, "u8"),
    0x2C: ("SUB",             1, ""),
    0x2D: ("DELAY_VAR",       1, ""),
    0x2E: ("DELAY",           3, "imm16"),
    0x30: ("LDROOM",          6, "ldroom"),       # room spawn_x(2) spawn_y(2)
    0x2F: ("SET_EGO_WALKTO",  5, "xy"),           # walk_x(2) walk_y(2)
    0x31: ("GETOWN",          2, "u8"),           # obj_id (8-bit)
    0x32: ("SETOWN",          3, "u8,u8"),        # obj_id owner
    0x33: ("PICKUP",          2, "u8"),           # obj_id (8-bit)
    0x34: ("FINDOBJ",         4, "findobj"),      # x_lo x_hi y
    0x35: ("GETINVCOUNT",     2, "u8"),           # actor ($FF = pop) → push count
    0x3D: ("FINDINV",         3, "u8,u8"),        # actor index(1-based) ($FF = pop) → push obj
    0x42: ("PRINT_AT",        5, ""),             # col row color msg_id
    0x55: ("DO_SENTENCE_ARGS", 6, ""),            # verb objA_lo/hi objB_lo/hi
    0x96: ("RAND_V",          1, ""),             # max popped from eval stack
    0x71: ("WALKSPEED",       3, "u8,u8"),        # scumm_sx scumm_sy (ego)
    0x72: ("FINDOBJ_V",       5, ""),             # x_var_idx(2) y_var_idx(2)
    0x3C: ("ACTORFROMPOS_V",  5, ""),             # x_var_idx(2) y_var_idx(2)
    0x56: ("GETACTCOSTUME",   2, "u8"),           # actor_id
    0xD6: ("GETACTCOSTUME_V", 3, ""),             # actor var_lo var_hi
    0xB7: ("PRINT_DYN_VAR",   1, ""),             # pops actor; text from STRING_LOAD_BUF
    0x75: ("GETACTMOVING",    2, "u8"),           # actor_id
    0xF5: ("GETACTMOVING_V",  3, ""),             # actor var_lo var_hi
    0xC3: ("GETACTX_V",       3, ""),             # actor via Global[var_idx]
    0xC4: ("GETACTY_V",       3, ""),             # actor via Global[var_idx]
    0xDF: ("PUTACTINROOM_V",  4, ""),             # actor_var_lo/hi room
    0x37: ("STARTOBJ",        4, "startobj"),     # obj_lo obj_hi verb
    0x6F: ("STARTOBJ_V",      2, "u8"),             # arg_count; pops verb+obj+args from stack
    0x38: ("SETCAMERA",       3, "imm16"),
    0x39: ("ROOMSCROLL",      5, "roomscroll"),   # min_lo min_hi max_lo max_hi
    0x3A: ("VERBOP",          3, "u8,u8"),        # sub_op verb_id
    0x3B: ("FOLLOWCAM",       2, "u8"),
    0x40: ("CUTSCENE",        1, ""),
    0x41: ("IS_SCRIPT_RUNNING", 2, "u8"),
    0x43: ("GETACTX",         2, "u8"),
    0x44: ("GETACTY",         2, "u8"),
    0x45: ("GETACTFACING",    2, "u8"),           # actor_id (was LDBITVAR, retired)
    0xC5: ("GETACTFACING_V",  3, ""),             # actor var_lo var_hi
    0x46: ("SETOBJNAME",      4, "setobjname"),   # obj_lo obj_hi msg_id
    0x47: ("WALKDIST",        2, "u8"),           # walkActorToActor dist (SCUMM64 px), prefixes WALKOBJ
    0x48: ("SETSTATE_VAR",    2, "u8"),           # state
    0x9C: ("ACTOR_CLASS",     2, "u8"),           # class byte; actor (+ $7F: class) popped
    0x4A: ("GETSTATE_VAR",    1, ""),
    0x4B: ("SETOWN_VAR",      2, "u8"),           # owner
    0x4C: ("GETOWN_VAR",      1, ""),
    0x4D: ("PICKUP_VAR",      1, ""),
    0x4F: ("CHAIN_LOCAL",     3, "addr"),
    0x50: ("PRINT",           2, "msg"),
    0x52: ("PRINTEGO",        2, "msg"),
    0x58: ("BEGINOVERRIDE",   3, "addr"),
    0x59: ("ENDOVERRIDE",     1, ""),
    0x5A: ("CHAIN_GLOBAL",    2, "u8"),
    0x5B: ("DO_SENTENCE",     1, ""),
    0x5C: ("GETDIST",         1, ""),
    0x5D: ("GET_VERB_ENTRY",  1, ""),
    0x5E: ("GETACTROOM",      2, "u8"),
    0x5F: ("PUTACTINROOM",    3, "u8,u8"),        # actor room
    0x77: ("IS_SCRIPT_RUNNING_V", 1, ""),        # pops the script num off the eval stack
    0x78: ("PUTACTINROOM_LV", 4, "u8,u8,u8"),     # actor_lit room_var_lo room_var_hi
    0x79: ("PUTACTINROOM_VV", 5, "u8,u8,u8,u8"),  # actor_var_lo .._hi room_var_lo .._hi
    0x60: ("SETBOXFLAGS",     3, "u8,u8"),        # box_id flags
    0x61: ("GETACTWALKBOX",   2, "u8"),
    0x62: ("STOP_SCRIPT",     2, "u8"),
    # 1 byte: pops a 16-bit script_num off the eval stack.  >= 200 resolves
    # against the CURRENT room's bundle LS table, < 200 against the global
    # index (vm_rom.c).  Emitted for var-form startScript and for a LITERAL
    # room-local id a unit cannot resolve at build time (global->local in
    # ls.py, object->local in oc.py).
    0x73: ("START_SCRIPT_V",   1, None),
    0x63: ("CALL_BG",         4, "call"),         # off_lo off_hi script_num (freeze-proof)
    0xAA: ("CALL_REC",        4, "call"),         # recursive: no duplicate-kill
    0xE3: ("CALL_BG_REC",     4, "call"),         # recursive + freeze-proof
    0x64: ("STG_INDEXED",    2, "u8"),           # base_idx
    0x65: ("LDA_INDEXED",    3, "addr16"),       # addr_lo addr_hi
    0x66: ("STA_INDEXED",    3, "addr16"),       # addr_lo addr_hi
    0xA4: ("LDL_INDEXED",    5, "locidx"),       # base ext_lo ext_hi ext_cnt (pop i, push Local[base+i])
    0xA5: ("STL_INDEXED",    5, "locidx"),       # base ext_lo ext_hi ext_cnt (pop i, pop v, Local[base+i]=v)
    0xA6: ("LDTAB",          0, "ldtab"),        # n word*n (pop i, push table[i] / 0) (variable size)
    0xA7: ("LOCALS",         1, ""),             # claim a Local[7+] frame (plan_vm_high_locals.md)
    0x67: ("CURSOR_ON",      1, ""),
    0x68: ("CURSOR_OFF",     1, ""),
    0x69: ("VERB_OFF",       1, ""),
    0x6A: ("CLEAR_TEXT",     1, ""),
    0x6B: ("VERB_SETNAME",   3, "verb_setname"), # verb_id msg_id
    0x6C: ("DLG_PRINT_EGO", 1, ""),              # ego speech from C state
    0x6D: ("LDG_INDEXED",    2, "u8"),           # base_idx (moved from 0x63)
    0x70: ("CLASSOFIS",       0, "classofis"),   # count cls1..clsN (variable size)
    0xBC: ("STR_COPY",        3, "str_copy"),
    0xBD: ("LOADSTR_MSG",     2, "msg"),         # room message as a template    # copyString dst src (string store)
    0x7B: ("LOADSTR_LIT",     0, "loadstr_lit"), # slot len text_bytes[len] (variable size)
    0xB8: ("PRINT_GLYPH",     0, "print_glyph"), # flags len text[len]; pops x y colour [obj]
    0xB9: ("DRAW_BOX",        1, None),          # pops x1 y1 x2 y2 colour
    0xBA: ("TEXT_SLOT",       2, "u8"),          # flags; pops [x y] (slot-0 text position)
    0xBB: ("SOUND_KLUDGE",    2, "u8"),          # n; pops n args (iMUSE soundKludge)
    0x7C: ("LDBITVAR_V",      3, "ldbitvar_v"),  # bit_base_lo bit_base_hi (pop index, push Bit[base+idx])
    0x7D: ("STBITVAR_V",      3, "ldbitvar_v"),  # bit_base_lo bit_base_hi (pop index, pop value, set Bit)
    0x7E: ("STR_GETCHAR",     1, ""),            # pop offset, push str29_buf[offset & $FF]
    0x7F: ("STR_SETCHAR",     1, ""),            # pop offset, pop value, str29_buf[offset & $FF] = value & $FF
    0x80: ("YIELD",           1, ""),
    0xA0: ("STOP",            1, ""),
    0xB0: ("DIALOGUE_BEGIN",  1, ""),
    0xB1: ("DIALOGUE_ADD",    3, "dlg_add"),      # choice_id msg_id
    0xB2: ("DIALOGUE_WAIT",   1, ""),
    0xB3: ("DIALOGUE_END",    1, ""),
    0xB4: ("DIALOGUE_ADD_DYN", 1, ""),            # pops choice_id; text from STRING_LOAD_BUF
    0xB5: ("WALKTOACTOR",     2, "u8"),           # actor_id (if ever used)
    0xC0: ("ENDCUTSCENE",     1, ""),
    0xD8: ("PRINTEGO_SCUMM",  2, "msg"),
}

# WAIT (0xAE) sub-opcodes: sub_op -> (name, total_size_including_AE)
WAIT_SUBOPS = {
    0x00: ("WAIT_ACTOR",   3),   # AE 00 actor_id
    0x01: ("WAIT_MESSAGE", 2),   # AE 01
    0x02: ("WAIT_CAMERA",  2),   # AE 02
    0x03: ("WAIT_SENTENCE", 2),  # AE 03
}

# Masked opcodes: (base, mask, name, base_size, exclusions, var_bit_info)
# These use SCUMM v5 variable-encoding in high bits.
# exclusions: set of exact opcodes that match the mask but are NOT this opcode.
# For the disassembler we handle these AFTER exact matches, so exclusions
# are opcodes that ARE in the exact table above.
# var_bit_info: list of (bit, param_name, is_word) — if bit is set in opcode,
#   param is a variable reference (always 2 bytes for words, 2 bytes for var-byte)
MASKED_OPCODES = [
    # FACEACTOR: base 0x09, mask 0x1F, 4 bytes base (op actor target_lo target_hi)
    # Exclusion: 0x29 (NEG)
    (0x09, 0x1F, "FACEACTOR", 4, {0x29},
     [(0x80, "actor", False), (0x40, "target", True)]),

    # PUTACTOR: base 0x0E, mask 0x1F, 6 bytes base (op actor x_lo x_hi y_lo y_hi)
    # Exclusions: 0x2E (DELAY), 0xAE (WAIT)
    (0x0E, 0x1F, "PUTACTOR", 6, {0x2E, 0xAE},
     [(0x80, "actor", False), (0x40, "x", True), (0x20, "y", True)]),

    # ANIMCOSTUME: base 0x11, mask 0x1F, 3 bytes base (op actor anim)
    # Exclusions: 0x31 (GETOWN), 0xB1 (DIALOGUE_ADD)
    (0x11, 0x1F, "ANIMCOSTUME", 3, {0x31, 0xB1},
     [(0x80, "actor", False), (0x40, "anim", False)]),

    # PRINT_BASE: base 0x14, mask 0x1F, 3 bytes base (op actor msg_id)
    # Exclusions: 0x34 (FINDOBJ)
    (0x14, 0x1F, "PRINT", 3, {0x34},
     [(0x80, "actor", False)]),

    # (STARTSOUND masked base 0x1C removed at M2: $1C is now the exact-match
    #  4-byte SOUND_CMD in the exact table above; the var-form rides bit 7 of
    #  its subop byte, not the opcode byte.)

    # WALKTO: base 0x1E, mask 0x1F, 6 bytes base (op actor x_lo x_hi y_lo y_hi)
    # Exclusions: 0x5E (GETACTROOM), 0x7E (STR_GETCHAR)
    (0x1E, 0x1F, "WALKTO", 6, {0x5E, 0x7E},
     [(0x80, "actor", False), (0x40, "x", True), (0x20, "y", True)]),

    # WALKOBJ: base 0x36, mask 0x3F, 4 bytes base (op actor obj_lo obj_hi)
    # Exclusion: 0x76 is WALKOBJ|0x40 (var obj) — NOT excluded, it's a variant
    (0x36, 0x3F, "WALKOBJ", 4, set(),
     [(0x80, "actor", False), (0x40, "obj", True)]),
]

# OP_VERB_OPS (0x7A) sub-op -> (name, total size incl. opcode + sub-op).
# Keep in lockstep with VERB_OPS_SUB_SIZES in tools/convert/scumm2mi64/util.py and
# the VM dispatch in src/vm/vm_rom.c (verb id and var payloads are POPPED
# from the eval stack; only the byte payloads below live in the stream).
VERB_OPS_SUBS = {
    0x09: ("NEW",       2),
    0x02: ("TEXT",      3),   # msg_id
    0x22: ("TEXT_NAMEVAR", 3),  # var: Name = getName(Var[var])
    0x03: ("COLOR",     3),
    0x04: ("HICOLOR",   3),
    0x05: ("SETXY",     4),
    0x25: ("SETXY_VAR", 4),
    0x06: ("ON",        2),
    0x07: ("OFF",       2),
    0x10: ("DIMCOLOR",  3),
    0x12: ("KEY",       3),
    0x13: ("CENTER",    2),
}

# ACTOROPS (SCUMM base 0x13) sub-op names, keyed on sub_op & 0x1F.
# Sizing mirrors the VM's payload-skip switch in src/vm/vm_rom.c
# (OP_ACTOROPS_BASE handler) — see _decode_actorops below.
ACTOROPS_NAMES = {
    0x00: "DUMMY", 0x01: "COSTUME", 0x02: "STEP_DIST", 0x03: "SOUND",
    0x04: "WALKANIM", 0x05: "TALKANIM", 0x06: "STANDANIM", 0x07: "ANIMATION",
    0x08: "INIT", 0x09: "ELEVATION", 0x0A: "ANIM_DEFAULT", 0x0B: "PALETTE",
    0x0C: "TALKCOLOR", 0x0D: "NAME", 0x0E: "INIT_ANIM", 0x10: "WIDTH",
    0x11: "SCALE", 0x12: "NEVER_ZCLIP", 0x13: "ALWAYS_ZCLIP",
    0x14: "IGNORE_BOXES", 0x15: "FOLLOW_BOXES", 0x16: "ANIM_SPEED",
    0x17: "SHADOW",
}

# Verb names for display
VERB_NAMES = {
    1: "Open", 2: "Close", 3: "Give", 4: "TurnOn", 5: "TurnOff",
    6: "Push", 7: "Pull", 8: "Use", 9: "LookAt", 10: "WalkTo",
    11: "PickUp", 12: "TalkTo", 13: "TalkTo",
}

# Known global variable names (commonly referenced)
GLOBAL_NAMES = {
    0: "G0_temp",
    20: "G20_script_arg",
    101: "G101_prev_room",
    107: "G107_sentence_verb",
    108: "G108_sentence_obj1",
    109: "G109_sentence_obj2",
    110: "G110_verb_explicit",
    163: "G163",
    165: "G165_talk_state",
    181: "G181_verb_default",
    193: "G193_dlg_result",
    194: "G194_money",
    195: "G195",
}


# =============================================================================
# Disassembly engine
# =============================================================================

def _state_name(state: int) -> str:
    """Render a setState value operand.  Visible states are 0..15; the high
    values are engine sentinels staged through the same byte (see
    tools/convert/scumm2mi64/opcodes.py STATE_DRAWOBJ and gfx/conv_untouch.s)."""
    return {0xFD: "drawObject(1)",
            0xFE: "untouchable=1",
            0xFF: "untouchable=0"}.get(state, str(state))


class Disassembler:
    def __init__(self, bytecode: List[int], messages: List[str],
                 collision_sizes: Dict[int, int]):
        self.bc = bytecode
        self.messages = messages
        self.collision_sizes = collision_sizes
        self.labels: Dict[int, str] = {}       # offset -> label name
        self.call_targets: Dict[int, int] = {} # offset -> script_num
        self.script_starts: Dict[int, str] = {} # offset -> section name

    def byte(self, off: int) -> int:
        if off < len(self.bc):
            return self.bc[off]
        return 0

    def word(self, off: int) -> int:
        return self.byte(off) | (self.byte(off + 1) << 8)

    def decode_one(self, off: int) -> Tuple[str, str, int, str]:
        """Decode one instruction at offset.

        Returns (mnemonic, hex_bytes, size, detail_str).
        """
        if off >= len(self.bc):
            return ("END", "", 0, "")

        op = self.byte(off)

        # collision_sizes provides size hints for ambiguous opcodes (e.g., WALKTO)
        # We use it as a size override but still decode normally

        # WAIT (0xAE) — special variable-length
        if op == 0xAE:
            return self._decode_wait(off)

        # VERB_OPS (0x7A) — variable-length by sub-op (verb id is popped
        # from the eval stack, so it does not appear in the stream)
        if op == 0x7A:
            return self._decode_verbops(off)

        # Exact match
        if op in OPCODES:
            return self._decode_exact(off, op)

        # ACTOROPS — SCUMM base 0x13 with v5 var-encoding in the opcode's
        # bit 7 (actor) and the sub-op byte's bits 0x80/0x40 (params).
        # 0xB3 (DIALOGUE_END) shares the low-5-bit pattern and is excluded
        # (it's in the exact table anyway, as are any other collisions).
        # Exclude every opcode the VM itself excludes from this masked match
        # (vm_rom.c OP_ACTOROPS_BASE arm): 0xB3 OP_DIALOGUE_END, 0x33 OP_PICKUP
        # and 0x73 OP_START_SCRIPT_V all have (op & 0x1F) == 0x13.  Without
        # 0x73 the disassembler rendered a perfectly good
        # `LDI n; OP_START_SCRIPT_V` as "ACTOROPS_TALKCOLOR actor=..." plus
        # garbage, which reads exactly like a converter bug.
        if (op & 0x1F) == 0x13 and op not in (0xB3, 0x33, 0x73):
            return self._decode_actorops(off, op)

        # Masked opcodes
        for base, mask, name, base_size, excl, var_bits in MASKED_OPCODES:
            if (op & mask) == base and op not in excl:
                # Also make sure it's not caught by exact table
                if op not in OPCODES:
                    return self._decode_masked(off, op, name, base_size, var_bits)

        # Unknown
        hex_str = f"{op:02X}"
        return ("???", hex_str, 1, f"unknown opcode ${op:02X}")

    def _hex(self, off: int, size: int) -> str:
        return " ".join(f"{self.byte(off + i):02X}" for i in range(size))

    def _decode_wait(self, off: int) -> Tuple[str, str, int, str]:
        sub = self.byte(off + 1)
        if sub in WAIT_SUBOPS:
            name, size = WAIT_SUBOPS[sub]
            hex_str = self._hex(off, size)
            if sub == 0x00:  # WAIT_ACTOR
                actor = self.byte(off + 2)
                return (name, hex_str, size, f"actor={actor}")
            return (name, hex_str, size, "")
        # Unknown WAIT sub-op
        hex_str = self._hex(off, 2)
        return ("WAIT_???", hex_str, 2, f"sub_op=${sub:02X}")

    def _decode_verbops(self, off: int) -> Tuple[str, str, int, str]:
        sub = self.byte(off + 1)
        if sub == 0x24:  # TEXT_INLINE: label len bytes[len]
            n = self.byte(off + 3)
            text = ''.join(f"{{v{self.byte(off + 5 + k):d}}}" if 0 else
                           (chr(c & 0x7F) if 32 <= (c & 0x7F) < 127 else f"\\x{c:02x}")
                           for k, c in enumerate(self.bc[off + 4: off + 4 + n]))
            return ("VERBOPS_TEXT_INLINE", self._hex(off, min(4 + n, 8)), 4 + n,
                    f"verb=pop, label {self.byte(off + 2)}, \"{text}\"")
        name, size = VERB_OPS_SUBS.get(sub, (f"???${sub:02X}", 2))
        hex_str = self._hex(off, size)
        if sub == 0x02:  # TEXT: payload byte = msg_id
            return (f"VERBOPS_{name}", hex_str, size,
                    f"verb=pop, {self._msg_text(self.byte(off + 2))}")
        payload = ", ".join(str(self.byte(off + 2 + i)) for i in range(size - 2))
        detail = "verb=pop" + (f", {payload}" if payload else "")
        return (f"VERBOPS_{name}", hex_str, size, detail)

    def _decode_actorops(self, off: int, op: int) -> Tuple[str, str, int, str]:
        # Mirrors the VM's OP_ACTOROPS_BASE handler (vm_rom.c): actor param
        # (2 bytes when opcode bit 7 says "var", else 1), sub-op byte, then a
        # payload whose size depends on the sub-op case (low 5 bits).
        pos = off + 1
        if op & 0x80:
            actor_desc = f"actor=Var[{self.word(pos)}]"
            pos += 2
        else:
            actor_desc = f"actor={self.byte(pos)}"
            pos += 1
        sub = self.byte(pos)
        pos += 1
        case = sub & 0x1F
        name = ACTOROPS_NAMES.get(case, f"???${case:02X}")
        if case == 0x0D:            # NAME: nul-terminated string
            while pos < len(self.bc) and self.byte(pos) != 0:
                pos += 1
            pos += 1                # consume the nul
        elif case in (0x08, 0x0A, 0x12, 0x14, 0x15):
            pass                    # no payload
        elif case in (0x02, 0x05, 0x0B):
            # STEP_DIST, TALKANIM, PALETTE: two var-aware byte params
            # (vm_fetch_byte_param 0x80 / 0x40: a global index is 2 bytes).
            # TALKANIM and PALETTE used to be decoded as a blind 2-byte skip,
            # which desynced the walk at every variable form (SC_046's
            # TalkAnimNr, SC_051..054's Palette).
            pos += 2 if sub & 0x80 else 1
            pos += 2 if sub & 0x40 else 1
        elif case == 0x01:          # COSTUME: one var-aware byte param
            pos += 2 if sub & 0x80 else 1
        elif case in (0x09, 0x11):
            pos += 2                # ELEVATION word (literal or index), SCALE
        elif case == 0x07:
            pos += 3                # ANIMATION: blind 3-byte skip
        else:
            pos += 1                # default 1-byte payload (incl. TALKCOLOR)
        size = pos - off
        hex_str = self._hex(off, size)
        return (f"ACTOROPS_{name}", hex_str, size, actor_desc)

    def _decode_exact(self, off: int, op: int) -> Tuple[str, str, int, str]:
        name, size, fmt = OPCODES[op]
        # Variable-length opcodes: compute size dynamically
        if size == 0 and fmt == "classofis":
            cnt = self.byte(off + 1) if off + 1 < len(self.bc) else 0
            size = 2 + cnt  # 1(opcode) + 1(count) + count(class bytes)
        elif size == 0 and fmt == "ldtab":
            n = self.byte(off + 1) if off + 1 < len(self.bc) else 0
            size = 2 + 2 * n  # 1(opcode) + 1(n) + n words
        elif size == 0 and fmt == "loadstr_lit":
            text_len = self.byte(off + 2) if off + 2 < len(self.bc) else 0
            size = 3 + text_len  # 1(opcode) + 1(slot) + 1(len) + len bytes
        elif size == 0 and fmt == "print_glyph":
            text_len = self.byte(off + 2) if off + 2 < len(self.bc) else 0
            size = 3 + text_len  # opcode, flags, len, text
        hex_str = self._hex(off, size)
        detail = self._format_operands(off, op, name, size, fmt)
        return (name, hex_str, size, detail)

    def _format_operands(self, off: int, op: int, name: str,
                         size: int, fmt: str) -> str:
        if fmt == "":
            return ""
        if fmt == "addr":
            target = self.word(off + 1)
            lbl = self.labels.get(target, f"${target:04X}")
            return f"-> {lbl}"
        if fmt == "var":
            idx = self.byte(off + 1)
            gname = GLOBAL_NAMES.get(idx, f"Var[{idx}]")
            return gname
        if fmt == "local":
            idx = self.byte(off + 1)
            return f"Local[{idx}]"
        if fmt == "imm16":
            val = self.word(off + 1)
            if op in (0x12, 0x38) and val == 0xFFFF:   # PAN/SETCAMERA var x
                return "x=<popped>"
            return f"{val}"
        if fmt == "u8":
            val = self.byte(off + 1)
            if op == 0x48:                     # SETSTATE_VAR state operand
                return _state_name(val)
            if op == 0x9C:                     # ACTOR_CLASS class byte
                if val == 0x7F:
                    return "class=<popped>"
                if val & 0x40:
                    return f"classOfIs {val & 0x1F}"
                return "clear-all" if val == 0 else \
                    f"{'+' if val & 0x80 else '-'}{val & 0x1F}"
            if op == 0x45 and val & 0x80:      # getActorElevation rides here
                return f"actor={val & 0x7F} (getActorElevation)"
            return f"{val}"
        if fmt == "u8,u8":
            a = self.byte(off + 1)
            b = self.byte(off + 2)
            # Special formatting for known opcodes
            if op == 0x5F:  # PUTACTINROOM
                return f"actor={a}, room={b}"
            if op == 0x60:  # SETBOXFLAGS
                return f"box={a}, flags={b}"
            if op == 0x32:  # SETOWN
                return f"obj={a}, owner={b}"
            if op == 0x3A:  # VERBOP
                return f"sub=${a:02X}, verb={b}"
            return f"{a}, {b}"
        if fmt == "u8,u8,u8":
            a = self.byte(off + 1)
            b = self.byte(off + 2)
            c = self.byte(off + 3)
            return f"{a}, {b}, {c}"
        if fmt == "sound":
            # SOUND_CMD $1C / SOUND_QUERY $3F: subop/flags, id_lo, id_hi.
            # subop bits 0-2 = command; bit 7 = id is a global var index.
            sub = self.byte(off + 1)
            idlo = self.byte(off + 2)
            idhi = self.byte(off + 3)
            if op == 0x1C:
                what = {0: "start", 1: "stop", 2: "stopAll"}.get(
                    sub & 0x07, f"cmd{sub & 0x07}")
            else:
                what = "running?"
            if sub & 0x80:
                gname = GLOBAL_NAMES.get(idlo, f"Var[{idlo}]")
                return f"{what} snd={gname}"
            return f"{what} snd={idlo | (idhi << 8)}"
        if fmt == "msg":
            msg_id = self.byte(off + 1)
            return self._msg_text(msg_id)
        if fmt == "call":
            target = self.word(off + 1)
            script_num = self.byte(off + 3)
            lbl = self.labels.get(target, f"${target:04X}")
            return f"{lbl} (LS_{script_num})"
        if fmt == "obj16":
            obj = self.word(off + 1)
            return f"obj={obj}"
        if fmt == "obj16,u8":
            obj = self.word(off + 1)
            state = self.byte(off + 3)
            return f"obj={obj}, state={_state_name(state)}"
        if fmt == "drawobj":
            obj = self.word(off + 1)
            x = self.word(off + 3)
            y = self.byte(off + 5)
            return f"obj={obj}, x={x}, y={y}"
        if fmt == "startobj":
            obj = self.word(off + 1)
            verb = self.byte(off + 3)
            vname = VERB_NAMES.get(verb, str(verb))
            return f"obj={obj}, verb={verb} ({vname})"
        if fmt == "findobj":
            x = self.word(off + 1)
            y = self.byte(off + 3)
            return f"x={x}, y={y}"
        if fmt == "classofis":
            cnt = self.byte(off + 1)
            cls_strs = []
            for ci in range(cnt):
                cb = self.byte(off + 2 + ci)
                cls_num = cb & 0x7F
                if cb & 0x80:
                    cls_strs.append(f"{cls_num}=set")
                else:
                    cls_strs.append(f"{cls_num}=!set")
            return f"count={cnt}, classes=[{','.join(cls_strs)}]"
        if fmt == "locidx":
            ext = self.word(off + 2)
            cnt = self.byte(off + 4)
            where = (f"Local[7..] at Var[{(ext - 0xCC20) // 2}] x{cnt}"
                     if cnt else "no Local[7+] storage")
            return f"Local[{self.byte(off + 1)} + pop], {where}"
        if fmt == "ldtab":
            n = self.byte(off + 1)
            vals = [self.word(off + 2 + 2 * j) for j in range(n)]
            return f"table[pop] of {vals}"
        if fmt == "print_glyph":
            flags = self.byte(off + 1)
            text_len = self.byte(off + 2)
            body = bytes(self.byte(off + 3 + j) for j in range(text_len))
            what = "getName(pop)" if flags & 2 else repr(body)[1:]
            return f"{'center ' if flags & 1 else ''}{what} at (pop x, pop y) colour pop"
        if fmt == "loadstr_lit":
            slot = self.byte(off + 1)
            text_len = self.byte(off + 2)
            text_bytes = bytes(self.byte(off + 3 + j) for j in range(text_len))
            # Template escapes: $02/$03/$04
            # + SCUMM64 global index = getVerb / getName / getInt of Var[n].
            parts, j = [], 0
            while j < len(text_bytes):
                b = text_bytes[j]
                if b in (2, 3, 4, 5) and j + 1 < len(text_bytes):
                    if b == 5:
                        parts.append(f"{{getString({text_bytes[j + 1]})}}")
                    else:
                        kind = {2: "getVerb", 3: "getName", 4: "getInt"}[b]
                        parts.append(f"{{{kind}(Var[{text_bytes[j + 1]}])}}")
                    j += 2
                    continue
                parts.append(chr(b))
                j += 1
            text_repr = "".join(parts)
            text_repr = text_repr.replace('\n', '\\n').replace('\r', '\\r')
            return f"slot={slot}, \"{text_repr}\""
        if fmt == "str_copy":
            return f"String[{self.byte(off + 1)}] = String[{self.byte(off + 2)}]"
        if fmt == "ldbitvar_v":
            bit_base = self.byte(off + 1) | (self.byte(off + 2) << 8)
            return f"Bit[{bit_base}+top]"
        if fmt == "ldroom":
            room = self.byte(off + 1)
            sx = self.word(off + 2)
            sy = self.word(off + 4)
            # The spawn word pair is overloaded (see ls.py load_room_with_ego):
            # $FFFF/$FFFF keeps the ego where it is, and $FFFE turns the second
            # word into an OBJECT id whose walk point the engine resolves after
            # the entry script runs.  Printing those as coordinates reads as a
            # wild y and hides which object the transition actually spawns at.
            if sx == 0xFFFF and sy == 0xFFFF:
                return f"room={room}, spawn=keep"
            if sx == 0xFFFE:
                return f"room={room}, spawn=at obj {sy}"
            return f"room={room}, spawn=({sx},{sy})"
        if fmt == "roomscroll":
            mn = self.word(off + 1)
            mx = self.word(off + 3)
            return f"min={mn}, max={mx}"
        if fmt == "dlg_add":
            choice = self.byte(off + 1)
            msg_id = self.byte(off + 2)
            return f"choice={choice}, {self._msg_text(msg_id)}"
        if fmt == "setobjname":
            obj = self.word(off + 1)
            msg_id = self.byte(off + 3)
            if obj == 0xFFFF:
                # variable form: converter pushed the obj id, VM pops it
                return f"obj=pop, {self._msg_text(msg_id)}"
            return f"obj={obj}, {self._msg_text(msg_id)}"
        if fmt == "verb_setname":
            verb_id = self.byte(off + 1)
            msg_id = self.byte(off + 2)
            return f"verb={verb_id}, {self._msg_text(msg_id)}"
        if fmt == "addr16":
            addr = self.word(off + 1)
            return f"${addr:04X}"
        return ""

    def _msg_text(self, msg_id: int) -> str:
        if msg_id < len(self.messages):
            text = self.messages[msg_id]
            # Clean up control characters
            text = text.replace('\xff', '<wait>').replace('\xfe', '<nl>')
            if len(text) > 60:
                text = text[:57] + "..."
            return f'msg[{msg_id}] = "{text}"'
        return f"msg[{msg_id}]"

    def _decode_masked(self, off: int, op: int, name: str,
                       base_size: int, var_bits) -> Tuple[str, str, int, str]:
        """Decode a masked (variable-encoding) opcode."""
        # Compute actual size based on which var bits are set
        # For masked opcodes, the base_size assumes all params are immediate.
        # Variable byte params: immediate=1 byte, var=2 bytes (var_lo var_hi)
        # Variable word params: always 2 bytes regardless
        size = base_size  # base includes opcode byte
        pos = off + 1  # position after opcode

        parts = []
        for bit, pname, is_word in var_bits:
            is_var = (op & bit) != 0
            if is_word:
                # Word params are always 2 bytes
                val = self.word(pos)
                if is_var:
                    parts.append(f"{pname}=Var[{val}]")
                else:
                    parts.append(f"{pname}={val}")
                pos += 2
            else:
                # Byte param: 1 byte immediate or 2 bytes variable
                if is_var:
                    val = self.word(pos)
                    parts.append(f"{pname}=Var[{val}]")
                    size += 1  # var byte adds 1 extra byte
                    pos += 2
                else:
                    val = self.byte(pos)
                    parts.append(f"{pname}={val}")
                    pos += 1

        # For PRINT masked variant, show message text
        if name == "PRINT" and len(var_bits) >= 1:
            # msg_id is the last byte param
            msg_id = self.byte(pos - 1) if not (op & 0x80) else self.byte(pos - 1)
            # Actually for PRINT, format is: op actor msg_id
            # actor is first param, msg_id is at pos after actor
            if not (op & var_bits[0][0]):
                # immediate actor
                msg_byte_off = off + 2
            else:
                # var actor
                msg_byte_off = off + 3
            msg_id = self.byte(msg_byte_off)
            parts.append(self._msg_text(msg_id))

        hex_str = self._hex(off, size)
        return (name, hex_str, size, ", ".join(parts))

    # =========================================================================
    # Two-pass disassembly
    # =========================================================================

    def collect_labels(self, start_offsets: Dict[int, str]):
        """First pass: collect all labels from script starts, jumps, and calls.

        Iteratively discovers CALL targets until no new ones are found.
        """
        self.script_starts = dict(start_offsets)

        # Add script starts as labels
        for off, name in start_offsets.items():
            self.labels[off] = name

        # Iteratively scan — each pass may discover new CALL targets
        scanned = set()
        to_scan = set(start_offsets.keys())

        while to_scan:
            for start_off in sorted(to_scan):
                self._scan_for_labels(start_off)
            scanned.update(to_scan)

            # Check for new CALL targets not yet scanned
            to_scan = set()
            for target_off in self.call_targets:
                if target_off not in scanned:
                    to_scan.add(target_off)
                    script_num = self.call_targets[target_off]
                    self.script_starts[target_off] = f"LS_{script_num}"

    def _scan_for_labels(self, start: int):
        """Scan from start, collecting labels until STOP or end of bytecode."""
        off = start
        max_off = len(self.bc)
        visited = set()

        while off < max_off and off not in visited:
            visited.add(off)
            _, _, size, _ = self.decode_one(off)
            if size == 0:
                break

            op = self.byte(off)

            # Jump targets
            if op in (0x03, 0x04, 0x18, 0x4F, 0x58):  # JZ, JNZ, JMP, CHAIN_LOCAL, BEGINOVERRIDE
                target = self.word(off + 1)
                if target not in self.labels:
                    self.labels[target] = f"L_{target:04X}"

            # CALL targets (CALL / CALL_BG / CALL_REC / CALL_BG_REC)
            if op in (0x2A, 0x63, 0xAA, 0xE3):
                target = self.word(off + 1)
                script_num = self.byte(off + 3)
                self.call_targets[target] = script_num
                if target not in self.labels:
                    self.labels[target] = f"LS_{script_num}"
                elif not self.labels[target].startswith("LS_"):
                    # Prefer LS_ labels over generic ones
                    self.labels[target] = f"LS_{script_num}"

            # Stop scanning at STOP
            if op == 0xA0:
                break

            off += size

    def disassemble_range(self, start: int, end: Optional[int] = None,
                          section_name: Optional[str] = None) -> List[str]:
        """Disassemble a range of bytecodes, returning formatted lines."""
        lines = []
        off = start
        max_off = end if end is not None else len(self.bc)

        while off < max_off:
            # Label line
            if off in self.labels and off != start:
                lines.append(f"  {self.labels[off]}:")

            mnemonic, hex_str, size, detail = self.decode_one(off)
            if size == 0:
                break

            # Format: "  XXXX: HH HH HH ...   MNEMONIC  detail"
            offset_str = f"{off:04X}"
            hex_padded = hex_str.ljust(18)
            if detail:
                line = f"  {offset_str}: {hex_padded} {mnemonic:<20s} {detail}"
            else:
                line = f"  {offset_str}: {hex_padded} {mnemonic}"
            lines.append(line)

            # Stop after STOP opcode
            if self.byte(off) == 0xA0:
                off += size
                break

            off += size

        return lines

    def discover_gaps(self):
        """Find undiscovered script regions in gaps between known sections.

        Tries to decode bytecodes in gaps. Accepts a region as a script if
        it decodes cleanly (no unknown opcodes) and ends with STOP.
        """
        all_offsets = sorted(self.script_starts.keys())
        gaps = []

        for i in range(len(all_offsets) - 1):
            # Find end of current section (after its STOP)
            current_end = self._find_stop(all_offsets[i])
            next_start = all_offsets[i + 1]
            if current_end < next_start:
                gaps.append((current_end, next_start))

        # Also check before first section
        if all_offsets and all_offsets[0] > 0:
            gaps.insert(0, (0, all_offsets[0]))

        for gap_start, gap_end in gaps:
            off = gap_start
            while off < gap_end:
                # Skip STOP padding bytes
                if self.byte(off) == 0xA0:
                    off += 1
                    continue

                # Try decoding from here as a potential script
                if self._try_decode_script(off, gap_end):
                    name = f"script_at_{off}"
                    self.script_starts[off] = name
                    self.labels[off] = name
                    self._scan_for_labels(off)
                    off = self._find_stop(off)
                    continue

                off += 1

    def _try_decode_script(self, start: int, limit: int) -> bool:
        """Test if decoding from start produces a valid script (ends in STOP, no unknowns)."""
        off = start
        count = 0
        while off < limit and count < 500:
            op = self.byte(off)
            mnemonic, _, size, _ = self.decode_one(off)
            if size == 0:
                return False
            if mnemonic == "???":
                return False
            count += 1
            if op == 0xA0:  # STOP
                return count >= 2  # At least 2 instructions
            off += size
        return False

    def _find_stop(self, start: int) -> int:
        """Find the offset after the STOP following start."""
        off = start
        while off < len(self.bc):
            _, _, size, _ = self.decode_one(off)
            if size == 0:
                return off + 1
            if self.byte(off) == 0xA0:
                return off + 1
            off += size
        return off

    def disassemble_all(self, filter_name: Optional[str] = None,
                        filter_offset: Optional[int] = None,
                        show_gaps: bool = False) -> str:
        """Full disassembly with section headers."""
        output_lines = []

        # Header
        output_lines.append(f"; MI64 Bytecode Disassembly")
        output_lines.append(f"; Bytecode: {len(self.bc)} bytes, "
                            f"Messages: {len(self.messages)}")
        output_lines.append("")

        # Discover gap scripts if requested
        if show_gaps:
            self.discover_gaps()

        # Build ordered list of all script sections
        sections = []  # (offset, name, end_offset)
        all_offsets = sorted(self.script_starts.keys())

        for i, off in enumerate(all_offsets):
            name = self.script_starts[off]
            # End = next section start or end of bytecode
            end = all_offsets[i + 1] if i + 1 < len(all_offsets) else len(self.bc)
            sections.append((off, name, end))

        # Also add CALL targets that aren't already in script_starts
        for target_off, script_num in sorted(self.call_targets.items()):
            if target_off not in self.script_starts:
                # Find which section this falls in and split it
                label = f"LS_{script_num}"
                # Insert into sections
                new_sections = []
                for soff, sname, send in sections:
                    if soff < target_off < send:
                        new_sections.append((soff, sname, target_off))
                        new_sections.append((target_off, label, send))
                    else:
                        new_sections.append((soff, sname, send))
                sections = new_sections

        sections.sort(key=lambda s: s[0])

        # Filter if requested
        if filter_name:
            fn = filter_name.lower()
            sections = [s for s in sections if fn in s[1].lower()]
        if filter_offset is not None:
            sections = [s for s in sections if s[0] == filter_offset]

        if not sections:
            return "; No matching scripts found.\n"

        for soff, sname, send in sections:
            output_lines.append(f"; === {sname} (offset ${soff:04X} = {soff}) ===")

            # Label at start
            if soff in self.labels:
                output_lines.append(f"  {self.labels[soff]}:")

            lines = self.disassemble_range(soff, send, sname)
            output_lines.extend(lines)
            output_lines.append("")

        # Messages section
        if self.messages and not filter_name and filter_offset is None:
            output_lines.append("; === Messages ===")
            for i, msg in enumerate(self.messages):
                text = msg.replace('\xff', '<wait>').replace('\xfe', '<nl>')
                if len(text) > 80:
                    text = text[:77] + "..."
                output_lines.append(f"  msg[{i:3d}] = \"{text}\"")

        return "\n".join(output_lines) + "\n"


# =============================================================================
# Main
# =============================================================================

def load_scripts_json(path: str) -> dict:
    with open(path) as f:
        return json.load(f)


def build_sections(data: dict) -> Dict[int, str]:
    """Build initial script sections from the JSON metadata."""
    sections = {}

    entry = data.get("entry_script")
    if entry is not None:
        sections[entry] = "entry_script"

    exit_s = data.get("exit_script")
    if exit_s is not None:
        sections[exit_s] = "exit_script"

    for obj_script in data.get("object_scripts", []):
        off = obj_script["offset"]
        obj_id = obj_script["obj_id"]
        verb = obj_script["verb"]
        vname = VERB_NAMES.get(verb, str(verb))
        sections[off] = f"obj_{obj_id}_verb_{verb}_{vname}"

    for ls in data.get("local_scripts", []):
        off = ls["offset"]
        sections[off] = f"LS_{ls['script_num']}"

    return sections


def main():
    parser = argparse.ArgumentParser(description="MI64 Bytecode Disassembler")
    parser.add_argument("scripts_json", help="Path to scripts.json file")
    parser.add_argument("--offset", type=int, default=None,
                        help="Disassemble script starting at this offset")
    parser.add_argument("--script", type=str, default=None,
                        help="Filter by script name (e.g., LS_211, entry, obj_323)")
    parser.add_argument("--gaps", action="store_true",
                        help="Discover and disassemble scripts in gap regions")
    parser.add_argument("--messages", action="store_true",
                        help="Only show messages")
    args = parser.parse_args()

    data = load_scripts_json(args.scripts_json)
    bytecode = data.get("bytecode", [])
    messages = data.get("messages", [])

    # Load collision sizes
    collision_sizes = {}
    for k, v in data.get("_collision_sizes", {}).items():
        collision_sizes[int(k)] = v

    if args.messages:
        for i, msg in enumerate(messages):
            text = msg.replace('\xff', '<wait>').replace('\xfe', '<nl>')
            print(f"  msg[{i:3d}] = \"{text}\"")
        return

    if not bytecode:
        print("; Empty bytecode", file=sys.stderr)
        return

    # Build sections from JSON metadata
    sections = build_sections(data)

    # Create disassembler
    dis = Disassembler(bytecode, messages, collision_sizes)

    # First pass: collect labels
    dis.collect_labels(sections)

    # Second pass: format output
    output = dis.disassemble_all(filter_name=args.script,
                                 filter_offset=args.offset,
                                 show_gaps=args.gaps)
    print(output, end="")


if __name__ == "__main__":
    main()
