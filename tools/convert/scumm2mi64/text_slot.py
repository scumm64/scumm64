"""Slot-0 text position: lower a print's Pos/Center/Left/Overhead parts.

SCUMM keeps one text slot for every actor
print, printEgo and the narrator (ScummVM decodeParseString maps all of them
to _string[0]).  Each print starts from the slot's saved default
(loadDefault), applies its parts in order, and saves the result back as the
new default only when the parse has NO text part (SO_TEXTSTRING returns
before saveDefault).  So a text-less print positions every later print, and
a print with text positions only itself.

The engine keeps that record at runtime (vm_slot_helpers.s OP_TEXT_SLOT); the
converter only emits

    [<push x> <push y>]  OP_TEXT_SLOT flags

in front of a print that HAS position parts, with the parts' order folded
into set/clear bits (Pos and Center/Left clear overhead; a later Overhead()
sets it again).  Prints without position parts emit nothing, so they read the
default, as in SCUMM.  Only the x/y values can be runtime (literal, global or
local pushes).

v3 adds one more rule (ScummVM decodeParseStringTextString, script_v5.cpp
~3713): after EVERY print with text, the slot's x/y (not its centre or
overhead flag, ScummVM bug #1588) are copied into the default.  Loom leans
on it: an empty-text print(1,[Center(),Pos(160,Var[166]),Text()]) sets the
position every later Center()-only line uses, and a narrator line with a Pos
moves it too.  TS_SAVE_XY carries that; TS_NO_PENDING marks an OP_TEXT_SLOT
that no slot-0 print consumes (an empty-text print emits no message; a
narrator line still rides narrator_row until stage 2).

Nothing is emitted unless game.json "text".position is enabled.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

from . import game_config as _game_config
from .opcodes import OP_LDI, OP_LDG, OP_LDL, OP_TEXT_SLOT

TS_POS = 0x01
TS_SET_CENTER = 0x02
TS_SET_OVERHEAD = 0x04
TS_CLR_CENTER = 0x08
TS_CLR_OVERHEAD = 0x10
TS_SAVE_XY = 0x20          # v3: x/y -> default after a print with text
TS_NO_PENDING = 0x40       # no slot-0 print follows: do not mark cur valid
TS_SAVE_DEFAULT = 0x80


def fold_parts(parts, version=4):
    """Fold a print's parts into (flags, xy_refs, has_position_parts).

    flags carries the set/clear bits, TS_SAVE_DEFAULT (text-less parse) and,
    for v3, TS_SAVE_XY (a parse with text); TS_POS is added by the emitter
    once the x/y pushes are known to be expressible."""
    center = None      # None keep, True set, False clear
    overhead = None
    xy = None
    has_pos = False
    has_text = False
    for part in parts:
        sub = part.get('sub')
        if sub == 'xy':
            xy = (part.get('x', {}), part.get('y', {}))
            overhead = False
            has_pos = True
        elif sub == 'center':
            center = True
            overhead = False
            has_pos = True
        elif sub == 'left':
            center = False
            overhead = False
            has_pos = True
        elif sub == 'overhead':
            overhead = True
            has_pos = True
        elif sub == 'text':
            has_text = True
    flags = 0
    if center is True:
        flags |= TS_SET_CENTER
    elif center is False:
        flags |= TS_CLR_CENTER
    if overhead is True:
        flags |= TS_SET_OVERHEAD
    elif overhead is False:
        flags |= TS_CLR_OVERHEAD
    if not has_text:
        flags |= TS_SAVE_DEFAULT
    elif version <= 3:
        flags |= TS_SAVE_XY
    return flags, xy, has_pos


def _push(conv, classify, ref):
    kind, value = classify(ref)
    if kind == 'lit':
        conv.emit(OP_LDI, value & 0xFF, (value >> 8) & 0xFF)
    elif kind == 'gvar':
        conv.emit(OP_LDG, value & 0xFF)
    elif kind == 'lvar':
        conv.emit(OP_LDL, value & 0xFF)
    else:
        return False
    return True


def enabled():
    return _game_config.text_position() != 'none'


def emitter(conv, inst, classify, consumer=True):
    """Return a zero-argument function that emits this print's OP_TEXT_SLOT,
    or None when there is nothing to emit (feature off, no position parts,
    or nothing that outlives a print no slot-0 opcode consumes).

    consumer=True: a slot-0 print opcode follows.  Call the emitter before
    EVERY message segment the print splits into: in SCUMM the whole string
    is one print with one position, but each SCUMM64 segment is its own print
    and consumes the current record.

    consumer=False: no slot-0 print follows (an empty-text print, or a
    narrator line still on narrator_row): only the default can change."""
    if not enabled():
        return None
    flags, xy, has_pos = fold_parts(inst.get('parts', []),
                                    _game_config.scumm_version())
    if not has_pos:
        return None
    if not consumer:
        if not flags & (TS_SAVE_DEFAULT | TS_SAVE_XY):
            return None
        if not flags & TS_SAVE_DEFAULT:
            if xy is None:
                return None       # SAVE_XY of an unchanged x/y: a no-op
            flags |= TS_NO_PENDING
    if xy is not None:
        kx, _ = classify(xy[0])
        ky, _ = classify(xy[1])
        if kx not in ('lit', 'gvar', 'lvar') or ky not in ('lit', 'gvar', 'lvar'):
            print(f"  WARNING: print Pos {xy} not expressible; position "
                  "dropped (flags kept)")
            xy = None

    def emit():
        f = flags
        if xy is not None:
            _push(conv, classify, xy[0])
            _push(conv, classify, xy[1])
            f |= TS_POS
        conv.emit(OP_TEXT_SLOT, f)
    return emit


# --- Slot-0 colour (narrator lines) -----------------------------------------
# ScummVM actorTalk: an actor's line is drawn in a->_talkColor, the narrator's
# (actor 255) in _string[0].color — the Color() part of the print, or the
# slot default a text-less parse saved.  MI1 voices every close-up speaker
# this way (the Scumm Bar pirates' Color(12), Elaine's Color(13), the ghost
# guard's cyan snore) and SCUMM64 drew them all white, Guybrush's colour.
#
# The colour rides the print's actor byte: NARRATOR_COLOR_BASE | C64 colour
# (0xE0..0xEF) is "narrator in this colour"; plain 0xFF stays the white
# narrator, so a line without Color() keeps its old bytes.  No SCUMM actor
# lives at 0x80..0xFE, and game.c treats every byte >= 0x80 as no actor (no
# talk animation, no overhead anchor, no speaker mask).
#
# The default is tracked STATICALLY over one script's instruction order, like
# ls.py's narrator_row: a default set by another script is not seen and the
# line falls back to white, which is what SCUMM64 drew before.
NARRATOR_COLOR_BASE = 0xE0


def part_color(parts, literal):
    """The EGA colour of a print's last literal Color() part, or None.
    `literal` is the caller's _var_literal (a runtime colour is not
    resolvable here and reads as None)."""
    clr = None
    for part in parts:
        if part.get('sub') == 'color':
            v = literal(part.get('val', {}))
            if v is not None:
                clr = v
    return clr


def has_text_part(parts):
    return any(part.get('sub') == 'text' for part in parts)


class SlotColor:
    """_string[0].color: loadDefault/saveDefault over one script."""

    def __init__(self):
        self.default = None     # EGA colour, None = unknown (white)

    def line_ega(self, parts, literal):
        """EGA colour of a slot-0 print WITH text: its own Color() wins,
        else the saved default.  A parse without a text part is SCUMM's
        saveDefault: record its Color() (if any) and return None."""
        clr = part_color(parts, literal)
        if not has_text_part(parts):
            if clr is not None:
                self.default = clr
            return None
        return clr if clr is not None else self.default

    @staticmethod
    def c64(ega):
        """C64 colour for an EGA one; unknown and black draw white (black
        ink on the black text background would be invisible)."""
        from .opcodes import EGA_TO_C64
        c = EGA_TO_C64[ega & 0x0F] if ega is not None else 1
        return c if c != 0 else 1

    @classmethod
    def narrator_byte(cls, ega):
        """The print actor byte for a narrator line in this colour."""
        c = cls.c64(ega)
        return 0xFF if c == 1 else NARRATOR_COLOR_BASE | c
