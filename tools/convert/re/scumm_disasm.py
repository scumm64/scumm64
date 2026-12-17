#!/usr/bin/env python3
"""
SCUMM v5 Bytecode Disassembler

Produces descumm-compatible text output for SCUMM v5 scripts.
Based on ScummVM and descumm documentation.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import contextlib
import struct
import signal
import threading
from typing import List, Tuple, Optional, Dict
from dataclasses import dataclass

# v5 real class 24 -> this SCUMM64 class (24 is untouchable in SCUMM64; see
# ScummV5Reader._untouchable_v5 and tools/build/build_class_table.py).
V5_REAL_CLASS24 = 17

# Timeout for disassembly to prevent runaway memory consumption
DISASM_TIMEOUT_SECS = 60

class DisasmTimeout(Exception):
    pass

def _timeout_handler(signum, frame):
    raise DisasmTimeout(f"Disassembly timed out after {DISASM_TIMEOUT_SECS}s")


@contextlib.contextmanager
def _disasm_watchdog():
    """Arm the SIGALRM watchdog around a disassembly loop, on the main thread.

    Python only lets the main thread install a signal handler: anywhere else
    signal.signal raises ValueError, which failed EVERY script a worker thread
    tried to read (the curation GUI's request-thread rebuilds).  A
    worker runs without the watchdog; the loops' instruction limits still bound
    it."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    old_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(DISASM_TIMEOUT_SECS)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)

# Named SCUMM variables
VAR_NAMES = {
    0: "VAR_KEYPRESS",
    1: "VAR_EGO",
    2: "VAR_CAMERA_POS_X",
    3: "VAR_HAVE_MSG",
    4: "VAR_ROOM",
    5: "VAR_OVERRIDE",
    6: "VAR_MACHINE_SPEED",
    7: "VAR_ME",
    8: "VAR_NUM_ACTOR",
    9: "VAR_CURRENTDRIVE",
    10: "VAR_TMR_1",
    11: "VAR_TMR_2",
    12: "VAR_TMR_3",
    13: "VAR_MUSIC_TIMER",
    14: "VAR_ACTOR_RANGE_MIN",
    15: "VAR_ACTOR_RANGE_MAX",
    16: "VAR_CAMERA_MIN_X",
    17: "VAR_CAMERA_MAX_X",
    18: "VAR_TIMER_NEXT",
    19: "VAR_VIRT_MOUSE_X",
    20: "VAR_VIRT_MOUSE_Y",
    21: "VAR_ROOM_RESOURCE",
    22: "VAR_LAST_SOUND",
    23: "VAR_CUTSCENEEXIT_KEY",
    24: "VAR_TALK_ACTOR",
    25: "VAR_CAMERA_FAST_X",
    26: "VAR_SCROLL_SCRIPT",
    27: "VAR_ENTRY_SCRIPT",
    28: "VAR_ENTRY_SCRIPT2",
    29: "VAR_EXIT_SCRIPT",
    30: "VAR_EXIT_SCRIPT2",
    31: "VAR_VERB_SCRIPT",
    32: "VAR_SENTENCE_SCRIPT",
    33: "VAR_INVENTORY_SCRIPT",
    34: "VAR_CUTSCENE_START_SCRIPT",
    35: "VAR_CUTSCENE_END_SCRIPT",
    36: "VAR_CHARINC",
    37: "VAR_WALKTO_OBJ",
    38: "VAR_DEBUGMODE",
    39: "VAR_HEAPSPACE",
    40: "VAR_RESTART_KEY",
    41: "VAR_PAUSE_KEY",
    42: "VAR_MOUSE_X",
    43: "VAR_MOUSE_Y",
    44: "VAR_TIMER",
    45: "VAR_TMR_4",
    47: "VAR_SOUNDRESULT",
    48: "VAR_TALKSTOP_KEY",
    49: "VAR_59",
    50: "VAR_NOSUBTITLES",
    51: "VAR_NUMDISKS",
    56: "VAR_SOUNDCARD",
    57: "VAR_VIDEOMODE",
    58: "VAR_MAINMENU_KEY",
    59: "VAR_FIXEDDISK",
    60: "VAR_CURSORSTATE",
    61: "VAR_USERPUT",
    # More can be added as needed
}


@dataclass
class Instruction:
    """A disassembled instruction."""
    offset: int
    opcode: int
    text: str
    length: int  # Total instruction length in bytes


class ScummDisasm:
    """SCUMM v5 bytecode disassembler."""

    def __init__(self, data: bytes, base_offset: int = 0):
        self.data = data
        self.base = base_offset
        self.ptr = 0

    def read_byte(self) -> int:
        """Read a single byte and advance pointer."""
        if self.ptr >= len(self.data):
            return 0
        b = self.data[self.ptr]
        self.ptr += 1
        return b

    def peek_byte(self, offset: int = 0) -> int:
        """Peek at a byte without advancing."""
        pos = self.ptr + offset
        if pos >= len(self.data):
            return 0
        return self.data[pos]

    def read_word(self) -> int:
        """Read a 16-bit little-endian word."""
        if self.ptr + 2 > len(self.data):
            return 0
        w = struct.unpack('<H', self.data[self.ptr:self.ptr+2])[0]
        self.ptr += 2
        return w

    def read_word_signed(self) -> int:
        """Read a signed 16-bit little-endian word."""
        if self.ptr + 2 > len(self.data):
            return 0
        w = struct.unpack('<h', self.data[self.ptr:self.ptr+2])[0]
        self.ptr += 2
        return w

    def get_var_name(self, var_id: int) -> str:
        """Get variable name for an ID."""
        if var_id in VAR_NAMES:
            return VAR_NAMES[var_id]
        return f"Var[{var_id}]"

    def read_var(self, opcode: int) -> str:
        """Read a variable reference based on opcode bits."""
        # High bit of opcode indicates variable vs immediate
        if opcode & 0x80:
            var_id = self.read_word()
            if var_id & 0x8000:
                # Indirect: Var[Var[x]]
                var_id &= 0x7FFF
                return f"Var[{self.get_var_name(var_id)}]"
            if var_id & 0x4000:
                # Local variable
                var_id &= 0x3FFF
                return f"Local[{var_id}]"
            return self.get_var_name(var_id)
        else:
            return str(self.read_byte())

    def read_var_or_byte(self, opcode: int, mask: int) -> str:
        """Read variable or byte based on opcode bit."""
        if opcode & mask:
            var_id = self.read_word()
            if var_id & 0x8000:
                var_id &= 0x7FFF
                return f"Var[{self.get_var_name(var_id)}]"
            if var_id & 0x4000:
                var_id &= 0x3FFF
                return f"Local[{var_id}]"
            return self.get_var_name(var_id)
        else:
            return str(self.read_byte())

    def read_var_or_word(self, opcode: int, mask: int) -> str:
        """Read variable or word based on opcode bit."""
        if opcode & mask:
            var_id = self.read_word()
            if var_id & 0x8000:
                var_id &= 0x7FFF
                return f"Var[{self.get_var_name(var_id)}]"
            if var_id & 0x4000:
                var_id &= 0x3FFF
                return f"Local[{var_id}]"
            return self.get_var_name(var_id)
        else:
            return str(self.read_word())

    def read_string(self) -> str:
        """Read a null-terminated string, handling SCUMM escape codes."""
        chars = []
        while self.ptr < len(self.data):
            c = self.read_byte()
            if c == 0:
                break
            elif c == 0xFF:
                # Escape code
                code = self.read_byte()
                if code == 1:
                    # newline: the 0xFF 0x01 escape carries NO operand word.
                    # ScummVM convertMessageToString(): codes 1/2/3/8 are
                    # copied verbatim; only 4/5/6/7/9/10/12/13/14 read a word.
                    chars.append(f"{{newline()}}")
                elif code == 2:
                    chars.append("{keepText()}")
                elif code == 3:
                    chars.append("{wait()}")
                elif code == 4:
                    val = self.read_word()
                    chars.append(f"{{getInt({val})}}")
                elif code == 5:
                    val = self.read_word()
                    chars.append(f"{{getVerb({val})}}")
                elif code == 6:
                    val = self.read_word()
                    chars.append(f"{{getName({val})}}")
                elif code == 7:
                    val = self.read_word()
                    chars.append(f"{{getString({val})}}")
                elif code == 8:
                    # Color prefix - skip
                    pass
                else:
                    chars.append(f"{{esc{code}}}")
            elif c == 0x0D or c == 0x0A:
                chars.append("^")  # Soft line break
            elif c >= 32 and c < 127:
                chars.append(chr(c))
            else:
                chars.append(f"\\x{c:02x}")
        return ''.join(chars)

    def read_args(self, opcode: int) -> List[str]:
        """Read a variable-length argument list."""
        args = []
        while True:
            b = self.peek_byte()
            if b == 0xFF:
                self.read_byte()  # consume 0xFF
                break
            args.append(self.read_var_or_word(opcode, 0x80))
            # Check if we're at end of data
            if self.ptr >= len(self.data):
                break
        return args

    def read_class_bytes(self) -> List[str]:
        """Read raw class bytes until 0xFF terminator (for classOfIs/setClass).
        Unlike read_args, these are single bytes — NOT (sub_opcode, word) pairs.
        ScummVM: while ((cls = fetchScriptByte()) != 0xFF) { ... }"""
        classes = []
        while self.ptr < len(self.data):
            b = self.read_byte()
            if b == 0xFF:
                break
            classes.append(str(b))
        return classes

    def read_class_bytes_structured(self) -> List[dict]:
        """Read raw class bytes until 0xFF, returning structured dicts.
        Each class byte is a literal value (single byte, not a var/word)."""
        classes = []
        while self.ptr < len(self.data):
            b = self.read_byte()
            if b == 0xFF:
                break
            classes.append({"type": "literal", "value": b})
        return classes

    def disasm_one(self) -> Optional[Instruction]:
        """Disassemble a single instruction."""
        if self.ptr >= len(self.data):
            return None

        start = self.ptr
        offset = start + self.base
        opcode = self.read_byte()

        # Handle instructions by opcode
        base_op = opcode & 0x1F  # Low 5 bits often determine instruction

        text = self._decode_opcode(opcode, offset)

        return Instruction(
            offset=offset,
            opcode=opcode,
            text=text,
            length=self.ptr - start
        )

    def _decode_opcode(self, opcode: int, offset: int) -> str:
        """Decode an opcode to text."""

        # stopObjectCode
        if opcode in (0x00, 0xA0):
            return "stopObjectCode();"

        # putActor
        if opcode & 0x1F == 0x01:
            actor = self.read_var_or_byte(opcode, 0x80)
            x = self.read_var_or_word(opcode, 0x40)
            y = self.read_var_or_word(opcode, 0x20)
            return f"putActor({actor},[{x},{y}]);"

        # startMusic
        if opcode in (0x02, 0x82):
            music = self.read_var_or_byte(opcode, 0x80)
            return f"startMusic({music});"

        # getActorRoom
        if opcode in (0x03, 0x83):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorRoom({actor});"

        # isGreaterEqual / isLess (comparisons)
        if opcode & 0x1F == 0x04:
            var = self.read_var_or_word(opcode, 0x80)
            val = self.read_var_or_word(opcode, 0x40)
            target = self.read_word()
            if opcode & 0x80:
                return f"if ({var} >= {val}) /*{target:04X}*/ {{"
            return f"unless ({var} >= {val}) goto {target:04X};"

        # drawObject
        if opcode in (0x05, 0x85, 0x45, 0xC5):
            obj = self.read_var_or_word(opcode, 0x80)
            first = self.read_byte()
            if first == 0x01:
                x = self.read_var_or_word(first, 0x80)
                y = self.read_var_or_word(first, 0x40)
                return f"drawObject({obj},[{x},{y}]);"
            elif first == 0x02:
                state = self.read_var_or_byte(first, 0x80)
                return f"drawObject({obj},state={state});"
            else:
                # MI1 form: drawObject(obj, x_word, y_word), no sub-op byte.
                # We already consumed x_lo in `first`.
                x = first | (self.read_byte() << 8)
                y = self.read_word()
                return f"drawObject({obj},{x},{y});"

        # getActorElevation
        if opcode in (0x06, 0x86):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorElevation({actor});"

        # setState
        if opcode in (0x07, 0x87, 0x47, 0xC7):
            obj = self.read_var_or_word(opcode, 0x80)
            state = self.read_var_or_byte(opcode, 0x40)
            return f"setState({obj},{state});"

        # isNotEqual / isEqual (comparisons)
        if opcode & 0x1F == 0x08:
            var = self.read_var_or_word(opcode, 0x80)
            val = self.read_var_or_word(opcode, 0x40)
            target = self.read_word()
            op_str = "!=" if opcode & 0x80 else "=="
            return f"if ({var} {op_str} {val}) /*{target:04X}*/ {{"

        # faceActor
        if opcode & 0x1F == 0x09:
            actor = self.read_var_or_byte(opcode, 0x80)
            obj = self.read_var_or_word(opcode, 0x40)
            return f"faceActor({actor},{obj});"

        # startScript
        if opcode & 0x1F == 0x0A:
            script = self.read_var_or_byte(opcode, 0x80)
            args = self.read_args(opcode)
            args_str = ','.join(args) if args else ''
            return f"startScript({script},[{args_str}]);"

        # getVerbEntrypoint
        if opcode in (0x0B, 0x8B, 0x4B, 0xCB):
            result = self.read_byte()
            obj = self.read_var_or_word(opcode, 0x80)
            verb = self.read_var_or_word(opcode, 0x40)  # verb is a WORD (see disasm_all path)
            return f"Var[{result}] = getVerbEntrypoint({obj},{verb});"

        # resourceRoutines
        if opcode in (0x0C, 0x8C):
            sub = self.read_byte()
            res = self.read_var_or_byte(sub, 0x80)
            if sub in (0x01, 0x81):
                return f"loadScript({res});"
            elif sub in (0x02, 0x82):
                return f"loadSound({res});"
            elif sub in (0x03, 0x83):
                return f"loadCostume({res});"
            elif sub in (0x04, 0x84):
                return f"loadRoom({res});"
            elif sub in (0x05, 0x85):
                return f"nukeScript({res});"
            elif sub in (0x06, 0x86):
                return f"nukeSound({res});"
            elif sub in (0x07, 0x87):
                return f"nukeCostume({res});"
            elif sub in (0x08, 0x88):
                return f"nukeRoom({res});"
            elif sub in (0x09, 0x89):
                return f"lockScript({res});"
            elif sub in (0x0A, 0x8A):
                return f"lockSound({res});"
            elif sub in (0x0B, 0x8B):
                return f"lockCostume({res});"
            elif sub in (0x0C, 0x8C):
                return f"lockRoom({res});"
            elif sub in (0x0D, 0x8D):
                return f"unlockScript({res});"
            elif sub in (0x0E, 0x8E):
                return f"unlockSound({res});"
            elif sub in (0x0F, 0x8F):
                return f"unlockCostume({res});"
            elif sub in (0x10, 0x90):
                return f"unlockRoom({res});"
            elif sub == 0x11:
                return "clearHeap();"
            elif sub in (0x12, 0x92):
                return f"loadCharset({res});"
            elif sub in (0x13, 0x93):
                return f"nukeCharset({res});"
            elif sub in (0x14, 0x94):
                obj = self.read_var_or_word(sub, 0x40)
                return f"loadFlObject({res},{obj});"
            return f"resourceRoutines({sub:02X},{res});"

        # walkActorToActor
        if opcode in (0x0D, 0x8D):
            actor = self.read_var_or_byte(opcode, 0x80)
            to_actor = self.read_var_or_byte(opcode, 0x40)
            dist = self.read_byte()
            return f"walkActorToActor({actor},{to_actor},{dist});"

        # putActorAtObject
        if opcode in (0x0E, 0x8E, 0x4E, 0xCE):
            actor = self.read_var_or_byte(opcode, 0x80)
            obj = self.read_var_or_word(opcode, 0x40)
            return f"putActorAtObject({actor},{obj});"

        # getObjectState
        if opcode in (0x0F, 0x8F):
            result = self.read_byte()
            obj = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] = getObjectState({obj});"

        # getObjectOwner
        if opcode in (0x10, 0x90):
            result = self.read_byte()
            obj = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] = getObjectOwner({obj});"

        # animateActor (ScummVM v5: 0x11/0x51/0x91/0xD1; 0x71/0xF1 is
        # getActorCostume — handled separately below).
        if opcode in (0x11, 0x51, 0x91, 0xD1):
            actor = self.read_var_or_byte(opcode, 0x80)
            anim = self.read_var_or_byte(opcode, 0x40)
            return f"animateActor({actor},{anim});"

        # getActorCostume (ScummVM script_v5.cpp:183,343)
        if opcode in (0x71, 0xF1):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorCostume({actor});"

        # panCameraTo
        if opcode in (0x12, 0x92):
            x = self.read_var_or_word(opcode, 0x80)
            return f"panCameraTo({x});"

        # actorOps
        if opcode in (0x13, 0x93):
            actor = self.read_var_or_byte(opcode, 0x80)
            ops = []
            while True:
                sub = self.read_byte()
                if sub == 0xFF:
                    break
                if sub in (0x01, 0x81):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"costume({val})")
                elif sub in (0x02, 0x82):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"walkSpeed({val})")
                elif sub in (0x03, 0x83):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"sound({val})")
                elif sub in (0x04, 0x84):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"walkAnimNr({val})")
                elif sub in (0x05, 0x85):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"talkAnimNr({val})")
                elif sub in (0x06, 0x86):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"standAnimNr({val})")
                elif sub in (0x07, 0x87):
                    # Animation: 3 params
                    a1 = self.read_var_or_byte(sub, 0x80)
                    a2 = self.read_var_or_byte(sub, 0x40)
                    a3 = self.read_var_or_byte(sub, 0x20)
                    ops.append(f"animation({a1},{a2},{a3})")
                elif sub == 0x08:
                    ops.append("default()")
                elif sub in (0x09, 0x89):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"elevation({val})")
                elif sub == 0x0A:
                    ops.append("defaultAnims()")
                elif sub in (0x0B, 0x8B):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"palette({val})")
                elif sub in (0x0C, 0x8C):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"talkColor({val})")
                elif sub in (0x0D, 0x8D):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"name(\"{val}\")")
                elif sub in (0x0E, 0x8E):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"initAnimNr({val})")
                elif sub in (0x10, 0x90):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"width({val})")
                elif sub in (0x11, 0x91):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"scale({val})")
                elif sub == 0x12:
                    ops.append("neverZClip()")
                elif sub in (0x13, 0x93):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"setZClip({val})")
                elif sub == 0x14:
                    ops.append("ignoreBoxes()")
                elif sub == 0x15:
                    ops.append("followBoxes()")
                elif sub in (0x16, 0x96):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"animSpeed({val})")
                elif sub in (0x17, 0x97):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"shadowMode({val})")
                else:
                    ops.append(f"op_{sub:02X}()")
                if self.ptr >= len(self.data):
                    break
            ops_str = ','.join(ops)
            return f"actorOps({actor},[{ops_str}]);"

        # print/printEgo
        if opcode in (0x14, 0x94, 0xD8):
            if opcode == 0xD8:
                prefix = "printEgo"
            else:
                actor = self.read_var_or_byte(opcode, 0x80)
                prefix = f"print({actor},"

            parts = []
            while True:
                sub = self.read_byte()
                if sub == 0xFF:
                    break
                if sub in (0x00, 0x01, 0x02, 0x03):
                    x = self.read_var_or_word(sub, 0x80 if sub == 0x00 else 0)
                    y = self.read_var_or_word(sub, 0x40 if sub == 0x00 else 0)
                    parts.append(f"XY({x},{y})")
                elif sub in (0x04, 0x84):
                    parts.append("Center()")
                elif sub == 0x06:
                    parts.append("Left()")
                elif sub == 0x07:
                    parts.append("Overhead()")
                elif sub in (0x08, 0x88):
                    val = self.read_var_or_byte(sub, 0x80)
                    parts.append(f"PlayCDTrack({val})")
                elif sub == 0x0F:
                    text = self.read_string()
                    parts.append(f'Text("{text}")')
                    break
                else:
                    parts.append(f"op_{sub:02X}()")
                if self.ptr >= len(self.data):
                    break

            parts_str = ','.join(parts)
            if opcode == 0xD8:
                return f"printEgo([{parts_str}]);"
            return f"print({actor},[{parts_str}]);"

        # getRandomNr
        if opcode in (0x16, 0x96):
            result = self.read_byte()
            val = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getRandomNr({val});"

        # and/or
        if opcode in (0x17, 0x97):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] &= {val};" if opcode == 0x17 else f"Var[{result}] |= {val};"

        # goto
        if opcode == 0x18:
            target = self.read_word_signed()
            abs_target = (offset + 3 + target) & 0xFFFF
            return f"goto {abs_target:04X};"

        # doSentence
        if opcode in (0x19, 0x99, 0x59, 0xD9):
            verb = self.read_var_or_byte(opcode, 0x80)
            if verb == 0xFE:
                return "doSentence(STOP);"
            elif verb == 0xFF:
                return "doSentence(RESET);"
            obj_a = self.read_var_or_word(opcode, 0x40)
            obj_b = self.read_var_or_word(opcode, 0x20)
            return f"doSentence({verb},{obj_a},{obj_b});"

        # move (assignment)
        if opcode & 0x1F == 0x1A:
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            if result & 0x40:
                # Local variable
                local_id = result & 0x3F
                return f"Local[{local_id}] = {val};"
            return f"Var[{result}] = {val};"

        # multiply
        if opcode in (0x1B, 0x9B):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] *= {val};"

        # startSound
        if opcode in (0x1C, 0x9C):
            sound = self.read_var_or_byte(opcode, 0x80)
            return f"startSound({sound});"

        # ifClassOfIs
        if opcode in (0x1D, 0x9D):
            obj = self.read_var_or_word(opcode, 0x80)
            classes = self.read_args(opcode)
            target = self.read_word()
            classes_str = ','.join(classes)
            return f"if (classOfIs({obj},[{classes_str}])) /*{target:04X}*/ {{"

        # walkActorTo
        if opcode & 0x1F == 0x1E:
            actor = self.read_var_or_byte(opcode, 0x80)
            x = self.read_var_or_word(opcode, 0x40)
            y = self.read_var_or_word(opcode, 0x20)
            return f"walkActorTo({actor},[{x},{y}]);"

        # isActorInBox
        if opcode in (0x1F, 0x9F):
            actor = self.read_var_or_byte(opcode, 0x80)
            box = self.read_var_or_byte(opcode, 0x40)
            target = self.read_word()
            return f"unless (isActorInBox({actor},{box})) goto {target:04X};"

        # stopMusic
        if opcode == 0x20:
            return "stopMusic();"

        # getAnimCounter
        if opcode in (0x22, 0xA2):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getAnimCounter({actor});"

        # getActorY
        if opcode in (0x23, 0xA3):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorY({actor});"

        # loadRoomWithEgo
        if opcode in (0x24, 0xA4, 0x64, 0xE4):
            obj = self.read_var_or_word(opcode, 0x80)
            room = self.read_var_or_byte(opcode, 0x40)
            x = self.read_word_signed()
            y = self.read_word_signed()
            return f"loadRoomWithEgo({obj},{room},{x},{y});"

        # pickupObject
        if opcode in (0x25, 0xA5, 0x65, 0xE5):
            obj = self.read_var_or_word(opcode, 0x80)
            room = self.read_var_or_byte(opcode, 0x40)
            return f"pickupObject({obj},{room});"

        # setVarRange
        if opcode in (0x26, 0xA6):
            result = self.read_byte()
            count = self.read_byte()
            values = []
            for _ in range(count):
                if opcode & 0x80:
                    values.append(str(self.read_word()))
                else:
                    values.append(str(self.read_byte()))
            values_str = ','.join(values)
            return f"setVarRange({result},{count},[{values_str}]);"

        # stringOps
        if opcode in (0x27, 0xA7):
            sub = self.read_byte()
            if sub in (0x01, 0x81):
                idx = self.read_var_or_byte(sub, 0x80)
                text = self.read_string()  # putCodeInString: inline null-terminated string
                return f'loadString({idx},"{text}");'
            elif sub in (0x02, 0x82):
                idx = self.read_var_or_byte(sub, 0x80)
                idx2 = self.read_var_or_byte(sub, 0x40)
                return f"copyString({idx},{idx2});"
            elif (sub & 0x1F) == 0x03:
                idx = self.read_var_or_byte(sub, 0x80)
                offset = self.read_var_or_byte(sub, 0x40)
                ch = self.read_var_or_byte(sub, 0x20)
                return f"setStringChar({idx},{offset},{ch});"
            elif (sub & 0x1F) == 0x04:
                result = self.read_byte()
                idx = self.read_var_or_byte(sub, 0x80)
                offset = self.read_var_or_byte(sub, 0x40)
                return f"Var[{result}] = getStringChar({idx},{offset});"
            elif (sub & 0x1F) == 0x05:
                idx = self.read_var_or_byte(sub, 0x80)
                size = self.read_var_or_byte(sub, 0x40)
                return f"createString({idx},{size});"
            return f"stringOps({sub:02X});"

        # unless (condition check with branch)
        if opcode == 0x28:
            # Read condition - this is a zero check
            var = self.read_byte()
            if var & 0x80:
                var_id = self.read_word()
                if var_id & 0x4000:
                    var_name = f"Local[{var_id & 0x3FFF}]"
                else:
                    var_name = self.get_var_name(var_id)
            else:
                var_name = f"Var[{var}]"
            target = self.read_word()
            return f"if (!{var_name}) /*{target:04X}*/ {{"

        # setOwnerOf
        if opcode in (0x29, 0xA9, 0x69, 0xE9):
            obj = self.read_var_or_word(opcode, 0x80)
            owner = self.read_var_or_byte(opcode, 0x40)
            return f"setOwnerOf({obj},{owner});"

        # delayVariable (0x2B, reads word for variable index)
        if opcode == 0x2B:
            var = self.read_word()
            return f"delayVariable(Var[{var}]);"

        # subtract (0x2B is delayVariable, not subtract)
        if opcode in (0xAB,):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] -= {val};"

        # getActorX
        if opcode in (0x2D, 0xAD):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorX({actor});"

        # delay
        if opcode == 0x2E:
            delay_low = self.read_byte()
            delay_mid = self.read_byte()
            delay_hi = self.read_byte()
            delay = delay_low | (delay_mid << 8) | (delay_hi << 16)
            return f"delay({delay});"

        # ifNotState
        if opcode in (0x2F, 0xAF):
            obj = self.read_var_or_word(opcode, 0x80)
            state = self.read_var_or_byte(opcode, 0x40)
            target = self.read_word()
            return f"unless (getState({obj}) == {state}) goto {target:04X};"

        # matrixOps (setBoxFlags / setBoxScale)
        if opcode in (0x30, 0xB0):
            sub = self.read_byte()  # sub-opcode carries var encoding bits
            if (sub & 0x1F) == 1:
                box = self.read_var_or_byte(sub, 0x80)
                val = self.read_var_or_byte(sub, 0x40)
                return f"setBoxFlags({box},{val});"
            elif (sub & 0x1F) == 2:
                box = self.read_var_or_byte(sub, 0x80)
                scale = self.read_var_or_byte(sub, 0x40)
                return f"setBoxScale({box},{scale});"
            else:
                return f"matrixOps({sub});"

        # getBitVar (not really, but placeholder)
        if opcode in (0x31, 0xB1):
            result = self.read_byte()
            base = self.read_var_or_word(opcode, 0x80)
            bit_num = self.read_var_or_byte(opcode, 0x40)
            return f"Var[{result}] = Bit[{base} + {bit_num}];"

        # setCameraAt
        if opcode in (0x32, 0xB2):
            x = self.read_var_or_word(opcode, 0x80)
            return f"setCameraAt({x});"

        # roomOps (all four opcodes; this text form has no v3 pre-params)
        if opcode in (0x33, 0x73, 0xB3, 0xF3):
            sub = self.read_byte()
            if sub in (0x01, 0x81):
                a = self.read_var_or_word(sub, 0x80)
                b = self.read_var_or_word(sub, 0x40)
                return f"roomScroll({a},{b});"
            elif sub in (0x02, 0x82):
                a = self.read_var_or_word(sub, 0x80)
                b = self.read_var_or_word(sub, 0x40)
                return f"roomColor({a},{b});"
            elif sub in (0x03, 0x83):
                a = self.read_var_or_word(sub, 0x80)
                b = self.read_var_or_word(sub, 0x40)
                return f"setScreen({a},{b});"
            elif sub in (0x04, 0x84):
                a = self.read_var_or_word(sub, 0x80)
                b = self.read_var_or_word(sub, 0x40)
                c = self.read_var_or_word(sub, 0x20)
                flag = self.read_byte()
                return f"setPalColor({a},{b},{c},{flag});"
            elif sub == 0x05:
                return "shakeOn();"
            elif sub == 0x06:
                return "shakeOff();"
            elif sub in (0x07, 0x87):
                scale1 = self.read_var_or_byte(sub, 0x80)
                y1 = self.read_var_or_byte(sub, 0x40)
                scale2 = self.read_var_or_byte(sub, 0x20)
                y2 = self.read_byte()
                slot = self.read_byte()
                return f"roomScale({scale1},{y1},{scale2},{y2},{slot});"
            elif sub in (0x08, 0x88):
                scale = self.read_var_or_byte(sub, 0x80)
                startcolor = self.read_var_or_byte(sub, 0x40)
                endcolor = self.read_var_or_byte(sub, 0x20)
                return f"roomIntensity({scale},{startcolor},{endcolor});"
            elif sub in (0x09, 0x89):
                slot = self.read_var_or_byte(sub, 0x80)
                name = self.read_string()
                return f'savegame({slot},"{name}");'
            elif sub in (0x0A, 0x8A):
                slot = self.read_var_or_byte(sub, 0x80)
                return f"loadgame({slot});"
            elif sub in (0x0B, 0x8B):
                r = self.read_var_or_byte(sub, 0x80)
                g = self.read_var_or_byte(sub, 0x40)
                b = self.read_var_or_byte(sub, 0x20)
                flags = self.read_byte()
                return f"roomIntensityRGB({r},{g},{b},{flags});"
            elif sub in (0x0C, 0x8C):
                r = self.read_var_or_byte(sub, 0x80)
                g = self.read_var_or_byte(sub, 0x40)
                b = self.read_var_or_byte(sub, 0x20)
                sColor = self.read_var_or_byte(sub, 0x10)
                eColor = self.read_byte()
                return f"roomShadow({r},{g},{b},{sColor},{eColor});"
            elif sub in (0x0D, 0x8D):
                slot = self.read_var_or_byte(sub, 0x80)
                return f"saveString({slot});"
            elif sub in (0x0E, 0x8E):
                slot = self.read_var_or_byte(sub, 0x80)
                return f"loadString({slot});"
            elif sub in (0x0F, 0x8F):
                a = self.read_var_or_byte(sub, 0x80)
                b = self.read_var_or_byte(sub, 0x40)
                return f"roomTransform({a},{b});"
            elif sub in (0x10, 0x90):
                idx = self.read_var_or_byte(sub, 0x80)
                startcolor = self.read_var_or_byte(sub, 0x40)
                endcolor = self.read_var_or_byte(sub, 0x20)
                return f"cycleSpeed({idx},{startcolor},{endcolor});"
            return f"roomOps({sub:02X});"

        # getDist (base 0x34, all 4 variants)
        if opcode in (0x34, 0x74, 0xB4, 0xF4):
            result = self.read_byte()
            obj_a = self.read_var_or_word(opcode, 0x80)
            obj_b = self.read_var_or_word(opcode, 0x40)
            return f"Var[{result}] = getDist({obj_a},{obj_b});"

        # findObject (0x35 base, bits 7/6 encode var params for x/y)
        if opcode in (0x35, 0x75, 0xB5, 0xF5):
            result = self.read_byte()
            x = self.read_var_or_word(opcode, 0x80)
            y = self.read_var_or_word(opcode, 0x40)
            return f"Var[{result}] = findObject({x},{y});"

        # walkActorToObject (ScummVM: 0x36, 0x76, 0xB6, 0xF6)
        if opcode in (0x36, 0x76, 0xB6, 0xF6):
            actor = self.read_var_or_byte(opcode, 0x80)
            obj = self.read_var_or_word(opcode, 0x40)
            return f"walkActorToObject({actor},{obj});"

        # startObject (ScummVM: 0x37, 0x77, 0xB7, 0xF7)
        if opcode in (0x37, 0x77, 0xB7, 0xF7):
            obj = self.read_var_or_word(opcode, 0x80)
            script = self.read_var_or_byte(opcode, 0x40)
            args = self.read_args(opcode)
            args_str = ','.join(args) if args else ''
            return f"startObject({obj},{script},[{args_str}]);"

        # isLessEqual / isGreater
        if opcode & 0x1F == 0x18 and opcode not in (0x18,):
            # Already handled 0x18 as goto
            var = self.read_var_or_word(opcode, 0x80)
            val = self.read_var_or_word(opcode, 0x40)
            target = self.read_word()
            if opcode & 0x80:
                return f"if ({var} > {val}) /*{target:04X}*/ {{"
            return f"unless ({var} > {val}) goto {target:04X};"

        # subtract/add variations
        if opcode in (0x3A, 0xBA):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] -= {val};"

        # getActorScale
        if opcode in (0x3B, 0xBB):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorScale({actor});"

        # stopSound (0x3C/0xBC — NOT getActorWalkBox, which is a sub-op)
        if opcode in (0x3C, 0xBC):
            sound = self.read_var_or_byte(opcode, 0x80)
            return f"stopSound({sound});"

        # findInventory
        if opcode in (0x3D, 0x7D, 0xBD, 0xFD):
            result = self.read_byte()
            owner = self.read_var_or_byte(opcode, 0x80)
            idx = self.read_var_or_byte(opcode, 0x40)
            return f"Var[{result}] = findInventory({owner},{idx});"

        # walkActorTo
        if opcode in (0x3E, 0xBE):
            actor = self.read_var_or_byte(opcode, 0x80)
            x = self.read_var_or_word(opcode, 0x40)
            y = self.read_var_or_word(opcode, 0x20)
            return f"walkActorTo({actor},[{x},{y}]);"

        # drawBox
        if opcode in (0x3F, 0x7F, 0xBF, 0xFF):
            x1 = self.read_var_or_word(opcode, 0x80)
            y1 = self.read_var_or_word(opcode, 0x40)
            sub = self.read_byte()
            x2 = self.read_var_or_word(sub, 0x80)
            y2 = self.read_var_or_word(sub, 0x40)
            color = self.read_var_or_byte(sub, 0x20)
            return f"drawBox({x1},{y1},{x2},{y2},{color});"

        # cutscene
        if opcode == 0x40:
            args = self.read_args(opcode)
            args_str = ','.join(args) if args else ''
            return f"cutscene([{args_str}]);"

        # isLess (comparison)
        if opcode in (0x44, 0xC4):
            var = self.read_var_or_word(opcode, 0x80)
            val = self.read_var_or_word(opcode, 0x40)
            target = self.read_word()
            return f"unless ({var} > {val}) goto {target:04X};"

        # increment (ScummVM: 0x46 only; 0xC6 = decrement)
        if opcode == 0x46:
            var = self.read_byte()
            return f"Var[{var}]++;"

        # chainScript — 0x42/0xC2 (ScummVM v5 table). Was wrongly (0x4A,
        # 0xCA): those are recursive startScript, already caught by the
        # masked `& 0x1F == 0x0A` branch above, leaving this dead AND
        # leaving real 0x42 chains undecoded in the text disasm.
        if opcode in (0x42, 0xC2):
            script = self.read_var_or_byte(opcode, 0x80)
            args = self.read_args(opcode)
            args_str = ','.join(args) if args else ''
            return f"chainScript({script},[{args_str}]);"

        # getActorWidth
        if opcode in (0x4C, 0xCC):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorWidth({actor});"

        # waitForSentence
        if opcode == 0x4C:
            return "waitForSentence();"

        # pickupObject
        if opcode in (0x50, 0xD0):
            obj = self.read_var_or_word(opcode, 0x80)
            return f"pickupObject({obj});"

        # actorFollowCamera (NOT getActorCostume — see structured decoder note)
        if opcode in (0x52, 0xD2):
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"actorFollowCamera({actor});"

        # setObjectName
        if opcode in (0x54, 0xD4):
            obj = self.read_var_or_word(opcode, 0x80)
            name = self.read_string()
            return f'setObjectName({obj},"{name}");'

        # decrement (ScummVM: 0xC6 only; 0x56/0xD6 = getActorMoving)
        if opcode == 0xC6:
            var = self.read_byte()
            return f"Var[{var}]--;"

        # beginOverride
        if opcode == 0x58:
            return "beginOverride();"

        # add
        if opcode in (0x5A, 0xDA):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] += {val};"

        # divide
        if opcode in (0x5B, 0xDB):
            result = self.read_byte()
            val = self.read_var_or_word(opcode, 0x80)
            return f"Var[{result}] /= {val};"

        # oldRoomEffect
        if opcode == 0x5C:
            sub = self.read_byte()
            val = self.read_word_signed()
            if sub == 0x03:
                return f"oldRoomEffect-set({val});"
            return f"oldRoomEffect({sub},{val});"

        # setClass
        if opcode in (0x5D, 0xDD):
            obj = self.read_var_or_word(opcode, 0x80)
            classes = self.read_args(opcode)
            classes_str = ','.join(classes)
            return f"setClass({obj},[{classes_str}]);"

        # freezeScripts
        if opcode in (0x60, 0xE0):
            script = self.read_var_or_byte(opcode, 0x80)
            return f"freezeScripts({script});"

        # stopScript
        if opcode in (0x62, 0xE2):
            script = self.read_var_or_byte(opcode, 0x80)
            return f"stopScript({script});"

        # stopObjectScript
        if opcode in (0x6E, 0xEE):
            obj = self.read_var_or_word(opcode, 0x80)
            return f"stopObjectScript({obj});"

        # getActorFacing
        if opcode in (0x63, 0xE3):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorFacing({actor});"

        # getActorMoving (ScummVM: 0x56, 0xD6)
        if opcode in (0x56, 0xD6):
            result = self.read_byte()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorMoving({actor});"

        # getScriptRunning
        if opcode in (0x68, 0xE8):
            result = self.read_byte()
            script = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getScriptRunning({script});"

        # debug(N) in v4 and v5 -- see the note in the structured decoder.
        if opcode in (0x6B, 0xEB):
            val = self.read_var_or_word(opcode, 0x80)
            return f"debug({val});"

        # getActorWidth (0x6C/0xEC) — see the structured decoder's note; this
        # is NOT soundKludge (that is 0x4C, and v4 disables it).
        if opcode in (0x6C, 0xEC):
            result = self.read_result_pos()
            actor = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = getActorWidth({actor});"

        # isActorInBox (another encoding)
        if opcode in (0x6F, 0xEF):
            actor = self.read_var_or_byte(opcode, 0x80)
            box = self.read_var_or_byte(opcode, 0x40)
            target = self.read_word()
            return f"unless (isActorInBox({actor},{box})) goto {target:04X};"

        # isSoundRunning
        if opcode in (0x70, 0xF0):
            result = self.read_byte()
            sound = self.read_var_or_byte(opcode, 0x80)
            return f"Var[{result}] = isSoundRunning({sound});"

        # loadRoom
        if opcode in (0x72, 0xF2):
            room = self.read_var_or_byte(opcode, 0x80)
            return f"loadRoom({room});"

        # verbOps
        if opcode in (0x7A, 0xFA):
            verb = self.read_var_or_byte(opcode, 0x80)
            ops = []
            while True:
                sub = self.read_byte()
                if sub == 0xFF:
                    break
                if sub in (0x01, 0x81):
                    val = self.read_var_or_word(sub, 0x80)
                    ops.append(f"Image({val})")
                elif sub in (0x02, 0x82):
                    val = self.read_string()
                    ops.append(f'Name("{val}")')
                elif sub in (0x03, 0x83):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"Color({val})")
                elif sub in (0x04, 0x84):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"HiColor({val})")
                elif sub in (0x05, 0x85):
                    x = self.read_var_or_word(sub, 0x80)
                    y = self.read_var_or_word(sub, 0x40)
                    ops.append(f"At({x},{y})")
                elif sub == 0x06:
                    ops.append("On()")
                elif sub == 0x07:
                    ops.append("Off()")
                elif sub == 0x08:
                    ops.append("Delete()")
                elif sub == 0x09:
                    ops.append("New()")
                elif sub in (0x10, 0x90):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"DimColor({val})")
                elif sub == 0x11:
                    ops.append("Dim()")
                elif sub in (0x12, 0x92):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"Key({val})")
                elif sub == 0x13:
                    ops.append("Center()")
                elif sub in (0x14, 0x94):
                    val = self.read_var_or_word(sub, 0x80)
                    ops.append(f"SetToObject({val})")
                elif sub in (0x16, 0x96):
                    val = self.read_var_or_byte(sub, 0x80)
                    ops.append(f"BkColor({val})")
                else:
                    ops.append(f"op_{sub:02X}()")
                if self.ptr >= len(self.data):
                    break
            ops_str = ','.join(ops)
            return f"verbOps({verb},[{ops_str}]);"

        # getActorAtPosition
        if opcode in (0x79, 0xF9):
            result = self.read_byte()
            x = self.read_var_or_word(opcode, 0x80)
            y = self.read_var_or_word(opcode, 0x40)
            return f"Var[{result}] = getActorAtPosition({x},{y});"

        # breakHere
        if opcode == 0x80:
            return "breakHere();"

        # isGreater / isLessEqual variations
        if opcode & 0x1F == 0x04:
            var = self.read_var_or_word(opcode, 0x80)
            val = self.read_var_or_word(opcode, 0x40)
            target = self.read_word()
            if opcode & 0x80:
                return f"if ({var} >= {val}) /*{target:04X}*/ {{"
            return f"unless ({var} >= {val}) goto {target:04X};"

        # cursorCommand
        if opcode in (0x7C, 0xFC):
            sub = self.read_byte()
            if sub == 0x01:
                return "cursorOn();"
            elif sub == 0x02:
                return "cursorOff();"
            elif sub == 0x03:
                return "userputOn();"
            elif sub == 0x04:
                return "userputOff();"
            elif sub == 0x05:
                return "cursorSoftOn();"
            elif sub == 0x06:
                return "cursorSoftOff();"
            elif sub == 0x07:
                return "userputSoftOn();"
            elif sub == 0x08:
                return "userputSoftOff();"
            elif sub in (0x09, 0x89):
                idx = self.read_var_or_byte(sub, 0x80)
                ch = self.read_var_or_byte(sub, 0x40)
                return f"setCursorImg({idx},{ch});"
            elif sub in (0x0A, 0x8A):
                idx = self.read_var_or_byte(sub, 0x80)
                return f"setCursorHotspot({idx});"
            elif sub in (0x0B, 0x8B):
                idx = self.read_var_or_byte(sub, 0x80)
                return f"initCharset({idx});"
            elif sub in (0x0C, 0x8C):
                args = self.read_args(sub)
                args_str = ','.join(args) if args else ''
                return f"charsetColors([{args_str}]);"
            elif sub in (0x0D, 0x8D):
                idx = self.read_var_or_byte(sub, 0x80)
                return f"loadCursor({idx});"
            return f"cursorCommand({sub:02X});"

        # wait
        if opcode == 0xAE:
            sub = self.read_byte()
            if sub in (0x01, 0x81):
                actor = self.read_var_or_byte(sub, 0x80)
                return f"waitForActor({actor});"
            elif sub == 0x02:
                return "waitForMessage();"
            elif sub == 0x03:
                return "waitForCamera();"
            elif sub == 0x04:
                return "waitForSentence();"
            return f"wait({sub:02X});"

        # endCutscene
        if opcode == 0xC0:
            return "endCutscene();"

        # endOverride
        if opcode == 0xC8:
            return "endOverride();"

        # pseudoRoom
        if opcode == 0xCC:
            args = self.read_args(opcode)
            args_str = ','.join(args) if args else ''
            return f"pseudoRoom([{args_str}]);"

        # Default: unknown opcode
        return f"op_{opcode:02X}();"

    def disassemble(self, end: Optional[int] = None) -> List[Instruction]:
        """Disassemble all instructions up to end offset.
        Self-terminates after DISASM_TIMEOUT_SECS to prevent runaway memory use."""
        instructions = []
        limit = end if end is not None else len(self.data)

        try:
            with _disasm_watchdog():
                while self.ptr < limit:
                    inst = self.disasm_one()
                    if inst is None:
                        break
                    instructions.append(inst)

                    # Stop on end markers
                    if inst.opcode in (0x00, 0xA0):
                        break

                    # Safety limit
                    if len(instructions) > 5000:
                        break
        except DisasmTimeout:
            import sys
            print(f"WARNING: disassemble() timed out after {DISASM_TIMEOUT_SECS}s "
                  f"at ptr={self.ptr}/{len(self.data)}, {len(instructions)} instructions",
                  file=sys.stderr)

        return instructions


