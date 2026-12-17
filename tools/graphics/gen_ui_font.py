#!/usr/bin/env python3
"""gen_ui_font.py — the proportional UI-panel font.

The panel is part of the 160x200 multicolour bitmap, so a glyph pixel is one
"fat" pixel (2 hi-res pixels wide).  This tool owns the font's two forms:

  draft    read a SCUMM v4 classic charset (e.g. MI1 EGA 901.LFL) and halve it
           horizontally into an editable text font.  A starting point only —
           the halving loses strokes (m, w, M, W, K ...) and the result is
           meant to be hand-tuned, then committed as the game's ui_font.txt.

  compile  ui_font.txt -> a ca65 include (gfx/ui_font.inc) for the Bank 4
           renderer (gfx/proptext.s): 1 bit per fat pixel, MSB = leftmost,
           8 rows per glyph, plus an advance table.

Text format (ui_font.txt):

    : A            glyph header: the character itself, `space`, or a hex
    .#.            code `0x11`..; optional `adv=N` (default ink width + 1)
    #.#            exactly 8 rows of '#' (ink) / '.' (blank); the widest row
    ...            is the ink width (<= 5: the renderer's shift budget)

Glyph index layout (shared with gfx/proptext.s — keep in step):
    0..94    ASCII 32..126
    95..104  codes 0x11..0x1A: the SCUMM charset's arrow pieces 1..10, kept
             10 codes higher in SCUMM64 strings because 0x01-0x03 are text
             escapes (bmptext's number escape, the verb-label templates).
    105..    the accented letters a translated release draws with, COMPACT:
             a font's glyphs at source codes 0x80..0xFF (the release's own
             bytes, CP437 for MI1 EN IT / Loom DE: 0x85 a-grave, 0xE1 sharp s
             ...) become runtime codes 0x80, 0x81 ... in ascending source
             order (ext_code_map; the converter rewrites the text the same
             way, scumm2mi64/game_config.cp437_text).  A font that has none
             compiles exactly as before, in Bank 4 ROML; one that has some
             moves the whole table to Bank 4 ROMH (segment UIFONTH,
             rom/romcode.cfg; build_crt.py keeps the packer off it) and
             UI_FONT_EXT (ui_font_cfg.inc) turns on proptext.s's mapping.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import struct
import sys

N_ASCII = 95                  # 32..126
ARROW_FIRST_CODE = 0x11       # SCUMM64 code of the charset's piece 1
N_ARROW = 10
N_GLYPHS = N_ASCII + N_ARROW
EXT_FIRST_CODE = 0x80         # source codes of accented letters: 0x80..0xFF
N_EXT_MAX = 0x100 - EXT_FIRST_CODE
# Runtime codes are 0x80.. compact; past 0xA5 they would reach bytes the
# text pipeline gives other meanings (PETSCII capitals 0xC1.., 0xFA hard
# space, the 0xFE/0xFF controls), so a build carries at most this many.
N_EXT_RUNTIME_MAX = 0xA6 - EXT_FIRST_CODE
MAX_INK = 5


def code_to_index(code):
    if 32 <= code <= 126:
        return code - 32
    if ARROW_FIRST_CODE <= code < ARROW_FIRST_CODE + N_ARROW:
        return N_ASCII + code - ARROW_FIRST_CODE
    if EXT_FIRST_CODE <= code < EXT_FIRST_CODE + N_EXT_MAX:
        return N_GLYPHS + code - EXT_FIRST_CODE
    raise ValueError(f"code {code:#x} has no glyph slot")


def index_to_code(idx):
    if idx < N_ASCII:
        return idx + 32
    if idx < N_GLYPHS:
        return ARROW_FIRST_CODE + idx - N_ASCII
    return EXT_FIRST_CODE + idx - N_GLYPHS


def ext_code_map(glyphs):
    """{source code: runtime code} of a parsed font's accented letters:
    ascending source code -> 0x80, 0x81, ...  The compiled table and the
    converter's text rewrite both follow it."""
    src = sorted(index_to_code(k) for k in glyphs if k >= N_GLYPHS)
    if len(src) > N_EXT_RUNTIME_MAX:
        sys.exit(f"gen_ui_font: {len(src)} accented glyphs, at most "
                 f"{N_EXT_RUNTIME_MAX} fit the runtime codes 0x80..0xA5")
    return {c: EXT_FIRST_CODE + i for i, c in enumerate(src)}


def runtime_advances(glyphs):
    """{runtime code: advance}: what the converter measures label text with
    (its text holds runtime codes once cp437_text has rewritten it)."""
    emap = ext_code_map(glyphs)
    out = {}
    for k, g in glyphs.items():
        c = index_to_code(k)
        out[emap[c] if k >= N_GLYPHS else c] = g[1]
    return out


