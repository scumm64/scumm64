#!/usr/bin/env python3
"""Unpack a SCUMM v3old (GF_OLD_BUNDLE) game into SCUMM64's MI1-shaped unpacked/ tree.

The SCUMM64 toolchain consumes ScummPacker's MI1 EGA layout (v4 small-header .dmp
blocks plus a few XML files).  Rather than teach ~30 readers a second layout,
this tool reads the ORIGINAL XOR-0xFF ``NN.LFL`` files and writes exactly that
shape, converting the handful of formats that differ (docs/plans/plan_loom_ega_v3.md
M1, Appendix A).  First user: Loom EGA (``data/loom-ega``).

Why the raw LFLs and not scummrp: scummrp's v3 export drops the local-script
numbers, the AdLib half of every sound and the room preload lists, and it
names one costume differently from the index (room 53 @38130: index CO_7,
scummrp COv3_0172).  ``--check-scummrp`` cross-checks the parts it does keep.

Output (under the game's unpacked/ dir, e.g. data/loom-ega/unpacked/):

  dobj.xml, roomnames.xml            ScummPacker conventions (see _write_dobj)
  charsets/CH_00N.dmp                charset N = (99-N).LFL (plain, not XORed;
                                     ScummEngine_v3::loadCharset): Loom has
                                     one, Indy3 two (99, 98)
  unpack_report.json                 counts, stale index entries, skips
  DISK01/LE/LF_NNN/
    order.xml, SC_NNN.dmp, CO_NNN.dmp, SO_NNN/{WA,AD}.dmp
    RO/HD.xml, BM.dmp, BM.ppm, BX.dmp, SA.dmp, NL.dmp, SL.dmp,
       zplane.png, zplane.pbm,
       scripts/{EN,EX,LS_NNN}.dmp,
       objects/order.xml, objects/NNNN_name/{OBHD.xml,OC.dmp,OI.dmp,OI.ppm}

Every .dmp carries the v4 small header (u32 LE size incl. header + 2-char
tag).  Format conversions:
  BM : room SMAP (identical to v4) + z-plane re-based to v4 (size word, +2)
  BX : 18-byte boxes -> 20-byte (scale u16 0x00FF appended); matrix verbatim
  OC : header 2 bytes shorter in v3 -> insert 2; name + verb offsets +2
  OI : bare SMAP+zplane -> u16 obj id + SMAP + v4 z-plane
  CO : v3 0x58 costume -> v4 0x58 layout (full rebuild, see costume_v3_to_v4)
  SO : WA chunk + AD chunk -> SO_NNN/WA.dmp + AD.dmp; MT-32 variants skipped
  LS : bare bytecode -> 'LS' + script-number byte + bytecode
  EN/EX: offset 0 = the room has none (ScummVM skips a zero _EXCD_offs) ->
       a lone stopObjectCode, ScummPacker's empty-script form (Indy3 rooms
       7, 8, 21)

Rooms are the files the index's room directory lists (disk byte != 0xFF), so
charset files are never parsed as rooms.  File names match NN.LFL or nn.lfl.

Output is deterministic (sorted iteration, no timestamps): two runs produce
byte-identical trees.

Usage:
    python3 tools/unpack/unpack_v3.py --game loom-ega [--src DIR] [--check-scummrp DIR]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import collections
import json
import os
import shutil
import struct
import sys
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape


def escape(s):
    """XML text for a SCUMM string.  XML 1.0 cannot carry control characters
    (Indy3 room 27 object 403 is named 'IndyWear\x10\x11 by Lucasfilm': two
    charset glyph codes, the TM mark), so they become their decimal escape
    spelled out as text, '\\016', which convert_room.py / the name bank
    see as plain characters.  Rare (one object in Indy3, none in Loom)."""
    return _xml_escape(''.join(c if ord(c) >= 0x20 or c in '\t\n\r'
                               else '\\%03o' % ord(c) for c in s))

from PIL import Image

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))
from game_paths import GamePaths  # noqa: E402

NUM_GLOBAL_SCRIPTS = 200    # v3 local-script ids start here (ScummVM)
MAX_CHARSETS = 3            # charset N lives in (99-N).LFL, N < 3 (resource_v3.cpp)

EGA = [(0, 0, 0), (0, 0, 170), (0, 170, 0), (0, 170, 170), (170, 0, 0),
       (170, 0, 170), (170, 85, 0), (170, 170, 170), (85, 85, 85),
       (85, 85, 255), (85, 255, 85), (85, 255, 255), (255, 85, 85),
       (255, 85, 255), (255, 255, 85), (255, 255, 255)]


def u16(d, o):
    return struct.unpack_from('<H', d, o)[0]


def s16(d, o):
    return struct.unpack_from('<h', d, o)[0]


def blk(tag, payload):
    """v4 small-header block: u32 size (incl. 6-byte header) + 2-char tag."""
    return struct.pack('<I', len(payload) + 6) + tag.encode() + payload


class Writer:
    def __init__(self, root):
        self.root = Path(root)

    def write(self, rel, data):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data if isinstance(data, bytes) else data.encode())
        return p


# ---------------------------------------------------------------- index
def lfl_path(src, n):
    """NN.LFL, or nn.lfl (Indy3's copy ships lowercase names)."""
    for name in ('%02d.LFL' % n, '%02d.lfl' % n):
        p = Path(src) / name
        if p.exists():
            return p
    return None


def read_lfl(src, n, xor=True):
    """Room/index files are XOR 0xFF; charset files are plain."""
    p = lfl_path(src, n)
    if p is None:
        return None
    d = p.read_bytes()
    return bytes(b ^ 0xFF for b in d) if xor else d


def load_index(src):
    """00.LFL (resource_v3.cpp:32-96): object table + 4 directories."""
    d = read_lfl(src, 0)
    if d is None or u16(d, 0) != 0x0100:
        raise SystemExit('unpack_v3: %s/00.LFL missing or not a v3old index'
                         % src)
    n = u16(d, 2)
    o = 4
    objs = []
    for _ in range(n):          # u24 class bits, u8 owner(lo)/state(hi)
        objs.append((d[o] | d[o + 1] << 8 | d[o + 2] << 16, d[o + 3]))
        o += 4
    dirs = {}
    for t in ('room', 'costume', 'script', 'sound'):
        num = d[o]
        o += 1
        rooms = list(d[o:o + num])
        o += num
        offs = list(struct.unpack_from('<%dH' % num, d, o))
        o += 2 * num
        dirs[t] = [(i, rooms[i], offs[i]) for i in range(num)]
    if o != len(d):
        raise SystemExit('unpack_v3: 00.LFL has %d trailing bytes'
                         % (len(d) - o))
    return objs, dirs


# ---------------------------------------------------------------- graphics
def draw_strip_ega(src, p, height, left=None, stats=None):
    """Gdi::drawStripEGA (ScummVM gfx.cpp:3950).  8 x height columns.

    The copy-left run mode reads the pixel at x-1; at x == 0 that is the
    LAST column of the strip to the left (ScummVM draws into the screen
    buffer left to right).  `left` supplies it; None (an object image
    decoded on its own, whose left neighbour is the room) falls back to 0."""
    col = [[0] * height for _ in range(8)]
    x = y = 0

    def put(c):
        nonlocal x, y
        if x < 8:
            col[x][y] = c
        y += 1
        if y >= height:
            y = 0
            x += 1

    while x < 8:
        color = src[p]
        p += 1
        if color & 0x80:
            run = color & 0x3F
            if color & 0x40:
                color = src[p]
                p += 1
                if run == 0:
                    run = src[p]
                    p += 1
                for z in range(run):
                    put((color & 0xF) if (z & 1) else (color >> 4))
            else:
                if run == 0:
                    run = src[p]
                    p += 1
                for _ in range(run):
                    if x == 0:
                        if stats is not None:
                            stats['copy_left_at_x0'] += 1
                        put(left[y] if left is not None else 0)
                    else:
                        put(col[x - 1][y] if x < 8 else 0)
        else:
            run = color >> 4
            if run == 0:
                run = src[p]
                p += 1
            for _ in range(run):
                put(color & 0xF)
    return col


def strips_fit(room, off, nstrips, height):
    """True if each EGA strip of the SMAP at room[off] holds exactly
    8 x height pixels and ends where the next strip (or the SMAP) ends."""
    if not height:
        return False
    sl = u16(room, off)
    for s in range(nstrips):
        p = off + u16(room, off + 2 + 2 * s)
        end = off + (u16(room, off + 4 + 2 * s) if s + 1 < nstrips else sl)
        done = 0
        while done < 8 * height and p < end:
            c = room[p]
            p += 1
            if c & 0x80:
                run = c & 0x3F
                if c & 0x40:
                    p += 1
                if run == 0:
                    run = room[p]
                    p += 1
            else:
                run = c >> 4
                if run == 0:
                    run = room[p]
                    p += 1
            done += run
        if done != 8 * height or p != end:
            return False
    return True


def decode_smap(img, width, height, stats=None, chain=True):
    """img starts at the SMAP (u16 smapLen, u16 strip offsets rel. SMAP).
    chain=True feeds each strip the previous strip's last column (rooms)."""
    pix = [[0] * width for _ in range(height)]
    left = None
    for s in range(width // 8):
        col = draw_strip_ega(img, u16(img, 2 + 2 * s), height, left, stats)
        left = col[7] if chain else None
        for xx in range(8):
            for yy in range(height):
                pix[yy][s * 8 + xx] = col[xx][yy]
    return pix


def decompress_mask(src, p, height):
    """Gdi::decompressMaskImg (gfx.cpp:3115)."""
    out = []
    while len(out) < height:
        b = src[p]
        p += 1
        if b & 0x80:
            out += [src[p]] * (b & 0x7F)
            p += 1
        else:
            out += list(src[p:p + b])
            p += b
    return out[:height]


def decode_zplane_v3(z, nstrips, height):
    """v3 z-plane: u16 offset per strip rel. plane start (0 = empty)."""
    rows = [[0] * nstrips for _ in range(height)]
    for s in range(nstrips):
        off = u16(z, 2 * s)
        if off:
            col = decompress_mask(z, off, height)
            for yy in range(height):
                rows[yy][s] = col[yy]
    return rows


def zplane_v3_to_v4(z, nstrips):
    """Prepend the v4 u16 size word; shift non-zero strip offsets by +2."""
    body = bytearray(z)
    for s in range(nstrips):
        off = u16(z, 2 * s)
        if off:
            struct.pack_into('<H', body, 2 * s, off + 2)
    return struct.pack('<H', len(body) + 2) + bytes(body)


def save_ppm(pix, path):
    h = len(pix)
    w = len(pix[0]) if h else 0
    im = Image.new('RGB', (w, h))
    im.putdata([EGA[c] for row in pix for c in row])
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, 'PPM')


def save_zplane(rows, base):
    h = len(rows)
    w = len(rows[0]) * 8 if h else 0
    im = Image.new('1', (w, h))
    im.putdata([0 if (b >> (7 - bit)) & 1 else 255
                for r in rows for b in r for bit in range(8)])
    im.save(str(base) + '.png')
    im.save(str(base) + '.pbm')


# ---------------------------------------------------------------- costumes
def costume_v3_to_v4(res):
    """v3 0x58 costume resource (incl. 4-byte header) -> (v4 'CO' block, #pics).

    v3 (ClassicCostumeLoader, costume.cpp:708-774, GF_OLD_BUNDLE), offsets
    relative to res[0]: res[4] numAnim, res[5] format|mirror, res[6] a 1-byte
    "palette" (that colour index is drawn with pal[0], costume.cpp:1110),
    res[7] u16 animCmds offset, res[9] 16 x u16 limb tables, res[41]
    (numAnim+1) x u16 anim-definition offsets.  Anim definitions use a ONE-
    byte animCmds index (0xFF = stop limb, costume.cpp:1046) plus one extra
    byte when not 0xFF.  Picture rel_x/rel_y are biased by (+72,+100)
    (base-costume.cpp:50).

    v4 small header (MI1's CO.dmp, render_costume.py): res[6] numAnim, res[7]
    format, res[8..23] palette, res[24] animCmds, res[26] limb tables, res[58]
    anim offsets; definition indices are u16 (0xFFFF = stop).  The re-encoded
    definitions change length, so the whole resource is rebuilt.
    """
    if res[5] & 0x7F != 0x58:
        raise ValueError('costume format %#x' % res[5])
    na = res[4]
    pal_idx = res[6]
    anim_cmds = u16(res, 7)
    limb_offs = [u16(res, 9 + 2 * i) for i in range(16)]
    anim_offs = [u16(res, 41 + 2 * i) for i in range(na + 1)]
    hdr_end = 41 + 2 * (na + 1)
    defs = {}
    for o in sorted(set(a for a in anim_offs if a)):
        if not hdr_end <= o < anim_cmds:
            raise ValueError('anim definition outside header..animCmds')
        mask = u16(res, o)
        p = o + 2
        enc = bytearray(struct.pack('<H', mask))
        m = mask
        while m & 0xFFFF:
            if m & 0x8000:
                j = res[p]
                p += 1
                if j == 0xFF:
                    enc += b'\xff\xff'
                else:
                    enc += struct.pack('<H', j) + bytes([res[p]])
                    p += 1
            m = (m << 1) & 0xFFFF
        defs[o] = bytes(enc)
    # Limb tables precede the pictures; a table ends at the next table or at
    # the first picture pointer seen so far.
    tbl_starts = sorted(set(limb_offs))
    if any(t < anim_cmds for t in tbl_starts):
        raise ValueError('limb table before animCmds')
    bounds = sorted(set(tbl_starts + [anim_cmds]))
    pics = set()
    pic_min = len(res)
    extents = {}
    for t in tbl_starts:
        end = min([b for b in bounds if b > t] + [pic_min, len(res)])
        o = t
        while o + 1 < end and o < pic_min:
            v = u16(res, o)
            if v:
                pics.add(v)
                pic_min = min(pic_min, v)
            o += 2
        extents[t] = max(t, min(o, pic_min))
    # [6 hdr][na][fmt][16 pal][u16 animCmds][16 u16 limbs][(na+1) u16][defs][tail]
    pos = 6 + 2 + 16 + 2 + 32 + 2 * (na + 1)
    def_pos = {}
    blob = bytearray()
    for o in sorted(defs):
        def_pos[o] = pos
        blob += defs[o]
        pos += len(defs[o])
    shift = pos - anim_cmds          # v3 offset X (>= animCmds) -> X + shift
    tail = bytearray(res[anim_cmds:])
    for t in tbl_starts:
        for o in range(t, extents[t] - 1, 2):
            v = u16(res, o)
            if v:
                struct.pack_into('<H', tail, o - anim_cmds, v + shift)
    for p in pics:                   # CostumeInfo: w, h, rel_x, rel_y, ...
        struct.pack_into('<h', tail, p - anim_cmds + 4, s16(res, p + 4) - 72)
        struct.pack_into('<h', tail, p - anim_cmds + 6, s16(res, p + 6) - 100)
    out = bytearray([na, res[5]])
    out += bytes(0 if i == pal_idx else i for i in range(16))
    out += struct.pack('<H', anim_cmds + shift)
    for o in limb_offs:
        out += struct.pack('<H', o + shift)
    for o in anim_offs:
        out += struct.pack('<H', def_pos[o] if o else 0)
    out += blob + tail
    return blk('CO', bytes(out)), len(pics)


# ---------------------------------------------------------------- sounds
def is_mt32(f, off):
    """MT-32 variants (ids 33-64 in Loom, rooms 82-85) are single tagless
    resources (sound.cpp:2062): byte 4 = 0xC8, byte 6 = 0xA0, where a PC-
    speaker WA chunk starts 7F/64/00 00 16 00."""
    return off + 7 <= len(f) and f[off + 4] == 0xC8 and f[off + 6] == 0xA0


def split_sound(f, off):
    """OLD_BUNDLE sound (sound.cpp:2078): WA chunk (u16 size, 2 bytes) then
    an AD chunk of the same shape."""
    was = u16(f, off)
    wa = f[off:off + was]
    ad = None
    ado = off + was
    if ado + 4 <= len(f):
        ads = u16(f, ado)
        if 4 < ads and ado + ads <= len(f):
            ad = f[ado:ado + ads]
    return wa, ad


# ---------------------------------------------------------------- rooms
def parse_room(d):
    """v3old room header (room.cpp:655-880, object.cpp:904-940)."""
    r = {'size': u16(d, 0), 'width': u16(d, 4), 'height': u16(d, 6),
         'im': u16(d, 0x0A), 'ma': u16(d, 0x0C), 'nobj': d[0x14],
         'box': u16(d, 0x15), 'ex': u16(d, 0x19), 'en': u16(d, 0x1B)}
    n = r['nobj']
    ns, nsc = d[0x17], d[0x18]
    p = 0x1D
    r['obim'] = [u16(d, p + 2 * i) for i in range(n)]
    r['obcd'] = [u16(d, p + 2 * n + 2 * i) for i in range(n)]
    p += 4 * n
    r['sounds'] = list(d[p:p + ns])
    p += ns
    r['scripts'] = list(d[p:p + nsc])
    p += nsc
    ls = []
    while d[p]:
        ls.append((d[p], u16(d, p + 1)))
        p += 3
    r['ls'] = ls
    return r


def safe_name(s):
    return ''.join(c if (c.isalnum() or c in ' -') else '_' for c in s)


def convert_room(no, d, out, stats):
    room = d[:u16(d, 0)]
    r = parse_room(room)
    W, H, n = r['width'], r['height'], r['nobj']
    ns = W // 8
    base = 'DISK01/LE/LF_%03d/RO/' % no

    # OBIM ownership: entries may share an offset or point at unrelated room
    # data.  Owner = the object whose OBCD width equals the SMAP strip count;
    # among several, the one whose height decodes every strip to exactly its
    # end (strips_fit), else the last such object.  Indy3 rooms 21 and 73
    # share one image between a 72/16-px object and a 128/24-px one; scummrp
    # agrees with the height rule in 88/88 Indy3 and 76/76 Loom rooms.
    first_oc = min(r['obcd']) if n else r['size']
    owner, fits = {}, {}
    for i in range(n):
        off = r['obim'][i]
        if off and r['ma'] < off < first_oc:
            c = r['obcd'][i]
            if room[c + 9] == (u16(room, off + 2) - 2) // 2:
                fit = strips_fit(room, off, room[c + 9], room[c + 15] & 0xF8)
                if fit or not fits.get(off):
                    owner[off] = i
                    fits[off] = fit
    marks = sorted(set([r['box'], r['im'], r['ma'], r['ex'], r['en'],
                        r['size']] + list(owner) + r['obcd']
                       + [o for _, o in r['ls']]))

    def nxt(o):
        return min([m for m in marks if m > o] + [r['size']])

    out.write(base + 'HD.xml',
              '<room>\n  <width>%d</width>\n  <height>%d</height>\n'
              '  <num_objects>%d</num_objects>\n</room>\n' % (W, H, n))
    smap = room[r['im']:r['ma']]
    if u16(smap, 0) != len(smap):
        raise SystemExit('room %d: z-plane does not follow the SMAP' % no)
    zp = room[r['ma']:nxt(r['ma'])]
    out.write(base + 'BM.dmp', blk('BM', smap + zplane_v3_to_v4(zp, ns)))
    save_ppm(decode_smap(smap, W, H, stats), out.root / (base + 'BM.ppm'))
    save_zplane(decode_zplane_v3(zp, ns, H), out.root / (base + 'zplane'))
    out.write(base + 'SA.dmp', blk('SA', b''))      # v3 has no scale slots

    bx = room[r['box']:r['im']]
    nb = bx[0]
    v4 = bytearray([nb])
    for i in range(nb):
        v4 += bx[1 + 18 * i:19 + 18 * i] + b'\xff\x00'
    v4 += bx[1 + 18 * nb:]
    out.write(base + 'BX.dmp', blk('BX', bytes(v4)))
    stats['boxes'] += nb

    for tag, off in (('EX', r['ex']), ('EN', r['en'])):
        code = room[off:nxt(off)] if off else b'\x00'
        out.write(base + 'scripts/%s.dmp' % tag, blk(tag, code))
    for sid, off in r['ls']:
        if sid < NUM_GLOBAL_SCRIPTS:
            raise SystemExit('room %d: local script id %d < %d'
                             % (no, sid, NUM_GLOBAL_SCRIPTS))
        out.write(base + 'scripts/LS_%03d.dmp' % sid,
                  blk('LS', bytes([sid]) + room[off:nxt(off)]))
    stats['local_scripts'] += len(r['ls'])
    # Room preload lists: the v4 NL (sounds) / SL (scripts) blocks.
    out.write(base + 'NL.dmp', blk('NL', bytes(r['sounds']) + b'\0'))
    out.write(base + 'SL.dmp', blk('SL', bytes(r['scripts']) + b'\0'))

    ids = []
    for i in range(n):
        c = r['obcd'][i]
        cd = room[c:c + u16(room, c)]
        oid = u16(cd, 4)
        ids.append(oid)
        x, yb, w, parent = cd[7], cd[8], cd[9], cd[10]
        wx, wy = s16(cd, 11), s16(cd, 13)
        hd = cd[15]
        name_off = cd[16]
        name = cd[name_off:cd.index(0, name_off)].decode('latin-1')
        body = bytearray(cd[4:])          # v4 OC payload starts at obj id
        body[12] = name_off + 2           # cd[16]
        q = 13                            # verb table at cd[17]
        while body[q]:
            struct.pack_into('<H', body, q + 1, u16(body, q + 1) + 2)
            q += 3
        odir = base + 'objects/%04d_%s/' % (oid, safe_name(name))
        out.write(odir + 'OC.dmp', blk('OC', bytes(body)))
        out.write(odir + 'OBHD.xml', (
            '<object>\n  <name>%s</name>\n  <id>%d</id>\n  <code>\n'
            '    <x>%d</x>\n    <y>%d</y>\n    <width>%d</width>\n'
            '    <height>%d</height>\n    <unknown>0x%x</unknown>\n'
            '    <parent_state>0x%x</parent_state>\n    <parent>0x%x</parent>\n'
            '    <walk_x>%d</walk_x>\n    <walk_y>%d</walk_y>\n'
            '    <actor_dir>%d</actor_dir>\n  </code>\n</object>\n' % (
                escape(name), oid, x, yb & 0x7F, w, hd & 0xF8, cd[6],
                yb & 0x80, parent, wx, wy, hd & 7)))
        im_off = r['obim'][i]
        im = room[im_off:nxt(im_off)] if owner.get(im_off) == i else b''
        oi = struct.pack('<H', oid)
        if im and 0 < u16(im, 0) <= len(im) and w and (hd & 0xF8):
            sl = u16(im, 0)
            zr = im[sl:]
            oi += im[:sl] + (zplane_v3_to_v4(zr, w) if len(zr) >= 2 * w
                             else b'')
            save_ppm(decode_smap(im, w * 8, hd & 0xF8, chain=False),
                     out.root / (odir + 'OI.ppm'))
            stats['object_images'] += 1
        out.write(odir + 'OI.dmp', blk('OI', oi))
    stats['objects'] += n
    order = '<order>\n'
    for t in ('OC', 'OI'):
        order += ('  <order-list block-type="%s">\n' % t
                  + ''.join('    <order-entry>%d</order-entry>\n' % i
                            for i in ids) + '  </order-list>\n')
    out.write(base + 'objects/order.xml', order + '</order>\n')
    return r


# ---------------------------------------------------------------- top level
def _write_dobj(out, objs):
    """dobj.xml in ScummPacker's conventions, which every SCUMM64 consumer
    corrects for (build_crt.py load_objimg_default_on, build_class_table.py,
    class_alloc.py, prep_overlay.py):
      * <id>N</id> holds object N-1's data (ScummPacker off-by-one);
      * <owner> holds the HIGH nibble of the index byte = ScummVM's state, and
        <state> the low nibble = ScummVM's owner (the nibbles are swapped).
    Emitting the same quirks keeps all four consumers untouched."""
    x = ['<object-directory>\n']
    for i, (cls, b) in enumerate(objs):
        x.append('  <object-entry>\n    <id>%d</id>\n    <owner>%d</owner>\n'
                 '    <state>%d</state>\n    <class-data>0x%x</class-data>\n'
                 '  </object-entry>\n' % (i + 1, b >> 4, b & 0xF, cls))
    out.write('dobj.xml', ''.join(x) + '</object-directory>\n')


def _room_names(gp, rooms):
    """v3 indexes carry no room names: synthesize roomNNN, overlaid by the
    optional hand-written data/<game>/roomnames.json ({"17": "graveyard"})."""
    names = {n: 'room%03d' % n for n in rooms}
    p = gp.base / 'roomnames.json'
    if p.exists():
        for k, v in json.loads(p.read_text()).items():
            if not k.startswith('_') and int(k) in names:
                names[int(k)] = v
    return names


def unpack(src, gp, check_scummrp=None, input_id=None):
    # Which release this is (game.json extract.inputs; recipes.md section 5):
    # recorded as unpack_report.json input_id, which GamePaths.input() reads
    # (lang, charset) -- the same fingerprinting as unpack_v4.
    from unpack_v4 import identify
    input_id, input_md5 = identify(Path(src), gp.inputs(), input_id)
    out_dir = gp.unpacked
    if out_dir.exists():
        if out_dir.name != 'unpacked' or gp.base not in out_dir.parents:
            raise SystemExit('unpack_v3: refusing to clear %s' % out_dir)
        shutil.rmtree(out_dir)
    out = Writer(out_dir)
    objs, dirs = load_index(src)
    stats = collections.Counter()
    report = {'input_id': input_id, 'input_md5': input_md5,
              'stale_index_entries': [], 'skipped_mt32_sounds': [],
              'sounds_without_adlib': []}
    byroom = collections.defaultdict(list)
    for t in ('script', 'costume', 'sound'):
        for i, rm, off in dirs[t]:
            if rm not in (0, 255) and off != 0xFFFF:
                byroom[rm].append((off, t, i))
    rooms = []
    for no in sorted(i for i, disk, _ in dirs['room'] if i and disk != 0xFF):
        d = read_lfl(src, no)
        if d is None:
            continue
        convert_room(no, d, out, stats)
        rooms.append(no)
        stats['rooms'] += 1
        order = collections.defaultdict(list)
        lf = 'DISK01/LE/LF_%03d/' % no
        for off, t, i in sorted(byroom[no]):
            entry = {'type': t, 'id': i, 'room': no, 'offset': off}
            if i == 0:
                # Resource 0 is SCUMM's "none" (startScript(0) never runs);
                # Loom's index points script 0 at room-1 bytes that decode
                # as junk and polluted the whole-game global scan.
                entry['reason'] = 'id 0 is the null resource'
                report['stale_index_entries'].append(entry)
                continue
            if off + 4 > len(d) or u16(d, off) < 4 or off + u16(d, off) > len(d):
                report['stale_index_entries'].append(entry)
                continue
            sz = u16(d, off)
            if t == 'script':
                out.write(lf + 'SC_%03d.dmp' % i, blk('SC', d[off + 4:off + sz]))
                stats['global_scripts'] += 1
            elif t == 'costume':
                try:
                    co, npic = costume_v3_to_v4(d[off:off + sz])
                except ValueError as e:
                    entry['reason'] = str(e)
                    report['stale_index_entries'].append(entry)
                    continue
                out.write(lf + 'CO_%03d.dmp' % i, co)
                stats['costumes'] += 1
                stats['costume_pictures'] += npic
            else:
                if is_mt32(d, off):
                    report['skipped_mt32_sounds'].append(i)
                    continue
                wa, ad = split_sound(d, off)
                out.write(lf + 'SO_%03d/WA.dmp' % i, blk('WA', wa[4:]))
                if ad:
                    out.write(lf + 'SO_%03d/AD.dmp' % i, blk('AD', ad[4:]))
                    stats['adlib_sounds'] += 1
                else:
                    report['sounds_without_adlib'].append(i)
                stats['sounds'] += 1
            order[{'script': 'SC', 'costume': 'CO', 'sound': 'SO'}[t]].append(i)
        x = '<order>\n'
        for t in ('SC', 'SO', 'CO'):
            if order[t]:
                x += ('  <order-list block-type="%s">\n' % t
                      + ''.join('    <order-entry>%d</order-entry>\n' % i
                                for i in order[t]) + '  </order-list>\n')
        out.write(lf + 'order.xml', x + '</order>\n')

    _write_dobj(out, objs)
    names = _room_names(gp, rooms)
    out.write('roomnames.xml', '<room_names>\n' + ''.join(
        '  <room>\n    <id>%d</id>\n    <name>%s</name>\n  </room>\n'
        % (n, escape(names[n])) for n in rooms) + '</room_names>\n')
    for cs in range(MAX_CHARSETS):
        if 99 - cs in rooms:
            break
        ch = read_lfl(src, 99 - cs, xor=False)
        if ch is None:
            break
        out.write('charsets/CH_%03d.dmp' % cs, blk('CH', ch[2:]))
        stats['charsets'] += 1

    if check_scummrp:
        report['scummrp_check'] = check_against_scummrp(out_dir, check_scummrp)
    report['counts'] = dict(sorted(stats.items()))
    out.write('unpack_report.json', json.dumps(report, indent=2) + '\n')
    return report


def check_against_scummrp(out_dir, dump):
    """Cross-check against a `scummrp -g loom` dump (LFv3_NNNN/...): object-
    image ownership per room and byte-identical WA halves.  Returns a dict of
    mismatch lists (all empty = pass)."""
    dump = Path(dump)
    res = {'object_image_mismatch': [], 'wa_mismatch': [], 'rooms_checked': 0}
    for rd in sorted(dump.glob('LFv3_*')):
        no = int(rd.name[5:])
        mine = out_dir / ('DISK01/LE/LF_%03d' % no)
        if not mine.exists():
            continue
        res['rooms_checked'] += 1
        theirs = sorted(int(p.name[5:]) for p in (rd / 'ROv3').glob('OIv3_*'))
        ours = sorted(int(p.parent.name[:4])
                      for p in (mine / 'RO/objects').glob('*/OI.dmp')
                      if p.stat().st_size > 8)
        if theirs != ours:
            res['object_image_mismatch'].append(
                {'room': no, 'scummrp': theirs, 'unpack_v3': ours})
        for so in sorted(rd.glob('SOv3_*')):
            wa = mine / ('SO_%03d/WA.dmp' % int(so.name[5:]))
            if wa.exists() and wa.read_bytes()[6:] != so.read_bytes()[4:]:
                res['wa_mismatch'].append(so.name)
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--game', default=None)
    ap.add_argument('--src', default=None,
                    help='dir with 00.LFL..NN.LFL (default: game.json '
                         'source_local in data/<game>/local.json)')
    ap.add_argument('--check-scummrp', default=None, metavar='DUMP',
                    help='scummrp -g loom dump dir to cross-check against')
    ap.add_argument('--input-id', default=None,
                    help='name an input game.json extract.inputs does not '
                         'list yet (a new release)')
    a = ap.parse_args()
    gp = GamePaths(a.game)
    m = gp.manifest()
    if m.get('scumm_version') != 3:
        raise SystemExit('unpack_v3: %s is not a v3 game' % gp.game)
    src = os.path.expanduser(a.src or gp.source_local())
    if lfl_path(src, 0) is None:
        raise SystemExit('unpack_v3: no 00.LFL in %r (pass --src)' % src)
    rep = unpack(src, gp, a.check_scummrp, a.input_id)
    print('unpack_v3: input %s: %s -> %s' % (rep['input_id'], src, gp.unpacked))
    for k, v in rep['counts'].items():
        print('  %-18s %d' % (k, v))
    print('  stale index entries: %d, MT-32 sounds skipped: %d, '
          'sounds without AdLib: %s' % (
              len(rep['stale_index_entries']),
              len(rep['skipped_mt32_sounds']), rep['sounds_without_adlib']))
    chk = rep.get('scummrp_check')
    if chk:
        bad = len(chk['object_image_mismatch']) + len(chk['wa_mismatch'])
        print('  scummrp cross-check: %d rooms, %s' % (
            chk['rooms_checked'], 'PASS' if not bad else '%d MISMATCHES' % bad))
        if bad:
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
