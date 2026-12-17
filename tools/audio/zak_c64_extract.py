#!/usr/bin/env python3
"""Extract Zak McKracken C64 (SCUMM v1) resources from the user's disk images.

Reference material for the FM-Towns port's sound work (the C64 version's
SID sounds and music, played through tools/audio/player_sid.py): nothing here
feeds a cart build directly.

A port of ScummVM's C64 disk reader (engines/scumm/file.cpp ScummDiskImage,
Zak tables) plus the v1 room layout (room.cpp ScummEngine_v3old::
setupRoomSubBlocks, object.cpp findObjectInRoom, script.cpp
getVerbEntrypoint, all at version <= 2):

  zak1.d64  index at sector 0 (signature 0x0A31): object flags, then per
            room disk ('1'/'2'), sector, track; then room+offset tables for
            costumes, scripts and sounds.  Rooms are raw sectors, each the
            concatenation of ZAK_RES_PER_FILE[room] resources (u16 size
            incl. itself; 0xFFFF = padding).
  zak2.d64  signature 0x0132.
  zak0.d64  (boot disk: loader + engine) is not read.

The bytes on disk are plain (ScummVM XORs them with 0xFF and its reader
XORs them back).  v1 has no local scripts: all 155 scripts are global,
stored in the room files.  A room carries an entry and an exit script
(offsets at 0x1A / 0x18) and per object an OBCD whose verb table (pairs
verb, offset; 0-terminated) starts at +15 and whose name offset is +14.

Output (default data/zak-towns/unpacked/c64/, git-ignored like all of
unpacked/):
  lfl/NN.LFL                    plain room files
  scripts/gNNN.bin              global script resources (4-byte header)
  scripts/rNN_entry.bin, rNN_exit.bin, rNN_oOOOO_vVV.bin
                                room/object code with a 4-byte dummy header,
                                cut at the next entry point, so every .bin
                                disassembles with `descumm -1 FILE`
  sounds/sNNN.bin               sound resources as the player reads them
                                (u16 size, 2 bytes, then data from +4)
  dis/*.txt                     descumm -1 output (when descumm is on PATH)
  index.json                    script/sound -> room, room objects + verbs

  python3 tools/audio/zak_c64_extract.py [--src DIR] [--out DIR]

--src defaults to the "c64_source_local" key of data/zak-towns/local.json
(the directory holding zak1.d64 and zak2.d64).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import argparse
import json
import os
import shutil
import struct
import subprocess
import sys

HERE = str(TOOLS)
sys.path.insert(0, HERE)
from game_paths import GamePaths  # noqa: E402

ZAK_RES_PER_FILE = [
    0, 29, 12, 14, 13, 4, 4, 10, 7, 4,
    14, 19, 5, 4, 7, 6, 11, 9, 4, 4,
    1, 3, 3, 5, 1, 9, 4, 10, 13, 6,
    7, 10, 2, 6, 1, 11, 2, 5, 7, 1,
    7, 1, 4, 2, 8, 6, 6, 6, 4, 13,
    3, 1, 2, 1, 2, 1, 10, 1, 1]
C64_SECTOR_OFFSET = [0, 0, 21, 42, 63, 84, 105, 126, 147, 168, 189, 210, 231,
                     252, 273, 294, 315, 336, 357, 376, 395, 414, 433, 452,
                     471, 490, 508, 526, 544, 562, 580, 598, 615, 632, 649, 666]
N_GOBJ, N_ROOMS, N_COST, N_SCR, N_SND = 775, 59, 38, 155, 127
HDR = b'HDR!'   # dummy 4-byte header: descumm -1 skips 4 bytes


def read_index(a):
    if struct.unpack_from('<H', a, 0)[0] != 0x0A31:
        sys.exit('zak1.d64: index signature 0x0A31 not found')
    p = 2 + N_GOBJ
    rdisk = [{0x31: 1, 0x32: 2}.get(x, x) for x in a[p:p + N_ROOMS]]
    p += N_ROOMS
    rsec = list(a[p:p + 2 * N_ROOMS:2])
    rtrk = list(a[p + 1:p + 2 * N_ROOMS:2])
    p += 2 * N_ROOMS

    def reslist(n):
        nonlocal p
        rooms = list(a[p:p + n])
        offs = list(struct.unpack_from('<%dH' % n, a, p + n))
        p += 3 * n
        return list(zip(rooms, offs))
    return dict(rdisk=rdisk, rsec=rsec, rtrk=rtrk, costumes=reslist(N_COST),
                scripts=reslist(N_SCR), sounds=reslist(N_SND))


def read_rooms(disks, idx):
    lfl = {}
    for r in range(1, N_ROOMS):
        d = idx['rdisk'][r]
        if d not in disks:
            continue
        img = disks[d]
        q = (C64_SECTOR_OFFSET[idx['rtrk'][r]] + idx['rsec'][r]) * 256
        buf = bytearray()
        for _ in range(ZAK_RES_PER_FILE[r]):
            while True:
                ln = struct.unpack_from('<H', img, q)[0]
                q += 2
                if ln != 0xFFFF:
                    break
            buf += struct.pack('<H', ln) + img[q:q + ln - 2]
            q += ln - 2
        lfl[r] = bytes(buf)
    return lfl


def resource(lfl, room, off):
    if off == 0xFFFF or room not in lfl or off + 2 > len(lfl[room]):
        return None
    b = lfl[room]
    return b[off:off + struct.unpack_from('<H', b, off)[0]]


def room_scripts(r, room):
    """-> {name: code bytes with dummy header}, objects info."""
    out, objs = {}, {}
    rlen = len(room)
    nobj = room[20]
    excd, encd = struct.unpack_from('<HH', room, 0x18)
    if excd:
        out['r%02d_exit' % r] = HDR + room[excd:encd if encd > excd else rlen]
    if encd:
        out['r%02d_entry' % r] = HDR + room[encd:rlen]
    for k in range(nobj):
        ob = struct.unpack_from('<H', room, 28 + 2 * nobj + 2 * k)[0]
        o = room[ob:ob + struct.unpack_from('<H', room, ob)[0]]
        obj = struct.unpack_from('<H', o, 4)[0]
        name_off = o[14]
        name = bytes(o[name_off:o.index(0, name_off)]).decode('latin-1')
        verbs, vp = [], 15
        while o[vp]:
            verbs.append((o[vp], o[vp + 1]))
            vp += 2
        bounds = sorted({off for _, off in verbs} | {name_off, len(o)})
        for v, off in verbs:
            end = min([x for x in bounds if x > off] or [len(o)])
            out['r%02d_o%04d_v%02x' % (r, obj, v)] = HDR + o[off:end]
        objs[obj] = {'name': name.rstrip('@'), 'verbs': [v for v, _ in verbs]}
    return out, objs


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--src', help='directory with zak1.d64 and zak2.d64')
    ap.add_argument('--out', help='output dir (default unpacked/c64)')
    ap.add_argument('--no-descumm', action='store_true')
    args = ap.parse_args()
    gp = GamePaths('zak-towns')
    src = args.src
    if not src:
        lj = gp.base / 'local.json'
        if lj.exists():
            src = os.path.expanduser(json.loads(lj.read_text()).get('c64_source_local', ''))
    if not src:
        sys.exit('no --src and no "c64_source_local" in data/zak-towns/local.json')
    out = args.out or str(gp.unpacked / 'c64')

    def disk(n):
        for name in ('zak%d.d64' % n, 'ZAK%d.D64' % n):
            p = os.path.join(src, name)
            if os.path.exists(p):
                return open(p, 'rb').read()
        sys.exit('zak%d.d64 not found in %s' % (n, src))
    disks = {1: disk(1), 2: disk(2)}
    if struct.unpack_from('<H', disks[2], 0)[0] != 0x0132:
        sys.exit('zak2.d64: signature 0x0132 not found')
    idx = read_index(disks[1])
    lfl = read_rooms(disks, idx)

    for d in ('lfl', 'scripts', 'sounds', 'dis'):
        shutil.rmtree(os.path.join(out, d), ignore_errors=True)
        os.makedirs(os.path.join(out, d))
    for r, b in lfl.items():
        open(os.path.join(out, 'lfl', '%02d.LFL' % r), 'wb').write(b)

    index = {'scripts': {}, 'sounds': {}, 'rooms': {}, 'bad': []}
    files = {}
    for i, (r, o) in enumerate(idx['scripts']):
        blob = resource(lfl, r, o)
        if blob is None:
            if o != 0xFFFF and r:
                index['bad'].append(['script', i, r, o])
            continue
        files['g%03d' % i] = blob
        index['scripts'][i] = {'room': r, 'len': len(blob)}
    for i, (r, o) in enumerate(idx['sounds']):
        blob = resource(lfl, r, o)
        if blob is None:
            if o != 0xFFFF and r:
                index['bad'].append(['sound', i, r, o])
            continue
        open(os.path.join(out, 'sounds', 's%03d.bin' % i), 'wb').write(blob)
        index['sounds'][i] = {'room': r, 'len': len(blob), 'music': len(blob) > 4 and blob[4] == 7}
    for r, b in lfl.items():
        room = b[:struct.unpack_from('<H', b, 0)[0]]
        scr, objs = room_scripts(r, room)
        files.update(scr)
        index['rooms'][r] = {'width': room[4] * 8, 'objects': objs}
    for name, data in files.items():
        open(os.path.join(out, 'scripts', name + '.bin'), 'wb').write(data)
    json.dump(index, open(os.path.join(out, 'index.json'), 'w'), indent=1, sort_keys=True)

    fails = []
    if not args.no_descumm and shutil.which('descumm'):
        for name in sorted(files):
            p = subprocess.run(['descumm', '-1', os.path.join(out, 'scripts', name + '.bin')],
                               capture_output=True, text=True, errors='replace')
            open(os.path.join(out, 'dis', name + '.txt'), 'w').write(p.stdout + p.stderr)
            if p.returncode:
                fails.append(name)
    print('zak_c64_extract: %d rooms, %d scripts, %d sounds, %d code blobs -> %s'
          % (len(lfl), len(index['scripts']), len(index['sounds']), len(files), out))
    if index['bad']:
        print('  bad index entries (offset past the room file):', index['bad'])
    if fails:
        print('  descumm failed on:', ' '.join(fails))


if __name__ == '__main__':
    main()
