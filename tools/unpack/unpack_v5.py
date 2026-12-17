#!/usr/bin/env python3
"""Unpack a SCUMM v5 game into SCUMM64's MI1-shaped unpacked/ tree.

The sibling of tools/unpack/unpack_v3.py, for the same reason: the toolchain consumes
ScummPacker's MI1 EGA layout, so the converter reads one layout whatever the
game's container (docs/archive/plan_mi2_boot_slice.md).  First user: Monkey Island 2
DOS (data/mi2-dos).

Input (game.json source_local in data/<game>/local.json): <stem>.000 index + <stem>.001..  data,
both XOR 0x69, blocks with a 4-char tag + big-endian u32 size incl. header.

Output (under the game's unpacked/ dir):

  dobj.xml, roomnames.xml            ScummPacker conventions (see _write_dobj)
  charsets/CH_NNN.dmp                v5 CHAR payload, NOT converted to v4: its
                                     glyph data sits 10 bytes further in
                                     (charset.cpp, 29 vs 17 from the resource)
  unpack_report.json                 counts, stale entries, format census
  DISK01/LE/LF_NNN/
    order.xml, SC_NNN.dmp, CO_NNN.dmp
    RO/HD.xml, BM.ppm, BX.dmp, SA.dmp, NL.dmp, SL.dmp,
       zplane.png, zplane.pbm, zplane2.*, zplane3.*
       scripts/{EN,EX,LS_NNN}.dmp,
       objects/order.xml,
       objects/NNNN_name/{OBHD.xml,OC.dmp,OI.dmp,OI.ppm,OI_2.ppm,...}

Every .dmp carries the v4 small header (u32 LE size incl. header + 2-char tag).
Format conversions:
  SC/EN/EX/LS: header swap; LS keeps its script-number byte.
  CO : header swap: v5 offsets count from resource+2 and v4's from the
       resource, so with a 2-byte shorter header they stay valid.  The palette
       holds room colour indices, which the EGA-index sprite pipeline cannot
       read, so each entry becomes the nearest EGA colour under the CLUT of
       the room that stores the costume.  Approximate where a costume is shown
       in a room with another palette.  (The room's EPAL dither pairs tint
       skin pink: nearest colour looked right on every slice costume.)
       Format 0x59 (32 colours) stays: render_costume.py reads it.
  OC : CDHD + VERB + OBNA -> v4 flat layout; verb offsets re-based.
  BX : BOXD (u16 count) + BOXM -> u8 count; records and matrix are identical.
  SA : SCAL, identical payload.
  BM.ppm: RMIM strips (8 bpp) through the room's CLUT.
  OI.ppm: object image state 1, OI_<n>.ppm state n.  The pipeline has no
       object transparency (v4 objects are opaque), so a transparent pixel
       becomes the room background under it: what the game shows over a static
       background.
  OI.dmp: u16 id + the raw v5 IMHD/IMnn blocks.  8 bytes = no image, the test
       every consumer already makes.  The bytes are NOT v4 EGA RLE: image
       consumers must read OI*.ppm (plan milestone M1).
  NL/SL: empty.  v5 has no room preload lists (its NLSC is a script count).

SO_NNN/ADL.dmp: the iMUSE AdLib song of a sound, whole 'ADL ' child with its
header (tools/audio/imuse_player/smf.py parses it).  Nothing here is MI1's AD format.

Deliberately absent: BM.dmp and the other sound drivers' data.  The only BM.dmp
consumers are fallbacks for rooms without BM.ppm / zplane.png, and they decode EGA
RLE, so a missing file is safer than 8 bpp bytes they would misread.

Output is deterministic (sorted iteration, no timestamps): two runs produce
byte-identical trees.

Usage:
    python3 tools/unpack/unpack_v5.py --game mi2-dos [--src DIR] [--check-scummrp DIR]
    python3 tools/unpack/unpack_v5.py --game indy4-dos [--input-id NEW]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import hashlib
import json
import os
import shutil
import struct
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from PIL import Image

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402
from unpack_v3 import (Writer, _write_dobj, blk, decompress_mask,  # noqa: E402
                       escape, safe_name, save_zplane)

XOR_KEY = 0x69
EGA = [(0, 0, 0), (0, 0, 170), (0, 170, 0), (0, 170, 170), (170, 0, 0),
       (170, 0, 170), (170, 85, 0), (170, 170, 170), (85, 85, 85),
       (85, 85, 255), (85, 255, 85), (85, 255, 255), (255, 85, 85),
       (255, 85, 255), (255, 255, 85), (255, 255, 255)]
NUM_GLOBAL_SCRIPTS = 200       # v5 local-script ids start here too
TRANSPARENT = -1


def u16(d, o):
    return struct.unpack_from('<H', d, o)[0]


def s16(d, o):
    return struct.unpack_from('<h', d, o)[0]


def blocks(d, o=0, e=None):
    """Yield (tag, offset, size) of the blocks in d[o:e]; size incl. header."""
    e = len(d) if e is None else e
    while o + 8 <= e:
        tag = d[o:o + 4].decode('latin-1')
        size = struct.unpack_from('>I', d, o + 4)[0]
        if size < 8 or o + size > e:
            raise SystemExit('unpack_v5: bad block %r size %d at %d'
                             % (tag, size, o))
        yield tag, o, size
        o += size


def children(d, o, size):
    """{tag: (offset, size)} of the blocks inside the block at o; a repeated
    tag keeps its first."""
    out = {}
    for tag, co, cs in blocks(d, o + 8, o + size):
        out.setdefault(tag, (co, cs))
    return out


def payload(d, ref):
    o, s = ref
    return d[o + 8:o + s]


def read_xor(path):
    return bytes(b ^ XOR_KEY for b in Path(path).read_bytes())


# ---------------------------------------------------------------- index
def load_index(path):
    d = read_xor(path)
    idx = {'names': {}, 'dirs': {}, 'objs': []}
    for tag, o, s in blocks(d):
        b = d[o + 8:o + s]
        if tag == 'RNAM':
            p = 0
            while b[p]:
                name = bytes(c ^ 0xFF for c in b[p + 1:p + 10])
                idx['names'][b[p]] = name.split(b'\0')[0].decode('latin-1')
                p += 10
        elif tag in ('DROO', 'DSCR', 'DSOU', 'DCOS', 'DCHR'):
            n = u16(b, 0)
            rooms = b[2:2 + n]
            offs = struct.unpack_from('<%dI' % n, b, 2 + n)
            idx['dirs'][tag] = [(i, rooms[i], offs[i]) for i in range(n)]
        elif tag == 'DOBJ':
            n = u16(b, 0)
            cls = struct.unpack_from('<%dI' % n, b, 2 + n)
            idx['objs'] = [(cls[i], b[2 + i]) for i in range(n)]
    return idx


def find_file(src, name):
    """`name` in `src` whatever its case: releases copied from DOS disks keep
    MONKEY2.000, other copies are monkey2.000 (unpack_v4.find_file's rule).
    None when absent."""
    want = name.lower()
    for p in Path(src).iterdir():
        if p.name.lower() == want:
            return p
    return None


def load_data_files(src, stem):
    """{room: (file path, LOFF offset of its ROOM block)} over <stem>.001.."""
    rooms = {}
    for n in range(1, 100):
        p = find_file(src, '%s.%03d' % (stem, n))
        if p is None:
            break
        d = read_xor(p)
        if d[:4] != b'LECF':
            raise SystemExit('unpack_v5: %s is not a LECF file' % p)
        loff = children(d, 0, len(d))['LOFF']
        b = payload(d, loff)
        for i in range(b[0]):
            room, off = struct.unpack_from('<BI', b, 1 + 5 * i)
            rooms[room] = (str(p), off)
    return rooms


# ---------------------------------------------------------------- strips
def draw_strip(d, off, height):
    """One 8-px strip -> (height*8 colour indices, is a transparent strip).
    Gdi::decompressBitmap (gfx.cpp): the code byte selects the method; code %
    10 is the colour width in bits."""
    code = d[off]
    n = 8 * height
    if code == 1:
        return list(d[off + 1:off + 1 + n]), False
    shift = code % 10
    basic_v = 14 <= code <= 18 or 34 <= code <= 38
    basic_h = 24 <= code <= 28 or 44 <= code <= 48
    complex_ = (64 <= code <= 68 or 84 <= code <= 88
                or 104 <= code <= 108 or 124 <= code <= 128)
    if not (basic_v or basic_h or complex_):
        raise ValueError('unknown strip code %d' % code)
    transp = (34 <= code <= 38 or 44 <= code <= 48
              or 84 <= code <= 88 or 124 <= code <= 128)

    # LSB-first bit reader.
    p = off + 2
    bits, nbits = 0, 0

    def rd(k):
        nonlocal p, bits, nbits
        while nbits < k:
            bits |= (d[p] if p < len(d) else 0) << nbits
            p += 1
            nbits += 8
        v = bits & ((1 << k) - 1)
        bits >>= k
        nbits -= k
        return v

    c = d[off + 1]
    out = [0] * n
    if complex_:
        pos = 0
        while pos < n:
            out[pos] = c
            while rd(1):
                if not rd(1):
                    c = rd(shift)
                    break
                inc = rd(3) - 4
                if inc:
                    c = (c + inc) & 0xFF
                    break
                for _ in range(rd(8) or 256):
                    pos += 1
                    if pos >= n:
                        break
                    out[pos] = c
                if pos >= n:
                    break
            pos += 1
    else:
        inc = -1
        order = ([y * 8 + x for x in range(8) for y in range(height)]
                 if basic_v else range(n))
        for pos in order:
            out[pos] = c
            if rd(1):
                if not rd(1):
                    c = rd(shift)
                    inc = -1
                else:
                    if rd(1):
                        inc = -inc
                    c = (c + inc) & 0xFF
    return out, transp


def decode_smap(d, ref, width, height, transparent, codes):
    """A SMAP block -> rows of colour indices (TRANSPARENT where a transparent
    strip holds the transparent colour).  Offsets are u32 from the SMAP tag."""
    o, s = ref
    smap = d[o:o + s]
    ns = width // 8
    rows = [[0] * width for _ in range(height)]
    for i in range(ns):
        off = struct.unpack_from('<I', smap, 8 + 4 * i)[0]
        codes[smap[off]] += 1
        px, transp = draw_strip(smap, off, height)
        for y in range(height):
            row = px[y * 8:y * 8 + 8]
            if transp:
                row = [TRANSPARENT if v == transparent else v for v in row]
            rows[y][i * 8:i * 8 + 8] = row
    return rows


def decode_zplane(d, ref, nstrips, height):
    """A ZPnn block: u16 strip offsets from the tag (0 = empty strip)."""
    o, _ = ref
    rows = [[0] * nstrips for _ in range(height)]
    for s in range(nstrips):
        off = u16(d, o + 8 + 2 * s)
        if off:
            col = decompress_mask(d, o + off, height)
            for y in range(height):
                rows[y][s] = col[y]
    return rows


def save_rgb(rows, clut, path, under=None, at=(0, 0)):
    """rows of colour indices -> PPM; TRANSPARENT takes `under`[y][x] (the
    room's indices) at offset `at`."""
    h, w = len(rows), len(rows[0]) if rows else 0
    im = Image.new('RGB', (w, h))
    data = []
    for y, row in enumerate(rows):
        for x, v in enumerate(row):
            if v == TRANSPARENT:
                v = 0
                if under is not None:
                    yy, xx = at[1] + y, at[0] + x
                    if 0 <= yy < len(under) and 0 <= xx < len(under[0]):
                        v = max(under[yy][xx], 0)
            data.append(tuple(clut[v * 3:v * 3 + 3]))
    im.putdata(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, 'PPM')


def costume_ega_palette(res, clut, pins=None):
    """A COST block's palette as bytes of nearest EGA indices.  `pins`
    ({CLUT index: EGA index}, game.json extract.costume_clut_pins) overrides
    the match where nearest-RGB is wrong for the C64: EGA has no dark brown,
    so Indy4's leather jacket (CLUT 197..201) went to dark grey while the
    C64 has a brown (EGA 6 -> C64 9)."""
    n = 32 if res[9] & 0x7F == 0x59 else 16
    out = bytearray()
    for v in res[10:10 + n]:
        if pins and v in pins:
            out.append(pins[v])
            continue
        rgb = clut[v * 3:v * 3 + 3]
        out.append(min(range(16), key=lambda i: sum(
            (a - b) ** 2 for a, b in zip(rgb, EGA[i]))))
    return bytes(out)


# ---------------------------------------------------------------- objects
def convert_oc(d, ref):
    """OBCD -> (v4 OC payload, id, name, x, y, w, h, parent_state, parent,
    walk_x, walk_y, actor_dir, verb count)."""
    kids = children(d, *ref)
    cd = payload(d, kids['CDHD'])
    oid = u16(cd, 0)
    x, y, w, h, flags, parent = cd[2], cd[3], cd[4], cd[5], cd[6], cd[7]
    wx, wy = s16(cd, 8), s16(cd, 10)
    adir = cd[12]
    # ScummVM resetRoomObject: flags == 0x80 -> 1, else flags & 0xF.
    pstate = 1 if flags == 0x80 else flags & 0xF
    name = b''
    if 'OBNA' in kids:
        name = payload(d, kids['OBNA']).split(b'\0')[0]
    table, code = [], b''
    if 'VERB' in kids:
        vb = d[kids['VERB'][0]:sum(kids['VERB'])]    # offsets count from tag
        q = 8
        while vb[q]:
            table.append((vb[q], u16(vb, q + 1)))
            q += 3
        code_old = q + 1
        code = vb[code_old:]
    # v4 OC, offsets from the size word: 6 id, 8 unknown, 9 x, 10 y|pstate<<7,
    # 11 w, 12 parent, 13 walk_x, 15 walk_y, 17 h|dir, 18 name offset, 19 table.
    name_off = 19 + 3 * len(table) + 1
    code_new = name_off + len(name) + 1
    if name_off > 0xFF:
        raise SystemExit('object %d: %d verbs overflow the v4 name offset'
                         % (oid, len(table)))
    if h * 8 > 0xF8 or adir > 7 or y > 0x7F:
        raise SystemExit('object %d: h=%d dir=%d y=%d do not fit v4 OC'
                         % (oid, h, adir, y))
    body = bytearray(struct.pack(
        '<HBBBBBhhBB', oid, 0, x, y | (0x80 if pstate else 0), w, parent,
        wx, wy, (h * 8) | adir, name_off))
    for verb, off in table:
        body += struct.pack('<BH', verb, code_new + off - code_old)
    body += b'\0' + name + b'\0' + code
    return (bytes(body), oid, name.decode('latin-1'), x, y, w, h * 8, pstate,
            parent, wx, wy, adir, len(table))


def obhd_xml(name, oid, x, y, w, h, pstate, parent, wx, wy, adir):
    return ('<object>\n  <name>%s</name>\n  <id>%d</id>\n  <code>\n'
            '    <x>%d</x>\n    <y>%d</y>\n    <width>%d</width>\n'
            '    <height>%d</height>\n    <unknown>0x0</unknown>\n'
            '    <parent_state>0x%x</parent_state>\n    <parent>0x%x</parent>\n'
            '    <walk_x>%d</walk_x>\n    <walk_y>%d</walk_y>\n'
            '    <actor_dir>%d</actor_dir>\n  </code>\n</object>\n' % (
                escape(name), oid, x, y, w, h, 0x80 if pstate else 0, parent,
                wx, wy, adir))


def fill_room_holes(bg, rows, ox, oy, transparent):
    """Some rooms leave a hole in their art, in the transparent colour, where an
    object is always drawn (MI2 room 20's flames, redrawn each frame by LS_209).
    SCUMM64's view is one image, so a hole takes the first image of the object over
    it; left alone it quantizes to a solid block."""
    for y, row in enumerate(rows):
        for x, v in enumerate(row):
            if (v != TRANSPARENT and oy + y < len(bg) and ox + x < len(bg[0])
                    and bg[oy + y][ox + x] == transparent):
                bg[oy + y][ox + x] = v


def convert_objects(d, room_ref, base, out, clut, transparent, bg, stats,
                    report, no):
    obim = {}
    for tag, o, s in blocks(d, room_ref[0] + 8, sum(room_ref)):
        if tag == 'OBIM':
            kids = children(d, o, s)
            obim[u16(d, kids['IMHD'][0] + 8)] = (o, s)
    ids = []
    for tag, o, s in blocks(d, room_ref[0] + 8, sum(room_ref)):
        if tag != 'OBCD':
            continue
        (body, oid, name, x, y, w, h, pstate, parent, wx, wy, adir,
         nverbs) = convert_oc(d, (o, s))
        ids.append(oid)
        odir = base + 'objects/%04d_%s/' % (oid, safe_name(name))
        out.write(odir + 'OC.dmp', blk('OC', body))
        out.write(odir + 'OBHD.xml', obhd_xml(name, oid, x, y, w, h, pstate,
                                              parent, wx, wy, adir))
        stats['verb_handlers'] += nverbs
        if pstate > 1:
            report['parent_state_over_1'].append({'object': oid, 'room': no,
                                                  'value': pstate})
        oi = struct.pack('<H', oid)
        if oid in obim:
            io, isz = obim[oid]
            kids = [(t, co, cs) for t, co, cs in blocks(d, io + 8, io + isz)]
            ims = sorted((int(t[2:], 16), co, cs) for t, co, cs in kids
                         if t.startswith('IM') and t != 'IMHD')
            imhd = children(d, io, isz)['IMHD']
            ih = payload(d, imhd)
            ix, iy, iw, ih_h = struct.unpack_from('<4H', ih, 8)
            if (ix, iy, iw, ih_h) != (x * 8, y * 8, w * 8, h):
                report['imhd_differs_from_cdhd'].append(
                    {'object': oid, 'room': no, 'imhd': [ix, iy, iw, ih_h],
                     'cdhd': [x * 8, y * 8, w * 8, h]})
            wrote = 0
            for state, co, cs in ims:
                sm = children(d, co, cs).get('SMAP')
                if sm is None or not iw or not ih_h:
                    continue
                rows = decode_smap(d, sm, iw, ih_h, transparent,
                                   stats['_codes'])
                fn = 'OI.ppm' if state == 1 else 'OI_%d.ppm' % state
                if state == 1:
                    fill_room_holes(bg, rows, ix, iy, transparent)
                save_rgb(rows, clut, out.root / (odir + fn), bg, (ix, iy))
                wrote += 1
                stats['object_image_states'] += 1
            if wrote:
                oi += d[io + 8:io + isz]
                stats['object_images'] += 1
        out.write(odir + 'OI.dmp', blk('OI', oi))
        stats['objects'] += 1
    order = '<order>\n'
    for t in ('OC', 'OI'):
        order += ('  <order-list block-type="%s">\n' % t
                  + ''.join('    <order-entry>%d</order-entry>\n' % i
                            for i in ids) + '  </order-list>\n')
    out.write(base + 'objects/order.xml', order + '</order>\n')
    return len(ids)


# ---------------------------------------------------------------- rooms
def convert_room(job):
    """One room's ROOM block + its directory-listed resources.  Runs in a worker;
    returns (counts, strip-code census, report fragments)."""
    no, path, loff, listed, root, pins = job
    d = read_xor(path)
    out = Writer(root)
    stats = collections.Counter()
    stats['_codes'] = collections.Counter()
    report = {'stale_index_entries': [], 'parent_state_over_1': [],
              'imhd_differs_from_cdhd': []}
    if d[loff:loff + 4] != b'ROOM':
        raise SystemExit('room %d: no ROOM at LOFF %d' % (no, loff))
    size = struct.unpack_from('>I', d, loff + 4)[0]
    room_ref = (loff, size)
    kids = children(d, loff, size)
    hd = payload(d, kids['RMHD'])
    W, H, nobj = struct.unpack_from('<3H', hd)
    clut = payload(d, kids['CLUT'])
    transparent = payload(d, kids['TRNS'])[0]
    lf = 'DISK01/LE/LF_%03d/' % no
    base = lf + 'RO/'
    # <transparent>: the room's TRNS colour.  An object image borrowed by
    # another room (loadFlObject, tools/unpack/extract_fl_objects.py) is drawn there,
    # so its transparent pixels must show the HOST's background: the baker
    # re-decodes OI.dmp with this index to find them.
    out.write(base + 'HD.xml',
              '<room>\n  <width>%d</width>\n  <height>%d</height>\n'
              '  <num_objects>%d</num_objects>\n'
              '  <transparent>%d</transparent>\n</room>\n'
              % (W, H, nobj, transparent))

    rmim = children(d, *kids['RMIM'])
    im00 = children(d, *rmim['IM00'])
    bg = decode_smap(d, im00['SMAP'], W, H, transparent, stats['_codes'])
    # A transparent strip in a ROOM has nothing under it: keep the colour.
    bg = [[transparent if v == TRANSPARENT else v for v in row] for row in bg]
    save_rgb(bg, clut, out.root / (base + 'BM.ppm'))
    planes = sorted(t for t in im00 if t.startswith('ZP'))
    for i, t in enumerate(planes):
        stem = 'zplane' if i == 0 else 'zplane%d' % (i + 1)
        (out.root / base).mkdir(parents=True, exist_ok=True)
        save_zplane(decode_zplane(d, im00[t], W // 8, H),
                    out.root / (base + stem))
    stats['rooms_with_%d_zplanes' % len(planes)] += 1

    out.write(base + 'SA.dmp', blk('SA', payload(d, kids['SCAL'])))
    boxd = payload(d, kids['BOXD'])
    nb = u16(boxd, 0)
    if nb > 0xFF or len(boxd) != 2 + 20 * nb:
        raise SystemExit('room %d: BOXD %d bytes, %d boxes' % (no, len(boxd), nb))
    out.write(base + 'BX.dmp',
              blk('BX', bytes([nb]) + boxd[2:] + payload(d, kids['BOXM'])))
    stats['boxes'] += nb
    out.write(base + 'NL.dmp', blk('NL', b'\0'))
    out.write(base + 'SL.dmp', blk('SL', b'\0'))

    out.write(base + 'scripts/EN.dmp', blk('EN', payload(d, kids['ENCD'])))
    out.write(base + 'scripts/EX.dmp', blk('EX', payload(d, kids['EXCD'])))
    for tag, o, s in blocks(d, loff + 8, loff + size):
        if tag == 'LSCR':
            sid = d[o + 8]
            if sid < NUM_GLOBAL_SCRIPTS:
                raise SystemExit('room %d: local script id %d' % (no, sid))
            out.write(base + 'scripts/LS_%03d.dmp' % sid,
                      blk('LS', d[o + 8:o + s]))
            stats['local_scripts'] += 1

    if convert_objects(d, room_ref, base, out, clut, transparent, bg, stats,
                       report, no) != nobj:
        raise SystemExit('room %d: RMHD says %d objects' % (no, nobj))
    save_rgb(bg, clut, out.root / (base + 'BM.ppm'))     # holes filled (fill_room_holes)

    order = collections.defaultdict(list)
    for t, i, off in sorted(listed, key=lambda e: e[2]):
        o = loff + off
        want = {'SC': b'SCRP', 'CO': b'COST', 'CH': b'CHAR'}[t]
        if d[o:o + 4] != want:
            report['stale_index_entries'].append(
                {'type': t, 'id': i, 'room': no, 'offset': off})
            continue
        s = struct.unpack_from('>I', d, o + 4)[0]
        if t == 'SC':
            out.write(lf + 'SC_%03d.dmp' % i, blk('SC', d[o + 8:o + s]))
            stats['global_scripts'] += 1
        elif t == 'CO':
            res = d[o:o + s]
            pal = costume_ega_palette(res, clut, pins)
            out.write(lf + 'CO_%03d.dmp' % i,
                      blk('CO', res[8:10] + pal + res[10 + len(pal):]))
            stats['costumes'] += 1
            stats['costumes_fmt_%02x' % d[o + 9]] += 1
        else:
            out.write('charsets/CH_%03d.dmp' % i, blk('CH', d[o + 8:o + s]))
            stats['charsets'] += 1
            continue
        order[t].append(i)
    x = '<order>\n'
    for t in ('SC', 'CO'):
        if order[t]:
            x += ('  <order-list block-type="%s">\n' % t
                  + ''.join('    <order-entry>%d</order-entry>\n' % i
                            for i in order[t]) + '  </order-list>\n')
    out.write(lf + 'order.xml', x + '</order>\n')
    stats['rooms'] += 1
    return stats, report


def extract_sounds(src, stem, out_dir):
    """SO_NNN/ADL.dmp for every sound with AdLib data; -> how many."""
    from imuse_player.resources import Game
    n = 0
    for sid, s in sorted(Game(src, stem).sounds.items()):
        if s.adl:
            d = Path(out_dir) / ('DISK01/LE/LF_%03d/SO_%03d' % (s.room, sid))
            d.mkdir(parents=True, exist_ok=True)
            (d / 'ADL.dmp').write_bytes(s.adl)
            n += 1
    return n


def identify(src, stem, inputs, input_id=None):
    """game.json extract.inputs fingerprint match (unpack_v4.identify's rule,
    keyed on the <stem>.NNN files).  A game that declares no inputs (MI2)
    skips the check and records no input_id, as before."""
    md5 = {f.name.upper(): hashlib.md5(f.read_bytes()).hexdigest()
           for f in sorted(Path(src).iterdir())
           if f.name.upper().startswith(stem.upper() + '.')
           and f.suffix[1:].isdigit()}
    found = None
    for iid, facts in (inputs or {}).items():
        keys = [k for k in facts if k.upper().startswith(stem.upper() + '.')]
        if keys and all(md5.get(k.upper()) == facts[k] for k in keys):
            found = iid
            break
    if input_id and found and input_id != found:
        raise SystemExit('--input-id %s: %s is the known input %s'
                         % (input_id, src, found))
    if not found and not input_id and inputs:
        raise SystemExit(
            '%s is not a release this port profile knows (game.json '
            'extract.inputs: %s; %s.000 md5 %s).  Pass --input-id NEW to '
            'unpack it as a new variant.' % (src, ', '.join(inputs), stem,
                                             md5.get(stem.upper() + '.000')))
    return found or input_id


def unpack(src, stem, gp, check_scummrp=None, input_id=None):
    out_dir = gp.unpacked
    if out_dir.exists():
        if out_dir.name != 'unpacked' or gp.base not in out_dir.parents:
            raise SystemExit('unpack_v5: refusing to clear %s' % out_dir)
        shutil.rmtree(out_dir)
    out = Writer(out_dir)
    idx = load_index(find_file(src, stem + '.000'))
    rooms = load_data_files(src, stem)

    listed = collections.defaultdict(list)
    report = {'stale_index_entries': [], 'parent_state_over_1': [],
              'imhd_differs_from_cdhd': []}
    for t, key in (('SC', 'DSCR'), ('CO', 'DCOS'), ('CH', 'DCHR')):
        for i, rm, off in idx['dirs'][key]:
            if rm == 0:
                continue                         # empty directory slot
            if rm in rooms:
                listed[rm].append((t, i, off))
            else:
                report['stale_index_entries'].append(
                    {'type': t, 'id': i, 'room': rm, 'offset': off})

    pins = {int(k): v for k, v in (gp.manifest().get('extract', {})
                                    .get('costume_clut_pins', {}).items())
            if not k.startswith('_')}
    jobs = [(no, rooms[no][0], rooms[no][1], listed[no], str(out_dir), pins)
            for no in sorted(rooms)]
    total = collections.Counter()
    codes = collections.Counter()
    with ProcessPoolExecutor(os.cpu_count() or 4) as ex:
        for stats, frag in ex.map(convert_room, jobs):
            codes.update(stats.pop('_codes'))
            total.update(stats)
            for k, v in frag.items():
                report[k] += v

    total['sounds_adl'] = extract_sounds(src, stem, out_dir)
    _write_dobj(out, idx['objs'])
    out.write('roomnames.xml', '<room_names>\n' + ''.join(
        '  <room>\n    <id>%d</id>\n    <name>%s</name>\n  </room>\n'
        % (n, escape(idx['names'].get(n, 'room%03d' % n)))
        for n in sorted(rooms)) + '</room_names>\n')

    for k in report:
        report[k].sort(key=lambda e: json.dumps(e, sort_keys=True))
    if check_scummrp:
        report['scummrp_check'] = check_against_scummrp(out_dir, check_scummrp)
    if input_id:
        report['input_id'] = input_id
    report['strip_codes'] = {str(k): codes[k] for k in sorted(codes)}
    report['counts'] = dict(sorted(total.items()))
    out.write('unpack_report.json', json.dumps(report, indent=2) + '\n')
    return report


def check_against_scummrp(out_dir, dump):
    """Cross-check against a `scummrp -g <game> -od <dump>` tree: every script
    and costume byte-identical (payload), the same local scripts per room, and
    the same object-image ownership.  All lists empty = pass."""
    res = {'missing': [], 'different': [], 'extra': [], 'rooms_checked': 0,
           'blocks_compared': 0}
    lecf = Path(dump) / 'DISK_0001' / 'LECF'

    def cmp(mine, theirs, hdr_mine, hdr_theirs):
        res['blocks_compared'] += 1
        if not mine.exists():
            res['missing'].append(str(theirs.relative_to(lecf)))
            return
        a, b = mine.read_bytes()[hdr_mine:], theirs.read_bytes()[hdr_theirs:]
        if theirs.name.startswith('COST_'):
            # All but the palette, which the unpacker rewrites.
            n = 2 + (32 if b[1] & 0x7F == 0x59 else 16)
            a, b = a[:2] + a[n:], b[:2] + b[n:]
        if a != b:
            res['different'].append(str(theirs.relative_to(lecf)))

    for rd in sorted(lecf.glob('LFLF_*')):
        no = int(rd.name[5:])
        lf = out_dir / ('DISK01/LE/LF_%03d' % no)
        res['rooms_checked'] += 1
        for p in sorted(rd.glob('SCRP_*')):
            cmp(lf / ('SC_%03d.dmp' % int(p.name[5:])), p, 6, 8)
        for p in sorted(rd.glob('COST_*')):
            cmp(lf / ('CO_%03d.dmp' % int(p.name[5:])), p, 6, 8)
        ro = rd / 'ROOM'
        for p in sorted(ro.glob('LSCR_*')):
            cmp(lf / ('RO/scripts/LS_%03d.dmp' % int(p.name[5:])), p, 6, 8)
        cmp(lf / 'RO/scripts/EN.dmp', ro / 'ENCD', 6, 8)
        cmp(lf / 'RO/scripts/EX.dmp', ro / 'EXCD', 6, 8)
        cmp(lf / 'RO/SA.dmp', ro / 'SCAL', 6, 8)
        theirs = {int(p.name[5:]) for p in ro.glob('OBIM_*')
                  if b'SMAP' in p.read_bytes()}
        ours = {int(p.parent.name[:4])
                for p in (lf / 'RO/objects').glob('*/OI.dmp')
                if p.stat().st_size > 8}
        if theirs != ours:
            res['extra'].append({'room': no,
                                 'only_scummrp': sorted(theirs - ours),
                                 'only_ours': sorted(ours - theirs)})
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--game', default=None)
    ap.add_argument('--src', default=None,
                    help='dir with the index + data files (default: game.json '
                         'source_local in data/<game>/local.json)')
    ap.add_argument('--input-id', default=None,
                    help='unpack a release game.json extract.inputs does not '
                         'list, under this id')
    ap.add_argument('--check-scummrp', default=None, metavar='DUMP',
                    help='scummrp -od dump dir to cross-check against')
    a = ap.parse_args()
    gp = GamePaths(a.game)
    m = gp.manifest()
    if m.get('scumm_version') != 5:
        raise SystemExit('unpack_v5: %s is not a v5 game' % gp.game)
    ext = m.get('extract', {})
    src = os.path.expanduser(a.src or gp.source_local())
    stem = ext.get('file_stem', '')
    if not stem or not Path(src).is_dir() or find_file(src, stem + '.000') is None:
        raise SystemExit('unpack_v5: no %s.000 in %r (extract.file_stem, --src)'
                         % (stem, src))
    iid = identify(src, stem, gp.inputs(), a.input_id)
    rep = unpack(src, stem, gp, a.check_scummrp, iid)
    print('unpack_v5: %s -> %s' % (src, gp.unpacked))
    for k, v in rep['counts'].items():
        print('  %-24s %d' % (k, v))
    print('  strip codes: %s' % rep['strip_codes'])
    print('  stale index entries: %d, parent_state > 1: %d, IMHD != CDHD: %d' % (
        len(rep['stale_index_entries']), len(rep['parent_state_over_1']),
        len(rep['imhd_differs_from_cdhd'])))
    chk = rep.get('scummrp_check')
    if chk:
        bad = len(chk['missing']) + len(chk['different']) + len(chk['extra'])
        print('  scummrp cross-check: %d rooms, %d blocks, %s' % (
            chk['rooms_checked'], chk['blocks_compared'],
            'PASS' if not bad else '%d MISMATCHES' % bad))
        if bad:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
