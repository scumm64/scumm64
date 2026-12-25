#!/usr/bin/env python3
"""Unpack a SCUMM v4 game (MI1 EGA) into SCUMM64's unpacked/ tree.

docs/archive/plan_vanilla_and_recipes.md M1 item 1.  Replaces the Python-2
ScummPacker step (tools/unpack/scummpacker, `-g MI1EGA -u`), whose output the whole
MI1 toolchain reads, and also writes the images ScummPacker never produced
(BM.ppm, OI.ppm, zplane.pbm/.png; until now made by an unrecorded tool).

Input: the original files of the user's copy, in one directory (any case):
  000.LFL                 index (plain): RN room names (XOR 0xFF), 0R room
                          disks, 0S/0N/0C script/sound/costume directories,
                          0O object directory
  DISK01..04.LEC          resources, XOR 0x69: LE > FO + LF (u16 room) >
                          RO + SC/SO/CO
  901-904.LFL             charsets: copied verbatim to unpacked/charsets/

Output (ScummPacker's layout, byte-identical for every .dmp and .xml it
wrote; checked by --check):
  dobj.xml, roomnames.xml, charsets/9NN.LFL
  DISKnn/LE/order.xml
  DISKnn/LE/LF_NNN/order.xml, SC_NNN.dmp, CO_NNN.dmp, SO_NNN/{WA,AD}.dmp
  DISKnn/LE/LF_NNN/RO/HD.xml, BM.dmp, BX.dmp, SA.dmp, ... (any other block),
     objects/order.xml, NL.dmp, SL.dmp, objects/NNNN_name/{OBHD.xml,OC.dmp,OI.dmp}
     scripts/{EN,EX,LS_NNN}.dmp
plus the images:
  RO/BM.ppm, RO/zplane.pbm + zplane.png (zplane2.* for a second plane),
  objects/NNNN_name/OI.ppm (state-1 image; none for a zero-size image)

Every .dmp is the block exactly as stored (decrypted, header included).
Output is deterministic: two runs give byte-identical trees.

  python3 tools/unpack/unpack_v4.py --game mi1-ega --src DIR [--out DIR] [--check REF]
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import hashlib
import json
import os
import shutil
import struct
import sys
from pathlib import Path

TOOLS = TOOLS
sys.path.insert(0, str(TOOLS))

LEC_XOR = 0x69
RN_XOR = 0xFF

# A sound may contain sounds.  MI1's SO_110 (room 10) declares a size that
# ends INSIDE its last nested sound; ScummPacker's container loop reads whole
# children while the position is before the declared end and the parent
# resumes where the last child ended, so the container really ends there.
# (ScummPacker's own +256 size patch for this block is keyed to an offset
# that never matches, Block_SO_V4.py dodgy_offsets; it never fired.)

# Characters ScummPacker keeps (scummpacker_util.py).
_FILE_CHARS = frozenset("-_.() abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_TEXT_CHARS = frozenset("!?@#$%&*+\"';:,-_.() abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")


def u16(d, o):
    return struct.unpack_from('<H', d, o)[0]


def u32(d, o):
    return struct.unpack_from('<I', d, o)[0]


def s16(d, o):
    return struct.unpack_from('<h', d, o)[0]


def file_name_chars(s):
    return ''.join(c for c in s if c in _FILE_CHARS)


def text_chars(s):
    """scummpacker_util.escape_invalid_chars, then the XML escaping
    ElementTree applies on write."""
    out = []
    for c in s:
        if c in _TEXT_CHARS:
            out.append(c)
        else:
            out.append('\\x' + hex(ord(c))[2:].lstrip('0').zfill(2))
    return ''.join(out).replace('&', '&amp;')


def xml_doc(root, children):
    """ElementTree output after scummpacker_util.indent_elementtree: two-space
    indent, no declaration, no trailing newline."""
    return f"<{root}>" + "".join(children) + f"\n</{root}>\n"


def node(name, value, level):
    value = str(value)
    if value == "":
        return "\n" + "  " * level + f"<{name} />"   # ElementTree's empty element
    return "\n" + "  " * level + f"<{name}>{value}</{name}>"


def order_xml(groups):
    """groups: [(block_type, [index, ...]), ...] in output order."""
    parts = []
    for btype, idxs in groups:
        if not idxs:
            parts.append(f'\n  <order-list block-type="{btype}" />')
            continue
        parts.append(f'\n  <order-list block-type="{btype}">')
        parts += [node("order-entry", i, 2) for i in idxs]
        parts.append("\n  </order-list>")
    return xml_doc("order", parts)


# -------------------------------------------------------------------- index --
def find_file(src, name):
    for p in src.iterdir():
        if p.name.lower() == name.lower():
            return p
    raise FileNotFoundError(f"{name} not found in {src}")


def load_index(src):
    d = find_file(src, '000.LFL').read_bytes()
    blocks, p = {}, 0
    while p < len(d):
        size, tag = u32(d, p), d[p + 4:p + 6].decode('latin-1')
        blocks[tag] = d[p + 6:p + size]
        p += size
    idx = {'room_names': [], 'dirs': {}, 'objects': []}
    rn = blocks['RN']
    p = 0
    while p < len(rn) and rn[p] != 0:
        room = rn[p]
        name = bytes(b ^ RN_XOR for b in rn[p + 1:p + 10]).split(b'\0')[0].decode('latin-1')
        idx['room_names'].append((room, name))
        p += 10
    for tag, kind in (('0S', 'SC'), ('0N', 'SO'), ('0C', 'CO')):
        b = blocks[tag]
        n = u16(b, 0)
        m = {}
        for i in range(n):
            room, off = b[2 + 5 * i], u32(b, 3 + 5 * i)
            if room or off:
                m.setdefault((room, off), i)
        idx['dirs'][kind] = m
    o = blocks['0O']
    for i in range(u16(o, 0)):
        q = 2 + 4 * i
        cls = o[q] | (o[q + 1] << 8) | (o[q + 2] << 16)
        os_ = o[q + 3]
        idx['objects'].append((i, os_ >> 4, os_ & 0x0F, cls))
    idx['_raw'] = blocks
    return idx


def write_index_xml(out, idx):
    ent = []
    # ScummPacker numbers the entries from 1 for directory entry 0, so every
    # <id> is the object number + 1.  Reproduced on purpose: the SCUMM64 readers
    # of dobj.xml correct for it (the "DOBJ off-by-one").
    for i, owner, state, cls in idx['objects']:
        ent.append("\n  <object-entry>" + node("id", i + 1, 2) + node("owner", owner, 2)
                   + node("state", state, 2) + node("class-data", hex(cls), 2)
                   + "\n  </object-entry>")
    (out / 'dobj.xml').write_text(xml_doc("object-directory", ent), encoding='latin-1')
    rooms = ["\n  <room>" + node("id", r, 2) + node("name", text_chars(n), 2) + "\n  </room>"
             for r, n in idx['room_names']]
    (out / 'roomnames.xml').write_text(xml_doc("room_names", rooms), encoding='latin-1')


# --------------------------------------------------------------------- rooms --
def iter_blocks(d, p, end):
    while p < end:
        size = u32(d, p)
        tag = d[p + 4:p + 6].decode('latin-1')
        if size < 6:
            raise ValueError(f"bad block {tag!r} size {size} at {p:#x}")
        yield p, size, tag
        p += size


class Unpacker:
    def __init__(self, idx, out, images=True):
        self.idx, self.out, self.images = idx, out, images
        self.unknown = {}
        self.stats = {'rooms': 0, 'objects': 0, 'scripts': 0, 'images': 0, 'unknown': []}

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            path.write_text(data, encoding='latin-1')
        else:
            path.write_bytes(data)

    def index_of(self, kind, room, off):
        i = self.idx['dirs'][kind].get((room, off))
        if i is None:
            n = self.unknown.get(kind, 0)
            self.unknown[kind] = n + 1
            self.stats['unknown'].append(f"{kind} room {room} +{off}")
            return None, n
        return i, None

    def disk(self, n, data):
        le = self.out / f"DISK{n:02d}" / "LE"
        lf_order = []
        for p, size, tag in iter_blocks(data, 0, len(data)):
            if tag != 'LE':
                raise ValueError(f"DISK{n:02d}: top block {tag!r}, expected LE")
            for q, qs, qt in iter_blocks(data, p + 6, p + size):
                if qt == 'FO':
                    continue        # regenerated on repack; ScummPacker does not dump it
                if qt != 'LF':
                    raise ValueError(f"unexpected {qt!r} in LE at {q:#x}")
                room = u16(data, q + 6)
                lf_order.append(room)
                self.lf(le / f"LF_{room:03d}", room, data, q, qs)
        self.write(le / "order.xml", order_xml([("LF", lf_order)]))

    def lf(self, path, room, d, p, size):
        groups = []
        ro_start = None
        q, end = p + 8, p + size
        while q < end:
            qs, qt = u32(d, q), d[q + 4:q + 6].decode('latin-1')
            if qs < 6:
                raise ValueError(f"bad block {qt!r} size {qs} at {q:#x}")
            nxt = q + qs
            if qt == 'RO':
                if ro_start is None:    # ScummPacker keeps the first room of an LF only
                    ro_start = q
                    self.room(path / "RO", room, d, q, qs)
                q = nxt
                continue
            if qt not in ('SC', 'CO', 'SO'):
                self.write(path / f"{qt}.dmp", d[q:nxt])
                q = nxt
                continue
            i, unk = self.index_of(qt, room, q - ro_start)
            name = f"{qt}_{i:03d}" if i is not None else f"{qt}_unk_{unk:03d}"
            if qt == 'SO':
                nxt = self.sound(path / name, d, q, qs, room, ro_start)
            else:
                self.write(path / f"{name}.dmp", d[q:nxt])
            q = nxt
            if i is not None:
                if groups and groups[-1][0] == qt:
                    groups[-1][1].append(i)
                else:
                    groups.append((qt, [i]))
        self.write_order(path, groups)

    def write_order(self, path, groups):
        """ScummPacker writes order.xml only for a container that has indexed
        children (rooms and plain sounds get none)."""
        if any(idxs for _, idxs in groups):
            self.write(path / "order.xml", order_xml(groups))

    def sound(self, path, d, p, size, room, ro_start):
        """SO: WA + AD, and in one MI1 sound nested SOs (indexed like any).
        Returns where the sound really ends (see the note at the top)."""
        nested = []
        q, end = p + 6, p + size
        while q < end:
            qs, qt = u32(d, q), d[q + 4:q + 6].decode('latin-1')
            if qs < 6:
                raise ValueError(f"bad block {qt!r} size {qs} at {q:#x}")
            if qt == 'SO':
                i, unk = self.index_of('SO', room, q - ro_start)
                q = self.sound(path / (f"SO_{i:03d}" if i is not None else f"SO_unk_{unk:03d}"),
                               d, q, qs, room, ro_start)
                if i is not None:
                    nested.append(i)
            else:
                self.write(path / f"{qt}.dmp", d[q:q + qs])
                q += qs
        self.write_order(path, [("SO", nested)])
        return q

    def room(self, path, room, d, p, size):
        self.stats['rooms'] += 1
        objs_oi, objs_oc, oc_order, oi_order = {}, {}, [], []
        hd = None
        for q, qs, qt in iter_blocks(d, p + 6, p + size):
            blk = d[q:q + qs]
            if qt == 'HD':
                hd = (u16(blk, 6), u16(blk, 8), u16(blk, 10))
                self.write(path / "HD.xml", xml_doc("room", [
                    node("width", hd[0], 1), node("height", hd[1], 1),
                    node("num_objects", hd[2], 1)]))
            elif qt == 'OI':
                oid = u16(blk, 6)
                objs_oi[oid] = blk
                oi_order.append(oid)
            elif qt == 'OC':
                oid = u16(blk, 6)
                objs_oc[oid] = blk
                oc_order.append(oid)
            elif qt in ('NL', 'SL'):
                self.write(path / "objects" / f"{qt}.dmp", blk)
            elif qt in ('EN', 'EX'):
                self.write(path / "scripts" / f"{qt}.dmp", blk)
                self.stats['scripts'] += 1
            elif qt == 'LS':
                self.write(path / "scripts" / f"LS_{blk[6]:03d}.dmp", blk)
                self.stats['scripts'] += 1
            elif qt == 'LC':
                continue        # number of local scripts: regenerated on repack
            else:
                self.write(path / f"{qt}.dmp", blk)
        if self.images:
            self.room_images(path, d[p:p + size], hd)   # objects read its pixels
        for oid in oc_order:
            self.obj(path / "objects", oid, objs_oc[oid], objs_oi.get(oid), d, hd)
        # The object container always writes its order.xml, empty lists too.
        self.write(path / "objects" / "order.xml",
                   order_xml([("OC", oc_order), ("OI", oi_order)]))

    def obj(self, path, oid, oc, oi, d, hd):
        self.stats['objects'] += 1
        name_off = oc[18]
        name = oc[name_off:oc.index(b'\0', name_off)].decode('latin-1')
        odir = path / (f"{oid:04d}_" + file_name_chars(name).rstrip())
        x, y_ps, w = oc[9], oc[10], oc[11]
        parent, walk_x, walk_y, h_ad = oc[12], s16(oc, 13), s16(oc, 15), oc[17]
        self.write(odir / "OBHD.xml", xml_doc("object", [
            node("name", text_chars(name), 1), node("id", oid, 1),
            "\n  <code>",
            node("x", x, 2), node("y", y_ps & 0x7F, 2), node("width", w, 2),
            node("height", h_ad & 0xF8, 2), node("unknown", hex(oc[8]), 2),
            node("parent_state", hex(y_ps & 0x80), 2), node("parent", hex(parent), 2),
            node("walk_x", walk_x, 2), node("walk_y", walk_y, 2),
            node("actor_dir", h_ad & 0x07, 2),
            "\n  </code>"]))
        self.write(odir / "OC.dmp", oc)
        if oi is not None:
            self.write(odir / "OI.dmp", oi)
            if self.images:
                self.object_image(odir, oi, x * 8, (y_ps & 0x7F) * 8, w * 8, h_ad & 0xF8)

    # ---------------------------------------------------------------- images
    def room_images(self, path, ro, hd):
        import unpack_v3 as v3
        width, height = hd[0], hd[1]
        self.room_pix = None
        for q, qs, qt in iter_blocks(ro, 6, len(ro)):
            if qt != 'BM':
                continue
            bm = ro[q + 6:q + qs]
            pix = v3.decode_smap(bm, width, height)
            v3.save_ppm(pix, path / "BM.ppm")
            self.room_pix = pix
            self.stats['images'] += 1
            self.zplanes(path, bm, width, height)
            break

    def zplanes(self, path, bm, width, height):
        import unpack_v3 as v3
        smap_len = u16(bm, 0)
        p, n = smap_len, 0
        nstrips = width // 8
        while p + 2 <= len(bm):
            zlen = u16(bm, p)
            if zlen == 0:
                break
            z = bm[p:p + zlen]
            rows = [[0] * nstrips for _ in range(height)]
            for s in range(nstrips):
                off = u16(z, 2 + 2 * s)
                if off:
                    col = v3.decompress_mask(z, off, height)
                    for yy in range(height):
                        rows[yy][s] = col[yy]
            n += 1
            v3.save_zplane(rows, path / ("zplane" if n == 1 else f"zplane{n}"))
            p += zlen

    def object_image(self, odir, oi, x, y, w, h):
        """State-1 image as ScummVM draws it: strips left to right into the
        screen, so a copy-left run at a strip's x == 0 reads the column to
        its left -- the previous strip of the object, or for the first strip
        the room background just left of the object."""
        import unpack_v3 as v3
        img = oi[8:]
        if w == 0 or h == 0 or len(img) < 4:
            return
        left = None
        room = self.room_pix
        if room is not None and x > 0:
            left = [room[y + r][x - 1] if y + r < len(room) else 0 for r in range(h)]
        pix = [[0] * w for _ in range(h)]
        for s in range(w // 8):
            col = v3.draw_strip_ega(img, u16(img, 2 + 2 * s), h, left)
            left = col[7]
            for xx in range(8):
                for yy in range(h):
                    pix[yy][s * 8 + xx] = col[xx][yy]
        v3.save_ppm(pix, odir / "OI.ppm")
        self.stats['images'] += 1


def tracked_in_git(path):
    """True if git tracks any file under path (the committed MI1 tree, until
    plan M5 stops committing it)."""
    import subprocess
    r = subprocess.run(["git", "-C", str(TOOLS.parent), "ls-files", "--", str(path.resolve())],
                       capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def identify(src, inputs, input_id=None):
    """The input id of the release in src: the game.json extract.inputs entry
    whose recorded file md5s all match (docs/archive/plan_vanilla_and_recipes.md
    §3.5).  An unknown release is an error unless input_id names it as a new
    variant; input_id must agree with the fingerprint when one matches."""
    md5 = {f.name.upper(): hashlib.md5(f.read_bytes()).hexdigest()
           for f in sorted(src.iterdir()) if f.suffix.upper() in ('.LFL', '.LEC')}
    found = None
    for iid, facts in (inputs or {}).items():
        keys = [k for k in facts if k.upper().endswith(('.LFL', '.LEC'))]
        if keys and all(md5.get(k.upper()) == facts[k] for k in keys):
            found = iid
            break
    if input_id and found and input_id != found:
        raise SystemExit(f"--input-id {input_id}: {src} is the known input {found}")
    if not found and not input_id and inputs:
        # The index file the known releases are fingerprinted by (000.LFL for
        # MI1, 00.LFL for the v3 games).
        idx = next((k.upper() for facts in inputs.values() for k in facts
                    if k.upper().endswith(('.LFL', '.LEC'))), '000.LFL')
        raise SystemExit(
            f"{src} is not a release this port profile knows (game.json "
            f"extract.inputs: {', '.join(inputs)}; {idx} md5 "
            f"{md5.get(idx)}).  Pass --input-id NEW to unpack it as a new "
            f"variant: every recipe entry then reports whether it applies.")
    return found or input_id, md5


def unpack(src, out, images=True, force=False, inputs=None, input_id=None):
    input_id, fp = identify(src, inputs, input_id)
    idx = load_index(src)
    if out.exists():
        if tracked_in_git(out) and not force:
            raise SystemExit(
                f"{out} holds files tracked by git (the committed extraction). "
                f"Unpack elsewhere with --out DIR, or pass --force to replace it.")
        shutil.rmtree(out)
    out.mkdir(parents=True)
    write_index_xml(out, idx)
    u = Unpacker(idx, out, images)
    n = 1
    while True:
        try:
            f = find_file(src, f"DISK{n:02d}.LEC")
        except FileNotFoundError:
            break
        u.disk(n, bytes(b ^ LEC_XOR for b in f.read_bytes()))
        n += 1
    if n == 1:
        raise SystemExit(f"no DISK01.LEC in {src}")
    # The charsets (901-904.LFL, plain) verbatim: ScummPacker skipped them,
    # but a vanilla build drafts its UI font from one (gen_ui_font.py draft;
    # docs/archive/plan_vanilla_and_recipes.md M1 item 6).
    for f in sorted(src.iterdir()):
        if f.suffix.upper() == '.LFL' and f.stem.isdigit() and int(f.stem) >= 900:
            (out / "charsets").mkdir(exist_ok=True)
            shutil.copyfile(f, out / "charsets" / f"{int(f.stem)}.LFL")
    report = dict(u.stats, disks=n - 1, input_id=input_id, input_md5=fp)
    (out / "unpack_report.json").write_text(json.dumps(report, indent=1) + "\n")
    return report


def check(out, ref):
    """Compare every .dmp/.xml (and order.xml) of REF with OUT.  Images are
    compared by pixels."""
    from PIL import Image
    bad, n, img_n, img_bad = [], 0, 0, []
    for r in sorted(ref.rglob('*')):
        if not r.is_file():
            continue
        rel = r.relative_to(ref)
        o = out / rel
        suf = r.suffix.lower()
        if suf in ('.dmp', '.xml'):
            n += 1
            if not o.exists():
                bad.append(f"missing {rel}")
            elif o.read_bytes() != r.read_bytes():
                bad.append(f"differs {rel}")
        elif r.name in ('BM.ppm', 'OI.ppm', 'zplane.pbm', 'zplane2.pbm'):
            img_n += 1
            if not o.exists():
                img_bad.append(f"missing {rel}")
            elif Image.open(o).convert('RGB').tobytes() != Image.open(r).convert('RGB').tobytes():
                img_bad.append(f"differs {rel}")
    extra = [str(p.relative_to(out)) for p in out.rglob('*')
             if p.is_file() and p.suffix.lower() in ('.dmp', '.xml')
             and not (ref / p.relative_to(out)).exists()]
    print(f"check: {n} .dmp/.xml in reference, {len(bad)} bad, {len(extra)} extra; "
          f"{img_n} images, {len(img_bad)} bad")
    for b in (bad + [f"extra {e}" for e in extra] + img_bad)[:40]:
        print("  " + b)
    return not (bad or extra or img_bad)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--game", default=os.environ.get("SCUMM64_GAME", os.environ.get("MI64_GAME", "mi1-ega")))
    ap.add_argument("--src", help="dir with 000.LFL + DISKnn.LEC (default: source_local in data/<game>/local.json)")
    ap.add_argument("--out", help="default: data/<game>/unpacked")
    ap.add_argument("--no-images", action="store_true")
    ap.add_argument("--force", action="store_true",
                    help="replace an output dir that holds git-tracked files")
    ap.add_argument("--check", metavar="REF", help="compare the output with a reference tree")
    ap.add_argument("--input-id", help="accept a release game.json does not list, under this id")
    args = ap.parse_args()
    from game_paths import GamePaths
    gp = GamePaths(args.game)
    src = args.src
    if not src:
        src = gp.source_local()
        if not src:
            ap.error("--src is required (or set source_local in %s)" % (gp.base / "local.json"))
    src = Path(os.path.expanduser(src))
    out = Path(args.out) if args.out else gp.base / "unpacked"
    rep = unpack(src, out, images=not args.no_images, force=args.force,
                 inputs=gp.inputs(), input_id=args.input_id)
    print(f"unpack_v4: input {rep['input_id']}, {rep['disks']} disks, {rep['rooms']} rooms, {rep['objects']} objects, "
          f"{rep['scripts']} room scripts, {rep['images']} images, "
          f"{len(rep['unknown'])} unindexed blocks -> {out}")
    if args.check and not check(out, Path(args.check)):
        sys.exit(1)


if __name__ == "__main__":
    main()