def disasm_to_text(data: bytes, base_offset: int = 0) -> str:
    """Disassemble bytecode to descumm-like text."""
    disasm = ScummDisasm(data, base_offset)
    instructions = disasm.disassemble()

    lines = []
    for inst in instructions:
        lines.append(f"[{inst.offset:04X}] ({inst.opcode:02X}) {inst.text}")
    lines.append("END")

    return '\n'.join(lines)


# =====================================================================
# Structured disassembler for SCUMM v5 with correct byte counting.
# Produces dicts with offset, opcode, type, params, strings, jump targets.
# All result positions read as WORDS (not bytes) per ScummVM v5.
# =====================================================================

class ScummV5Reader:
    """SCUMM v3/v4/v5 bytecode reader for structured output.

    Layered like ScummVM: v5 base, v4 overrides (ScummEngine_v4), v3
    overrides on top (ScummEngine_v3 derives from v4).  Gates therefore
    test `version <= 4` for the v4 family and `version == 3` for v3-only.
    Pass version=4 for MI1 EGA, version=3 for Loom EGA (v3old).
    V4 overrides: 0x25/0x65/0xA5/0xE5 = drawObject (not pickupObject),
    0x22/0xA2 = saveLoadGame (not getAnimCounter),
    0x0F/0x4F/0x8F/0xCF = ifState, 0x2F/0x6F/0xAF/0xEF = ifNotState.
    V3 overrides (script_v3.cpp:29-40, script_v5.cpp version==3 paths):
    0x30/0xB0 = setBoxFlags (not matrixOps), 0x4C = waitForSentence,
    roomOps reads its two words BEFORE the sub-op, print sub-op 6 takes a
    word (height), actorOps scale takes two bytes, cursorCommand 14 two.

    `dialect` holds per-game operand rules that ScummVM keys on a game id
    rather than a version (game.json "dialect", via scumm_reader):
      wait_no_subop   0xAE has no sub-op byte and always waits for the
                      message (Indy3 DOS, script_v5.cpp o5_wait)
      actor_xy_byte   getActorX/Y take a var-or-BYTE actor (Indy3 DOS,
                      o5_getActorX/o5_getActorY)
      print_getname   keep getName(var) escapes in EVERY string, not only a
                      VerbOps Name, as {getNameVar(...)} tokens.  The
                      converter templates the global-var ones and strips
                      the rest, as this reader used to (MI2: room 32's card
                      prints the book's name between its subject and blurb)
      towns_start_music_result  0x02 startMusic stores a result first: the
                      FM-Towns v3 CD status query (o5_startMusic; Zak SC_009)
    """

    DIALECT_FLAGS = frozenset({'wait_no_subop', 'actor_xy_byte', 'print_getname',
                               'towns_start_music_result'})

    def __init__(self, data: bytes, version: int = 5, dialect=()):
        self.data = data
        self.ptr = 0
        self.version = version
        self.dialect = frozenset(dialect)
        unknown = self.dialect - self.DIALECT_FLAGS
        if unknown:
            raise ValueError(f"ScummV5Reader: unknown dialect flags {sorted(unknown)}")
        self._keep_getname = False  # VerbOps Name only (read_string)

    def read_byte(self) -> int:
        if self.ptr >= len(self.data):
            return 0
        b = self.data[self.ptr]
        self.ptr += 1
        return b

    def peek_byte(self) -> int:
        if self.ptr >= len(self.data):
            return 0
        return self.data[self.ptr]

    def read_word(self) -> int:
        if self.ptr + 2 > len(self.data):
            return 0
        w = struct.unpack('<H', self.data[self.ptr:self.ptr+2])[0]
        self.ptr += 2
        return w

    def read_word_signed(self) -> int:
        if self.ptr + 2 > len(self.data):
            return 0
        w = struct.unpack('<h', self.data[self.ptr:self.ptr+2])[0]
        self.ptr += 2
        return w

    def _decode_var_id(self, var_id: int) -> Dict:
        """Decode a raw SCUMM v5 variable ID, handling the 0x2000 indexed-array
        encoding. When bit 13 (0x2000) is set, an additional word is fetched
        from the script stream to compute the index offset.

        ScummVM's readVariable() code:
            if (var & 0x2000) {
                a = fetchScriptWord();
                if (a & 0x2000)
                    var += readVar(a & ~0x2000);  // runtime var lookup, no more script bytes
                else
                    var += a & 0xFFF;             // literal index
                var &= ~0x2000;
            }
        Note: the recursive readVar() reads from the VARIABLE ARRAY at runtime,
        NOT from the script stream. So only ONE extra word is read from the script."""
        if var_id & 0x2000:
            base = var_id & ~0x2000
            idx_word = self.read_word()  # only script read for the index
            if idx_word & 0x2000:
                # Index is a runtime variable reference — resolve the var ID
                # but do NOT read more script bytes
                ref_id = idx_word & ~0x2000
                if ref_id & 0x8000:
                    idx_ref = {"type": "bit", "id": ref_id & 0x7FFF}
                elif ref_id & 0x4000:
                    idx_ref = {"type": "local", "id": ref_id & 0x0FFF}
                else:
                    idx_ref = {"type": "global", "id": ref_id}
                return {"type": "indexed", "base": base, "index": idx_ref}
            else:
                idx = idx_word & 0xFFF
                final_id = base + idx
                # Clear the 0x2000 bit is already done; check remaining flags
                if final_id & 0x8000:
                    return {"type": "bit", "id": final_id & 0x7FFF}
                if final_id & 0x4000:
                    return {"type": "local", "id": final_id & 0x0FFF}
                return {"type": "global", "id": final_id}
        if var_id & 0x8000:
            return {"type": "bit", "id": var_id & 0x7FFF}
        if var_id & 0x4000:
            return {"type": "local", "id": var_id & 0x0FFF}
        return {"type": "global", "id": var_id}

    def read_result_pos(self) -> Dict:
        """Read SCUMM v5 result variable position (always a word).
        Returns dict: {"type": "global"/"local"/"bit"/"indirect"/"indexed", ...}"""
        var_id = self.read_word()
        return self._decode_var_id(var_id)

    def read_var_or_byte(self, sub_op: int, mask: int) -> Dict:
        """Read variable or immediate byte. Returns value dict."""
        if sub_op & mask:
            var_id = self.read_word()
            return self._decode_var_id(var_id)
        else:
            return {"type": "literal", "value": self.read_byte()}

    def _read_actor_xy_operand(self, opcode: int) -> Dict:
        """getActorX/Y's actor: a var-or-word, or a var-or-byte under the
        actor_xy_byte dialect (Indy3 DOS)."""
        if 'actor_xy_byte' in self.dialect:
            return self.read_var_or_byte(opcode, 0x80)
        return self.read_var_or_word(opcode, 0x80)

    def read_var_or_word(self, sub_op: int, mask: int) -> Dict:
        """Read variable or immediate word. Returns value dict."""
        if sub_op & mask:
            var_id = self.read_word()
            return self._decode_var_id(var_id)
        else:
            return {"type": "literal", "value": self.read_word()}

    def read_var_word(self) -> Dict:
        """Read a variable reference (always a word)."""
        var_id = self.read_word()
        return self._decode_var_id(var_id)

    def read_string(self) -> str:
        """Read a null-terminated string."""
        chars = []
        while self.ptr < len(self.data):
            c = self.read_byte()
            if c == 0:
                break
            elif c == 0xFF:
                code = self.read_byte()
                if code == 1:
                    # newline: 0xFF 0x01 is a two-byte escape with NO operand
                    # word.  The stray read_word() that used to sit here ate
                    # the first two characters of every continuation line
                    # ("All Rights Reserved." -> "l Rights Reserved.", the
                    # intro titles in room 10).  See ScummVM
                    # convertMessageToString(): codes 1/2/3/8 take no operand.
                    chars.append('^')  # newline
                elif code == 2:
                    pass  # keepText
                elif code == 3:
                    chars.append(chr(0xFF))  # wait marker
                elif code == 4:
                    var_word = self.read_word()
                    # getInt(var): a token with the FULL variable, so the
                    # converter maps it like every other global
                    # (scumm2mi64/util.py resolve_getint -> SCUMM64 escape
                    # $01 <SCUMM64 global>).  The low byte alone named the
                    # wrong variable for every global >= 256 or remapped:
                    # MI2's winning number Var[268] (SCUMM64 Var[15]) printed
                    # Var[12].  ScummVM convertIntMessage: readVar(word).
                    if var_word & 0xE000 in (0, 0x4000):
                        kind = 'local' if var_word & 0x4000 else 'global'
                        chars.append(f"{{getIntVar({kind}:{var_word & 0x1FFF})}}")
                        continue
                    # Emit SCUMM64 escape: 0x01 + var_idx (low byte only, globals 0-255)
                    var_idx = var_word & 0xFF
                    if var_idx in (0x00, 0xFE, 0xFF):
                        import sys
                        print(f"WARNING: getInt var_idx {var_idx:#x} collides with "
                              f"string terminator/marker — text may be truncated",
                              file=sys.stderr)
                    chars.append(chr(0x01))
                    chars.append(chr(var_idx))
                elif code == 7:
                    # getString(N) — runtime-loaded string slot.  Expose as a
                    # recognizable token so the SCUMM64 converter can detect
                    # `print(actor, getString(N))` (SC_79 pirate response)
                    # and emit OP_PRINT_DYN_VAR.  Other code-5/6 escapes
                    # (getVerb, getName) are silently consumed below to
                    # preserve pre-2026-05-17 behavior — they were inert
                    # tokens that left the text rendering with gaps, and
                    # leaking them as visible `{getName(N)}` literals
                    # caused on-screen artifacts in normal speech.
                    val = self.read_word()
                    if self.version == 3:
                        # v3: the word names a VARIABLE holding the string
                        # slot (string.cpp:1947 readVar).  Distinct token so
                        # no consumer mistakes it for a literal slot.
                        chars.append(f"{{getStringVar({val})}}")
                    else:
                        chars.append(f"{{getString({val})}}")
                elif code == 6 and (self.version == 3 or self._keep_getname
                                    or 'print_getname' in self.dialect):
                    # v3 getName: the word names a VARIABLE holding the
                    # object (ScummVM convertNameMessage readVar).  Loom's
                    # SC_007/SC_008 print the hovered object's name under
                    # the icon with print(254) — the glyph-print lowering
                    # (scumm2mi64/glyph_print.py) consumes this token.  v4/v5
                    # keep the silent skip below (MI1 speech relies on it),
                    # except in a VerbOps Name (_keep_getname): MI1 SC_009
                    # names the inventory verbs Text(getName(Var[134+i])),
                    # a dynamic verb label.
                    var = self._decode_var_id(self.read_word())
                    if (self.version == 3 or self._keep_getname
                            or var.get('type') == 'global'):
                        chars.append(f"{{getNameVar({var.get('type')}:{var.get('id')})}}")
                    # else print_getname with a local: dropped, as before (a
                    # message template can only read a global)
                elif code == 5 and self._keep_getname:
                    # getVerb(var) in a VerbOps Name: MI1 SC_012 builds the
                    # sentence line (verb 100) from getVerb(Var[107]) and
                    # getVerb(Var[110]).
                    var = self._decode_var_id(self.read_word())
                    chars.append(f"{{getVerbVar({var.get('type')}:{var.get('id')})}}")
                elif code in (5, 6):
                    self.read_word()  # silently skip getVerb / getName
                elif code == 8:
                    pass  # color prefix
                else:
                    # 9 startAnim, 10 sound, 12 color, 13, 14 charset (and any
                    # other code): ScummVM's resStrLen skips a word operand for
                    # every escape except 1/2/3/8, so the script stream does
                    # too.  Consumed silently (MI2 talk lines use startAnim).
                    self.read_word()
            elif c == 0x0D or c == 0x0A:
                chars.append('^')
            elif 32 <= c < 127:
                chars.append(chr(c))
            else:
                chars.append(f'\\x{c:02x}')
        return ''.join(chars)

    def _untouchable_v5(self, classes: List[Dict]) -> List[Dict]:
        """v5's Untouchable is class 32; SCUMM64 keeps it as class 24, its number in
        the small-header games ScummVM's getClass translates to.  One place, so
        every consumer sees 24.  MI2 scripts use 32 at 411 sites.  A REAL
        class 24 moves to 17 first (V5_REAL_CLASS24; build_class_table.py does
        the same to the DOBJ bits): MI2's parrots ask classOfIs(item, [24]) of
        the crackers, the only objects that carry it, and with untouchable
        folded onto 24 they never matched ("It doesn't seem
        interested").  MI2 uses class 17 nowhere."""
        if self.version < 5:
            return classes
        for c in classes:
            if c.get('type') != 'literal':
                continue
            n = c.get('value', 0) & 0x7F
            if n == 24:
                c['value'] = (c['value'] & 0x80) | V5_REAL_CLASS24
            elif n == 32:
                c['value'] = (c['value'] & 0x80) | 24
        return classes

    def read_args_list(self) -> List[Dict]:
        """Read SCUMM v5 variable-length argument list.
        Each entry: read sub-opcode byte, if 0xFF stop, else getVarOrDirectWord."""
        args = []
        while self.ptr < len(self.data):
            sub = self.read_byte()
            if sub == 0xFF:
                break
            args.append(self.read_var_or_word(sub, 0x80))
        return args

    def read_class_bytes_structured(self) -> list:
        """Read raw class bytes until 0xFF terminator (classOfIs/setClass).
        Unlike read_args_list, these are single bytes — NOT (sub_opcode, word) pairs.
        ScummVM: while ((cls = fetchScriptByte()) != 0xFF) { ... }"""
        classes = []
        while self.ptr < len(self.data):
            b = self.read_byte()
            if b == 0xFF:
                break
            classes.append({"type": "literal", "value": b})
        return classes

    def read_jump_target(self) -> int:
        """Read relative jump offset and compute absolute target.
        ScummVM: target = (ptr after reading offset) + signed_offset.
        I.e. _scriptPointer += fetchScriptWord()."""
        offs = self.read_word_signed()
        return (self.ptr + offs) & 0xFFFF

    def disasm_all(self) -> List[Dict]:
        """Walk entire bytecode and return list of structured instruction dicts.
        Does NOT stop at stopObjectCode — parses all bytes so multi-section
        scripts (jumped-to code after stop) are fully decoded.
        Self-terminates after DISASM_TIMEOUT_SECS to prevent runaway memory use."""
        instructions = []

        try:
            with _disasm_watchdog():
                while self.ptr < len(self.data):
                    start = self.ptr
                    opcode = self.read_byte()
                    base = opcode & 0x1F

                    inst = {"offset": start, "opcode": opcode, "length": 0}

                    try:
                        self._decode_structured(opcode, base, start, inst)
                    except (IndexError, struct.error):
                        inst["type"] = "error"
                        inst["desc"] = f"decode error at {start:04X}"

                    inst["length"] = self.ptr - start
                    instructions.append(inst)

                    if len(instructions) > 10000:
                        break
        except DisasmTimeout:
            import sys
            print(f"WARNING: disasm_all() timed out after {DISASM_TIMEOUT_SECS}s "
                  f"at ptr={self.ptr}/{len(self.data)}, {len(instructions)} instructions",
                  file=sys.stderr)

        return instructions

    def _decode_structured(self, opcode: int, base: int, start: int, inst: Dict):
        """Decode one opcode into structured dict.
        Uses EXACT opcode matching per ScummVM v5 opcode table.
        No base-masked dispatch (SCUMM v5 0x20-0x3F are different ops from 0x00-0x1F)."""

        # stopObjectCode
        if opcode in (0x00, 0xA0):
            inst["type"] = "stop"
            return

        # putActor - all 8 variants
        if opcode in (0x01, 0x21, 0x41, 0x61, 0x81, 0xA1, 0xC1, 0xE1):
            inst["type"] = "put_actor"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["x"] = self.read_var_or_word(opcode, 0x40)
            inst["y"] = self.read_var_or_word(opcode, 0x20)
            return

        # startMusic
        if opcode in (0x02, 0x82):
            inst["type"] = "start_music"
            # FM-Towns v3 (o5_startMusic): a CD status query that stores a
            # result (0 = CD polled idle, 254 = current CD sound, 255 = CD
            # volume, else track length) -- result var first.
            if 'towns_start_music_result' in self.dialect:
                inst["result"] = self.read_result_pos()
            inst["music"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getActorRoom
        if opcode in (0x03, 0x83):
            inst["type"] = "get_actor_room"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # isGreaterEqual
        if opcode in (0x04, 0x84):
            inst["type"] = "cond_ge"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # drawObject — V4 (GF_SMALL_HEADER): all variants use (obj, x, y)
        # V4 remaps 0x25/0x45/0x65/0xA5/0xC5/0xE5 to drawObject
        _v4_draw_object_set = (0x05, 0x25, 0x45, 0x65, 0x85, 0xA5, 0xC5, 0xE5)
        # v5: 0x15/0x55/0x95/0xD5 are actorFromPos (script_v5.cpp table)
        _v5_draw_object_set = (0x05, 0x45, 0x85, 0xC5)
        _draw_set = _v4_draw_object_set if self.version <= 4 else _v5_draw_object_set
        if opcode in _draw_set:
            inst["type"] = "draw_object"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            if self.version <= 4:
                # GF_SMALL_HEADER: getVarOrDirectWord(PARAM_2), getVarOrDirectWord(PARAM_3)
                inst["x"] = self.read_var_or_word(opcode, 0x40)
                inst["y"] = self.read_var_or_word(opcode, 0x20)
            else:
                # o5_drawObject: a sub-op byte whose low 5 bits select the
                # form and whose high bits are the PARAM_n var flags.
                first = self.read_byte()
                sub = first & 0x1F
                if sub == 0x01:
                    inst["x"] = self.read_var_or_word(first, 0x80)
                    inst["y"] = self.read_var_or_word(first, 0x40)
                elif sub == 0x02:
                    inst["state"] = self.read_var_or_word(first, 0x80)
                # 0x1F: neither position nor state
            return

        # getActorElevation
        if opcode in (0x06, 0x86):
            inst["type"] = "get_actor_elevation"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getStringWidth (script_v5.cpp:170/330; v3/v4 inherit it): the
        # width in pixels of string slot N.  Same nibble as setState, but NOT
        # setState: 0x67 is 3 bytes (result + direct byte), setState's
        # 0x47/0xC7 layout would read 4.
        if opcode in (0x67, 0xE7):
            inst["type"] = "get_string_width"
            inst["result"] = self.read_result_pos()
            inst["string"] = self.read_var_or_byte(opcode, 0x80)
            return

        # setState
        if opcode in (0x07, 0x47, 0x87, 0xC7):
            # setState (ScummVM: 0x07/0x47/0x87/0xC7; 0x57/0xD7 = or)
            inst["type"] = "set_state"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["state"] = self.read_var_or_byte(opcode, 0x40)
            return

        # isNotEqual
        if opcode in (0x08, 0x88):
            inst["type"] = "cond_ne"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # isEqual
        if opcode in (0x48, 0xC8):
            inst["type"] = "cond_eq"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # equalZero
        if opcode == 0x28:
            inst["type"] = "cond_zero"
            inst["var"] = self.read_var_word()
            inst["target"] = self.read_jump_target()
            return

        # notEqualZero
        if opcode == 0xA8:
            inst["type"] = "cond_not_zero"
            inst["var"] = self.read_var_word()
            inst["target"] = self.read_jump_target()
            return

        # faceActor
        if opcode in (0x09, 0x49, 0x89, 0xC9):
            inst["type"] = "face_actor"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["obj"] = self.read_var_or_word(opcode, 0x40)
            return

        # delayVariable (0x2B — NOT subtract; uses fetchScriptWord for var index)
        if opcode == 0x2B:
            inst["type"] = "delay_variable"
            var_word = self.read_word()
            if var_word & 0x4000:
                inst["var"] = {"type": "local", "id": var_word & 0x0FFF}
            elif var_word & 0x8000:
                inst["var"] = {"type": "bit", "id": var_word & 0x7FFF}
            else:
                inst["var"] = {"type": "global", "id": var_word & 0x0FFF}
            return

        # startScript — all 8 bit combinations map to o5_startScript
        # (ScummVM script_v5.cpp opcode table: 0x0a/2a/4a/6a/8a/aa/ca/ea).
        # bit 5 (0x20) = freeze-resistant (F flag), bit 6 (0x40) = RECURSIVE:
        # ScummVM runScript does `if (!recursive) stopScript(script)` — a
        # recursive start lets multiple instances of the same script id
        # coexist (jail cells 0x6A LS_207 x3, hellcliff fires LS_203 x4).
        if opcode in (0x0A, 0x2A, 0x4A, 0x6A, 0x8A, 0xAA, 0xCA, 0xEA):
            inst["type"] = "start_script"
            inst["background"] = bool(opcode & 0x20)  # bit 5 = freeze-proof/background (F flag)
            inst["recursive"] = bool(opcode & 0x40)   # bit 6 = no duplicate-kill
            inst["script"] = self.read_var_or_byte(opcode, 0x80)
            inst["args"] = self.read_args_list()
            return

        # getVerbEntrypoint
        if opcode in (0x0B, 0x4B, 0x8B, 0xCB):
            inst["type"] = "get_verb_entrypoint"
            inst["result"] = self.read_result_pos()
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            # ScummVM o5_getVerbEntrypoint reads BOTH operands via
            # getVarOrDirectWord — verb is a WORD, not a byte. Reading it as a
            # byte under-consumed 1 byte whenever the verb was a direct literal
            # (e.g. the rubber chicken's getVerbEntrypoint(Local[0],8) = `08 00`),
            # leaving the `00` to be misparsed as a stopObjectCode that
            # truncated the rest of the handler — collapsing the chicken's USE
            # swap-bounce to a bare STOP.
            inst["verb"] = self.read_var_or_word(opcode, 0x40)
            return

        # resourceRoutines
        if opcode in (0x0C, 0x8C):
            inst["type"] = "resource"
            sub = self.read_byte()
            inst["sub"] = sub
            # ScummVM: op = sub & 0x3F (bit 5 is part of the op; only the
            # FM-Towns games use ops >= 32, sound/CD volume, below).
            sub_base = sub & 0x3F
            if sub_base in (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
                            0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E,
                            0x0F, 0x10,   # 0x0F=unlockCostume, 0x10=unlockRoom
                            0x12, 0x13,   # 0x12=loadCharset, 0x13=nukeCharset
                            0x20, 0x21, 0x23, 0x24, 0x25):
                inst["res"] = self.read_var_or_byte(sub, 0x80)
            # FM-Towns sound ops (o5_resourceRoutines 35/36/37): 35 setVolumeCD
            # and 37 setSoundNote take one more var-or-byte, 36 setSoundVolume
            # a var-or-byte and a plain byte (Zak FM-Towns SC_034).
            if sub_base in (0x23, 0x24, 0x25):
                inst["arg"] = self.read_var_or_byte(sub, 0x40)
            if sub_base == 0x24:
                inst["arg2"] = {"type": "literal", "value": self.read_byte()}
            # sub 0x11 = SO_CLEAR_HEAP (clearHeap): NO operands. This was wrongly
            # treated as "loadFlObject: 2 params" and read 2 phantom operand
            # bytes, desyncing the parser and silently swallowing the following
            # opcode. ScummVM o5_resourceRoutines: case 17 (0x11) SO_CLEAR_HEAP
            # has no params; loadFlObject is case 20 (0x14), handled below.
            # Concretely this dropped SC_001's `CursorShow` at $0674 (clearHeap
            # at $0672 ate the `2C 01`), leaving the cursor hidden in gameplay.
            if sub_base == 0x14:
                inst["res"] = self.read_var_or_byte(sub, 0x80)
                inst["res2"] = self.read_var_or_word(sub, 0x40)
            return

        # walkActorToActor
        if opcode in (0x0D, 0x4D, 0x8D, 0xCD):
            inst["type"] = "walk_actor_to_actor"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["to_actor"] = self.read_var_or_byte(opcode, 0x40)
            inst["dist"] = self.read_byte()
            return

        # putActorAtObject
        if opcode in (0x0E, 0x4E, 0x8E, 0xCE):
            inst["type"] = "put_actor_at_object"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["obj"] = self.read_var_or_word(opcode, 0x40)
            return

        # V4: 0x0F/0x4F/0x8F/0xCF = ifState (NOT v5's getObjectState)
        #     0x2F/0x6F/0xAF/0xEF = ifNotState (disabled in V5)
        # V5: 0x0F/0x8F = getObjectState (handled below); 0x4F/0xCF = ifState
        if self.version <= 4 and opcode in (0x0F, 0x4F, 0x8F, 0xCF):
            inst["type"] = "if_state"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["state"] = self.read_var_or_byte(opcode, 0x40)
            inst["target"] = self.read_jump_target()
            return

        if self.version <= 4 and opcode in (0x2F, 0x6F, 0xAF, 0xEF):
            inst["type"] = "if_not_state"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["state"] = self.read_var_or_byte(opcode, 0x40)
            inst["target"] = self.read_jump_target()
            return

        # V5: o5_getObjectState (script_v5.cpp: getResultPos, then
        # getVarOrDirectWord(PARAM_1)).
        if self.version > 4 and opcode in (0x0F, 0x8F):
            inst["type"] = "get_object_state"
            inst["result"] = self.read_result_pos()
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            return

        # o5_getClosestObjActor.  v3/v4 inherit it from v5's table
        # (ScummEngine_v4/v3::setupOpcodes do not override 0x66); MI1 and the
        # EGA v3 games never use it, Zak FM-Towns does (room 12 LS_200).
        if opcode in (0x66, 0xE6):
            inst["type"] = "get_closest_obj_actor"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_word(opcode, 0x80)
            return

        # getObjectOwner
        if opcode in (0x10, 0x90):
            inst["type"] = "get_object_owner"
            inst["result"] = self.read_result_pos()
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            return

        # animateActor (ScummVM script_v5.cpp:63,143,223,303 — 0x11/0x51/0x91/0xD1).
        # Note: 0x71/0xF1 is getActorCostume (script_v5.cpp:183,343), NOT
        # animateActor; that bug previously stole costume queries into the
        # animate path silently — see the 0x52/0xD2 actorFollowCamera fix
        # in this file for the same class of mistake.
        if opcode in (0x11, 0x51, 0x91, 0xD1):
            inst["type"] = "animate_actor"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["anim"] = self.read_var_or_byte(opcode, 0x40)
            return

        # getActorCostume
        if opcode in (0x71, 0xF1):
            inst["type"] = "get_actor_costume"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # panCameraTo
        if opcode in (0x12, 0x92):
            inst["type"] = "pan_camera"
            inst["x"] = self.read_var_or_word(opcode, 0x80)
            return

        # actorOps (0x73/0xF3 are roomOps: script_v5.cpp:185/345)
        if opcode in (0x13, 0x53, 0x93, 0xD3):
            self._decode_actor_ops(opcode, inst)
            return

        # getDist (base 0x34, bit7=a var, bit6=b var) — must check before print
        if opcode in (0x34, 0x74, 0xB4, 0xF4):
            inst["type"] = "get_dist"
            inst["result"] = self.read_result_pos()
            inst["a"] = self.read_var_or_word(opcode, 0x80)
            inst["b"] = self.read_var_or_word(opcode, 0x40)
            return

        # print (base 0x14, bit7=actor var; NOT 0x74/0xF4 which are getDist)
        if opcode in (0x14, 0x94):
            inst["type"] = "print"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            self._decode_print_parts(inst)
            return

        # printEgo
        if opcode == 0xD8:
            inst["type"] = "print_ego"
            self._decode_print_parts(inst)
            return

        # actorFromPos (0x15 base — NOT 0x75/0xF5 which are findObject variants)
        if opcode in (0x15, 0x55, 0x95, 0xD5):
            inst["type"] = "actor_from_pos"
            inst["result"] = self.read_result_pos()
            inst["x"] = self.read_var_or_word(opcode, 0x80)
            # o5_actorFromPos reads BOTH x and y (script_v5.cpp:416).  Omitting
            # the y read under-consumed 2 bytes and desynced the whole rest of
            # the script: room 002's LS_203 decoded into a bogus `multiply`
            # whose operand bytes a real `jump` targeted mid-instruction.
            inst["y"] = self.read_var_or_word(opcode, 0x40)
            return

        # getRandomNr (0x76/0xF6 are walkActorToObject variants, not getRandomNr)
        if opcode in (0x16, 0x96):
            inst["type"] = "get_random"
            inst["result"] = self.read_result_pos()
            inst["max"] = self.read_var_or_byte(opcode, 0x80)
            return

        # and (ScummVM: 0x17, 0x97)
        if opcode in (0x17, 0x97):
            inst["type"] = "and"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # or (ScummVM: 0x57, 0xD7)
        if opcode in (0x57, 0xD7):
            inst["type"] = "or"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # jumpRelative (unconditional goto)
        if opcode == 0x18:
            inst["type"] = "jump"
            inst["target"] = self.read_jump_target()
            return

        # isLessEqual (o5_lessOrEqual): 0x38 = lit PARAM_1, 0xB8 = var PARAM_1.
        # Bug fix: 0xB8 was previously misclassified as cond_gt
        # (because of the historical scumm_disasm grouping), which inverted
        # every threshold check in SC_71/SC_72/SC_86/SC_97 (the duel logic).
        # See ScummVM script_v5.cpp:112,272 and script_v4.cpp setupOpcodes
        # (v4 inherits these from v5 without overriding).
        if opcode in (0x38, 0xB8):
            inst["type"] = "cond_le"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # isGreater (o5_isGreater): 0x78 = lit PARAM_1, 0xF8 = var PARAM_1.
        # Previously also included 0x98 (=systemOps) and 0xB8 (=isLessEqual);
        # both removed — handled by their own dispatches.
        if opcode in (0x78, 0xF8):
            inst["type"] = "cond_gt"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # systemOps (o5_systemOps): 1-byte sub-op encodes restart/pause/quit.
        # 2 bytes total.  SCUMM64 doesn't translate these — emitted as a
        # synthetic 'system_ops' type so the converter can skip without
        # desyncing.  See ScummVM script_v5.cpp:232 / o5_systemOps body.
        if opcode == 0x98:
            inst["type"] = "system_ops"
            inst["sub"] = self.read_byte()
            return

        # doSentence - all 8 variants
        if opcode in (0x19, 0x39, 0x59, 0x79, 0x99, 0xB9, 0xD9, 0xF9):
            inst["type"] = "do_sentence"
            verb = self.read_var_or_byte(opcode, 0x80)
            inst["verb"] = verb
            v = verb.get("value", 0) if verb.get("type") == "literal" else -1
            if v not in (0xFE, 0xFF):
                inst["obj_a"] = self.read_var_or_word(opcode, 0x40)
                inst["obj_b"] = self.read_var_or_word(opcode, 0x20)
            return

        # move
        if opcode in (0x1A, 0x9A):
            inst["type"] = "move"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # multiply (0x1B/0x9B only — 0x7B/0xFB are getActorWalkBox)
        if opcode in (0x1B, 0x9B):
            inst["type"] = "multiply"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # getActorWalkBox
        if opcode in (0x7B, 0xFB):
            inst["type"] = "get_actor_walkbox"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # startSound
        if opcode in (0x1C, 0x9C):
            inst["type"] = "start_sound"
            inst["sound"] = self.read_var_or_byte(opcode, 0x80)
            return

        # ifClassOfIs
        if opcode in (0x1D, 0x9D):  # 0x7D/0xFD are findInventory
            inst["type"] = "class_of_is"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["classes"] = self._untouchable_v5(self.read_args_list())
            inst["target"] = self.read_jump_target()
            return

        # walkActorTo - all 8 variants
        if opcode in (0x1E, 0x3E, 0x5E, 0x7E, 0x9E, 0xBE, 0xDE, 0xFE):
            inst["type"] = "walk_actor_to"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["x"] = self.read_var_or_word(opcode, 0x40)
            inst["y"] = self.read_var_or_word(opcode, 0x20)
            return

        # isActorInBox (ScummVM script_v5.cpp: 0x1F/0x5F/0x9F/0xDF; 0x7F is
        # drawBox, below -- read as isActorInBox it desynced Indy4 SC_49/50)
        if opcode in (0x1F, 0x5F, 0x9F, 0xDF):
            inst["type"] = "is_actor_in_box"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["box"] = self.read_var_or_byte(opcode, 0x40)
            inst["target"] = self.read_jump_target()
            return

        # drawBox: 0x3F/0x7F/0xBF/0xFF (script_v5.cpp)
        if opcode in (0x3F, 0x7F, 0xBF, 0xFF):
            inst["type"] = "draw_box"
            inst["x1"] = self.read_var_or_word(opcode, 0x80)
            inst["y1"] = self.read_var_or_word(opcode, 0x40)
            sub = self.read_byte()
            inst["x2"] = self.read_var_or_word(sub, 0x80)
            inst["y2"] = self.read_var_or_word(sub, 0x40)
            inst["color"] = self.read_var_or_byte(sub, 0x20)
            return

        # stopMusic
        if opcode == 0x20:
            inst["type"] = "stop_music"
            return

        # V4: saveLoadGame, V5: getAnimCounter (same byte count: result_pos + var_or_byte)
        if opcode in (0x22, 0xA2):
            if self.version <= 4:
                inst["type"] = "save_load_game"
            else:
                inst["type"] = "get_anim_counter"
            inst["result"] = self.read_result_pos()
            inst["param"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getActorY
        if opcode in (0x23, 0xA3):
            inst["type"] = "get_actor_y"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self._read_actor_xy_operand(opcode)
            return

        # loadRoomWithEgo
        if opcode in (0x24, 0x64, 0xA4, 0xE4):
            inst["type"] = "load_room_with_ego"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["room"] = self.read_var_or_byte(opcode, 0x40)
            inst["x"] = self.read_word_signed()
            inst["y"] = self.read_word_signed()
            return

        # pickupObject (V5 only — in V4, 0x25/0x65/0xA5/0xE5 are drawObject, handled above)
        if self.version > 4 and opcode in (0x25, 0x65, 0xA5, 0xE5):
            inst["type"] = "pickup_object"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["room"] = self.read_var_or_byte(opcode, 0x40)
            return

        # setVarRange
        if opcode in (0x26, 0xA6):
            inst["type"] = "set_var_range"
            inst["result"] = self.read_result_pos()
            count = self.read_byte()
            inst["count"] = count
            values = []
            for _ in range(count):
                if opcode & 0x80:
                    values.append(self.read_word())
                else:
                    values.append(self.read_byte())
            inst["values"] = values
            return

        # V4: 0xA7 is saveLoadVars, not stringOps (o4_saveLoadVars,
        # script_v4.cpp:145-260): a save(1)/load byte, then sub-ops until a
        # 0 byte or the 0x04 / 0x1F terminators.  1 = var range (two result
        # positions), 2 = string range (two var-or-byte), 3 = file name.
        if opcode == 0xA7 and self.version <= 4:
            inst["type"] = "save_load_vars"
            inst["sub"] = self.read_byte()
            ops = []
            while self.ptr < len(self.data):
                so = self.read_byte()
                if so == 0:
                    break
                sb = so & 0x1F
                if sb == 0x01:
                    ops.append({"sub": sb, "a": self.read_result_pos(),
                                "b": self.read_result_pos()})
                elif sb == 0x02:
                    ops.append({"sub": sb,
                                "a": self.read_var_or_byte(so, 0x80),
                                "b": self.read_var_or_byte(so, 0x40)})
                elif sb == 0x03:
                    ops.append({"sub": sb, "name": self.read_string()})
                else:
                    ops.append({"sub": sb})
                    if sb in (0x04, 0x1F):
                        break
            inst["ops"] = ops
            return

        # stringOps (V4: only 0x27; V5: 0x27 and 0xA7)
        if opcode in (0x27, 0xA7):
            inst["type"] = "string_ops"
            sub = self.read_byte()
            inst["sub"] = sub
            sb = sub & 0x1F
            if sb == 0x01:
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["text"] = self.read_string()  # putCodeInString: inline null-terminated string
            elif sb == 0x02:
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["idx2"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x03:
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["char_offset"] = self.read_var_or_byte(sub, 0x40)
                inst["ch"] = self.read_var_or_byte(sub, 0x20)
            elif sb == 0x04:
                inst["result_var"] = self.read_result_pos()
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["char_offset"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x05:
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["size"] = self.read_var_or_byte(sub, 0x40)
            return

        # setOwnerOf
        if opcode in (0x29, 0x69, 0xA9, 0xE9):
            inst["type"] = "set_owner"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["owner"] = self.read_var_or_byte(opcode, 0x40)
            return

        # subtract (0x2B is delayVariable, not subtract)
        # 0xAB/0xEB are saveRestoreVerbs, NOT subtract
        if opcode in (0x3A, 0xBA):
            inst["type"] = "subtract"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # saveRestoreVerbs (0xAB/0xEB)
        if opcode in (0xAB, 0xEB):
            inst["type"] = "save_restore_verbs"
            sub_op = self.read_byte()
            inst["sub"] = sub_op
            inst["a"] = self.read_var_or_byte(sub_op, 0x80)
            inst["b"] = self.read_var_or_byte(sub_op, 0x40)
            inst["c"] = self.read_var_or_byte(sub_op, 0x20)
            return

        # isSoundRunning (0x7C/0xFC — NOT cursor_command!)
        if opcode in (0x7C, 0xFC):
            inst["type"] = "is_sound_running"
            inst["result"] = self.read_result_pos()
            inst["sound"] = self.read_var_or_byte(opcode, 0x80)
            return

        # cursorCommand (0x2C only)
        if opcode == 0x2C:
            inst["type"] = "cursor_command"
            sub = self.read_byte()
            inst["sub"] = sub
            sb = sub & 0x1F
            if sb in (0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08):
                pass  # on/off/userput variants, no params
            elif sb == 0x09:
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["ch"] = self.read_var_or_byte(sub, 0x40)
            # Operand counts per o5_cursorCommand (script_v5.cpp:881-930):
            elif sb == 0x0A:    # SO_CURSOR_IMAGE: cursor, charset letter
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["ch"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x0B:    # SO_CURSOR_HOTSPOT: cursor, x, y
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["x"] = self.read_var_or_byte(sub, 0x40)
                inst["y"] = self.read_var_or_byte(sub, 0x20)
            elif sb in (0x0C, 0x0D):   # SO_CURSOR_SET / SO_CHARSET_SET
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x0E:    # charset colours (v3: two var-or-byte)
                if self.version == 3:
                    inst["a"] = self.read_var_or_byte(sub, 0x80)
                    inst["b"] = self.read_var_or_byte(sub, 0x40)
                else:
                    inst["args"] = self.read_args_list()
            return

        # getActorX (base 0x43, bit7=actor var)
        if opcode in (0x43, 0xC3):
            inst["type"] = "get_actor_x"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self._read_actor_xy_operand(opcode)
            return

        # delay
        if opcode == 0x2E:
            inst["type"] = "delay"
            d_lo = self.read_byte()
            d_mid = self.read_byte()
            d_hi = self.read_byte()
            inst["frames"] = d_lo | (d_mid << 8) | (d_hi << 16)
            return

        # (ifNotState 0x2F/0xAF and ifState 0x6F/0xEF are handled earlier with the
        # full V4 ifState/ifNotState block at 0x0F/0x4F/0x8F/0xCF/0x2F/0x6F/0xAF/0xEF)

        # v3: o3_setBoxFlags (script_v3.cpp:42-48) — box var-or-byte, then a
        # literal flag byte; no sub-op.  Same shape as matrixOps sub 1 once
        # decoded, so it reuses the "set_box_flags" type.
        if opcode in (0x30, 0xB0) and self.version == 3:
            inst["type"] = "set_box_flags"
            inst["box"] = self.read_var_or_byte(opcode, 0x80)
            inst["val"] = {"type": "literal", "value": self.read_byte()}
            return

        # matrixOps (setBoxFlags / setBoxScale)
        if opcode in (0x30, 0xB0):
            sub = self.read_byte()  # sub-opcode carries var encoding bits
            if (sub & 0x1F) == 1:
                inst["type"] = "set_box_flags"
                inst["box"] = self.read_var_or_byte(sub, 0x80)
                inst["val"] = self.read_var_or_byte(sub, 0x40)
            elif (sub & 0x1F) == 2:
                inst["type"] = "set_box_scale"
                inst["box"] = self.read_var_or_byte(sub, 0x80)
                inst["scale"] = self.read_var_or_byte(sub, 0x40)
            else:
                inst["type"] = "matrix_ops"
                inst["sub"] = sub
            return

        # getInventoryCount (o5_getInventoryCount, script_v5.cpp:103/263):
        # result, then the actor as var-or-byte.  Was decoded as a
        # nonexistent "getBitVar" (word + byte), which desynced MI1's SC_009
        # from its first use onward.
        if opcode in (0x31, 0xB1):
            inst["type"] = "get_inventory_count"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # setCameraAt
        if opcode in (0x32, 0xB2):
            inst["type"] = "set_camera"
            inst["x"] = self.read_var_or_word(opcode, 0x80)
            return

        # roomOps.  All four opcodes (script_v5.cpp:105/185/265/345): the
        # 0x80/0x40 bits only matter for v3's params-before-sub-op read, so
        # v4/v5 compilers emit 0x33 alone, but Indy3 has 0x73 (b a var).
        if opcode in (0x33, 0x73, 0xB3, 0xF3):
            inst["type"] = "room_ops"
            # v3 (non-PCE) reads the two word params BEFORE the sub-op,
            # keyed off the opcode's own bits (script_v5.cpp:2352-2357);
            # sub-ops 1-4 consume them, the rest ignore them.
            pre = None
            if self.version == 3:
                pre = (self.read_var_or_word(opcode, 0x80),
                       self.read_var_or_word(opcode, 0x40))
            sub = self.read_byte()
            inst["sub"] = sub
            sb = sub & 0x1F
            if pre is not None and sb in (0x01, 0x02, 0x03, 0x04):
                inst["a"], inst["b"] = pre
            elif sb in (0x01, 0x02, 0x03):
                inst["a"] = self.read_var_or_word(sub, 0x80)
                inst["b"] = self.read_var_or_word(sub, 0x40)
            elif sb == 0x04:
                # roomOps SetPalColor: v4 takes 2 word args (slot, color),
                # v5 added a 3rd arg + flag byte.  Reading the v5 format
                # in v4 bytecode swallows the next opcode (one room-63
                # symptom: SetPalColor mid-loop ate the trailing
                # Local[0]++ + condition, producing an infinite-yield
                # palette ramp that hung the EN script).
                inst["a"] = self.read_var_or_word(sub, 0x80)
                inst["b"] = self.read_var_or_word(sub, 0x40)
                if self.version >= 5:
                    # o5_roomOps case 4 (non-small-header): a, b, c words,
                    # then a second sub-op byte and d = var-or-byte(PARAM_1).
                    inst["c"] = self.read_var_or_word(sub, 0x20)
                    sub2 = self.read_byte()
                    inst["d"] = self.read_var_or_byte(sub2, 0x80)
            elif sub in (0x05, 0x06):
                pass  # shakeOn/Off
            elif sb == 0x07:
                # SO_ROOM_SCALE: a, b bytes; sub-op; c, d bytes; sub-op; e
                # (PARAM_2 of the third sub-op byte).
                inst["s1"] = self.read_var_or_byte(sub, 0x80)
                inst["y1"] = self.read_var_or_byte(sub, 0x40)
                sub2 = self.read_byte()
                inst["s2"] = self.read_var_or_byte(sub2, 0x80)
                inst["y2"] = self.read_var_or_byte(sub2, 0x40)
                sub3 = self.read_byte()
                inst["slot"] = self.read_var_or_byte(sub3, 0x40)
            elif sb == 0x08:
                inst["scale"] = self.read_var_or_byte(sub, 0x80)
                inst["start"] = self.read_var_or_byte(sub, 0x40)
                inst["end"] = self.read_var_or_byte(sub, 0x20)
            elif sb == 0x09:
                # SO_ROOM_SAVEGAME: _saveLoadFlag, _saveLoadSlot
                inst["flag"] = self.read_var_or_byte(sub, 0x80)
                inst["slot"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x0A:
                # SO_ROOM_FADE: getVarOrDirectWord(PARAM_1) in every version
                # (script_v5.cpp o5_roomOps case 10); lo = effect, hi = effect2.
                inst["slot"] = self.read_var_or_word(sub, 0x80)
            elif sb in (0x0B, 0x0C):
                # SO_RGB_ROOM_INTENSITY / SO_ROOM_SHADOW: r, g, b words; a
                # second sub-op byte; start, end var-or-bytes.
                inst["r"] = self.read_var_or_word(sub, 0x80)
                inst["g"] = self.read_var_or_word(sub, 0x40)
                inst["b_val"] = self.read_var_or_word(sub, 0x20)
                sub2 = self.read_byte()
                inst["start"] = self.read_var_or_byte(sub2, 0x80)
                inst["end"] = self.read_var_or_byte(sub2, 0x40)
            elif sb in (0x0D, 0x0E):
                # SO_SAVE_STRING / SO_LOAD_STRING: slot, then a file name
                inst["slot"] = self.read_var_or_byte(sub, 0x80)
                inst["name"] = self.read_string()
            elif sb == 0x0F:
                # SO_ROOM_TRANSFORM: a; sub-op; b, c; sub-op; d
                inst["a"] = self.read_var_or_byte(sub, 0x80)
                sub2 = self.read_byte()
                inst["b"] = self.read_var_or_byte(sub2, 0x80)
                inst["c"] = self.read_var_or_byte(sub2, 0x40)
                sub3 = self.read_byte()
                inst["d"] = self.read_var_or_byte(sub3, 0x80)
            elif sb == 0x10:
                # SO_CYCLE_SPEED: idx, delay
                inst["idx"] = self.read_var_or_byte(sub, 0x80)
                inst["start"] = self.read_var_or_byte(sub, 0x40)
            return

        # findObject (0x35 base, bits 7/6 encode var params for x/y).
        # Literal coords are BYTES (o5_findObject, script_v5.cpp:1213-1214);
        # read as words until 2026-10-05 — MI1 only uses the all-variable
        # form (0xF5), where both widths agree, so only Loom desynced.
        if opcode in (0x35, 0x75, 0xB5, 0xF5):
            inst["type"] = "find_object"
            inst["result"] = self.read_result_pos()
            inst["x"] = self.read_var_or_byte(opcode, 0x80)
            inst["y"] = self.read_var_or_byte(opcode, 0x40)
            return

        # walkActorToObject (ScummVM: 0x36, 0x76, 0xB6, 0xF6)
        if opcode in (0x36, 0x76, 0xB6, 0xF6):
            inst["type"] = "walk_actor_to_object"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["obj"] = self.read_var_or_word(opcode, 0x40)
            return

        # startObject (ScummVM: 0x37, 0x77, 0xB7, 0xF7)
        if opcode in (0x37, 0x77, 0xB7, 0xF7):
            inst["type"] = "start_object"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["script"] = self.read_var_or_byte(opcode, 0x40)
            inst["args"] = self.read_args_list()
            return

        # getActorScale (V5 only — disabled/nullptr in V4)
        if opcode in (0x3B, 0xBB):
            if self.version <= 4:
                # v4: waitForActor(actor) — wait for actor to stop moving
                inst["type"] = "wait_for_actor"
                inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            else:
                inst["type"] = "get_actor_scale"
                inst["result"] = self.read_result_pos()
                inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # add
        if opcode in (0x5A, 0xDA):
            inst["type"] = "add"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # stopSound (0x3C/0xBC)
        if opcode in (0x3C, 0xBC):
            inst["type"] = "stop_sound"
            inst["sound"] = self.read_var_or_byte(opcode, 0x80)
            return

        # findInventory
        if opcode in (0x3D, 0x7D, 0xBD, 0xFD):
            inst["type"] = "find_inventory"
            inst["result"] = self.read_result_pos()
            inst["owner"] = self.read_var_or_byte(opcode, 0x80)
            inst["idx"] = self.read_var_or_byte(opcode, 0x40)
            return

        # cutscene
        if opcode == 0x40:
            inst["type"] = "cutscene"
            inst["args"] = self.read_args_list()
            return

        # chainScript — 0x42/0xC2 ONLY (ScummVM v5 table). 0x4A/0xCA were
        # wrongly listed here (they are recursive o5_startScript, decoded
        # above); the startScript branch runs first so this was dead for
        # them, but keep the set correct.
        if opcode in (0x42, 0xC2):
            inst["type"] = "chain_script"
            inst["script"] = self.read_var_or_byte(opcode, 0x80)
            inst["args"] = self.read_args_list()
            return

        # isLess
        if opcode in (0x44, 0xC4):
            inst["type"] = "cond_lt"
            inst["var"] = self.read_var_word()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            inst["target"] = self.read_jump_target()
            return

        # increment (ScummVM: 0x46 only; 0xC6 = decrement)
        if opcode == 0x46:
            inst["type"] = "increment"
            inst["var"] = self.read_result_pos()
            return

        # V5: soundKludge at 0x4C (script_v4.cpp:61 disables it in V4).
        # ScummVM o5_soundKludge is `getWordVararg(args)` — a VARIABLE-length
        # operand list, not the result+byte shape this used to read.  (The
        # old comment here had the confusion inverted: 0x4C is soundKludge,
        # and it is 0x6C/0xEC that are getActorWidth — see above.)
        if opcode == 0x4C and self.version > 4:
            inst["type"] = "sound_kludge_4c"
            inst["args"] = self.read_args_list()
            return
        # v3: o3_waitForSentence, no operands (script_v3.cpp:40).
        if opcode == 0x4C and self.version == 3:
            inst["type"] = "wait_for_sentence"
            return

        # pickupObject2
        if opcode in (0x50, 0xD0):
            inst["type"] = "pickup_object2"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            return

        # actorFollowCamera (NOT getActorCostume — 0x52/0xD2 in v5 is
        # actorFollowCamera per ScummVM script_v5.cpp:144,304 — getActorCostume
        # lives at 0x71/0xF1 per script_v5.cpp:183,343, decoded above).
        if opcode in (0x52, 0xD2):
            inst["type"] = "follow_camera"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # setObjectName
        if opcode in (0x54, 0xD4):
            inst["type"] = "set_object_name"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["name"] = self.read_string()
            return

        # decrement (ScummVM: 0xC6 only; 0x56/0xD6 = getActorMoving)
        if opcode == 0xC6:
            inst["type"] = "decrement"
            inst["var"] = self.read_result_pos()
            return

        # beginOverride / endOverride
        if opcode == 0x58:
            sub = self.read_byte()
            if sub != 0:
                inst["type"] = "begin_override"
            else:
                inst["type"] = "end_override"
            return

        # divide
        if opcode in (0x5B, 0xDB):
            inst["type"] = "divide"
            inst["result"] = self.read_result_pos()
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # oldRoomEffect (V4: 0x5C and 0xDC; V5: 0x5C only)
        if opcode in (0x5C, 0xDC) if self.version <= 4 else opcode == 0x5C:
            inst["type"] = "old_room_effect"
            sub = self.read_byte()
            inst["sub"] = sub
            if self.version <= 4:
                # V4: _opcode overwritten with sub; only reads word if (sub & 0x1F) == 3
                if (sub & 0x1F) == 3:
                    inst["value"] = self.read_var_or_word(sub, 0x80)
            else:
                inst["value"] = {"type": "literal", "value": self.read_word_signed()}
            return

        # setClass
        if opcode in (0x5D, 0xDD):
            inst["type"] = "set_class"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            inst["classes"] = self._untouchable_v5(self.read_args_list())
            return

        # freezeScripts
        if opcode in (0x60, 0xE0):
            inst["type"] = "freeze_scripts"
            inst["script"] = self.read_var_or_byte(opcode, 0x80)
            return

        # stopScript
        if opcode in (0x62, 0xE2):
            inst["type"] = "stop_script"
            inst["script"] = self.read_var_or_byte(opcode, 0x80)
            return

        # stopObjectScript (script_v5.cpp:179/339, o5_stopObjectScript): stop
        # the running verb script of an object.  Indy3 only (MI1/Loom: 0 uses).
        if opcode in (0x6E, 0xEE):
            inst["type"] = "stop_object_script"
            inst["obj"] = self.read_var_or_word(opcode, 0x80)
            return

        # getActorFacing
        if opcode in (0x63, 0xE3):
            inst["type"] = "get_actor_facing"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getActorMoving (ScummVM: 0x56, 0xD6)
        if opcode in (0x56, 0xD6):
            inst["type"] = "get_actor_moving"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getScriptRunning
        if opcode in (0x68, 0xE8):
            inst["type"] = "get_script_running"
            inst["result"] = self.read_result_pos()
            inst["script"] = self.read_var_or_byte(opcode, 0x80)
            return

        # debug(N): 0x6B/0xEB is o5_debug in v4 AND v5 (script_v5.cpp
        # OPCODE(0x6b/0xeb, o5_debug)): opcode + var_or_word (3 bytes).
        # It was once read as a v5 "getVerbFromXY" (result + x + y), which is
        # no v3-v5 opcode: 9 bytes for 3 desynced every Indy4 script with a
        # debug() in an error branch (17 segments; MI2 has none).  The earlier
        # bug it fixed for v4 (SC_79's pirate reply never emitted) is the same
        # misread.
        if opcode in (0x6B, 0xEB):
            inst["type"] = "debug"
            inst["value"] = self.read_var_or_word(opcode, 0x80)
            return

        # getActorWidth — ScummVM script_v5.cpp OPCODE(0x6c/0xec,
        # o5_getActorWidth): getResultPos() then getVarOrDirectByte(PARAM_1).
        # v4 inherits v5's table unchanged here (script_v4.cpp overrides
        # neither byte), so this holds for MI1 EGA too.
        #
        # These were `sound_kludge` (0x6C, read_args_list — a VARIABLE-length
        # read where the real opcode takes result+byte, so any 0x6C site would
        # have desynced the stream) and `get_inv_count` (0xEC — right shape,
        # wrong name, so ls.py's misc-skip list dropped it under a name nobody
        # would look for).  soundKludge is 0x4C, and v4 disables it outright
        # (script_v4.cpp:61).  getInventoryCount is 0x31/0xB1.
        #
        # The 0xEC site that matters: SC_002's give-to-a-person branch computes
        # its reach gate as `Local[7] = getActorWidth(objB)/2 +
        # getActorWidth(ego)` and then fails the sentence when
        # `getDist(ego, objB) >= Local[7]`.
        if opcode in (0x6C, 0xEC):
            inst["type"] = "get_actor_width"
            inst["result"] = self.read_result_pos()
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            return

        # putActorInRoom (base 0x2D, bit7=actor, bit6=room)
        if opcode in (0x2D, 0x6D, 0xAD, 0xED):
            inst["type"] = "put_actor_in_room"
            inst["actor"] = self.read_var_or_byte(opcode, 0x80)
            inst["room"] = self.read_var_or_byte(opcode, 0x40)
            return

        # lights (o5_lights, ScummVM script_v5.cpp:182/342/1796): a =
        # var-or-byte, then two plain bytes.  NOT isSoundRunning (that is
        # 0x7C/0xFC, below).  Until 2026-10-02 this was decoded as
        # isSoundRunning — same length, so offset parity never caught it —
        # and the converter turned MI1's lights(11,0,0) into
        # `Var[11] = soundQuery(0)`, clobbering VAR_TMR_1.
        if opcode in (0x70, 0xF0):
            inst["type"] = "lights"
            inst["a"] = self.read_var_or_byte(opcode, 0x80)
            inst["b"] = self.read_byte()
            inst["c"] = self.read_byte()
            return

        # loadRoom
        if opcode in (0x72, 0xF2):
            inst["type"] = "load_room"
            inst["room"] = self.read_var_or_byte(opcode, 0x80)
            return

        # getActorAtPosition
        if opcode in (0x79, 0xF9):
            inst["type"] = "get_actor_at_pos"
            inst["result"] = self.read_result_pos()
            inst["x"] = self.read_var_or_word(opcode, 0x80)
            inst["y"] = self.read_var_or_word(opcode, 0x40)
            return

        # verbOps
        if opcode in (0x7A, 0xFA):
            self._decode_verb_ops(opcode, inst)
            return

        # breakHere
        if opcode == 0x80:
            inst["type"] = "break_here"
            return

        # expression (RPN stack machine)
        # Sub-op 0x01/0x81: push value from script (getVarOrDirectWord)
        # Sub-ops 0x02-0x05: pure RPN stack ops (no script operand)
        #   0x02=add, 0x03=sub, 0x04=mul, 0x05=div
        # 0xFF: end expression, setResult(dst, pop())
        if opcode == 0xAC:
            inst["type"] = "expression"
            inst["result"] = self.read_result_pos()
            ops = []
            while self.ptr < len(self.data):
                sub = self.read_byte()
                if sub == 0xFF:
                    break
                sb = sub & 0x1F
                if sb == 0x01:
                    ops.append({"op": "load", "val": self.read_var_or_word(sub, 0x80)})
                elif sb == 0x02:
                    ops.append({"op": "add"})
                elif sb == 0x03:
                    ops.append({"op": "sub"})
                elif sb == 0x04:
                    ops.append({"op": "mul"})
                elif sb == 0x05:
                    ops.append({"op": "div"})
                elif sb == 0x06:
                    # Sub-op 0x06: execute embedded opcode, push VAR_RESULT
                    # Recursively decode the next full opcode
                    emb_start = self.ptr
                    emb_opcode = self.read_byte()
                    emb_base = emb_opcode & 0x1F
                    emb_inst = {"offset": emb_start, "opcode": emb_opcode, "length": 0}
                    self._decode_structured(emb_opcode, emb_base, emb_start, emb_inst)
                    emb_inst["length"] = self.ptr - emb_start
                    ops.append({"op": "embedded", "inst": emb_inst})
                else:
                    ops.append({"op": f"unk_{sub:02X}"})
            inst["ops"] = ops
            return

        # wait
        if opcode == 0xAE:
            if 'wait_no_subop' in self.dialect:
                inst["type"] = "wait_message"
                return
            sub = self.read_byte()
            if (sub & 0x1F) == 0x01:
                inst["type"] = "wait_actor"
                inst["actor"] = self.read_var_or_byte(sub, 0x80)
            elif sub == 0x02:
                inst["type"] = "wait_message"
            elif sub == 0x03:
                inst["type"] = "wait_camera"
            elif sub == 0x04:
                inst["type"] = "wait_sentence"
            else:
                inst["type"] = "wait_unknown"
                inst["sub"] = sub
            return

        # endCutscene
        if opcode == 0xC0:
            inst["type"] = "end_cutscene"
            return

        # pseudoRoom
        if opcode == 0xCC:
            # ScummVM script_v5.cpp o5_pseudoRoom():
            #   int i = fetchScriptByte();              // host room (plain byte)
            #   while ((j = fetchScriptByte()) != 0)    // pseudo-room ids
            #       if (j >= 0x80) _resourceMapper[j & 0x7F] = i;
            # The base is a PLAIN byte (fetchScriptByte), NOT a var-or-byte —
            # opcode 0xCC has bit 7 set, so read_var_or_byte(.,0x80) would
            # misread the host as a 2-byte variable and drop the first mapping.
            # Then raw bytes until 0x00. NOT a read_args_list (sub-byte + word
            # pairs terminated by 0xFF) — that mis-decode swallows surrounding
            # instructions whole (see SC_001's intro block, where the buggy
            # reader merged ~169 bytes of pseudoRoom + string_ops +
            # startScript(152/149) into one phantom instruction). Both the
            # var-or-byte and byte forms terminate at the same 0x00, so the
            # decoded instruction length is unchanged either way.
            inst["type"] = "pseudo_room"
            inst["base"] = self.read_byte()
            mappings = []
            while self.ptr < len(self.data):
                b = self.read_byte()
                if b == 0:
                    break
                mappings.append({"type": "literal", "value": b})
            inst["mappings"] = mappings
            return

        # Default: unknown
        inst["type"] = "unknown"
        inst["desc"] = f"unknown opcode 0x{opcode:02X}"

    def _decode_actor_ops(self, opcode: int, inst: Dict):
        """Decode actorOps sub-operations.

        For v4 (GF_SMALL_HEADER: MI1 VGA floppy, Loom etc.) the low 5 bits of
        the raw sub-op byte are remapped via ScummVM's v4→v5 convertTable
        before the case switch. The table is exactly the one in ScummVM's
        engines/scumm/script_v5.cpp ScummEngine_v5::o5_actorOps() —
        copied verbatim to avoid the 2026-04 decoder regression where an
        incorrect convertTable + compensating case handlers for cases 0x05,
        0x07, 0x0B, 0x0D, and 0x0F produced plausible-looking-but-wrong sub-op
        streams (e.g. misdecoding actor_name strings as short 2-byte ops and
        turning MI1 Palette into 'Elevation with word payload').
        Ref: engines/scumm/script_v5.cpp (ScummVM convertTable[20])."""
        inst["type"] = "actor_ops"
        inst["actor"] = self.read_var_or_byte(opcode, 0x80)
        ops = []
        # ScummVM v4→v5 remap (engines/scumm/script_v5.cpp convertTable[20]).
        _V4_SUBOP_TABLE = (1, 0, 0, 2, 3, 4, 5, 6, 7, 8,
                           9, 10, 11, 12, 13, 14, 15, 16, 17, 20)
        while self.ptr < len(self.data):
            raw_sub = self.read_byte()
            if raw_sub == 0xFF:
                break
            if self.version <= 4:
                raw_lo = raw_sub & 0x1F
                if 1 <= raw_lo <= 20:
                    mapped_lo = _V4_SUBOP_TABLE[raw_lo - 1]
                else:
                    mapped_lo = raw_lo
                sub = (raw_sub & 0xE0) | mapped_lo
            else:
                sub = raw_sub
            op_entry = {"sub": sub}
            sb = sub & 0x1F
            # Sub-opcode case layout mirrors ScummVM o5_actorOps().
            if sb == 0x00:
                # case 0: dummy — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x01:
                # case 1: SO_COSTUME — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x02:
                # case 2: SO_STEP_DIST — 2 bytes (x_speed, y_speed)
                op_entry["a1"] = self.read_var_or_byte(sub, 0x80)
                op_entry["a2"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x03:
                # case 3: SO_SOUND — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x04:
                # case 4: SO_WALK_ANIMATION — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x05:
                # case 5: SO_TALK_ANIMATION — 2 bytes (start_frame, stop_frame)
                op_entry["a1"] = self.read_var_or_byte(sub, 0x80)
                op_entry["a2"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x06:
                # case 6: SO_STAND_ANIMATION — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x07:
                # case 7: SO_ANIMATION — 3 bytes
                op_entry["a1"] = self.read_var_or_byte(sub, 0x80)
                op_entry["a2"] = self.read_var_or_byte(sub, 0x40)
                op_entry["a3"] = self.read_var_or_byte(sub, 0x20)
            elif sb == 0x08:
                # case 8: SO_DEFAULT / initActor(0) — no params
                pass
            elif sb == 0x09:
                # case 9: SO_ELEVATION — 1 word
                op_entry["val"] = self.read_var_or_word(sub, 0x80)
            elif sb == 0x0A:
                # case 10: SO_ANIMATION_DEFAULT — no params
                pass
            elif sb == 0x0B:
                # case 11: SO_PALETTE — 2 bytes (slot, color)
                op_entry["a1"] = self.read_var_or_byte(sub, 0x80)
                op_entry["a2"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x0C:
                # case 12: SO_TALK_COLOR — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x0D:
                # case 13: SO_ACTOR_NAME — null-terminated string
                op_entry["name"] = self.read_string()
            elif sb == 0x0E:
                # case 14: SO_INIT_ANIMATION — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x10:
                # case 16: SO_ACTOR_WIDTH — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x11:
                # case 17: SO_ACTOR_SCALE — v4: 1 byte (both dims share);
                # v3 and v5: 2 bytes (script_v5.cpp:604 tests version == 4)
                op_entry["a1"] = self.read_var_or_byte(sub, 0x80)
                if self.version != 4:
                    op_entry["a2"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x12:
                # case 18: SO_NEVER_ZCLIP — no params
                pass
            elif sb == 0x13:
                # case 19: SO_ALWAYS_ZCLIP — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x14:
                # case 20: SO_IGNORE_BOXES — no params
                pass
            elif sb == 0x15:
                # case 21: SO_FOLLOW_BOXES — no params
                pass
            elif sb == 0x16:
                # case 22: SO_ANIMATION_SPEED — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x17:
                # case 23: SO_SHADOW — 1 byte
                op_entry["val"] = self.read_var_or_byte(sub, 0x80)
            else:
                pass  # unknown sub-op, no params
            ops.append(op_entry)
        inst["ops"] = ops

    def _decode_print_parts(self, inst: Dict):
        """Decode print sub-operations (shared by print and printEgo)."""
        parts = []
        while self.ptr < len(self.data):
            sub = self.read_byte()
            if sub == 0xFF:
                break
            sb = sub & 0x0F
            if sb == 0x00:
                parts.append({"sub": "xy", "x": self.read_var_or_word(sub, 0x80),
                              "y": self.read_var_or_word(sub, 0x40)})
            elif sb == 0x01:
                parts.append({"sub": "color", "val": self.read_var_or_byte(sub, 0x80)})
            elif sb == 0x02:
                parts.append({"sub": "clipping", "val": self.read_var_or_word(sub, 0x80)})
            elif sb == 0x03:
                # SO_ERASE: two word operands (decodeParseString case 3;
                # ScummVM errors on it, so no shipped game should use it).
                parts.append({"sub": "erase",
                              "w": self.read_var_or_word(sub, 0x80),
                              "h": self.read_var_or_word(sub, 0x40)})
            elif sb == 0x04:
                parts.append({"sub": "center"})
            elif sb == 0x06:
                if self.version == 3:   # v3: SO_HEIGHT, one word
                    parts.append({"sub": "height",
                                  "val": self.read_var_or_word(sub, 0x80)})
                else:
                    parts.append({"sub": "left"})
            elif sb == 0x07:
                parts.append({"sub": "overhead"})
            elif sb == 0x08:
                # SO_SAY_VOICE: two word operands (offset, delay) —
                # Loom CD's PlayCDTrack.  Read as operand-less until
                # 2026-10-02, which desynced 167 Loom CD scripts.
                parts.append({"sub": "say_voice",
                              "offset": self.read_var_or_word(sub, 0x80),
                              "delay": self.read_var_or_word(sub, 0x40)})
            elif sb == 0x0F:
                text = self.read_string()
                parts.append({"sub": "text", "text": text})
                break  # text is always last
            else:
                parts.append({"sub": f"unk_{sub:02X}"})
        inst["parts"] = parts

    def _decode_verb_ops(self, opcode: int, inst: Dict):
        """Decode verbOps sub-operations."""
        inst["type"] = "verb_ops"
        inst["verb"] = self.read_var_or_byte(opcode, 0x80)
        ops = []
        while self.ptr < len(self.data):
            sub = self.read_byte()
            if sub == 0xFF:
                break
            sb = sub & 0x1F
            op_entry = {"sub": sub}
            if sb == 0x01:
                op_entry["image"] = self.read_var_or_word(sub, 0x80)
            elif sb == 0x02:
                self._keep_getname = True     # see read_string, code 6
                try:
                    op_entry["name"] = self.read_string()
                finally:
                    self._keep_getname = False
            elif sb == 0x03:
                op_entry["color"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x04:
                op_entry["hicolor"] = self.read_var_or_byte(sub, 0x80)
            elif sb == 0x05:
                op_entry["x"] = self.read_var_or_word(sub, 0x80)
                op_entry["y"] = self.read_var_or_word(sub, 0x40)
            elif sub == 0x06:
                op_entry["on"] = True
            elif sub == 0x07:
                op_entry["off"] = True
            elif sub == 0x08:
                op_entry["delete"] = True
            elif sub == 0x09:
                op_entry["new"] = True
            elif sb == 0x10:
                op_entry["dimcolor"] = self.read_var_or_byte(sub, 0x80)
            elif sub == 0x11:
                op_entry["dim"] = True
            elif sb == 0x12:
                op_entry["key"] = self.read_var_or_byte(sub, 0x80)
            elif sub == 0x13:
                op_entry["center"] = True
            elif sb == 0x14:
                op_entry["set_to_obj"] = self.read_var_or_word(sub, 0x80)
            elif sb == 0x16:
                # case 22: assign object image (o5_verbOps: word + byte).
                op_entry["image"] = self.read_var_or_word(sub, 0x80)
                op_entry["image_room"] = self.read_var_or_byte(sub, 0x40)
            elif sb == 0x17:
                # case 23: back colour.
                op_entry["bkcolor"] = self.read_var_or_byte(sub, 0x80)
            ops.append(op_entry)
        inst["ops"] = ops


def disasm_all(data: bytes, version: int = 5) -> List[Dict]:
    """Disassemble SCUMM bytecode into structured instruction list.
    Converter code should use tools/lib/scumm_reader.make_reader() instead,
    which takes the version from the active game's manifest."""
    reader = ScummV5Reader(data, version=version)
    return reader.disasm_all()


if __name__ == '__main__':
    import sys

    if len(sys.argv) < 2:
        print("Usage: scumm_disasm.py <file.dmp> [offset] "
              "[--structured [--version=3|4|5]]")
        sys.exit(1)

    with open(sys.argv[1], 'rb') as f:
        data = f.read()

    offset = int(sys.argv[2], 0) if len(sys.argv) > 2 else 0

    if '--structured' in sys.argv:
        version = 5
        for a in sys.argv:
            if a.startswith('--version='):
                version = int(a.split('=', 1)[1])
        instructions = disasm_all(data[offset:], version)
        for inst in instructions:
            print(f"[{inst['offset']:04X}] ({inst['opcode']:02X}) {inst.get('type', '?')}"
                  f" len={inst['length']}")
    else:
        print(disasm_to_text(data[offset:], offset))
