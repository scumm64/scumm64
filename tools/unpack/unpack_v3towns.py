#!/usr/bin/env python3
"""Unpack a SCUMM v3 FM-Towns game (GF_OLD256) into SCUMM64's MI1-shaped unpacked/ tree.

The sibling of tools/unpack/unpack_v3.py (v3old, EGA) and tools/unpack/unpack_v5.py (v5,
VGA), for the same reason: the toolchain reads one layout, ScummPacker's MI1
EGA tree, whatever the game's container (docs/plans/plan_zak_fmtowns_v3.md M0).
First user: Zak McKracken FM-Towns (data/zak-towns).

ScummVM builds these games as ScummEngine_v3, not v3old (metaengine.cpp:464):
small-header blocks like v4, no XOR, and 256-colour room/object images through
the FM-Towns strip codecs.

Input: the user's files, one directory (any case):
  00.LFL                  index: 0R rooms, 0S/0N/0C script/sound/costume
                          directories (u16 count, then room byte + u32 offset
                          from the start of that room's file), 0O objects.
                          No room names (v3).
  NN.LFL                  RO block, then top-level SC/SO/CO blocks.  A file
                          without RO (Zak: 47.LFL) holds only global scripts
                          and sounds.
  98.LFL, 99.LFL          charsets 1 and 0: u16 size + v3 font (plain)
  Track*.fla              CD audio: not read

Output (under the game's unpacked/ dir):
  dobj.xml, roomnames.xml            ScummPacker conventions (unpack_v3._write_dobj)
  charsets/CH_00N.dmp                charset N = (99-N).LFL minus its size word
  unpack_report.json                 counts, strip-codec census, input id + md5s
  DISK01/LE/LF_NNN/
    order.xml, SC_NNN.dmp, CO_NNN.dmp, SO_NNN/TOWNS.dmp
    RO/HD.xml, PA.dmp, BM.ppm, BX.dmp, SA.dmp, NL.dmp, SL.dmp,
       zplane.png, zplane.pbm (zplaneN.* for further planes),
       scripts/{EN,EX,LS_NNN}.dmp,
       objects/order.xml, objects/NNNN_name/{OBHD.xml,OC.dmp,OI.dmp,OI.ppm}

Every .dmp carries the v4 small header (u32 LE size incl. header + 2-char
tag).  Formats:
  SC/EN/EX/LS/NL/SL/OC: verbatim (already v4 small-header; LS keeps its
       script-number byte, OC its v4 flat layout).
  BX : v3 18-byte boxes -> 20-byte (scale u16 0x00FF appended), as unpack_v3.
  SA : empty (v3 has no scale slots).
  CO : verbatim (small header: ScummVM ClassicCostumeLoader ptr += 0, the
       same layout as MI1's), except the 16 palette bytes, which index the
       256-colour room palette: each becomes the nearest EGA colour under the
       palette of the room file that stores the costume (unpack_v5's rule).
       The original indices are kept in the report (costume_palettes).
       The anim definitions are re-encoded from v3's one-byte animCmds
       index to v4's u16 (costume_defs_to_v4); offsets shift accordingly.
       Limb codes 0x7C..0x7F become 0x7B (normalise_costume_codes): the
       GF_OLD256 "draw nothing" rule in the v4 form SCUMM64's tools read.
  BM.ppm / OI.ppm: strips through the room's PA palette.  The images are
       NOT written as .dmp in a v4 EGA form: image consumers read the .ppm
       (as for MI2).  OI.dmp = u16 id + the raw Towns image; 8 bytes = no
       image, the test every consumer already makes.
  PA : the room palette block verbatim (u16 count + 256 RGB triplets).
  SO : the raw block (Towns PCM / CD-track reference / Euphony);
       no SCUMM64 consumer yet (plan M8).

Output is deterministic (sorted iteration, no timestamps).

  python3 tools/unpack/unpack_v3towns.py --game zak-towns [--src DIR]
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
import unpack_v3 as v3  # noqa: E402  (blk, Writer, decompress_mask, save_zplane, _write_dobj, ...)

NUM_GLOBAL_SCRIPTS = 200
MAX_CHARSETS = 3


def u16(d, o):
    return struct.unpack_from('<H', d, o)[0]


def u32(d, o):
    return struct.unpack_from('<I', d, o)[0]


def s16(d, o):
    return struct.unpack_from('<h', d, o)[0]


def blocks(d, p, end):
    """(tag, offset, size) of the small-header blocks in d[p:end]."""
    while p < end:
        size = u32(d, p)
        tag = d[p + 4:p + 6].decode('latin-1')
        if size < 6 or p + size > end:
            raise ValueError('bad block %r size %d at %#x' % (tag, size, p))
        yield tag, p, size
        p += size


def find_file(src, name):
    for p in Path(src).iterdir():
        if p.name.lower() == name.lower():
            return p
    return None


# ---------------------------------------------------------------- index
def load_index(src):
    d = find_file(src, '00.LFL').read_bytes()
    b = {t: d[o + 6:o + s] for t, o, s in blocks(d, 0, len(d))}
    dirs = {}
    for tag, kind in (('0R', 'room'), ('0S', 'SC'), ('0N', 'SO'), ('0C', 'CO')):
        x = b[tag]
        dirs[kind] = [(i, x[2 + 5 * i], u32(x, 3 + 5 * i))
                      for i in range(u16(x, 0))]
    o = b['0O']
    objs = []
    for i in range(u16(o, 0)):
        q = 2 + 4 * i
        objs.append((o[q] | (o[q + 1] << 8) | (o[q + 2] << 16), o[q + 3]))
    return dirs, objs


# ---------------------------------------------------------------- strips
def draw_strip(src, p, height):
    """One 8-px strip -> column-major pixel list (index = x * height + y).
    Gdi::decompressBitmap for GF_OLD256 (gfx.cpp): codes 1 drawStripRaw,
    2/3/4/7 unkDecode8/9/10/11.  All of them fill COLUMN by column (the
    NEXT_ROW macro), not row by row."""
    code = src[p]
    p += 1
    n = 8 * height
    out = []
    # the Towns bit reader (READ_BIT_256): LSB first, refill on mask overflow
    st = {'p': p, 'buf': 0, 'mask': 128}

    def bit():
        st['mask'] <<= 1
        if st['mask'] == 256:
            st['buf'] = src[st['p']]
            st['p'] += 1
            st['mask'] = 1
        return 1 if st['buf'] & st['mask'] else 0

    def bits(k):
        c = 0
        for i in range(k):
            c += bit() << i
        return c

    if code == 1:                                   # RAW256
        out = list(src[p:p + n])
    elif code == 2:                                 # unkDecode8: (run-1, colour)
        while len(out) < n:
            run, col = src[p] + 1, src[p + 1]
            p += 2
            out += [col] * run
    elif code == 3:                                 # unkDecode9: 4-bit nibbles
        run = 0
        while len(out) < n:
            c = bits(4)
            k = c >> 2
            if k == 0:
                col = bits(4)
                out += [run * 16 + col] * ((c & 3) + 2)
            elif k == 1:
                for _ in range((c & 3) + 1):
                    out.append(run * 16 + bits(4))
            elif k == 2:
                run = bits(4)
    elif code == 4:                                 # unkDecode10: local palette
        nc = src[p]
        pal = src[p + 1:p + 1 + nc]
        p += 1 + nc
        while len(out) < n:
            c = src[p]
            p += 1
            if c < nc:
                out.append(pal[c])
            else:
                out += [src[p]] * (c - nc + 1)
                p += 1
    elif code == 7:                                 # unkDecode11: delta bits
        col = src[p]
        st['p'] = p + 1
        inc = 1
        for _ in range(8):
            for _ in range(height):
                out.append(col)
                i = 0
                while i < 3:
                    if not bit():
                        break
                    i += 1
                if i == 1:
                    inc = -inc
                    col = (col - inc) & 0xFF
                elif i == 2:
                    col = (col - inc) & 0xFF
                elif i == 3:
                    inc = 1
                    col = bits(8)
    else:
        raise ValueError('unknown Towns strip code %d' % code)
    return code, out[:n]


def decode_image(img, width, height, codes):
    """A Towns SMAP (u32 length = z-plane offset, then u32 strip offsets, all
    from the SMAP start) -> rows of palette indices."""
    rows = [[0] * width for _ in range(height)]
    for s in range(width // 8):
        code, col = draw_strip(img, u32(img, 4 + 4 * s), height)
        codes[code] += 1
        for x in range(8):
            base = x * height
            for y in range(height):
                rows[y][s * 8 + x] = col[base + y]
    return rows


def decode_zplanes(img, nstrips, height):
    """Gdi::getZPlanes for GF_OLD256: plane 1 at img + u32(img) (absent when
    its first u32 is 0); plane i+1 = plane i + u16(plane i).  Strip offsets
    are u16 at +4 (drawBitmap, GF_OLD256), from the plane start."""
    planes = []
    p = u32(img, 0)
    while p + 4 <= len(img) and u32(img, p) != 0:
        rows = [[0] * nstrips for _ in range(height)]
        for s in range(nstrips):
            off = u16(img, p + 4 + 2 * s)
            if off:
                col = v3.decompress_mask(img, p + off, height)
                for y in range(height):
                    rows[y][s] = col[y]
        planes.append(rows)
        size = u16(img, p)
        if size == 0:
            break
        p += size
    return planes


def save_rgb(rows, pal, path):
    h, w = len(rows), len(rows[0]) if rows else 0
    im = Image.new('RGB', (w, h))
    im.putdata([tuple(pal[3 * v:3 * v + 3]) for row in rows for v in row])
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, 'PPM')


def nearest_ega(rgb):
    return min(range(16), key=lambda i: sum(
        (a - b) ** 2 for a, b in zip(rgb, v3.EGA[i])))


def costume_defs_to_v4(res):
    """A small-header v3 0x58 costume -> the same costume in the v4 layout.

    Everything but the anim definitions already has v4's shape (header at
    res[0]: res[6] numAnim, res[7] format, res[8..23] palette, res[24]
    animCmds, res[26] 16 limb-table offsets, res[58] (numAnim+1) anim
    offsets; no GF_OLD_BUNDLE position bias, base-costume.cpp:49).  But the
    definitions use v3's ONE-byte animCmds index, 0xFF = stop, with the extra
    byte only when not 0xFF (costume.cpp:1046, version <= 3); v4 reads a u16
    (0xFFFF = stop).  The definitions grow, so they are re-encoded in place
    and every offset at or past animCmds shifts (animCmds, the limb tables,
    their picture pointers).  Returns (bytes, #pictures)."""
    na = res[6]
    anim_cmds = u16(res, 24)
    limb_offs = [u16(res, 26 + 2 * i) for i in range(16)]
    anim_offs = [u16(res, 58 + 2 * i) for i in range(na + 1)]
    hdr_end = 58 + 2 * (na + 1)
    defs = {}
    for o in sorted(set(a for a in anim_offs if a)):
        if not hdr_end <= o < anim_cmds:
            raise ValueError('anim definition outside header..animCmds')
        mask = u16(res, o)
        q = o + 2
        enc = bytearray(struct.pack('<H', mask))
        m = mask
        while m:
            if m & 0x8000:
                j = res[q]
                q += 1
                if j == 0xFF:
                    enc += b'\xff\xff'
                else:
                    enc += struct.pack('<H', j) + bytes([res[q]])
                    q += 1
            m = (m << 1) & 0xFFFF
        defs[o] = bytes(enc)
    tbl_starts = sorted(set(limb_offs))
    if any(t < anim_cmds for t in tbl_starts):
        raise ValueError('limb table before animCmds')
    bounds = sorted(set(tbl_starts + [anim_cmds]))
    pics, pic_min, extents = set(), len(res), {}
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
    pos = hdr_end
    def_pos, blob = {}, bytearray()
    for o in sorted(defs):
        def_pos[o] = pos
        blob += defs[o]
        pos += len(defs[o])
    shift = pos - anim_cmds
    tail = bytearray(res[anim_cmds:])
    for t in tbl_starts:
        for o in range(t, extents[t] - 1, 2):
            v = u16(res, o)
            if v:
                struct.pack_into('<H', tail, o - anim_cmds, v + shift)
    out = bytearray(res[6:24])
    out += struct.pack('<H', anim_cmds + shift)
    for o in limb_offs:
        out += struct.pack('<H', o + shift)
    for o in anim_offs:
        out += struct.pack('<H', def_pos[o] if o else 0)
    out += blob + tail
    return v3.blk('CO', bytes(out)), len(pics)


def normalise_costume_codes(co):
    """GF_OLD256 drawLimb draws nothing for a limb code >= 0x79
    (costume.cpp:907); the v4 rule every SCUMM64 costume consumer follows only
    skips 0x7B and would read 0x7C..0x7F as frame indices.  Codes 0x79/0x7A
    are stop/unstop commands, which costumeDecodeData handles before any
    draw, so only 0x7C..0x7F need rewriting: to 0x7B ("nothing to draw"),
    keeping the high bit.  Rewrites only the commands an anim's limb ranges
    reach; returns how many bytes changed."""
    ac = u16(co, 24)
    n = 0
    for a in range(co[6] + 1):
        r = u16(co, 58 + 2 * a)
        if not r:
            continue
        mask = u16(co, r)
        r += 2
        for _ in range(16):
            if mask & 0x8000:
                j = u16(co, r)
                r += 2
                if j != 0xFFFF:         # an OFF entry (FF FF) has no length byte
                    extra = co[r]
                    r += 1
                    for k in range(ac + j, min(ac + j + (extra & 0x7F) + 1, len(co))):
                        if 0x7C <= co[k] & 0x7F <= 0x7F:
                            co[k] = (co[k] & 0x80) | 0x7B
                            n += 1
            mask = (mask << 1) & 0xFFFF
    return n


# ---------------------------------------------------------------- rooms
def obhd_xml(name, oc):
    x, y_ps, w = oc[9], oc[10], oc[11]
    parent, wx, wy, h_ad = oc[12], s16(oc, 13), s16(oc, 15), oc[17]
    return ('<object>\n  <name>%s</name>\n  <id>%d</id>\n  <code>\n'
            '    <x>%d</x>\n    <y>%d</y>\n    <width>%d</width>\n'
            '    <height>%d</height>\n    <unknown>0x%x</unknown>\n'
            '    <parent_state>0x%x</parent_state>\n    <parent>0x%x</parent>\n'
            '    <walk_x>%d</walk_x>\n    <walk_y>%d</walk_y>\n'
            '    <actor_dir>%d</actor_dir>\n  </code>\n</object>\n' % (
                v3.escape(name), u16(oc, 6), x, y_ps & 0x7F, w, h_ad & 0xF8,
                oc[8], y_ps & 0x80, parent, wx, wy, h_ad & 7))


def convert_room(job):
    """One RO block -> RO/ tree.  Runs in a worker; returns (stats, report,
    palette bytes)."""
    no, path, root = job
    d = Path(path).read_bytes()
    out = v3.Writer(root)
    stats = collections.Counter()
    codes = collections.Counter()
    report = {'unknown_room_blocks': []}
    tag, p, size = next(blocks(d, 0, len(d)))
    assert tag == 'RO'
    base = 'DISK01/LE/LF_%03d/RO/' % no
    kids = collections.defaultdict(list)
    for t, o, s in blocks(d, p + 6, p + size):
        kids[t].append((o, s))
    hd = d[kids['HD'][0][0]:sum(kids['HD'][0])]
    W, H, nobj = u16(hd, 6), u16(hd, 8), u16(hd, 10)
    out.write(base + 'HD.xml',
              '<room>\n  <width>%d</width>\n  <height>%d</height>\n'
              '  <num_objects>%d</num_objects>\n</room>\n' % (W, H, nobj))
    po, ps = kids['PA'][0]
    pa = d[po:po + ps]
    out.write(base + 'PA.dmp', pa)
    ncol = u16(pa, 6)
    pal = bytes(pa[8:8 + 3 * ncol]) + bytes(3 * (256 - ncol))

    bo, bs = kids['BM'][0]
    bm = d[bo + 6:bo + bs]
    bg = decode_image(bm, W, H, codes)
    save_rgb(bg, pal, out.root / (base + 'BM.ppm'))
    planes = decode_zplanes(bm, W // 8, H)
    (out.root / base).mkdir(parents=True, exist_ok=True)
    for i, rows in enumerate(planes):
        v3.save_zplane(rows, out.root / (base + ('zplane' if i == 0
                                                 else 'zplane%d' % (i + 1))))
    stats['rooms_with_%d_zplanes' % len(planes)] += 1

    out.write(base + 'SA.dmp', v3.blk('SA', b''))
    xo, xs = kids['BX'][0]
    bx = d[xo + 6:xo + xs]
    nb = bx[0]
    v4 = bytearray([nb])
    for i in range(nb):
        v4 += bx[1 + 18 * i:19 + 18 * i] + b'\xff\x00'
    v4 += bx[1 + 18 * nb:]
    out.write(base + 'BX.dmp', v3.blk('BX', bytes(v4)))
    stats['boxes'] += nb

    for t in ('NL', 'SL'):
        o, s = kids[t][0] if kids[t] else (None, None)
        out.write(base + t + '.dmp', d[o:o + s] if o is not None
                  else v3.blk(t, b'\0'))
    for t in ('EN', 'EX'):
        o, s = kids[t][0]
        out.write(base + 'scripts/%s.dmp' % t, d[o:o + s])
    for o, s in kids['LS']:
        sid = d[o + 6]
        if sid < NUM_GLOBAL_SCRIPTS:
            raise SystemExit('room %d: local script id %d' % (no, sid))
        out.write(base + 'scripts/LS_%03d.dmp' % sid, d[o:o + s])
        stats['local_scripts'] += 1

    oi = {u16(d, o + 6): (o, s) for o, s in kids['OI']}
    ids = []
    for o, s in kids['OC']:
        oc = d[o:o + s]
        oid = u16(oc, 6)
        ids.append(oid)
        name_off = oc[18]
        name = oc[name_off:oc.index(b'\0', name_off)].decode('latin-1')
        odir = base + 'objects/%04d_%s/' % (oid, v3.safe_name(name))
        out.write(odir + 'OC.dmp', oc)
        out.write(odir + 'OBHD.xml', obhd_xml(name, oc))
        w, h = oc[11] * 8, oc[17] & 0xF8
        io, isz = oi.get(oid, (None, 0))
        if io is not None:
            out.write(odir + 'OI.dmp', d[io:io + isz])
            img = d[io + 8:io + isz]
            if w and h and len(img) >= 8:
                save_rgb(decode_image(img, w, h, codes), pal,
                         out.root / (odir + 'OI.ppm'))
                stats['object_images'] += 1
        else:
            out.write(odir + 'OI.dmp', v3.blk('OI', struct.pack('<H', oid)))
        stats['objects'] += 1
    if len(ids) != nobj:
        raise SystemExit('room %d: HD says %d objects, %d OC' % (no, nobj, len(ids)))
    order = '<order>\n'
    for t in ('OC', 'OI'):
        order += ('  <order-list block-type="%s">\n' % t
                  + ''.join('    <order-entry>%d</order-entry>\n' % i
                            for i in ids) + '  </order-list>\n')
    out.write(base + 'objects/order.xml', order + '</order>\n')
    known = {'HD', 'PA', 'BM', 'BX', 'NL', 'SL', 'EN', 'EX', 'LS', 'LC', 'OI', 'OC'}
    report['unknown_room_blocks'] = sorted(set(kids) - known)
    stats['rooms'] += 1
    return no, stats, codes, report, pal


# ---------------------------------------------------------------- top level
def identify(src, inputs, input_id=None):
    """game.json extract.inputs fingerprint match (unpack_v4.identify's rule)."""
    md5 = {f.name.upper(): hashlib.md5(f.read_bytes()).hexdigest()
           for f in sorted(Path(src).iterdir()) if f.suffix.upper() == '.LFL'}
    found = None
    for iid, facts in (inputs or {}).items():
        keys = [k for k in facts if k.upper().endswith('.LFL')]
        if keys and all(md5.get(k.upper()) == facts[k] for k in keys):
            found = iid
            break
    if input_id and found and input_id != found:
        raise SystemExit('--input-id %s: %s is the known input %s'
                         % (input_id, src, found))
    if not found and not input_id and inputs:
        raise SystemExit(
            '%s is not a release this port profile knows (game.json '
            'extract.inputs: %s; 00.LFL md5 %s).  Pass --input-id NEW to '
            'unpack it as a new variant.' % (src, ', '.join(inputs),
                                             md5.get('00.LFL')))
    return found or input_id, md5


def unpack(src, gp, input_id=None, jobs=None):
    m = gp.manifest()
    input_id, md5 = identify(src, m.get('extract', {}).get('inputs'), input_id)
    out_dir = gp.unpacked
    if out_dir.exists():
        if out_dir.name != 'unpacked' or gp.base not in out_dir.parents:
            raise SystemExit('unpack_v3towns: refusing to clear %s' % out_dir)
        shutil.rmtree(out_dir)
    out = v3.Writer(out_dir)
    dirs, objs = load_index(src)
    stats = collections.Counter()
    codes = collections.Counter()
    report = {'stale_index_entries': [], 'unknown_room_blocks': {},
              'files_without_room': [], 'costume_palettes': {},
              'costume_codes_normalised': {}}

    files = {}
    for f in Path(src).iterdir():
        if f.suffix.upper() == '.LFL' and f.stem.isdigit():
            n = int(f.stem)
            if 0 < n < 98:
                files[n] = f
    rooms = []
    for n in sorted(files):
        d = files[n].read_bytes()
        if d[4:6] == b'RO':
            rooms.append(n)
        else:
            report['files_without_room'].append(n)

    pals = {}
    with ProcessPoolExecutor(max_workers=jobs) as ex:
        for no, st, cd, rep, pal in ex.map(
                convert_room, [(n, str(files[n]), str(out_dir)) for n in rooms]):
            stats.update(st)
            codes.update(cd)
            pals[no] = pal
            if rep['unknown_room_blocks']:
                report['unknown_room_blocks'][no] = rep['unknown_room_blocks']
    # A costume stored in a file without a room (none in Zak) takes the
    # palette of the lowest-numbered room.
    default_pal = pals[min(pals)]

    byfile = collections.defaultdict(list)
    for kind in ('SC', 'SO', 'CO'):
        for i, rm, off in dirs[kind]:
            if rm == 0 and off == 0:
                continue
            byfile[rm].append((off, kind, i))
    for n in sorted(files):
        d = files[n].read_bytes()
        lf = 'DISK01/LE/LF_%03d/' % n
        order = collections.defaultdict(list)
        for off, kind, i in sorted(byfile.get(n, [])):
            entry = {'type': kind, 'id': i, 'room': n, 'offset': off}
            if i == 0 or off + 6 > len(d) or d[off + 4:off + 6] != kind.encode():
                report['stale_index_entries'].append(entry)
                continue
            s = u32(d, off)
            res = d[off:off + s]
            if kind == 'SC':
                out.write(lf + 'SC_%03d.dmp' % i, res)
                stats['global_scripts'] += 1
            elif kind == 'CO':
                fmt = res[7] & 0x7F
                if fmt != 0x58:
                    raise SystemExit('costume %d: format %#x (expected 0x58)' % (i, fmt))
                pal = pals.get(n, default_pal)
                orig = list(res[8:24])
                ega = bytes(nearest_ega(pal[3 * v:3 * v + 3]) for v in orig)
                v4co, npic = costume_defs_to_v4(res[:8] + ega + res[24:])
                co = bytearray(v4co)
                stats['costume_pictures'] += npic
                report['costume_codes_normalised'][i] = normalise_costume_codes(co)
                out.write(lf + 'CO_%03d.dmp' % i, bytes(co))
                report['costume_palettes'][i] = orig
                stats['costumes'] += 1
            else:
                out.write(lf + 'SO_%03d/TOWNS.dmp' % i, res)
                stats['sounds'] += 1
            order[kind].append(i)
        x = '<order>\n'
        for t in ('SC', 'SO', 'CO'):
            if order[t]:
                x += ('  <order-list block-type="%s">\n' % t
                      + ''.join('    <order-entry>%d</order-entry>\n' % i
                                for i in order[t]) + '  </order-list>\n')
        if n in rooms or order:
            out.write(lf + 'order.xml', x + '</order>\n')

    v3._write_dobj(out, objs)
    names = v3._room_names(gp, rooms)
    out.write('roomnames.xml', '<room_names>\n' + ''.join(
        '  <room>\n    <id>%d</id>\n    <name>%s</name>\n  </room>\n'
        % (n, v3.escape(names[n])) for n in rooms) + '</room_names>\n')
    for cs in range(MAX_CHARSETS):
        f = find_file(src, '%02d.LFL' % (99 - cs))
        if f is None:
            break
        out.write('charsets/CH_%03d.dmp' % cs, v3.blk('CH', f.read_bytes()[2:]))
        stats['charsets'] += 1

    report['counts'] = dict(sorted(stats.items()))
    report['strip_codes'] = {str(k): v for k, v in sorted(codes.items())}
    report['input_id'] = input_id
    report['input_md5'] = md5
    out.write('unpack_report.json', json.dumps(report, indent=1) + '\n')
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--game', default=None)
    ap.add_argument('--src', default=None,
                    help='dir with 00.LFL..NN.LFL (default: source_local in '
                         'data/<game>/local.json)')
    ap.add_argument('--input-id', default=None,
                    help='name an unknown release as a new variant')
    ap.add_argument('-j', '--jobs', type=int, default=None)
    a = ap.parse_args()
    gp = GamePaths(a.game)
    m = gp.manifest()
    if m.get('scummvm_class') != 'ScummEngine_v3':
        raise SystemExit('unpack_v3towns: %s is not a ScummEngine_v3 (Towns) game'
                         % gp.game)
    src = os.path.expanduser(a.src or gp.source_local())
    if not src or find_file(src, '00.LFL') is None:
        raise SystemExit('unpack_v3towns: no 00.LFL in %r (pass --src)' % src)
    rep = unpack(src, gp, a.input_id, a.jobs)
    print('unpack_v3towns: %s -> %s (input %s)' % (src, gp.unpacked, rep['input_id']))
    for k, v in rep['counts'].items():
        print('  %-24s %d' % (k, v))
    print('  strip codes: %s' % rep['strip_codes'])
    print('  stale index entries: %d, files without a room: %s, unknown room '
          'blocks: %s' % (len(rep['stale_index_entries']),
                          rep['files_without_room'], rep['unknown_room_blocks']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
