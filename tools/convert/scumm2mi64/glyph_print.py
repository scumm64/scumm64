"""Glyph prints and drawBox for games whose labels use the game's own charset.

plan_loom_ega_v3.md M5.4/M5.5.  Loom draws its interface with print(254):
the eight note glyphs (\\x10-\\x17) under the distaff threads, the thread
pieces (`_`, `` ` ``, `<`, `=`) at pixel-precise y 168-188, the draft being
played, the hovered object's name under its icon (getName), plus a few labels
in rooms 2/69.  Positions and colours are often locals.  MI1's print(254)
labels go through OP_PRINT_AT (whole 8x8 cells, SCUMM64 font, literal operands);
a game that sets game.json "label_font" gets this lowering instead:

    <push x> <push y> <push colour> [<push obj>]
    OP_PRINT_GLYPH flags len text[len]

flags bit 0 = Center() (x is the string's centre), bit 1 = getName (text is
empty; the object id is the extra push), bit 2 = a black background behind
each glyph's whole advance (game.json label_font.name_background: object
names only; the original draws them over the icon with no background).  text is raw charset codes, at most
GLYPH_TEXT_MAX bytes so the whole instruction sits inside the script window
(vm_slot_helpers.s gscript_check_refill guarantees 12 bytes past the PC).
The VM pops, stages and MAINCALLs the renderer (game/ui_verbimg.s
svc_glyph), which draws only the set pixels, as ScummVM's drawBits1 does —
Loom erases a glyph by printing it again in colour 0.

drawBox(x1, y1, x2, y2, colour) lowers to five pushes and OP_DRAW_BOX.

Positions, centre and colour are sticky across prints exactly as in the
actor-254 branch of ls.py (ScummVM loadDefault/saveDefault): a text-less
print saves them as the defaults for the next one.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import re

from .opcodes import OP_LDI, OP_LDG, OP_LDL, OP_PRINT_GLYPH, OP_DRAW_BOX

GLYPH_FLAG_CENTER = 0x01
GLYPH_FLAG_NAME = 0x02
GLYPH_FLAG_BG = 0x04

# opcode + flags + len + text must fit the 12 bytes the window guarantees
# past the PC (refill when 20 of 32 bytes are consumed).
GLYPH_TEXT_MAX = 9

_NAME_TOKEN = re.compile(r'^\{getNameVar\((\w+):(\d+)\)\}$')


def _name_background() -> bool:
    """game.json label_font.name_background (a recipe knob): object names
    draw on black."""
    from scumm2mi64 import game_config
    return bool(game_config.GamePaths().manifest().get('label_font', {})
                .get('name_background'))


class LabelDefaults:
    """ScummVM's _string[0] defaults for print(254) (sticky across prints)."""

    def __init__(self):
        self.x = None
        self.y = None
        self.color = None
        self.center = False


def _push(conv, classify, ref, what):
    """Push a SCUMM operand onto the SCUMM64 eval stack.  Returns False when it
    cannot be expressed (bit var, expression)."""
    kind, value = classify(ref)
    if kind == 'lit':
        conv.emit(OP_LDI, value & 0xFF, (value >> 8) & 0xFF)
    elif kind == 'gvar':
        conv.emit(OP_LDG, value & 0xFF)
    elif kind == 'lvar':
        conv.emit(OP_LDL, value & 0xFF)
    else:
        print(f"  WARNING: glyph print {what} operand {ref} not expressible; "
              "label dropped")
        return False
    return True


def _literal_ref(v):
    return {'type': 'literal', 'value': v}


def _text_bytes(raw):
    """Reader text -> raw charset codes (\\xNN escapes decoded)."""
    out = bytearray()
    i = 0
    while i < len(raw):
        m = re.match(r'\\x([0-9a-fA-F]{2})', raw[i:])
        if m:
            out.append(int(m.group(1), 16))
            i += 4
        else:
            out.append(ord(raw[i]) & 0xFF)
            i += 1
    return bytes(out)


def lower_label_print(conv, inst, classify, defaults):
    """Lower one print(254, [...]) instruction.  `classify` is the caller's
    _classify_operand closure; `defaults` its LabelDefaults."""
    x_ref = y_ref = None
    if defaults.x is not None:
        x_ref, y_ref = _literal_ref(defaults.x), _literal_ref(defaults.y)
    col_ref = _literal_ref(defaults.color) if defaults.color is not None else None
    center = defaults.center
    text = None
    for part in inst.get('parts', []):
        sub = part.get('sub')
        if sub == 'xy':
            x_ref, y_ref = part.get('x', {}), part.get('y', {})
        elif sub == 'color':
            col_ref = part.get('val', {})
        elif sub == 'center':
            center = True
        elif sub == 'left':
            center = False
        elif sub == 'text':
            text = part.get('text', '')
    if text is None:
        # Text-less parse: ScummVM saveDefault.  Only literal parts can be
        # carried forward at build time.
        if x_ref is not None:
            xl, yl = x_ref.get('value'), y_ref.get('value')
            if x_ref.get('type') == 'literal' and y_ref.get('type') == 'literal':
                defaults.x, defaults.y = xl, yl
        if col_ref is not None and col_ref.get('type') == 'literal':
            defaults.color = col_ref.get('value')
        defaults.center = center
        return
    if x_ref is None:
        print("  WARNING: glyph print with no position; label dropped")
        return
    if col_ref is None:
        col_ref = _literal_ref(15)
    m = _NAME_TOKEN.match(text)
    flags = GLYPH_FLAG_CENTER if center else 0
    if m:
        flags |= GLYPH_FLAG_NAME
        if _name_background():
            flags |= GLYPH_FLAG_BG
        body = b''
        obj_ref = {'type': m.group(1), 'id': int(m.group(2))}
    else:
        if '{' in text:
            print(f"  WARNING: glyph print text {text!r} has an unsupported "
                  "escape; label dropped")
            return
        body = _text_bytes(text)
        if not body:
            return
        if len(body) > GLYPH_TEXT_MAX:
            raise ValueError(f"glyph print text {text!r} is {len(body)} bytes; "
                             f"the script window allows {GLYPH_TEXT_MAX}")
    refs = [(x_ref, 'x'), (y_ref, 'y'), (col_ref, 'colour')]
    if flags & GLYPH_FLAG_NAME:
        refs.append((obj_ref, 'object'))
    # Check every operand before emitting any push, so a dropped label leaves
    # nothing on the eval stack.
    if any(classify(r)[0] is None for r, _ in refs):
        print(f"  WARNING: glyph print {inst.get('offset')}: operand not "
              "expressible; label dropped")
        return
    for r, what in refs:
        _push(conv, classify, r, what)
    conv.emit(OP_PRINT_GLYPH, flags, len(body))
    for b in body:
        conv.emit(b)


def lower_draw_box(conv, inst, classify):
    """Lower drawBox(x1, y1, x2, y2, colour) to five pushes + OP_DRAW_BOX."""
    keys = ('x1', 'y1', 'x2', 'y2', 'color')
    if any(classify(inst.get(k, {}))[0] is None for k in keys):
        print(f"  WARNING: drawBox {inst.get('offset')}: operand not "
              "expressible; dropped")
        return
    for k in keys:
        _push(conv, classify, inst.get(k, {}), k)
    conv.emit(OP_DRAW_BOX)