def code_name(code):
    if code == 32:
        return 'space'
    if 33 <= code <= 126 and chr(code) not in '#:':
        return chr(code)
    return f'0x{code:02x}'


# ---------------------------------------------------------------------------
# draft: v4 classic charset -> halved text font
# ---------------------------------------------------------------------------
def load_v4_charset(path):
    """{code: rows} of a SCUMM v4 classic charset (ScummVM charset.cpp:
    resource = file[4:], font header at +17: bpp, height, numChars, then a
    uint32 offset per char; each glyph = w, h, offX, offY, then packed px)."""
    data = open(path, 'rb').read()
    size = struct.unpack('<I', data[:4])[0] + 11
    f = data[4:4 + size][17:]
    bpp, n = f[0], struct.unpack('<H', f[2:4])[0]
    glyphs = {}
    for c in range(n):
        off = struct.unpack('<I', f[4 + c * 4:8 + c * 4])[0]
        if not off:
            continue
        p = f[off:]
        w, h = p[0], p[1]
        bits, bi, rows = p[4:], 0, []
        for _ in range(h):
            row = []
            for _ in range(w):
                sh = 8 - bpp - (bi % 8)
                row.append((bits[bi // 8] >> sh) & ((1 << bpp) - 1))
                bi += bpp
            rows.append(row)
        glyphs[c] = (w, rows)
    return glyphs


def halve(w, rows):
    ink = [q for q in range(w) if any(r[q] for r in rows)]
    iw = (max(ink) + 1) if ink else 0
    fw = (iw + 1) // 2
    out = []
    for r in range(8):
        src = rows[r] if r < len(rows) else [0] * w
        out.append(''.join('#' if any(src[q] for q in (2 * k, 2 * k + 1) if q < w)
                           else '.' for k in range(fw)))
    return out


def cmd_draft(args):
    src = load_v4_charset(args.lfl)
    lines = ["# SCUMM64 UI-panel font: 1 char = 8 rows of fat (multicolour) pixels.",
             "# Drafted by tools/graphics/gen_ui_font.py draft; hand-tuned since.", ""]
    for idx in range(N_GLYPHS):
        code = index_to_code(idx)
        # the source charset keeps the arrow pieces at codes 1..10
        scode = code if idx < N_ASCII else code - ARROW_FIRST_CODE + 1
        hdr = f": {code_name(code)}"
        if code == 32:
            rows, hdr = ['.'] * 8, ": space adv=2"
        elif code == ord('@'):
            # SCUMM pads object/actor names with '@' to reserve room for a
            # later setObjectName, and the original engine never draws it
            # (ScummVM skips '@' in names).  The hand-tuned MI1 font has it
            # empty with adv=0 for the same reason; a draft that kept the
            # charset's real '@' glyph would draw and space every pad
            # character of a padded name.
            rows, hdr = ['.'] * 8, ": @ adv=0"
        elif scode not in src:
            rows = ['.'] * 8
        else:
            rows = [r or '.' for r in halve(*src[scode])]
            if idx >= N_ASCII:          # pieces tile: full cell, no gap
                rows = [r.ljust(4, '.') for r in rows]
                hdr += " adv=4"
        lines.append(hdr)
        lines.extend(rows)
        lines.append('')
    n = N_GLYPHS
    # The accented letters the input's text uses (--ext 85,8a,...: the
    # converter keeps them only for an input whose game.json charset is
    # cp437), halved from the charset like the rest.
    for code in sorted(int(c, 16) for c in (args.ext or '').replace(',', ' ').split()):
        if code not in src:
            continue
        rows = [r or '.' for r in halve(*src[code])]
        lines += [f": {code_name(code)}"] + rows + ['']
        n += 1
    open(args.out, 'w').write('\n'.join(lines))
    print(f"gen_ui_font: draft of {n} glyphs -> {args.out}")


# ---------------------------------------------------------------------------
# compile: text font -> ca65 include
# ---------------------------------------------------------------------------
def parse_font(path):
    glyphs = {}
    lines = open(path).read().splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        i += 1
        if not ln or ln.startswith('#'):
            continue
        if not ln.startswith(':'):
            sys.exit(f"{path}:{i}: expected a ': <char>' header, got {ln!r}")
        parts = ln[1:].split()
        name, adv = parts[0], None
        for p in parts[1:]:
            if p.startswith('adv='):
                adv = int(p[4:])
        code = 32 if name == 'space' else int(name, 16) if name.startswith('0x') else ord(name)
        if len(name) > 1 and name not in ('space',) and not name.startswith('0x'):
            sys.exit(f"{path}:{i}: bad glyph name {name!r}")
        rows = [lines[i + k].strip() for k in range(8)]
        i += 8
        for r in rows:
            if set(r) - set('#.'):
                sys.exit(f"{path}: glyph {name!r}: bad row {r!r}")
        width = max(len(r.rstrip('.')) for r in rows)
        if width > MAX_INK:
            sys.exit(f"{path}: glyph {name!r}: ink {width} px > {MAX_INK}")
        if adv is None:
            adv = width + 1 if width else 2
        if not 0 <= adv <= 8:
            sys.exit(f"{path}: glyph {name!r}: advance {adv} out of range")
        bits = []
        for r in rows:
            b = 0
            for k, ch in enumerate(r):
                if ch == '#':
                    b |= 0x80 >> k
            bits.append(b)
        glyphs[code_to_index(code)] = (bits, adv, width)
    return glyphs


def advance(glyphs, s):
    total = 0
    for ch in s:
        idx = code_to_index(ord(ch)) if 32 <= ord(ch) <= 126 else 0
        total += glyphs.get(idx, ([0] * 8, 2, 0))[1]
    return total


def write_cfg(path, ext, romh=0):
    if path:
        open(path, 'w').write(
            "; GENERATED by tools/graphics/gen_ui_font.py compile — do not edit.\n"
            "; Extension glyphs (runtime codes $80..) the font has; 0 = none,\n"
            "; and gfx/proptext.s assembles no mapping for them.\n"
            f"UI_FONT_EXT = {ext}\n"
            "; Bytes the font table takes at the bottom of Bank 4 ROMH ($A000;\n"
            "; 0 = it is in ROML).  build_crt.py reads this line to keep the\n"
            "; room packers off them.\n"
            f"UI_FONT_ROMH = {romh}\n")


def cmd_compile(args):
    if not args.font:
        open(args.out, 'w').write("; no ui_font for this game (game.json)\n")
        write_cfg(args.cfg, 0)
        return
    g = parse_font(args.font)
    missing = [code_name(index_to_code(k)) for k in range(N_GLYPHS) if k not in g]
    if missing:
        sys.exit(f"gen_ui_font: {args.font} lacks glyphs: {' '.join(missing)}")
    emap = ext_code_map(g)
    ext = len(emap)
    n = N_GLYPHS + ext
    # compact: runtime glyph N_GLYPHS + i is the i-th accented source code
    g = dict(g)
    for c, rc in emap.items():
        g[N_GLYPHS + rc - EXT_FIRST_CODE] = g.pop(code_to_index(c))
    blank = ([0] * 8, 2, 0)
    out = [f"; GENERATED by tools/graphics/gen_ui_font.py from {args.font} — do not edit.",
           f"; Row-planar: row R of glyph k is ui_font_bits + R * {n} + k,",
           "; so the renderer reads every row with one index register."]
    if ext:
        out += ["; Accented letters (runtime code: source code) "
                + " ".join(f"${rc:02X}:${c:02X}" for c, rc in emap.items()),
                "; With them the table lives in Bank 4 ROMH (rom/romcode.cfg).",
                '.segment "UIFONTH"']
    out += [f"UI_FONT_GLYPHS = {n}",
            "ui_font_bits:"]
    for r in range(8):
        out.append(f"        ; row {r}")
        for k in range(0, n, 16):
            out.append("        .byte " + ",".join(f"${g.get(j, blank)[0][r]:02X}"
                                              for j in range(k, min(k + 16, n))))
    out.append("ui_font_adv:")
    for k in range(0, n, 16):
        out.append("        .byte " + ",".join(str(g.get(j, blank)[1]) for j in range(k, min(k + 16, n))))
    open(args.out, 'w').write('\n'.join(out) + '\n')
    write_cfg(args.cfg, ext, 9 * n if ext else 0)


def cmd_measure(args):
    """Widest strings, in fat px vs their cell budget (strlen * 4)."""
    g = parse_font(args.font)
    worst = []
    for s in open(args.strings).read().splitlines():
        if not s:
            continue
        px = advance(g, s)
        worst.append((px - 4 * len(s), px, s))
    worst.sort(reverse=True)
    for d, px, s in worst[:args.top]:
        print(f"{d:+4d}  {px:4d} px / {4 * len(s):4d}  {s!r}")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    d = sub.add_parser('draft')
    d.add_argument('--lfl', required=True)
    d.add_argument('-o', '--out', required=True)
    d.add_argument('--ext', default='', help="extension codes to draft too (hex, e.g. 85,8a)")
    c = sub.add_parser('compile')
    c.add_argument('--font', default='', help="ui_font.txt; empty = no font")
    c.add_argument('-o', '--out', required=True)
    c.add_argument('--cfg', default='', help="also write UI_FONT_EXT here (ui_font_cfg.inc)")
    m = sub.add_parser('measure')
    m.add_argument('--font', required=True)
    m.add_argument('--strings', required=True, help="one string per line")
    m.add_argument('--top', type=int, default=20)
    args = ap.parse_args()
    {'draft': cmd_draft, 'compile': cmd_compile, 'measure': cmd_measure}[args.cmd](args)


if __name__ == '__main__':
    main()
