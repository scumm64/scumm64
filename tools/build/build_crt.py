#!/usr/bin/env python3
"""
Build EasyFlash CRT for SCUMM64 cc65 game.

Memory layout:
  Bank 0 ROML ($8000): Cartridge header (9 bytes) + first ~8KB of game
  Bank 0 ROMH ($E000): Startup code at $FC00, vectors at $FFFA
  Banks 1-3: (unused)
  Bank 4 ROML ($8000): Actor ROM module (runs from ROM, not copied to RAM)
  Bank 5 ROML ($8000): Game code chunk 2 (copied to RAM)
  Bank 6 ROML ($8000): Game code chunk 3 (if needed)

The startup copies game from ROM banks 0,5,6 to RAM at $0801, then jumps to it.
ROM code modules (bank 4) execute directly from ROM when needed.
"""
import struct
import sys
import os
import re
import json
import argparse
import subprocess
import tempfile
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
# src/: the engine build this packer reads its blobs from (the Makefile runs
# it with src/ as the working directory).
SRC_DIR = str(ROOT / 'src')

CHIP_SIZE = 0x2000  # 8KB
# HITAIL (c64_4000.cfg: RODATA+DATA+HICODE, run at $E000) is loaded from the
# cart at boot in TWO pieces:
#   head  bank 0 ROMH offset 0, HITAIL_HEAD bytes — util/boot0.s copies 24
#         pages.  Bank 0 ROMH cannot feed more: the EasyFlash convention keeps
#         the EAPI flash driver at bank 0 ROMH $1800-$1AFF ($B800), and VICE
#         (easyflash.c, on attach) and EasyProg (on flashing) write their own
#         EAPI there whatever the .crt holds.  Until 2026-10-30 this comment
#         said the head ran to $1C00 (ef_startup); 6 KB was the real ceiling.
#   tail  bank 3 ROMH offset HITAIL_TAIL_OFF ($BE00-$BFFF, 512 B): above
#         the ego costume region, OUTSIDE the packer's harvest (the bank-3
#         ROMH free-map entry below stops there) — util/hitail_tail.s copies
#         it from main() in 16K mode.  It sat at the top of bank 4 ROML
#         until the proportional-text renderer (gfx/proptext.s) needed
#         those 512 B.  Lower
#         HITAIL_TAIL_OFF (and raise the cfg cap / move HIRAM) if HITAIL ever
#         needs more than 6.5 KB.
# HITAIL_WINDOW is the TOTAL the link may use (the Makefile passes the cfg's
# __HITAIL_CAP__ via --hitail-window): 6.5 KB ($E000-$F9FF; 6 KB from
# 2026-10-28, 5 KB before).  A VMTRACE/ORPHANTRACE build keeps its ring at
# $F800-$F9FF and links 6 KB, i.e. head only.  Keep HITAIL_HEAD in lockstep
# with boot0.s's page count and hitail_tail.s's HITAIL_HEAD.
HITAIL_WINDOW = 0x1A00
HITAIL_HEAD = 0x1800
HITAIL_TAIL_BANK = 3
HITAIL_TAIL_OFF = 0x1E00   # last 512 B of bank 3 ROMH ($BE00), above the costume region

# --- Mask compression spike ---
# Single-room masks load once at room entry into the $C000 RAM buffer, so they
# can be ZX0-compressed in cart and decoded on the way in with zero per-frame
# cost. Spike: compress ONE room's mask (gated by scumm_id) and flag it so the
# runtime takes the decode branch; every other room stays raw.
# Single-screen rooms whose mask got ZX0-compressed (populated during packing,
# read by _inject_mask_zx0_flag). Only the $1400-weld mask_load_view path —
# excludes WIDE (streamed masks) and FULLSCREEN-layout (mask welded elsewhere).
_mask_zx0_rooms = set()
_ZX02 = os.path.join(str(TOOLS), 'third_party', 'zx02')

def zx02_compress(data):
    """ZX0-compress bytes via tools/third_party/zx02 (matches util/dzx0.s). Returns
    (compressed_bytes, delta) — delta is the in-place safety slack reported by
    zx02 (the max bytes the write pointer may be ahead of the read pointer)."""
    with tempfile.NamedTemporaryFile(delete=False) as fi:
        fi.write(data)
        inp = fi.name
    outp = inp + '.zx2'
    r = subprocess.run([_ZX02, '-f', inp, outp],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        if r.returncode != 0:
            raise RuntimeError(f"zx02 failed: {r.stderr.decode()}")
        m = re.search(r'delta (\d+)', (r.stdout + r.stderr).decode())
        delta = int(m.group(1)) if m else 0
        return open(outp, 'rb').read(), delta
    finally:
        for p in (inp, outp):
            try:
                os.unlink(p)
            except OSError:
                pass

def pad(data, size, fill=0xFF):
    """Pad data to specified size."""
    if len(data) >= size:
        return data[:size]
    return data + bytes([fill] * (size - len(data)))


def ld65_lbl_addr(lbl_path, name):
    """Address of a label from an ld65 -Ln file ("al 00XXXX .name"), or None.
    (The map's export list omits exports nobody imports, which is exactly what
    the post-link patch targets are.)"""
    try:
        with open(lbl_path) as f:
            for line in f:
                p = line.split()
                if len(p) >= 3 and p[0] == 'al' and p[2] == '.' + name:
                    return int(p[1], 16)
    except OSError:
        pass
    return None


def game_limits_inc():
    """NAME -> int for every plain `NAME = value` line of the generated
    game/game_limits.inc (decimal or $hex)."""
    out = {}
    try:
        with open(os.path.join(SRC_DIR,
                               'game', 'game_limits.inc')) as f:
            for line in f:
                m = re.match(r'^\s*([A-Z_][A-Z0-9_]*)\s*=\s*(\$[0-9A-Fa-f]+|\d+)\b', line)
                if m:
                    v = m.group(2)
                    out[m.group(1)] = int(v[1:], 16) if v.startswith('$') else int(v)
    except OSError:
        pass
    return out


def build_objbits_table(lim):
    """Per-room object runs for rom/objbits_rom.s (docs/object_state_bits.md):
    the objects with a bit in the whole-game object-state bitset (identity ids
    [MAX_OBJECTS, OBJBITS_ID_END), pool ids CLASS_POOL_BASE +
    [OBJBITS_POOL_LO, MAX_OBJECTS)) that have an OBJECT IMAGE in a room on
    this cart — drawing is what the entry seed is for; a persisted object
    without an image only matters to getState, and the cross-room reads are
    the persist allowlist's (gfx/conv_persist.s).  Taken from the sidecars
    before packing (a superset of what gets packed), so the space is known
    before the objimg packer harvests bank 4.  Rows: alias redirect rows
    {alias, $FF, parent} first, then {room, nruns, nruns x (start u16,
    count u8)} (object families are mostly consecutive ids), 0 terminator.
    Every byte here is object-image space on a full cart 1."""
    mo, end = lim['MAX_OBJECTS'], lim['OBJBITS_ID_END']
    pb, plo = lim['CLASS_POOL_BASE'], lim['OBJBITS_POOL_LO']
    by_room = {}
    for sid, objs in read_objimg_blobs(ROOM_DEFS).items():
        ids = sorted({oid for oid, _ in objs
                      if mo <= oid < end or pb + plo <= oid < pb + mo})
        if ids:
            by_room[sid] = ids
    data = bytearray()
    for parent, aliases in sorted(load_alias_map().items()):
        if parent not in by_room:
            continue
        for a in sorted(set(aliases)):
            if a not in by_room and 0 < a < 256:
                data += bytes([a, 0xFF, parent])
    n = 0
    for room in sorted(by_room):
        runs = []
        for oid in by_room[room]:
            if runs and runs[-1][0] + runs[-1][1] == oid and runs[-1][1] < 255:
                runs[-1][1] += 1
            else:
                runs.append([oid, 1])
        if len(runs) > 84:
            sys.exit(f"objbits table: room {room} has {len(runs)} runs; "
                     f"rom/objbits_rom.s skips a row with one byte (<= 84)")
        data += bytes([room, len(runs)])
        for start, cnt in runs:
            data += struct.pack('<HB', start, cnt)
        n += len(by_room[room])
    data.append(0)
    return bytes(data), n


def patch_objbits_bank18(bmptext_data):
    """Append the object-state runs at rom/objbits_rom.s _objbits_tab (the end
    of Bank 18's ROML module — that free tail is not harvested by the objimg
    packer, so the table costs no object images) and patch _objbits_io_jmp's
    operand with MAIN's objbits_io (game/objbits.s).  No-op for a game
    without the bitset."""
    lim = game_limits_inc()
    if not lim.get('OBJBITS_BYTES') or not bmptext_data:
        return bmptext_data
    tab = ld65_lbl_addr('bmptext.lbl', '_objbits_tab')
    jmp = ld65_lbl_addr('bmptext.lbl', '_objbits_io_jmp')
    io = ld65_lbl_addr('game.lbl', 'objbits_io')
    if None in (tab, jmp, io):
        sys.exit(f"objbits: missing symbol (_objbits_tab={tab}, "
                 f"_objbits_io_jmp={jmp}, objbits_io={io}) — rebuild")
    table, n = build_objbits_table(lim)
    off = tab - 0x8000
    if off + len(table) > CHIP_SIZE:
        sys.exit(f"objbits table ({len(table)} B at ${tab:04X}) overflows "
                 f"Bank 18 ROML")
    buf = bytearray(bmptext_data)
    assert all(b == 0xFF for b in buf[off:off + len(table)]), \
        "objbits table would overwrite linked Bank 18 bytes"
    assert buf[jmp - 0x8000] == 0x4C, "_objbits_io_jmp is not a JMP"
    buf[off:off + len(table)] = table
    buf[jmp - 0x8000 + 1] = io & 0xFF
    buf[jmp - 0x8000 + 2] = io >> 8
    print(f"Bank 18: object-state runs {len(table)} B ({n} objects) at "
          f"${tab:04X} (ROML free after: {CHIP_SIZE - off - len(table)} B); "
          f"objbits_io -> ${io:04X}")
    return bytes(buf)


def ld65_map_end(map_path):
    """One past the highest byte any non-zeropage segment occupies, from an
    ld65 map's "Segment list" (End is inclusive).  None if the map is absent.
    For ROM modules linked with fill = yes, where the .bin length is the whole
    region, not the code."""
    try:
        with open(map_path) as f:
            text = f.read()
    except OSError:
        return None
    seg = text.split('Segment list:', 1)[-1].split('\n\n\n', 1)[0]
    ends = [int(m.group(2), 16) + 1
            for m in re.finditer(r'^(\w+)\s+[0-9A-F]{6}\s+([0-9A-F]{6})\s+'
                                 r'([0-9A-F]{6})', seg, re.M)
            if m.group(1) != 'ZEROPAGE' and int(m.group(3), 16) > 0]
    return max(ends) if ends else None

MASK_OFFSET = 0x1400


def mask_weld_offset(view_len):
    """Byte offset of a single room's welded mask, relative to its view start.

    The mask is welded a fixed distance after the view so the loader stub can
    find it with one page-hi add (game.c: SINGLE_MASK_BASE_HI).  That distance
    was hardcoded to MASK_OFFSET, which SILENTLY CORRUPTS any room whose
    COMPRESSED view is longer: the mask is written after the view, so it
    overwrites the view's tail, zx0 then reads mask bytes where its terminator
    should be, its dst pointer runs wild and the decompress floods RAM over
    MAIN's code.  That is room 18 (view 5185 B vs a 5120 B weld) crashing with
    a JAM at $4700 the moment you click the crack.

    Keep MASK_OFFSET whenever the view fits, so every room that already packs
    correctly keeps its exact ROM layout; only oversized rooms move their weld
    to the first page after the view.  The chosen offset travels to the engine
    in the room table's mask_bpr byte (see write_room_table_inc).
    """
    if view_len <= MASK_OFFSET:
        return MASK_OFFSET
    return ((view_len + 255) // 256) * 256
BUNDLE_OFFSET = 0x1D00

FULLSCREEN_MASK_OFFSET_MIN = 0x0800  # Default mask offset in ROMH (fullscreen rooms)

def fullscreen_mask_offset(bundle_len):
    # Place mask page-aligned after the bundle, never before the $0800 default.
    # Bundles > $800 would otherwise overwrite message strings that sit at the
    # bundle tail (fixed for room 85 which has a 0x817-byte bundle).
    end = (bundle_len + 0xFF) & ~0xFF
    return max(FULLSCREEN_MASK_OFFSET_MIN, end)

def make_single_room_bank(view_data, mask_data, bundle_data, fullscreen=False):
    """Build ROML+ROMH for a single-screen room.

    Normal: ROML has view at 0, mask at MASK_OFFSET, bundle at BUNDLE_OFFSET.
            ROMH has bundle if too large for ROML.

    Fullscreen: ROML has view at 0 (can use full 8KB, no mask/bundle).
                ROMH has bundle at 0, mask page-aligned after bundle.
    """
    roml = bytearray(b'\xFF' * CHIP_SIZE)
    romh = bytearray(b'\xFF' * CHIP_SIZE)
    if view_data:
        roml[0:len(view_data)] = view_data
    if fullscreen:
        # Fullscreen: view uses full ROML, mask+bundle go to ROMH
        if bundle_data:
            romh[0:len(bundle_data)] = bundle_data
        if mask_data:
            mo = fullscreen_mask_offset(len(bundle_data) if bundle_data else 0)
            if mo + len(mask_data) > CHIP_SIZE:
                raise ValueError(
                    f"Fullscreen bundle+mask overflow ROMH: bundle={len(bundle_data)} "
                    f"mask_off=${mo:04X} mask_len={len(mask_data)}")
            romh[mo:mo+len(mask_data)] = mask_data
    else:
        # Normal layout
        if mask_data:
            roml[MASK_OFFSET:MASK_OFFSET+len(mask_data)] = mask_data
        if bundle_data:
            if len(bundle_data) <= (CHIP_SIZE - BUNDLE_OFFSET):
                roml[BUNDLE_OFFSET:BUNDLE_OFFSET+len(bundle_data)] = bundle_data
            else:
                romh[0:len(bundle_data)] = bundle_data
    return bytes(roml), bytes(romh)

def make_wide_room_banks(wide_data, bundle_data, mask_data):
    """Build banks for a wide room.
    Returns list of (roml, romh) tuples:
    Bank 0: ROML=view cols 0-39, ROMH=bundle
    Bank 1: ROML=remaining view cols
    Bank 2: ROML=mask (if provided)"""
    banks = []
    # Bank 0: first 7201 bytes of wide view + bundle in ROMH
    roml0 = bytearray(b'\xFF' * CHIP_SIZE)
    romh0 = bytearray(b'\xFF' * CHIP_SIZE)
    chunk = min(len(wide_data), 7201)
    roml0[0:chunk] = wide_data[:chunk]
    if bundle_data:
        romh0[0:len(bundle_data)] = bundle_data
    banks.append((bytes(roml0), bytes(romh0)))
    # Bank 1: remaining wide view columns
    roml1 = bytearray(b'\xFF' * CHIP_SIZE)
    offset = 7201
    if len(wide_data) > offset:
        remaining = wide_data[offset:]
        roml1[0:len(remaining)] = remaining
    banks.append((bytes(roml1), pad(bytes(), CHIP_SIZE)))
    # Bank 2: mask
    if mask_data:
        banks.append((pad(mask_data, CHIP_SIZE), pad(bytes(), CHIP_SIZE)))
    return banks

def make_chip(bank, addr, data):
    """Create a CRT CHIP packet."""
    if len(data) != CHIP_SIZE:
        raise ValueError(f"Bank {bank} @ ${addr:04X}: data is {len(data)} bytes, expected {CHIP_SIZE}")
    chip = bytearray(16)
    chip[0:4] = b'CHIP'
    struct.pack_into('>I', chip, 4, 16 + len(data))
    struct.pack_into('>H', chip, 8, 2)        # Flash ROM type
    struct.pack_into('>H', chip, 10, bank)    # Bank number
    struct.pack_into('>H', chip, 12, addr)    # Load address
    struct.pack_into('>H', chip, 14, len(data))  # Data size
    return bytes(chip) + data

def make_crt_header(name):
    """Create CRT file header."""
    header = bytearray(64)
    header[0:16] = b'C64 CARTRIDGE   '
    struct.pack_into('>I', header, 0x10, 64)      # Header length
    struct.pack_into('>H', header, 0x14, 0x0100)  # Version
    struct.pack_into('>H', header, 0x16, 32)      # EasyFlash type
    header[0x18] = 1  # EXROM
    header[0x19] = 0  # GAME
    name_bytes = name.encode('ascii')[:32]
    header[0x20:0x20+len(name_bytes)] = name_bytes
    return bytes(header)

# =============================================================================
# File reading helpers
# =============================================================================

def read_file(path):
    """Read a binary file. Returns bytes, or empty bytes if not found."""
    if os.path.exists(path):
        with open(path, 'rb') as f:
            return f.read()
    return bytes()

def read_file_or_none(path):
    """Read a binary file. Returns bytes, or None if not found."""
    if os.path.exists(path):
        with open(path, 'rb') as f:
            return f.read()
    return None

# Source files whose mtime must not exceed the bundle's — if any is newer, the
# bundle is stale and would silently bake outdated bytecode / walkbox / object
# data into the CRT. The usual way this happens is running
# `tools/build/regenerate_scripts.sh <room>` (which rewrites scripts.json) without a
# subsequent `make`, and then running `python3 build_crt.py` by hand. The
# generic pattern rule in src/Makefile rebuilds bundles automatically; this
# check is the last line of defence for paths that go around make.
BUNDLE_SRC_FILES = ('scripts.json', 'walkboxes.json', 'objects.json', 'room.json')


def check_bundle_freshness(room_defs):
    """Raise SystemExit if any room bundle is older than one of its source JSONs."""
    stale = []
    for rdef in room_defs:
        bundle_path = f"{rdef['base']}.bundle"
        if not os.path.exists(bundle_path):
            continue  # missing bundle will be caught by read_file()/make_chip()
        bundle_mtime = os.path.getmtime(bundle_path)
        room_dir = os.path.dirname(bundle_path)
        newer = []
        for dep in BUNDLE_SRC_FILES:
            dep_path = os.path.join(room_dir, dep)
            if os.path.exists(dep_path) and os.path.getmtime(dep_path) > bundle_mtime:
                newer.append(dep)
        if newer:
            stale.append((room_dir, newer))
    if not stale:
        return
    lines = ["ERROR: room bundles are older than their source files:"]
    for room_dir, deps in stale:
        lines.append(f"  {room_dir}  (newer: {', '.join(deps)})")
    lines.append("")
    lines.append("Run `make rooms` (or just `make`) from src/ to rebuild stale bundles.")
    lines.append("Or rebuild a single room by hand:")
    sample_dir, _ = stale[0]
    sample_base = os.path.basename(sample_dir)
    lines.append(f"  python3 tools/build/build_room.py {sample_dir} -o {sample_dir}/{sample_base}.bundle")
    sys.exit('\n'.join(lines))


# =============================================================================
# Room definitions — single source of truth for all room data
# Bank numbers are auto-assigned by pack_rooms(); 'bank' field is ignored.
# =============================================================================

# --- Game selection & manifest
# The room manifest lives in data/<game-id>/game.json. Game selection:
# SCUMM64_GAME env (Makefile GAME=) or --game; cart via --cart (default: first).
_TOOLS_DIR = str(TOOLS)
from game_paths import GamePaths, load_object_defs, og_index_region, planted_tables_layout  # noqa: E402

GAME = os.environ.get('SCUMM64_GAME', os.environ.get('MI64_GAME', 'mi1-ega'))

_ROOM_OPTIONAL_KEYS = ('mask_bpr', 'fullscreen_layout', 'windowed', 'romh_masked',
                       'fullscreen_ui', 'cameo', 'drop_mask', 'objimg_drop',
                       'scale_compress', 'actor_show', 'view_only',
                       'verb_image_drop')


def objimg_drop_ids(rdef):
    """Object images this cart leaves out of a room: the room entry's own
    `objimg_drop` (images only -- the room's scripts ship whole) plus a
    cameo's `cameo.objimg_drop`.  Items are ids or "first-last" ranges
    (inclusive), so a planted block another cart owns is one line.  For a
    room shared by two carts whose planted frames only the other cart's
    scripts ever play (MI1 cart 1 vs the part-4 rows on cart 3)."""
    out = set(planted_foreign_ids().get(int(rdef['scumm_id']), ()))
    for item in (list(rdef.get('objimg_drop', ()))
                 + list(rdef.get('cameo', {}).get('objimg_drop', ()))):
        if isinstance(item, str) and '-' in item:
            a, b = (int(v) for v in item.split('-', 1))
            if a > b:
                raise ValueError(f"room {rdef['scumm_id']}: objimg_drop "
                                 f"range {item!r} runs backwards")
            out.update(range(a, b + 1))
        else:
            out.add(int(item))
    return out


# Planted-row cart ownership (actor_animations.json, per row `"carts":
# ["cart1", ...]`).  A room on several carts used to ship every planted row
# baked into it on all of them, so planting a shared room for one cart filled
# the other (Loom cart 2 took ~100 KB of cart-1 scenes).  A row
# with `carts` ships only on the carts it names; a row without it ships on
# every cart holding its room, as before.  The curation GUI stamps the cart
# being curated on rows it creates in a shared room.

def _known_cart_ids():
    try:
        return {c['id'] for c in GP.manifest()['carts']}
    except Exception:
        return set()


def planted_row_on_cart(e, cart_id=None):
    """True when actor_animations row `e` ships on this cart (or `cart_id`)."""
    carts = e.get('carts')
    if carts is None:
        return True
    known = _known_cart_ids()
    bad = [c for c in carts if c not in known]
    if bad:
        raise ValueError(
            f"actor_animations room {e.get('room')} actor {e.get('actor')} "
            f"costume {e.get('costume')}: \"carts\" names {bad}, not carts in "
            f"game.json ({sorted(known)})")
    return (cart_id or _CART.get('id')) in carts


def planted_row_objs(e, static_obj=None):
    """Every object id an actor_animations row owns, as the baker numbered
    them (the same resolution build_render_anim_table uses)."""
    import planted_sequences as ps
    if ps.is_v2(e):
        import gen_actor_patches as gap
        co_path = gap.find_costume(f"CO_{int(e['costume']):03d}")
        if co_path is None:
            return set()
        seqs = ps.resolve_sequences(e, gap.load_costume(co_path))
    elif 'chore_map' in e:
        static = (static_obj or {}).get((int(e['room']),
                                         int(e.get('actor', 0)) & 0xFF), 0)
        seqs = ps.sequences_from_chore_map(e, static)
    else:
        return set()
    return set(ps.frame_objs(e, seqs).values())


_PLANTED_FOREIGN = {}           # cart id -> {room: ids}


def planted_foreign_ids():
    """{room: synthetic obj ids} this cart leaves out: the frames of planted
    rows whose `carts` does not name it, less any id a row shipping here also
    owns, and never a row's presence object (a real object of the room)."""
    cid = _CART.get('id')
    if cid in _PLANTED_FOREIGN:
        return _PLANTED_FOREIGN[cid]
    out = _PLANTED_FOREIGN[cid] = {}
    try:
        rows = json.load(open(GP.actor_animations)).get('animations', [])
    except Exception:
        return out
    if not any('carts' in e for e in rows):
        return out
    static_obj = {}
    try:
        acfg = json.load(open(os.path.join(_DATA_ROOT, 'actor_config.json')))
        for room, rd in acfg.get('rooms', {}).items():
            for actor, a in rd.get('actors', {}).items():
                if 'synthetic_obj_id' in a:
                    static_obj[(int(room), int(actor))] = a['synthetic_obj_id']
    except Exception:
        pass
    gone, kept = {}, {}
    for e in rows:
        room = int(e['room'])
        objs = planted_row_objs(e, static_obj)
        pres = int(e.get('presence_obj', 0) or 0)
        objs.discard(pres)
        (kept if planted_row_on_cart(e) else gone).setdefault(
            room, set()).update(objs)
    for room, ids in gone.items():
        ids -= kept.get(room, set())
        if ids:
            out[room] = ids
    return out


def _load_game(game, cart_id=None):
    """game.json -> (room_defs, gscript_first_bank, GamePaths).

    Rebuilds the exact dict shape the old inline ROOM_DEFS had; 'base'
    becomes an absolute path derived from the manifest 'dir'."""
    gp = GamePaths(game)
    manifest = gp.manifest()
    cart = gp.cart(cart_id)
    room_defs = []
    for r in cart['rooms']:
        rd = {'scumm_id': r['scumm_id'], 'bank': r['bank'], 'type': r['type'],
              'name': r['name'], 'base': str(gp.room_base(r['dir']))}
        for k in _ROOM_OPTIONAL_KEYS:
            if k in r:
                rd[k] = r[k]
        if rd.get('windowed'):
            # Entered with the verb panel: the room's windowed view variant
            # (build_room.py <stem>.view.win.zx2) and no fullscreen layout,
            # so every later decision treats it as a plain single room.
            rd.pop('fullscreen_layout', None)
            rd['view_file'] = rd['base'] + '.view.win.zx2'
        room_defs.append(rd)
    return room_defs, manifest['gscript_first_bank'], gp, cart


ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART = _load_game(GAME)
import mask_columns  # noqa: E402  (tools/: column-format wide masks, the only
#                      form the engine reads)


def cameo_trim_bundle(rdef, bundle):
    """Cut a room bundle down to what a cart actually runs there.

    A cart room entry may carry `"cameo": {"keep_local": [...]}`: the room is
    on this cart only as the stage of a cutscene that runs its entry/exit
    scripts and a few local scripts (MI1 cart 1: room 70, the SC_117/118
    "meanwhile" shots).  Its other local scripts, its object verb scripts and
    the messages only they print are dead weight there.

    The kept scripts must sit in a bytecode PREFIX: everything from the first
    dropped script on is cut and replaced by one STOP, and every dropped
    LS-table / object-script entry is repointed at that STOP, so tables keep
    their size and any start of a dropped script (or a branch landing exactly
    on the cut, e.g. a CALL to the first dropped script) ends at once.  A
    branch from the kept prefix past the cut fails the build.  Messages no
    kept instruction prints become empty strings (ids are kept)."""
    spec = rdef.get('cameo')
    if not spec or not bundle:
        return bundle
    sys.path.insert(0, _TOOLS_DIR)
    from scumm2mi64 import util as _u
    import prune_gscripts as _pg
    sj = json.load(open(os.path.join(os.path.dirname(rdef['base']),
                                     'scripts.json')))
    code = bytes(sj['bytecode'])
    b = bytearray(bundle)
    (scripts_off, scripts_size) = struct.unpack_from('<HH', b, 0x1A)
    if b[scripts_off:scripts_off + scripts_size] != code:
        raise ValueError(f"cameo room {rdef['scumm_id']}: bundle bytecode "
                         "differs from scripts.json (stale bundle?)")
    sys.path.insert(0, _TOOLS_DIR)
    from build_room import build_inline_messages
    msgs = sj.get('messages', [])
    if len(b) != scripts_off + scripts_size + len(build_inline_messages(msgs)):
        raise ValueError(f"cameo room {rdef['scumm_id']}: bundle does not end "
                         "in its inline message table")
    (verb_script,) = struct.unpack_from('<H', b, 0x23)
    keep_ls = set(spec['keep_local'])
    ls = {e['script_num']: e['offset'] for e in sj.get('local_scripts', [])}
    if keep_ls - set(ls):
        raise ValueError(f"cameo room {rdef['scumm_id']}: no local script(s) "
                         f"{sorted(keep_ls - set(ls))}")
    dropped = [o for n, o in ls.items() if n not in keep_ls]
    dropped += [e['offset'] for e in sj.get('object_scripts', [])]
    cut = min(dropped) if dropped else len(code)
    kept = [sj['entry_script'], sj['exit_script'], verb_script]
    kept += [ls[n] for n in keep_ls]
    if any(o is not None and o != 0xFFFF and o >= cut for o in kept):
        raise ValueError(f"cameo room {rdef['scumm_id']}: a kept script lies "
                         f"past the cut ${cut:04X}; kept scripts must be a "
                         "bytecode prefix")
    # Walk the prefix: branch targets must stay <= cut, collect message ids.
    dis = _pg._disassembler()
    d = dis.Disassembler(list(code), [], sj.get('_collision_sizes', {}))
    coll = {int(k): v for k, v in sj.get('_collision_sizes', {}).items()}
    used_msgs, off = set(), 0
    while off < cut:
        _name, args, size, _x = d.decode_one(off)
        if _u.instruction_size(list(code), off, coll) != size:
            raise ValueError(f"cameo room {rdef['scumm_id']}: walker/"
                             f"disassembler disagree at ${off:04X}")
        for t in re.findall(r'(?:^|-> )\$([0-9A-F]{4})', str(args)):
            if int(t, 16) > cut:
                raise ValueError(f"cameo room {rdef['scumm_id']}: ${off:04X} "
                                 f"branches to ${t} past the cut ${cut:04X}")
        m = _u.message_byte_offset(list(code), off)
        if m is not None:
            used_msgs.add(code[off + m])
        off += size
    if off != cut:
        raise ValueError(f"cameo room {rdef['scumm_id']}: instruction walk "
                         f"overran the cut (${off:04X} != ${cut:04X})")
    # Repoint dropped table entries at the STOP.
    ls_n, ls_off = b[0x28], struct.unpack_from('<H', b, 0x29)[0]
    for i in range(ls_n if ls_off else 0):
        p = ls_off + 3 * i
        if b[p] not in keep_ls:
            struct.pack_into('<H', b, p + 1, cut)
    os_n, os_off = b[0x1E], struct.unpack_from('<H', b, 0x1F)[0]
    for i in range(os_n):
        struct.pack_into('<H', b, os_off + 5 * i + 3, cut)
    n_msgs = max(used_msgs) + 1 if used_msgs else 0
    msg_section = build_inline_messages(
        [m if i in used_msgs else '' for i, m in enumerate(msgs[:n_msgs])])
    struct.pack_into('<H', b, 0x1C, cut + 1)
    out = bytes(b[:scripts_off]) + code[:cut] + bytes([0xA0]) + msg_section
    print(f"  cameo room {rdef['scumm_id']}: bundle {len(bundle)} -> "
          f"{len(out)} B (bytecode cut at ${cut:04X}, "
          f"{len(used_msgs)}/{len(msgs)} messages kept)")
    return out


def read_room_mask(rdef):
    """The room's .mask.bin as this cart ships it: None when the cart room
    entry sets `drop_mask` (the room packs and runs as an unmasked room)."""
    if rdef.get('drop_mask'):
        return None
    mask = read_file_or_none(f"{rdef['base']}.mask.bin")
    # Header only, no rows: the room has a z-plane with nothing on it (MI2's
    # galleon, room 66).  It packs as an unmasked room, like a dropped mask;
    # the column encoder (tools/build/mask_columns.py) has nothing to encode.
    if mask is not None and len(mask) <= 2:
        return None
    return mask


def actor_show_bundle(rdef, bundle):
    """Clear the HIDDEN flag (actor byte bit 6, actor_obj_map "hidden": true)
    for the actors a cart room entry lists in `actor_show`.

    A room shared by two carts has one bundle, so a hide curated for one
    cart's scene reaches the other's too.  MI1 room 83: Stan (actor 3) is
    hidden there for cart 3's part-4 plunge (planted, SC_142), but cart 1's
    last scene (LS_200, Stan shows the ship) needs his sprite.  Every listed
    actor must be hidden in the bundle, or the entry is stale: the build
    fails."""
    show = {int(a) for a in rdef.get('actor_show', ())}
    if not show or not bundle:
        return bundle
    b = bytearray(bundle)
    count = b[37]
    off = struct.unpack_from('<H', b, 38)[0]
    found = set()
    for i in range(count):
        e = off + 6 * i
        if (b[e] & 0x3F) in show and b[e] & 0x40:
            b[e] &= ~0x40 & 0xFF
            found.add(b[e] & 0x3F)
    if found != show:
        raise ValueError(f"room {rdef['scumm_id']}: actor_show {sorted(show - found)} "
                         "not hidden in the bundle's actor_obj table (stale entry?)")
    print(f"  room {rdef['scumm_id']}: actor_show {sorted(show)} (hidden flag cleared on this cart)")
    return bytes(b)


def read_room_bundle(rdef):
    """The room's .bundle as this cart ships it (cameo_trim_bundle and
    actor_show applied)."""
    return actor_show_bundle(
        rdef, cameo_trim_bundle(rdef, read_file(f"{rdef['base']}.bundle")))


def _check_adopted_scripts(gp, cart, room_defs, gs_index_path):
    """Fail the build if a cart packs a room that adopted a script the cart's
    global blob does not carry.

    "global_script_adopt" (patches.json) hoists a room-local script into the
    global blob under a free global number so the room's bundle fits the 16KB
    one-bank cap; the room's call sites are renumbered to that global at
    conversion time.  Adoptions may be gated by a "when" flag that selects
    WHICH blob gets the script, but a room bundle is built once for all carts —
    so a cart whose blob lacks the script would silently start nothing at the
    renumbered call site.  Catch that here rather than in play."""
    patches_path = gp.patches
    if not patches_path.exists():
        return
    with open(patches_path) as f:
        adopt = json.load(f).get('global_script_adopt', [])
    if not adopt:
        return
    packed = {rd['scumm_id'] for rd in room_defs}
    if not os.path.exists(gs_index_path):
        return      # a pruned blob not built yet; main() re-checks after Make
    with open(gs_index_path) as f:
        have = {int(k) for k in json.load(f)}
    for a in adopt:
        if a['from_room'] in packed and a['as'] not in have:
            sys.exit(
                f"build_crt: room {a['from_room']} is packed on cart "
                f"'{cart['id']}' and its LS_{a['local_script']} was adopted as "
                f"global SC_{a['as']:03d}, but that cart's blob "
                f"({cart.get('global_blob', 'global_scripts')}) does not carry "
                f"SC_{a['as']:03d}.\n"
                f"Either drop the adoption's \"when\" gate so this cart's blob "
                f"builds it, or remove room {a['from_room']} from this cart.")


def _blob_paths(gp, cart):
    """(bin, index) paths for a cart's global-script blob.

    Each cart's game.json entry may name its blob basename via "global_blob"
    (default "global_scripts"); the cart-2 continue-from-save build uses
    "global_scripts_cart2boot" so it coexists with cart-1's blob instead of
    thrashing it. The index filename tracks the blob: index.json for the
    default, index_<suffix>.json otherwise (matches build_global_scripts.py)."""
    base = cart.get('global_blob', 'global_scripts')
    d = gp.global_scripts_dir
    if base == 'global_scripts':
        idx = 'index.json'
    else:
        idx = 'index_' + base[len('global_scripts_'):] + '.json'
    return str(d / f'{base}.bin'), str(d / idx)


def _packed_blob_paths(gp, cart):
    """(bin, index) of the blob this cart actually PACKS.

    A cart with "gscript_prune": true packs build/<game>/<cart>.gscripts.bin,
    its reachable subset repacked by tools/build/prune_gscripts.py (the Makefile
    builds it first).  Everything else packs the canonical blob.  Scans that
    must see the whole game (_scan_converted: persist allowlist, class-24
    ids — they shape the cart-handoff save) keep using _blob_paths."""
    if not cart.get('gscript_prune'):
        return _blob_paths(gp, cart)
    b, i = gp.cart_gscripts(cart['id'])
    return str(b), str(i)


def _packed_blob_present():
    """False when there is no blob to pack.  A pruning cart whose pruned blob
    is missing is a hard error, never "no global scripts": a 0-bank answer
    would let the room packer take the gscript banks."""
    if os.path.exists(GSCRIPT_PACKED_BIN):
        return True
    if _CART.get('gscript_prune'):
        sys.exit(f"build_crt: cart '{_CART['id']}' has gscript_prune but "
                 f"{GSCRIPT_PACKED_BIN} is missing; run tools/build/prune_gscripts.py "
                 f"--cart {_CART['id']} (the Makefile does)")
    return False


def count_room_banks(rdef):
    """Count how many contiguous banks a room needs (without reading full data)."""
    base = rdef['base']
    if rdef['type'] == 'wide':
        wide_path = f"{base}.wide"
        mask_path = f"{base}.mask.bin"
        bundle_path = f"{base}.bundle"
        wide_size = os.path.getsize(wide_path) if os.path.exists(wide_path) else 0
        has_mask = os.path.exists(mask_path) and not rdef.get('drop_mask')
        if wide_size == 0:
            return 1  # bundle-only bank
        num_cols = (wide_size - 1) // 180  # strip bgcolor byte
        # Base bank: 41 cols if bundle in ROML, else 45
        bundle_size = os.path.getsize(bundle_path) if os.path.exists(bundle_path) else 0
        bundle_in_romh = bundle_size > (CHIP_SIZE - BUNDLE_OFFSET)
        base_cap = 45 if bundle_in_romh else (BUNDLE_OFFSET // 180)  # 41
        remaining_cols = num_cols - min(num_cols, base_cap)
        num_view_banks = 1  # base bank
        while remaining_cols > 0:
            num_view_banks += 1
            remaining_cols -= 45
        return num_view_banks + (1 if has_mask else 0)
    else:
        return 1  # single-screen room = 1 bank


# Fixed bank assignments (immovable — hardcoded in startup code, linker configs,
# etc.). Stays in `reserved` so the wide-column packer and 16KB-bundle allocator
# skip them. Portions of these banks are still scavengeable for room data — see
# the two tuples below and the scavenging logic in build_all_room_chips().
#
# Name bank lives entirely in Bank 25 (16KB cap; see build_name_bank.BANK_SIZE).
# Banks 1/44/45 used to be reserved as name-bank overflow but the actual data
# is ~3KB. After single-screen rooms with >8KB bundles got promoted to 16KB
# layout (their messages no longer spill into the name bank's MS64 section),
# Banks 1/44/45 are returned to the room packer.
FIXED_BANKS = {0, 2, 3, 4, 5, 6, 7, 8, 17, 18, 25}

# First EF bank holding global-script images (ROML/ROMH pairs from here up):
# GSCRIPT_FIRST_BANK, loaded from game.json above.
from build_global_scripts import INDEX_SIZE as GSCRIPT_INDEX_SIZE  # noqa: E402
# Image slack shorter than this stays padding (not worth a gap entry).
GSCRIPT_SLACK_MIN = 64

# Banks whose ROML is reserved for startup/system but whose ROMH is free, so
# they can host orphan room bundles in ROMH. Pre-registered in single_banks
# with ROML marked fully used; the real ROML data is merged back by the
# assembly phase. Banks 4-7 hold game code that's copied to RAM at boot, so
# their ROMH is free at runtime. Bank 18 ROML = bmptext, ROMH empty.
#
# NOTE: the global-scripts *tail* bank is also ROMH-scavengeable, but ONLY when
# the image count is odd (the last bank then uses ROML alone, leaving its ROMH
# free).  That bank moves as the script set grows (bank 40 at 13 images, bank 41
# at 15, …), so it is NOT hardcoded here — it is computed by
# gscript_romh_scavenge_bank() and unioned in at the call sites.  Hardcoding it
# silently rots: a stale entry hands the evacuator a bank whose ROMH the gscript
# emit later overwrites, and misses the bank whose ROMH is actually free.
ROMH_SCAVENGEABLE_BANKS = (4, 5, 6, 7, 18)

# Bank 4 ROMH bottom: the UI font table, when the font has accented letters
# (tools/graphics/gen_ui_font.py moves it out of the full ROML into segment UIFONTH,
# rom/romcode.cfg).  Its size is
# read from the generated game/ui_font_cfg.inc so the layout-only pass
# (--gen-room-table, before the engine links) reserves the same footprint as
# the full build.
def ui_font_romh_size():
    path = os.path.join(SRC_DIR,
                        'game', 'ui_font_cfg.inc')
    if not os.path.exists(path):
        return 0
    m = re.search(r'^UI_FONT_ROMH\s*=\s*(\d+)', open(path).read(), re.M)
    return int(m.group(1)) if m else 0

# Banks that are entirely unused in the baseline build — full ROML+ROMH
# available for a single room's view + mask + bundle. Bank 2 is ONCE-segment
# overflow that never gets populated today (game fits in banks 0, 5-7, 3).
# If game code grows to need it, drop it from this list.
FULLY_SCAVENGEABLE_BANKS = (2,)

# EasyFlash 1 address space: 64 banks x 16 KB.  Bound for the free-bank sweep
# in build_all_room_chips Phase 6.
EF_MAX_BANKS = 64

# ---- Bank-18 ROMH data page ----
# The engine link appends a PERSIST_PAGE_SIZE-byte page to bmptext_rom.bin
# (bmptextcode.cfg ROMH18 = Bank 18 ROMH $A000-$ABFF).  It carries, in order:
#   $A000  persistent ext-state overlay:
#          the id>=58 GETSTATE allowlist table + the set/get/inject hook
#          bodies from gfx/conv_persist.s
#   $A1xx  gfx/conv_drawfamily.s code (the drawObject same-bbox family clear)
#   $A2BB  vm/conv_local_indexed.s (OP_LDL/STL_INDEXED body; linker-pinned,
#          never patched here)
#   $A400  the drawfamily TABLE, patched in below
# The page sits at the BOTTOM of bank-18 ROMH so the content-scanning
# allocators below pack orphan bundles page-aligned above it; a linker-pinned
# $5A sentinel at the last byte keeps its non-$FF footprint exactly
# PERSIST_PAGE_SIZE, so every build mode (incl. --gen-room-table's zero
# placeholder) computes the same free offset.
#
# PERSIST TABLE ABI (keep in lockstep with conv_persist.s "TABLE LAYOUT IS
# ABI"): count at page offset 0, ids_lo at 1..48, ids_hi at 49..96.
PERSIST_PAGE_SIZE = 0xC00
PERSIST_MAX = 48
PERSIST_OFF_COUNT = 0
PERSIST_OFF_IDS_LO = 1
PERSIST_OFF_IDS_HI = 1 + PERSIST_MAX

# ---- drawObject same-bbox family table (gfx/conv_drawfamily.s) ----
# ABI: page offset FAMILY_OFF == the DRAWFAM segment start in bmptextcode.cfg.
# Capacity runs to the sentinel byte at the end of the page.
#   table  := block* $00
#   block  := room u8, skip u8, family* $00     # skip = bytes after `skip`
#   family := count u8, (id u16 LE) * count
FAMILY_OFF = 0x400

# ---- global class-24 store id table (gfx/conv_class24.s) ----
# ABI: page offset CL24_OFF == the CL24 segment start in bmptextcode.cfg;
# count u8, ids_lo[CL24_MAX], ids_hi[CL24_MAX].  CL24_OFF also caps the
# family table above.  CL24_MAX bounds the two RAM bitmaps at $1D20.
CL24_OFF = 0x980
CL24_MAX = 152

_DATA_ROOT = str(GP.base)  # active game's data/<game-id>/ dir


# ---- Music-manifest ROMH claims -------------------------------------------
# data/sid/tracks.json `regions` are the areas gen_snd_tracks.py may place
# Format-A stream chunks in.  Parts move around
# inside a region whenever the track list changes — WITHOUT a room repack —
# so the room-side ROMH allocators must treat the whole region as occupied,
# not just the bytes snd_parts.json uses today.  This was implicit while the
# layout was stable ("bank 43 ROMH wholly free" in the freemap snapshot the
# manifest was curated from); the bank-18 persist-page reservation
# shifted the orphan-bundle cascade into bank 43 and the snd-part pool assert
# caught it.  ROML claims (bank 3 driver tail) are handled by the driver-side
# checks in main() and stay out of this map.
def _load_snd_romh_claims():
    path = os.path.join(_DATA_ROOT, 'sid', 'tracks.json')
    claims = {}
    if os.path.exists(path):
        with open(path) as f:
            manifest = json.load(f)
        for r in manifest.get('regions', []):
            addr = int(str(r['addr']), 0)
            if addr >= 0xA000:
                start = addr - 0xA000
                claims.setdefault(r['bank'], []).append((start, start + r['size']))
    return claims


SND_ROMH_CLAIMS = _load_snd_romh_claims()


def snd_claim_blocks(bank, start, end):
    """True if a ROMH allocation [start, end) in `bank` overlaps a music
    region.  start/end are byte offsets within ROMH (0 = $A000)."""
    return any(end > cs and start < ce
               for cs, ce in SND_ROMH_CLAIMS.get(bank, ()))


def scan_persist_allowlist():
    """Every object id >= 58 that any converted script reads with a literal
    GETSTATE (0x0F lo hi) — the set whose state must survive room changes
    (the runtime hooks in gfx/conv_persist.s bsearch this table).
    GETSTATE_VAR (stack-id) reads resolve at runtime against the same
    table; an audit found every such site's target also literally
    GETSTATE'd elsewhere."""
    ids = set()
    # Below this id the object's state lives in obj_state already.  58 was
    # MI1's object space when this was written and stays every game's
    # default; game.json limits.persist_min_id raises it (Zak: max_objects,
    # its compact ids are identity, so 58..235 are obj_state slots).
    lo = int(GamePaths(GAME).manifest()['limits'].get('persist_min_id', 58))
    # limits.persist_cross_room_only (Zak): only objects read from OUTSIDE
    # their own room (a global script, or another room's script) need the
    # table.  An in-room read finds the object in EXT2, which the room entry
    # seeds from the whole-game bitset (limits.object_state_bits).  The scan
    # stays whole-game so every cart lists the same ids in the same order
    # (the saved values are positional, and they cross cart swaps).
    cross_only = bool(GamePaths(GAME).manifest()['limits'].get('persist_cross_room_only'))
    read_in = {}

    def visit(name, data, off):
        if name == 'GETSTATE':
            oid = data[off + 1] | (data[off + 2] << 8)
            if oid >= lo:
                ids.add(oid)
                read_in.setdefault(oid, set()).add(_SCAN_ROOM)
    _scan_converted(visit)
    if cross_only:
        home = {}
        for e in load_object_defs(GAME):
            home[e['id']] = e.get('initial_room')
        inroom = {i for i in ids if i in home and read_in.get(i) == {home[i]}}
        if inroom:
            print(f"Persist allowlist: {len(inroom)} ids read only in their own room "
                  f"left to EXT2 + the bitset (limits.persist_cross_room_only)")
        ids -= inroom
    # limits.stable_needs_cart (a partial build, MI2's boot slice, Zak's
    # viewer): an object whose home room is on no cart of this game stays
    # out, as gen_object_defs leaves it in the pool -- nothing on these carts
    # can load its room.  Printed, because it is capacity debt for the full
    # game (Zak: docs/plans/plan_zak_fmtowns_v3.md M2).
    lim = GamePaths(GAME).manifest()['limits']
    if lim.get('stable_needs_cart'):
        on_cart = {r['scumm_id'] for c in GamePaths(GAME).manifest().get('carts') or []
                   for r in c['rooms']}
        home = {}
        for e in load_object_defs(GAME, os.environ.get('SCUMM64_CART', os.environ.get('MI64_CART'))):
            home.setdefault(e['id'], set()).add(
                None if 'pickupable' in e.get('flags', ()) else e.get('initial_room'))
        off = {i for i in ids if i in home and None not in home[i]
               and not home[i] & on_cart}
        if off:
            print(f"Persist allowlist: {len(off)} ids of objects whose room is on "
                  f"no cart left out (limits.stable_needs_cart)")
            ids -= off
    return sorted(ids)


PERSIST_VAL_BASE = 0x1970      # conv_persist.s PERSIST_VAL (romcall.h PERSIST_VAL_BASE)


def persist_allowlist():
    """The allowlist this cart patches into its persist page.

    PERSIST_VAL is saved POSITIONALLY and a cart swap (a state-only load)
    pokes it back as is, so every cart of a game must list the same ids in
    the same order.  scan_persist_allowlist is per cart in two ways (the
    cart's own global-script blob; limits.stable_needs_cart's on-cart
    filter): Zak's San Francisco cart lacked 263/366/40121/40125, so after
    the trip to Mars every later slot read its neighbour's state.
    limits.persist_union_carts: the union over the game's
    carts (cart aliases, the viewer, excluded), sorted -- identical
    everywhere.  Off, the cart's own scan, as before (MI1's four carts agree
    already; MI2's do not, see docs)."""
    global ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART, GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX
    man = GamePaths(GAME).manifest()
    if not man.get('limits', {}).get('persist_union_carts'):
        return scan_persist_allowlist()
    aliases = (man.get('limits', {}).get('object_cart_plan') or {}).get('aliases', {})
    carts = [c['id'] for c in man.get('carts') or [] if c['id'] not in aliases]
    saved = (ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART,
             GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX, os.environ.get('SCUMM64_CART', os.environ.get('MI64_CART')))
    ids = set()
    try:
        for c in carts:
            os.environ['SCUMM64_CART'] = os.environ['MI64_CART'] = c
            ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART = _load_game(GAME, c)
            GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX = _blob_paths(GP, _CART)
            ids |= set(scan_persist_allowlist())
    finally:
        (ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART,
         GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX, _mc) = saved
        if _mc is None:
            os.environ.pop('SCUMM64_CART', None); os.environ.pop('MI64_CART', None)
        else:
            os.environ['SCUMM64_CART'] = os.environ['MI64_CART'] = _mc
    return sorted(ids)


def persist_boot_seeds(max_objects):
    """[(PERSIST_VAL address, state)] for the allowlisted objects the original
    starts in a nonzero state (dobj.xml), in allowlist slot order.  The
    overlay answers getState from PERSIST_VAL ahead of EXT2 and the bitset,
    and PERSIST_VAL powers up zero, so these slots are seeded at boot through
    the same table as the bits (tools/build/gen_game_limits.py, opt-in
    limits.object_state_bits_boot).  Compact ids (< max_objects) keep their
    state in obj_state and are skipped, as the overlay skips them."""
    import xml.etree.ElementTree as ET
    states = {}
    try:
        for e in ET.parse(str(GamePaths(GAME).dobj_xml)).getroot().findall('object-entry'):
            st = e.find('owner')            # genuine state (nibble swap)
            if st is not None and int(st.text) & 0x0F:
                states[int(e.find('id').text) - 1] = int(st.text) & 0x0F  # off-by-one
    except (OSError, ET.ParseError):
        return []
    seeds = []
    for slot, rid in enumerate(persist_allowlist()):
        if rid < max_objects:
            continue
        sid = rid - 40000 if rid >= 40000 else rid
        if states.get(sid):
            seeds.append((PERSIST_VAL_BASE + slot, states[sid]))
    return seeds


def check_persist_boot_seeds():
    """The boot seeds game_limits.inc carries for PERSIST_VAL must be this
    build's (the allowlist comes from the converted scripts, which
    game_limits does not otherwise see): fail loudly on a mismatch."""
    lim = GamePaths(GAME).manifest().get('limits', {})
    if not lim.get('object_state_bits_boot'):
        return
    inc = open(os.path.join(SRC_DIR, 'game', 'game_limits.inc')).read()
    m = re.search(r'\.macro GAME_OBJ_BOOT_SEEDS\n(.*?)\.endmacro', inc, re.S)
    have = set()
    if m:
        for a, hx, v in re.findall(r'\.word \$([0-9A-F]{4})\n\s+\.byte (\$?)([0-9A-F]+)', m.group(1)):
            addr = int(a, 16)
            if PERSIST_VAL_BASE <= addr < PERSIST_VAL_BASE + PERSIST_MAX:
                have.add((addr, int(v, 16) if hx else int(v)))
    want = set(persist_boot_seeds(int(lim['max_objects'])))
    if have != want:
        raise SystemExit(f"game_limits.inc PERSIST_VAL boot seeds {sorted(have)} != this "
                         f"build's {sorted(want)}: regenerate game_limits (the persist "
                         f"allowlist changed with the converted scripts)")
    print(f"Persist boot seeds: {len(want)} slot(s) seeded, game_limits.inc agrees")


def scan_cl24_ids():
    """Every object id a converted script changes class 24 (untouchable) on:
    a literal SETSTATE with the $FE (set) / $FF (clear) sentinel.  These are
    the objects gfx/conv_class24.s keeps a global value for — ScummVM's
    _classData is game-wide, SCUMM64's untouchable mask is rebuilt from static
    data on every room entry.  Runtime (remapped) ids, read straight from the
    converted bytecode, which is what the SETSTATE comm bytes carry."""
    ids = set()

    def visit(name, data, off):
        if name == 'SETSTATE' and data[off + 3] in (0xFE, 0xFF):
            ids.add(data[off + 1] | (data[off + 2] << 8))
    _scan_converted(visit)
    # patches.json "cl24_extra_ids": objects whose class 24 a script changes
    # through a VARIABLE (setClass(Local[0], [152])), which the literal scan
    # above cannot see.  Raw SCUMM ids, mapped to runtime ids like the rest.
    with open(GP.patches) as f:
        extra = json.load(f).get('cl24_extra_ids', {}).get('ids', [])
    if extra:
        idm = objimg_runtime_id_map()
        ids.update(idm.get(int(o), int(o)) for o in extra)
    return sorted(ids)


_SCAN_ROOM = None   # room of the script _scan_converted is walking (None = global)


def _scan_converted(visit):
    """Call visit(opcode_name, script_bytes, offset) for every opcode of every
    converted script (global blob + all room scripts).  Walks each script
    from its declared start offset with the disassembler's
    collision-size-aware opcode walker so data bytes can't fake hits."""
    import glob
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'disasm_mi64', os.path.join(_TOOLS_DIR, 'convert', 'disasm_mi64.py'))
    dis = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dis)

    global _SCAN_ROOM

    def scan(data, starts, collision_sizes=None):
        d = dis.Disassembler(list(data), [], collision_sizes or {})
        bounds = sorted(set(s for s in starts if s < len(data))) + [len(data)]
        for i, start in enumerate(bounds[:-1]):
            off, end = start, bounds[i + 1]
            while off < end:
                try:
                    name, _args, size, _note = d.decode_one(off)
                except Exception:
                    break  # undecodable → stop this strand, never resync blindly
                visit(name, data, off)
                off += size

    # Global scripts: one image per pair of EF banks starting at
    # GSCRIPT_FIRST_BANK; index offsets are within the 16K image.
    # Cart-aware blob (see _blob_paths): cart-2 reads global_scripts_cart2boot.
    with open(GLOBAL_SCRIPTS_INDEX) as f:
        gs_index = json.load(f)
    with open(GLOBAL_SCRIPTS_BIN, 'rb') as f:
        gs_blob = f.read()
    _SCAN_ROOM = None                   # a global script: every room
    for entry in gs_index.values():
        base = (entry['bank'] - GSCRIPT_FIRST_BANK) * 0x4000 + entry['offset']
        scan(gs_blob[base:base + entry['bytecode_size']], [0])

    # Room scripts: walk each declared script (entry/exit/object/local).
    for path in sorted(glob.glob(os.path.join(_DATA_ROOT, 'rooms', '*', 'scripts.json'))):
        with open(path) as f:
            sj = json.load(f)
        # The room these scripts belong to (room_NNN_name), for visitors that
        # care where an opcode runs (scan_persist_allowlist).
        _m = re.match(r'room_(\d+)_', os.path.basename(os.path.dirname(path)))
        _SCAN_ROOM = int(_m.group(1)) if _m else None
        starts = [sj['entry_script'], sj['exit_script']]
        starts += [o['offset'] for o in sj.get('object_scripts', [])]
        starts += [o['offset'] for o in sj.get('local_scripts', [])]
        scan(sj['bytecode'], starts, sj.get('_collision_sizes'))


def build_family_table(page):
    """Bake the per-room same-rectangle object families into the bank-18 page.

    ScummVM's o5_drawObject resets every object sharing the drawn object's
    (x, y, width, height) to state 0 before drawing.  SCUMM64 cannot reproduce
    that scan at runtime — its RoomObject tables carry only objects with a
    hit-box or a script, and the pure-image animation frames that make up most
    families are not in them — so the equivalence classes are computed here,
    from the same rectangles ScummVM compares, and read back by
    gfx/conv_drawfamily.s.  See that file's "TABLE LAYOUT IS ABI".
    """
    import glob
    idm = objimg_runtime_id_map()
    blocks = bytearray()
    nfam = nid = 0
    for path in sorted(glob.glob(os.path.join(_DATA_ROOT, 'rooms', '*',
                                              'objects.json'))):
        with open(path) as f:
            oj = json.load(f)
        objs = oj['objects'] if isinstance(oj, dict) else oj
        with open(os.path.join(os.path.dirname(path), 'room.json')) as f:
            room = int(json.load(f)['room_id'])
        by_rect = {}
        for o in objs:
            # RUNTIME ids: conv_drawfamily.s matches these against the id in
            # the SETSTATE comm bytes, which the converter has already
            # remapped (objects.json is raw SCUMM).  Baking raw ids meant a
            # remapped family member matched no family, so its siblings were
            # never reset to state 0 and the `if (getState(f)==0) drawObject(f)`
            # idiom latched after one pass — the exact freeze the same-bbox family reset fixed,
            # still live in every room the compact map touched.
            by_rect.setdefault((o['x'], o['y'], o['width'], o['height']),
                               []).append(idm.get(int(o['id']), int(o['id'])))
        fams = sorted(sorted(v) for v in by_rect.values() if len(v) > 1)
        if not fams:
            continue
        body = bytearray()
        for ids in fams:
            body.append(len(ids))
            for oid in ids:
                body += bytes((oid & 0xFF, oid >> 8))
        body.append(0)                      # end of this room's families
        if len(body) > 255:
            raise ValueError(
                f"room {room} family block is {len(body)} B > 255 — the "
                f"block `skip` byte is u8 (gfx/conv_drawfamily.s ABI)")
        blocks += bytes((room, len(body))) + body
        nfam += len(fams)
        nid += sum(len(v) for v in fams)
    blocks.append(0)                        # end of table
    limit = CL24_OFF - FAMILY_OFF               # the CL24 table follows
    if len(blocks) > limit:
        raise ValueError(
            f"drawObject family table is {len(blocks)} B > {limit} — grow "
            f"ROMH18 in gfx/bmptextcode.cfg and PERSIST_PAGE_SIZE here in "
            f"lockstep (the sentinel address moves too)")
    page = bytearray(page)
    page[FAMILY_OFF:FAMILY_OFF + len(blocks)] = blocks
    print(f"drawObject families: {nfam} families / {nid} ids in "
          f"{len(blocks)}/{limit} B")
    return bytes(page)


def build_cl24_table(page):
    """Patch the class-24 id table into conv_class24.s's slots (CL24 ABI
    above).  Loud failure on overflow — a truncated table would silently
    lose untouchable changes across room loads again."""
    ids = scan_cl24_ids()
    if GamePaths(GAME).manifest()['limits'].get('object_cart_plan'):
        # Hub carts: a bit means one object on every cart (object_defs.json
        # "cl24"), so the table is indexed by it and holes never match.
        by_id = {}
        table = [0xFFFF] * CL24_MAX
        for e in load_object_defs(GAME, os.environ.get('SCUMM64_CART', os.environ.get('MI64_CART'))):
            if 'cl24' in e:
                by_id[e['id']] = e
        # The global scripts carry other carts' code too, where an id can be
        # another object's: only an id no cart's object explains is an error.
        elsewhere = {i for e in load_object_defs(GAME) if 'cl24' in e
                     for i in (e.get('id_by_cart') or {e['id']: 0}).values()} | {
                    e['id'] for e in load_object_defs(GAME) if 'cl24' in e}
        here = []
        for oid in ids:
            if oid in by_id:
                table[by_id[oid]['cl24']] = oid
                here.append(by_id[oid]['cl24'])
            elif oid not in elsewhere:
                raise ValueError(f"class-24 target {oid} has no cl24 index in "
                                 f"object_defs.json: the source scan missed it")
        ids = table[:max(here) + 1] if here else []
    if len(ids) > CL24_MAX:
        raise ValueError(
            f"class-24 table has {len(ids)} ids > CL24_MAX {CL24_MAX} — grow "
            f"CL24_MAX here and in gfx/conv_class24.s (two RAM bitmaps of "
            f"CL24_MAX/8 bytes at $1D20, inside saveload region 1)")
    page = bytearray(page)
    page[CL24_OFF] = len(ids)
    for i, oid in enumerate(ids):
        page[CL24_OFF + 1 + i] = oid & 0xFF
        page[CL24_OFF + 1 + CL24_MAX + i] = oid >> 8
    print(f"Class-24 store: {len(ids)}/{CL24_MAX} ids")
    return bytes(page)


def build_persist_page(page):
    """Patch the GETSTATE allowlist into conv_persist.s's table slots at the
    head of the bank-18 ROMH page (see PERSIST ABI above).  Loud failure on
    overflow — a silently truncated allowlist would drop story state."""
    check_persist_boot_seeds()
    allowlist = persist_allowlist()
    if len(allowlist) > PERSIST_MAX:
        raise ValueError(
            f"persist allowlist has {len(allowlist)} ids > PERSIST_MAX "
            f"{PERSIST_MAX} — grow PERSIST_VAL ($1970, saveload region 4, "
            f"obj_init clear) + N_PERSIST_MAX in conv_persist.s in lockstep")
    page = bytearray(page)
    page[PERSIST_OFF_COUNT] = len(allowlist)
    for i, oid in enumerate(allowlist):
        page[PERSIST_OFF_IDS_LO + i] = oid & 0xFF
        page[PERSIST_OFF_IDS_HI + i] = oid >> 8
    print(f"Persist allowlist: {len(allowlist)}/{PERSIST_MAX} ids >= 58 "
          f"(GETSTATE-read): {allowlist}")
    return bytes(page)


def pack_rooms(room_defs, gscript_ef_banks):
    """Placeholder — bank allocation now handled by pack_wide_columns and Phase 4.
    Sets placeholder bank=0 for all rooms.
    """
    for rdef in room_defs:
        rdef['bank'] = 0
    print(f"\nBank packer: {len(room_defs)} rooms to pack")


COLS_PER_BANK = 45
COLS_PER_BANK_WITH_BUNDLE = BUNDLE_OFFSET // 180  # 41

# Wide+fullscreen rooms (e.g. the 640x200 intro, room 10) emit 25-row columns
# of 250 bytes (200 bitmap + 25 screen + 25 color).  They are packed into
# dedicated banks at a 256-byte slot stride so the engine's slot→ROM-offset
# math is the trivial slot*256 (hi=slot) — see the @fs_slot_offset branch in
# src/gfx/scroll_rom.s.  Such a bank can never mix with 180-byte rooms.
FS_COL_SRC_STRIDE = 250                                # bytes per column in the .wide file
FS_COL_DST_STRIDE = 256                                # slot stride in the packed bank
FS_COLS_PER_BANK = CHIP_SIZE // FS_COL_DST_STRIDE              # 32
FS_COLS_PER_BANK_WITH_BUNDLE = BUNDLE_OFFSET // FS_COL_DST_STRIDE  # 29


def pack_wide_columns(room_defs, reserved_banks):
    """Pack columns from ALL wide rooms into shared ROML banks.

    Args:
      room_defs: list of room definitions
      reserved_banks: set of bank numbers NOT available for columns (system + singles)

    Returns:
      col_banks: dict of bank_num → bytearray(8192) ROML data
      room_col_ranges: dict of scumm_id → [(first_col, bank, first_slot), ...]
      room_bundles: dict of scumm_id → (bundle_bank, bundle_bytes, bundle_in_romh)
    """
    # Phase 1: Collect all wide rooms' column data
    wide_rooms = []
    for rdef in room_defs:
        if rdef['type'] != 'wide':
            continue
        base = rdef['base']
        wide_data = read_file(f"{base}.wide")
        bundle = read_room_bundle(rdef)
        if not wide_data:
            continue
        col_data = wide_data[1:]  # strip bgcolor byte
        fullscreen = bool(rdef.get('fullscreen_layout'))
        src_stride = FS_COL_SRC_STRIDE if fullscreen else 180
        if len(col_data) % src_stride != 0:
            raise ValueError(
                f"Room {rdef['scumm_id']} ({rdef['name']}): .wide column data "
                f"{len(col_data)} B is not a multiple of {src_stride} "
                f"({'fullscreen 25-row' if fullscreen else 'normal 18-row'}). "
                f"Regenerate the room bundle (stale .wide?).")
        num_cols = len(col_data) // src_stride
        bundle_in_romh = bundle and len(bundle) > (CHIP_SIZE - BUNDLE_OFFSET)
        bundle_is_16kb = bundle and len(bundle) > CHIP_SIZE
        wide_rooms.append({
            'scumm_id': rdef['scumm_id'], 'name': rdef['name'],
            'col_data': col_data, 'num_cols': num_cols,
            'fullscreen': fullscreen, 'src_stride': src_stride,
            'bundle': bundle, 'bundle_in_romh': bundle_in_romh,
            'bundle_is_16kb': bundle_is_16kb,
        })

    # Phase 2: First-fit-decreasing column packing
    # Each bank ROML has 45 column slots (45 * 180 = 8100).
    # Rooms with ROML bundles get a special "bundle bank" with only 41 slots.
    # Sort rooms by column count descending for better packing.
    wide_rooms.sort(key=lambda r: r['num_cols'], reverse=True)

    col_banks = {}      # bank_num → bytearray (ROML)
    bank_slots_used = {}  # bank_num → number of slots used
    bank_slot_cap = {}    # bank_num → max slots (41 if ROML bundle, else 45)
    room_col_ranges = {}  # scumm_id → [(first_col, bank, first_slot), ...]
    room_bundles = {}     # scumm_id → (bundle_bank, bundle_bytes, bundle_in_romh)
    fs_banks = set()      # banks dedicated to wide+fullscreen (256B slots); never shared

    # Track which banks are available for columns (allocated by pack_rooms)
    # We'll use the banks already assigned by pack_rooms to each wide room
    # plus dynamically allocate shared banks as needed

    def get_or_create_bank(bank_num, cap=COLS_PER_BANK):
        if bank_num not in col_banks:
            col_banks[bank_num] = bytearray(b'\xFF' * CHIP_SIZE)
            bank_slots_used[bank_num] = 0
            bank_slot_cap[bank_num] = cap
        else:
            # Reduce cap if needed (e.g., ROML bundle added to existing bank)
            bank_slot_cap[bank_num] = min(bank_slot_cap[bank_num], cap)
        return col_banks[bank_num]

    def find_bank_with_slots(needed, exclude=None):
        """Find a bank with >= needed free slots, or allocate a new one."""
        # First try existing column banks with free space
        for bn in sorted(col_banks.keys()):
            if bn in fs_banks:
                continue  # fullscreen banks use a 256B slot stride — never mix
            if exclude and bn in exclude:
                continue
            free = bank_slot_cap.get(bn, COLS_PER_BANK) - bank_slots_used[bn]
            if free >= needed:
                return bn
        # Need new bank — find one not reserved by system/singles
        for bn in range(1, 64):
            if bn not in col_banks and bn not in reserved_banks:
                return bn
        raise ValueError("No free banks for columns")

    def find_free_fs_bank():
        """Allocate a fresh bank for fullscreen (256B-slot) columns."""
        for bn in range(1, 64):
            if bn not in col_banks and bn not in reserved_banks:
                return bn
        raise ValueError("No free banks for fullscreen columns")

    # Pack wide+fullscreen rooms first, into dedicated 256-byte-slot banks.
    # Source columns are 250 B (FS_COL_SRC_STRIDE); they are placed at a 256 B
    # slot stride so the leftover 6 B/slot stay $FF (never read by the helper).
    for wr in [r for r in wide_rooms if r['fullscreen']]:
        scumm_id = wr['scumm_id']
        col_data = wr['col_data']
        num_cols = wr['num_cols']
        bundle = wr['bundle']
        bundle_in_romh = wr['bundle_in_romh']
        ranges = []
        # The first (bundle) bank loses tail slots to a ROML bundle at $1D00.
        base_cap = (FS_COLS_PER_BANK_WITH_BUNDLE
                    if (bundle and not bundle_in_romh) else FS_COLS_PER_BANK)
        bundle_bank = wr.get('assigned_bank') or find_free_fs_bank()
        col_idx = 0
        first = True
        while col_idx < num_cols:
            if first:
                bank_num = bundle_bank
                cap = base_cap
                first = False
            else:
                bank_num = find_free_fs_bank()
                cap = FS_COLS_PER_BANK
            get_or_create_bank(bank_num, cap=cap)
            fs_banks.add(bank_num)
            first_slot = bank_slots_used[bank_num]
            n = min(cap - first_slot, num_cols - col_idx)
            roml = col_banks[bank_num]
            for i in range(n):
                s = (col_idx + i) * FS_COL_SRC_STRIDE
                d = (first_slot + i) * FS_COL_DST_STRIDE
                roml[d:d + FS_COL_SRC_STRIDE] = col_data[s:s + FS_COL_SRC_STRIDE]
            bank_slots_used[bank_num] += n
            ranges.append((col_idx, bank_num, first_slot))
            col_idx += n
        if num_cols > 128:
            raise SystemExit(f"room {scumm_id}: {num_cols} wide-scroll columns > 128 (COL_BANK/SLOT_TABLE are 128 entries since 2026-11-08)")
        room_col_ranges[scumm_id] = ranges
        room_bundles[scumm_id] = (bundle_bank, bundle, bundle_in_romh, wr['bundle_is_16kb'])
        print(f"Room {scumm_id} ({wr['name']}): {num_cols} fullscreen cols "
              f"(250B data / 256B slot) → {len(ranges)} bank(s): "
              + ', '.join(f'B{b}:s{s}' for _, b, s in ranges))

    # Pack normal 18-row wide rooms into the shared 180-byte slot pool.
    for wr in [r for r in wide_rooms if not r['fullscreen']]:
        scumm_id = wr['scumm_id']
        col_data = wr['col_data']
        num_cols = wr['num_cols']
        bundle = wr['bundle']
        bundle_in_romh = wr['bundle_in_romh']
        ranges = []

        # Bundle bank: needs ROMH (for large bundles) or ROML tail (for small)
        # The bundle bank is also the first column bank for the room
        # How many columns fit in the bundle bank?
        if bundle and not bundle_in_romh:
            base_cap = COLS_PER_BANK_WITH_BUNDLE  # 41
        else:
            base_cap = COLS_PER_BANK  # 45

        bundle_bank = wr.get('assigned_bank', find_bank_with_slots(1))
        get_or_create_bank(bundle_bank, cap=base_cap)

        # Place columns
        col_idx = 0
        first = True
        while col_idx < num_cols:
            if first:
                bank_num = bundle_bank
                cap = min(base_cap, bank_slot_cap.get(bank_num, COLS_PER_BANK) - bank_slots_used[bank_num])
                first = False
            else:
                # Find a bank with free slots for remaining columns
                remaining = num_cols - col_idx
                bank_num = find_bank_with_slots(min(remaining, 1))
                get_or_create_bank(bank_num)
                cap = bank_slot_cap.get(bank_num, COLS_PER_BANK) - bank_slots_used[bank_num]

            n = min(cap, num_cols - col_idx)
            if n <= 0:
                # This bank is full, find another
                bank_num = find_bank_with_slots(1, exclude={bank_num})
                get_or_create_bank(bank_num)
                cap = COLS_PER_BANK - bank_slots_used[bank_num]
                n = min(cap, num_cols - col_idx)

            first_slot = bank_slots_used[bank_num]
            roml = col_banks[bank_num]
            src_start = col_idx * 180
            dst_start = first_slot * 180
            roml[dst_start:dst_start + n * 180] = col_data[src_start:src_start + n * 180]
            bank_slots_used[bank_num] += n
            ranges.append((col_idx, bank_num, first_slot))
            col_idx += n

        if num_cols > 128:
            raise SystemExit(f"room {scumm_id}: {num_cols} wide-scroll columns > 128 (COL_BANK/SLOT_TABLE are 128 entries since 2026-11-08)")
        room_col_ranges[scumm_id] = ranges
        room_bundles[scumm_id] = (bundle_bank, bundle, bundle_in_romh, wr['bundle_is_16kb'])

        # Print summary
        range_str = ', '.join(f'cols {fc}-{fc+n-1}→B{b}:s{s}' for i, (fc, b, s) in enumerate(ranges)
                              for n in [ranges[i+1][0] - fc if i+1 < len(ranges) else num_cols - fc])
        print(f"Room {scumm_id} ({wr['name']}): {num_cols} cols packed into {len(ranges)} range(s): {range_str}")

    # Exact ROML high-water per column bank (slots pack contiguously from 0):
    # the free-bank packer harvests above this instead of treating col-bank
    # ROML as fully occupied.
    col_slots_end = {bn: bank_slots_used[bn] * (FS_COL_DST_STRIDE if bn in fs_banks else 180)
                     for bn in col_banks}

    return col_banks, room_col_ranges, room_bundles, col_slots_end


def build_col_index_romh(room_col_ranges):
    """Build the column range index for bank 8 ROMH.

    Format at $A000:
      For each wide room:
        scumm_id:    u8
        num_ranges:  u8
        For each range:
          first_col:   u8
          bank:        u8
          first_slot:  u8
      Terminator: scumm_id = 0

    Returns: 8KB ROMH data (padded with $FF).
    """
    # A pseudo-room of a wide host scrolls the host's columns, so it needs the
    # host's rows under its own number: _scroll_load_col_index_impl looks the
    # CURRENT room up, and a miss leaves the previous rooms' bank/slot tables in
    # place.  Zak's Mars landing site (room 27, pseudo-rooms 184/185) drew
    # pieces of three other rooms.  The room table and the objimg
    # index already resolve aliases (expand_room_aliases, redirect rows).
    room_col_ranges = dict(room_col_ranges)
    for host, aliases in sorted(load_alias_map().items()):
        if host not in room_col_ranges:
            continue
        for alias in sorted(set(aliases)):
            if alias not in room_col_ranges:
                room_col_ranges[alias] = room_col_ranges[host]
    data = bytearray()
    for scumm_id in sorted(room_col_ranges.keys()):
        ranges = room_col_ranges[scumm_id]
        data.append(scumm_id)
        data.append(len(ranges))
        for first_col, bank, first_slot in ranges:
            data.append(first_col)
            data.append(bank)
            data.append(first_slot)
    data.append(0)  # terminator
    print(f"Column index: {len(data)} bytes for {len(room_col_ranges)} wide rooms")
    return pad(bytes(data), CHIP_SIZE)


# =============================================================================
# Object-image (drawObject) packing — Phase 3 (Option A: UNCOMPRESSED, direct
# ROM map)
#
# Each room's `<base>.objimg` sidecar (UNCOMPRESSED sparse cell patches, see
# tools/graphics/gen_object_patches.py and docs/room_bundles.md) is split into its
# per-object blobs, and EACH OBJECT is packed WHOLE into one EasyFlash bank's
# reclaimable free space. This is deliberately isolated from the
# wide-column/mask/bundle packer: it runs LAST, over space the rest of the
# build left free, so it cannot interact with the gscript reservation or
# wide-column footguns documented in build_all_room_chips().
#
# Why uncompressed + per-object (not per-room zx0): the C64 runtime reads ONE
# object's cells directly from ROM via a single bank-switch — no decompression
# (there is no spare ~26 KB RAM buffer to inflate the forest's per-room stream)
# and no cross-bank object (a single object is <= ~3.2 KB, so it always fits
# one gap; only the room *aggregate* ever needed splitting, which direct-map
# can't use). A bank offers 16 KB contiguous in 16K mode ($8000-$BFFF: ROML
# $8000-$9FFF + ROMH $A000-$BFFF), so the runtime reads an object at
# $8000+offset. The room->[(obj_id,bank,offset)] lookup is written to bank 8
# ROMH at OBJIMG_INDEX_OFF (clear of the column index, which uses <512 B of
# that 8 KB region). No size is stored: each blob is self-describing via its
# changed_count field.
# =============================================================================

OBJIMG_INDEX_BANK = 8                       # shares bank 8 ROMH with col index
OBJIMG_INDEX_OFF = 0x1000                   # ROMH offset (=$B000); col index is at 0
OBJIMG_INDEX_MAGIC = b'OG'
OBJIMG_EMPTY_MAX = 8                        # sidecars this small carry no objects
# Object ids at/above this are SYNTHETIC actor-bitmap objects baked by
# tools/graphics/gen_actor_patches.py (not real SCUMM objects). They are forced
# default-ON in the OG index — see build_objimg_index().
SYNTHETIC_OBJIMG_BASE = 1000
# ...but runtime ids at/above this are POOL ids (40000 + SCUMM id: real
# objects the whole-game classifier left non-compact, e.g. walked animation
# frames — tools/convert/gen_object_defs_wholegame.py POOL_BASE).  They are real
# objects whose state lives in the EXT2 side table, so they draw only when a
# script turns them on.  Treating them as synthetic forced every pool frame ON
# at room entry: the monkey head's mouth frames (40145-40156) drew it open
# before the Q-tip, and room 10's never-drawn 117-121 sat on the view.
OBJIMG_POOL_BASE = int(GamePaths(GAME).manifest()['limits'].get('pool_base', 40000))


def parse_objimg_sidecar(data):
    """Parse an uncompressed `.objimg` sidecar into [(obj_id, blob_bytes), ...].

    Sidecar format (see docs/room_bundles.md):
      magic "OB" | room u8 | count u8 | count x (obj_id u16, blob_off u16)
      | blobs.   Magic "OL" is the same file with a u32 blob_off (6 B index
      entries) — used when the blob area exceeds 64 KB and the u16 overflows
      (room 39, the hell maze). The blobs themselves are identical, and the
      runtime never sees this index (it reads the OG index built below), so
      the long form costs no engine change.
                 blob_off is relative to the blobs base (just past the index);
      each object's self-contained blob runs to the next object's offset (EOF
      for the last). A blob is `col0,row0,cols,rows | changed_count u16 |
      changed_count x cell(22 B)` — exactly what the runtime reads from ROM.
      Each 22 B cell = col,row | object{bitmap[8],screen,color} |
      background{bitmap[8],screen,color} (object half drawn on show, background
      half blitted on hide to restore the room view).
    """
    assert data[:2] in (b'OB', b'OL'), "bad .objimg magic"
    fmt, esz = ('<HI', 6) if data[:2] == b'OL' else ('<HH', 4)
    count = data[3]
    idx = 4
    entries = []                            # (obj_id, blob_off)
    for _ in range(count):
        oid, boff = struct.unpack_from(fmt, data, idx)
        idx += esz
        entries.append((oid, boff))
    base = idx
    blobs = []
    for i, (oid, boff) in enumerate(entries):
        nxt = entries[i + 1][1] if i + 1 < len(entries) else (len(data) - base)
        blobs.append((oid, data[base + boff:base + nxt]))
    return blobs


# A state-image row (limits.objimg_state_images,
# gen_object_patches.extra_image_states): its SIDECAR id is the SCUMM id |
# (state-1) << 12 (SCUMM ids of such objects are below 4096; an untagged
# sidecar id is too).  Here its RUNTIME id is the SCUMM64 id | (state-1) << 12,
# also below 4096, plus OBJIMG_TAGGED (bit 16, never packed), which
# build_objimg_index turns into flags_bank bit 6: the runtime decodes the tag
# only on a marked row, so an untagged id may be any 16-bit value (pool ids).
OBJIMG_TAG_SHIFT = 12
OBJIMG_TAGGED = 0x10000


def _objimg_state_tag(oid):
    """State tag (state - 1) of a SIDECAR id (or a marked runtime id); 0 for
    a base image.  Runtime ids test OBJIMG_TAGGED instead: an untagged one
    may be any 16-bit value."""
    if not GamePaths(GAME).manifest()['limits'].get('objimg_state_images'):
        return 0
    return (oid >> OBJIMG_TAG_SHIFT) & 0xF


def _objimg_rt_id(idm, oid):
    """Runtime id of a sidecar row.  A state-image row of an object whose SCUMM64
    id is below 4096 gets the nibble tag + OBJIMG_TAGGED (flags bit 6, states
    2..15); a wider id (a cart-foreign 16000+ id) keeps the 2-bit form, tag in
    bits 14-15, unmarked: states 2..4 (objimg_draw.s obj_live_on decodes
    both; objimg_dirty.s dispatch_oid composes both)."""
    tag = _objimg_state_tag(oid)
    if not tag:
        return idm.get(oid, oid)
    raw = oid & ((1 << OBJIMG_TAG_SHIFT) - 1)
    rt = idm.get(raw, raw)
    if rt < 1 << OBJIMG_TAG_SHIFT:
        return OBJIMG_TAGGED | tag << OBJIMG_TAG_SHIFT | rt
    if tag > 3 or rt >= 0x4000:
        # states 5..15 need the nibble form: drop the image, the base stays
        print(f"  objimg: obj {raw} (runtime id {rt}) state {tag + 1} image "
              f"dropped: only states 2..4 fit a 16000+ id")
        return None
    return rt | tag << 14


def _objimg_state_row(rt):
    """Is this RUNTIME id a state-image row (either form)?"""
    if not GamePaths(GAME).manifest()['limits'].get('objimg_state_images'):
        return False
    return rt >= OBJIMG_TAGGED or rt >= 0x4000


def objimg_runtime_id_map():
    """SCUMM obj id -> runtime SCUMM64 id (data/object_defs.json, the converter's
    two-pass rule). The .objimg sidecars are keyed by SCUMM ids (gen_object_
    patches reads OBHD/dobj), but EVERYTHING at runtime — obj_state, the
    bundles' hotspot tables, OC/EN/LS bytecode — uses the remapped ids (e.g.
    kitchen meat: SCUMM 331 -> 20). The OG index must carry the runtime id or
    objimg_draw/erase_object(id) can never find the blob (the kitchen
    pickup-no-redraw bug)."""
    sys.path.insert(0, str(TOOLS))
    import objimg_hide_mine
    return objimg_hide_mine._load_id_map(str(GP.object_defs))


def objimg_sidecar_signature(rdef):
    """{file name: [size, sha1]} of a room's .objimg sidecar and its
    room-colour variants: how the curation GUI tells which rooms changed since
    the build recorded their packed size (freemap 'shipped').  A content hash,
    not the mtime: a rebake that writes identical bytes is not a change, and
    the freemap must depend on inputs only (plan_vanilla_and_recipes.md M0)."""
    import glob as _g, hashlib as _h
    out = {}
    for p in [f"{rdef['base']}.objimg"] + sorted(_g.glob(f"{rdef['base']}.objimg.alias*")):
        if os.path.exists(p):
            with open(p, 'rb') as f:
                data = f.read()
            out[os.path.basename(p)] = [len(data), _h.sha1(data).hexdigest()]
    return out


def objimg_room_packed_bytes(rdef):
    """What one room's object images take from the pool, by the build's own
    per-room transforms (family union, cell sort, bg strip, v3 dedup) — the
    same quantity the freemap records per room, for a room whose sidecar
    changed since.  Assumes the room's v3 table finds a gap (it always has)."""
    blobs = read_objimg_blobs([rdef])
    blobs = strip_objimg_bg(sort_objimg_cells(union_family_cells(blobs, [rdef])))
    blobs, tables = dedup_objimg_bg(blobs)
    if OBJIMG_SOLID:
        blobs = solidify_objimg_cells(blobs, tables)
    return sum(sum(len(b) for _o, b in objs) + len(tables.get(sid, b'')) + 5 * len(objs)
               for sid, objs in blobs.items())


def objimg_draw_order(entries, base):
    """Sidecar entries [(scumm_obj_id, blob), ...] in SCUMM's draw order, which
    the OG index row keeps (pack_objimg) and every runtime walk of it follows
    (room entry, the live pass, the scroll-column refill).

    ScummVM loads a room's objects in their OBCD file order (resetRoomObjects)
    and drawRoomObjects paints them LAST to first, so an object early in the
    room's list ends on top.  The sidecar is sorted by id instead, which is
    wrong wherever two drawn objects share cells: room 70's ghost ship gone
    (746-748, state 1, early in the list) must cover the flag frames
    (908-919) whose last drawObject states persist across rooms, or the
    flags stay over the empty sea.  objects.json lists the room's objects in
    OBCD order (convert_room.py reads order.xml).  Synthetic planted frames
    (ids >= SYNTHETIC_OBJIMG_BASE) stand for actors, which SCUMM draws over
    every object: they go last, in their own order.  Ids the room's
    objects.json does not list keep their place ahead of the synthetics."""
    rank = {}
    try:
        with open(os.path.join(os.path.dirname(base), 'objects.json')) as f:
            od = json.load(f)
        for i, o in enumerate(od['objects'] if isinstance(od, dict) else od):
            rank.setdefault(int(o['id']), i)
    except (OSError, ValueError, KeyError, TypeError):
        return list(entries)
    real = [e for e in entries if e[0] < SYNTHETIC_OBJIMG_BASE]
    synth = [e for e in entries if e[0] >= SYNTHETIC_OBJIMG_BASE]
    known = sorted((e for e in real if e[0] in rank),
                   key=lambda e: -rank[e[0]])
    unknown = [e for e in real if e[0] not in rank]
    return unknown + known + synth


def read_objimg_blobs(room_defs):
    """scumm_id -> [(obj_id, blob_bytes), ...] from the UNCOMPRESSED .objimg
    sidecar. Each blob is a self-contained per-object record (bbox header +
    changed cells) read directly from ROM at runtime (Option A, no decompress).
    Empty v4 twins (changed_count==0) are kept — the runtime needs their bbox
    to erase that region. Object ids are translated SCUMM -> runtime here
    (objimg_runtime_id_map) so every downstream consumer (strip, OG index,
    self-check) lives in the runtime id space."""
    idm = objimg_runtime_id_map()
    blobs = {}
    import glob as _g
    for rdef in room_defs:
        path = f"{rdef['base']}.objimg"
        data = read_file_or_none(path)
        if data and len(data) > OBJIMG_EMPTY_MAX:
            # A cameo room (cameo_trim_bundle) ships only the images its
            # kept scripts can draw on this cart; any room may also drop
            # images (planted frames) that only another cart plays.
            drop = objimg_drop_ids(rdef)
            blobs[rdef['scumm_id']] = [
                (rt, blob)
                for rt, blob in ((_objimg_rt_id(idm, oid), blob)
                                 for oid, blob in objimg_draw_order(
                                     parse_objimg_sidecar(data), rdef['base'])
                                 if oid not in drop)
                if rt is not None]
        # Room-colour variants for this room's pseudo-rooms
        # (tools/graphics/gen_room_color_variants.py): keyed by the ALIAS id, so every
        # per-room transform below treats them like a room of their own;
        # merge_objimg_alias_rows then gives the alias a full index row.
        for vpath in sorted(_g.glob(f"{rdef['base']}.objimg.alias*")):
            vdata = read_file_or_none(vpath)
            if not vdata or len(vdata) <= OBJIMG_EMPTY_MAX:
                continue
            alias = vdata[2]
            blobs[alias] = [(idm.get(oid, oid), blob)
                            for oid, blob in parse_objimg_sidecar(vdata)]
            OBJIMG_ALIAS_PARENT[alias] = rdef['scumm_id']
    return blobs


# Pseudo-room -> host room for every alias that ships room-colour variant
# object images (filled by read_objimg_blobs).
OBJIMG_ALIAS_PARENT = {}


def merge_objimg_alias_rows(index):
    """Give each pseudo-room with variant object images a FULL OG index row:
    the host room's entries in order, with the variant objects pointing at
    their own blobs.  The runtime scan stops at the first real row that
    matches (objimg_draw.s @found), so a partial row would hide every other
    object; build_objimg_index then omits the alias's redirect row.  An alias
    whose variants did not all fit a gap, or whose host has no row, keeps the
    plain redirect (the variant is lost, never the room)."""
    rows = dict(index)
    for alias, parent in sorted(OBJIMG_ALIAS_PARENT.items()):
        own = {oid: (bank, off) for oid, bank, off in rows.pop(alias, [])}
        if not own or parent not in rows:
            continue
        rows[alias] = [(oid,) + own.get(oid, (bank, off))
                       for oid, bank, off in rows[parent]]
        print(f"Object images: pseudo-room {alias} has its own index row "
              f"({len(own)} room-colour variant(s) over room {parent}'s "
              f"{len(rows[parent])} objects)")
    return sorted(rows.items())


def union_family_cells(blobs, room_defs):
    """Give every member of a same-rectangle drawObject family the UNION of
    the family's cells, filling the cells a member lacks with the background.

    A blob stores only the cells where its image differs from the room
    background, and objimg_draw blits only those.  ScummVM's o5_drawObject
    un-draws the family (same x/y/w/h) and draws the new frame over the WHOLE
    rectangle; SCUMM64's family clear (gfx/conv_drawfamily.s) resets the
    siblings' state but deliberately does not erase them, relying on "the new
    frame covers the old pixels".  That fails wherever the new frame equals
    the background: the close-up talking heads' blink (room 79: 838 half-shut,
    839 shut, 841 open) — 841 IS the background, so it had 0 cells, drawing it
    painted nothing, and the eyes stayed shut.  Also a partial leak whenever a
    frame has fewer cells than the sibling it replaces.

    A missing cell's content is the background (the member's image matches it
    there, or the baker would have kept the cell), taken from a sibling's bg
    half at the same (col,row).  Families with a POSITIONED member (drawn with
    explicit x/y — the forest/hellmaze metarooms) are skipped: their cells can
    be blitted away from where the background was baked.  Runs before the cell
    sort and the bg strip, so both see ordinary v1 blobs.
    """
    sys.path.insert(0, str(TOOLS))
    import objimg_hide_mine
    positioned = objimg_hide_mine.mine().positioned
    idm = objimg_runtime_id_map()
    base_by_sid = {rdef['scumm_id']: rdef['base'] for rdef in room_defs}
    nfam = ncell = 0
    for sid, objs in blobs.items():
        base = base_by_sid.get(sid)
        oj_path = os.path.join(os.path.dirname(base), 'objects.json') if base else None
        if not oj_path or not os.path.exists(oj_path):
            continue
        with open(oj_path) as f:
            oj = json.load(f)
        by_rect = {}
        for o in (oj['objects'] if isinstance(oj, dict) else oj):
            by_rect.setdefault((o['x'], o['y'], o['width'], o['height']),
                               []).append(idm.get(int(o['id']), int(o['id'])))
        index = {oid: i for i, (oid, _) in enumerate(objs)}
        for ids in by_rect.values():
            ids = [oid for oid in ids if oid in index]
            if len(ids) < 2 or any(oid in positioned for oid in ids):
                continue
            cells = {}          # oid -> {(col,row): 22-B cell}
            for oid in ids:
                blob = objs[index[oid]][1]
                (cc,) = struct.unpack_from('<H', blob, 4)
                assert len(blob) == 6 + 22 * cc, \
                    f"objimg blob size mismatch: room {sid} obj {oid}"
                cells[oid] = {(blob[6 + 22 * i], blob[7 + 22 * i]):
                              blob[6 + 22 * i: 6 + 22 * (i + 1)]
                              for i in range(cc)}
            bg = {}             # (col,row) -> 10-B bg half, agreed by all
            for oid in ids:
                for pos, cell in cells[oid].items():
                    prev = bg.setdefault(pos, cell[12:22])
                    assert prev == cell[12:22], \
                        f"room {sid} family {ids}: siblings disagree on the " \
                        f"background at cell {pos}"
            headers = {objs[index[oid]][1][:4] for oid in ids}
            assert len(headers) == 1, \
                f"room {sid} family {ids}: members have different bboxes"
            added = False
            for oid in ids:
                missing = sorted(set(bg) - set(cells[oid]))
                if not missing:
                    continue
                added = True
                ncell += len(missing)
                for pos in missing:
                    cells[oid][pos] = bytes(pos) + bg[pos] + bg[pos]
                blob = objs[index[oid]][1]
                objs[index[oid]] = (oid, blob[:4]
                                    + struct.pack('<H', len(cells[oid]))
                                    + b''.join(cells[oid][p]
                                               for p in sorted(cells[oid])))
            nfam += added
    print(f"objimg family union: {nfam} drawObject families padded with "
          f"{ncell} background cells (a frame equal to the background must "
          f"still cover its siblings)")
    return blobs


def sort_objimg_cells(blobs):
    """Sort every blob's cells by (col,row).

    The runtime's mode-1 (scroll-refill single-column) scan in
    gfx/objimg_draw.s STOPS at the first cell whose col exceeds the filter
    column, so it visits only the cells left of / at the filter instead of
    the whole blob (bar col 20: 375 -> 165 cells, tools/graphics/objimg_stats.py).
    That early-stop is SOUND ONLY IF cells are col-sorted — this function
    is the enforcement point.  Sorting is safe: cells within one object are
    unique (col,row) patches, and every other consumer (modes 0/2/3 draw or
    erase, the RA driver's planted bitmaps aside — different format) blits
    all cells order-independently.  Done at pack time so sidecars already
    on disk (row-major from gen_object_patches.py diff order, incl. the
    synthetic actor blobs) are covered without regeneration; runs BEFORE
    strip_objimg_bg, which preserves cell order.  gen_object_patches.py
    also emits col-sorted going forward — this stays as the invariant
    gate either way.
    """
    resorted = 0
    for sid, objs in blobs.items():
        out = []
        for oid, blob in objs:
            (cc,) = struct.unpack_from('<H', blob, 4)
            assert cc & 0x8000 == 0, \
                f"unexpected v2 blob on disk: room {sid} obj {oid}"
            assert len(blob) == 6 + 22 * cc, \
                f"objimg blob size mismatch: room {sid} obj {oid}"
            cells = [blob[6 + 22 * i: 6 + 22 * (i + 1)] for i in range(cc)]
            scells = sorted(cells, key=lambda c: (c[0], c[1]))
            if scells != cells:
                resorted += 1
            out.append((oid, blob[:6] + b''.join(scells)))
        blobs[sid] = out
    print(f"objimg cell sort: {resorted} blobs re-sorted to (col,row) order "
          f"(mode-1 early-stop invariant)")
    return blobs


def strip_objimg_bg(blobs):
    """v2 no-bg strip (bg-half reclaim).

    A blob cell is 22 B = col,row | object{bitmap[8],screen,color} = 10 B |
    background{...} = 10 B. The background half is read ONLY when a script
    hides the object (setState state&$0F==0): objimg_erase_object blits it
    at the baked cells, objimg_erase_object_at (positioned objects) at the
    RoomObject position. The hide-miner (tools/build/objimg_hide_mine.py) walks
    the CONVERTED bytecode (scripts.json incl. OC verbs — the IR corpus is
    incomplete, see the miner's docstring; door Close verbs live only in OC)
    plus the global-script IR, and proves which objects NO shipped bytecode
    can ever hide — park-pair hides (DRAW_OBJECT off-room + SETSTATE 0, the
    forest metaroom's per-entry parks) are exempt, since their positioned
    erase no-ops in the column filter (Slice B; see the miner's docstring).
    For never-hidden objects, drop the 10 background bytes per cell and set
    bit 15 of changed_count (the v2 flag objimg_draw.s keys the 12 B cell
    stride and the erase no-op on). Synthetic anim frames (id >= 1000, erased
    by the RA driver) and empty blobs are never stripped; rooms with a local
    OP_SETSTATE_VAR hide (object unknowable — bar mugs, village street) are
    excluded wholesale. Sidecars on disk keep the full 22 B cells — the strip
    happens at pack time only, and the miner re-runs every build (it FAILS
    the build if a GLOBAL dynamic hide ever appears, which would make the
    strip unsound everywhere).
    """
    # game.json "objimg_bg_strip": false -- a game whose global scripts hide
    # an object chosen at run time (Zak's SC_32, called with variable
    # arguments from room 11) cannot be stripped anywhere; keep every
    # background half instead of failing.  Default true: the miner's
    # assert below stays the guard for every other game.
    if GamePaths(GAME).manifest().get('objimg_bg_strip', True) is False:
        print("Objimg bg strip: off (game.json objimg_bg_strip)")
        return blobs
    sys.path.insert(0, str(TOOLS))
    import objimg_hide_mine
    m = objimg_hide_mine.mine()
    m.assert_strippable()

    stripped = saved = 0
    for sid, objs in blobs.items():
        if not m.room_strippable(sid):
            # a room-local OP_SETSTATE_VAR hide can erase ANY object of this
            # room — none may lose its background half
            continue
        out = []
        for oid, blob in objs:
            (cc,) = struct.unpack_from('<H', blob, 4)
            # oid < 58 (MAX_OBJECTS): the obj_state-tracked set — pickupable /
            # owner-mutable objects. Their state changes outside SETSTATE
            # bytecode (obj_pickup's putState(1), obj_drop's putState(0)), so
            # the SETSTATE mine alone cannot prove they are never erased —
            # always keep their bg half. Also keeps dynamic OP_PICKUP_VAR /
            # OP_SETOWN_VAR sound (ids >= 58 have no owner storage).
            # An extra state image is never erased: the base record does that.
            if not _objimg_state_row(oid) and (
                    oid < 58 or oid >= SYNTHETIC_OBJIMG_BASE or cc == 0
                    or not m.never_hidden(oid)):
                out.append((oid, blob))
                continue
            assert len(blob) == 6 + 22 * cc, \
                f"objimg blob size mismatch: room {sid} obj {oid}"
            v2 = bytearray(blob[:4])
            v2 += struct.pack('<H', cc | 0x8000)          # v2 flag = bit 15
            for c in range(cc):
                base = 6 + 22 * c
                v2 += blob[base:base + 12]                 # col,row + object half
            out.append((oid, bytes(v2)))
            stripped += 1
            saved += len(blob) - len(v2)
        blobs[sid] = out
    print(f"objimg bg strip: {stripped} never-hidden objects -> v2 no-bg "
          f"({saved} B saved; {len(m.hidden)} hideable objects keep bg; "
          f"rooms excluded for local dynamic hides: "
          f"{sorted(m.dynamic_rooms) or 'none'})")
    return blobs


# ---- objimg cell formats (changed_count flag bits; gfx/objimg_draw.s) -------
# The u16 at blob offset 4 is the cell count with the top bits stolen as format
# flags, so a cell count must stay clear of them (asserted below).
OBJIMG_V2_FLAG = 0x8000     # no-bg cells (12 B); erase is a no-op
OBJIMG_V3_FLAG = 0x4000     # bg half replaced by an index into the room table
OBJIMG_V3_IDX2 = 0x2000     # v3 only: the index is 2 bytes, not 1
OBJIMG_SOLID_FLAG = 0x1000  # a solid-cell section follows
OBJIMG_CC_MAX  = 0x1000     # cell counts must stay below the lowest flag bit
OBJIMG_SOLID = True         # pack solid cells (8 equal bitmap bytes) as 1 fill byte
OBJIMG_SOLID_MAX = 255      # solid cells per blob (u8 count); extras stay normal


def objimg_v3_reconstruct(blob, table):
    """Rebuild the pre-dedup v1 blob from a v3 blob + its room table.

    This is the v3 byte-identity gate, and it mirrors exactly what
    gfx/objimg_draw.s resolves at runtime — if the two ever disagree the build fails here rather than shipping a corrupt erase.
    """
    (cc,) = struct.unpack_from('<H', blob, 4)
    assert cc & OBJIMG_V3_FLAG, "not a v3 blob"
    w = 2 if cc & OBJIMG_V3_IDX2 else 1
    n = cc & (OBJIMG_CC_MAX - 1)
    out = bytearray(blob[:4]) + struct.pack('<H', n)
    stride = 12 + w
    for c in range(n):
        base = 9 + stride * c
        out += blob[base:base + 12]                      # col,row + object half
        idx = (blob[base + 12] if w == 1
               else struct.unpack_from('<H', blob, base + 12)[0])
        out += table[idx * 10:idx * 10 + 10]             # bg half from the table
    return bytes(out)


def _objimg_geom(blob):
    """-> (n, flags, hdr, stride, w) of a packed blob: normal-section cell count,
    the flag bits of the u16 at offset 4, the header length (6, or 9 for v3,
    before any solid extension), the normal cell stride and the v3 index
    width (0 when not v3)."""
    (raw,) = struct.unpack_from('<H', blob, 4)
    flags = raw & ~(OBJIMG_CC_MAX - 1) & 0xFFFF
    n = raw & (OBJIMG_CC_MAX - 1)
    if flags & OBJIMG_V2_FLAG:
        return n, flags, 6, 12, 0
    if flags & OBJIMG_V3_FLAG:
        w = 2 if flags & OBJIMG_V3_IDX2 else 1
        return n, flags, 9, 12 + w, w
    return n, flags, 6, 22, 0


def objimg_blob_len(blob):
    """Bytes a packed blob occupies (blob may run past its end — the gate reads
    it out of a whole bank)."""
    n, flags, hdr, stride, _w = _objimg_geom(blob)
    if not flags & OBJIMG_SOLID_FLAG:
        return hdr + n * stride
    cnt = blob[hdr + 2]
    return hdr + 3 + n * stride + cnt * (stride - 7)


def objimg_unpack(blob, table=None):
    """One decoder for every packed format -> the blob as strip_objimg_bg left
    it (v1 22-byte cells, or v2 12-byte cells): the solid section expanded and
    merged back in (col,row) order, v3 bg indices resolved through the room
    `table`.  Mirrors gfx/objimg_draw.s; the build gates compare against it."""
    n, flags, hdr, stride, w = _objimg_geom(blob)
    pos = hdr
    cells = []
    solid = []
    if flags & OBJIMG_SOLID_FLAG:
        (off,) = struct.unpack_from('<H', blob, hdr)
        cnt = blob[hdr + 2]
        sst = stride - 7
        spos = hdr + off
        for i in range(cnt):
            c = blob[spos + sst * i:spos + sst * (i + 1)]
            solid.append(c[0:2] + c[2:3] * 8 + c[3:5] + c[5:])
        pos = hdr + 3
    cells = [blob[pos + stride * i:pos + stride * (i + 1)] for i in range(n)]
    cells = sorted(cells + solid, key=lambda c: (c[0], c[1]))
    if w:
        assert table is not None, "v3 blob needs its room table"
        out = []
        for c in cells:
            idx = c[12] if w == 1 else struct.unpack_from('<H', c, 12)[0]
            out.append(c[:12] + table[idx * 10:idx * 10 + 10])
        cells = out
    keep = flags & OBJIMG_V2_FLAG
    return bytes(blob[:4]) + struct.pack('<H', len(cells) | keep) + b''.join(cells)


def solidify_objimg_cells(blobs, tables):
    """Solid cells in their own section.

    A cell whose 8 bitmap bytes are equal (an all-$00 or all-$FF patch: the
    forest, the mansion) stores the byte once.  Lossless: the runtime writes
    it 8 times.  Solid cells move to a second (col,row)-sorted section with a
    fixed stride, so the scroll-refill skip loop keeps its cost:

        blob  : header (6, or 9 for v3) with changed_count | SOLID |
                solid_off u16, solid_cnt u8 | normal cells | solid cells
                (solid_off counts from the extension's first byte)
        solid : col,row, fill, screen, colour [, bg[10] v1 | idx[w] v3]
                = the normal cell minus 7 bytes

    Runs on the packed blobs (after the bg strip, the v3 dedup and the table
    pointer patch, which only writes header bytes 6-8).  A blob without a
    solid cell is left byte-identical.  Gate: every blob unpacks to its input."""
    conv = saved = 0
    for sid in sorted(blobs):
        out = []
        for oid, blob in blobs[sid]:
            n, flags, hdr, stride, w = _objimg_geom(blob)
            if n == 0 or flags & OBJIMG_SOLID_FLAG:
                out.append((oid, blob))
                continue
            cells = [blob[hdr + stride * i:hdr + stride * (i + 1)] for i in range(n)]
            normal, solid = [], []
            for c in cells:
                if len(solid) < OBJIMG_SOLID_MAX and c[2:10] == c[2:3] * 8:
                    solid.append(c)
                else:
                    normal.append(c)
            if not solid:
                out.append((oid, blob))
                continue
            b = bytearray(blob[:4])
            b += struct.pack('<H', len(normal) | flags | OBJIMG_SOLID_FLAG)
            b += blob[6:hdr]
            b += struct.pack('<HB', 3 + stride * len(normal), len(solid))
            for c in normal:
                b += c
            for c in solid:
                b += c[0:3] + c[10:12] + c[12:]
            b = bytes(b)
            assert len(b) == objimg_blob_len(b) == len(blob) + 3 - 7 * len(solid)
            t = tables.get(sid)
            if w:
                ok = objimg_unpack(b, t) == objimg_unpack(blob, t)
            else:
                ok = objimg_unpack(b) == blob
            assert ok, (f"solid-cell gate FAILED: room {sid} obj {oid} does not "
                        f"unpack to its input")
            out.append((oid, b))
            conv += 1
            saved += len(blob) - len(b)
        blobs[sid] = out
    print(f"objimg solid cells: {conv} blobs carry a solid section "
          f"({saved} B saved)")
    return blobs


def dedup_objimg_bg(blobs):
    """v3 background dictionary.

    Every cell that still carries a background half after strip_objimg_bg holds
    the CLEAN ROOM content for its own cell (compute_record composites onto the
    clean bg and stores the clean cell), so two cells with identical clean-room
    content have byte-identical bg halves no matter where they sit.  Within one
    room they repeat heavily: the union-cell rebake (rebake_anim_frames, the
    shimmer fix) forces every frame of an animation to carry the
    group's FULL changed-cell union, so the static cells of a cycle repeat once
    per frame — 128 anim frame blobs on 2026-08-14, the growing mass.

    Replace the inline 10-byte bg half with an index into a per-room table:

        v3 blob : col0,row0,cols,rows | cc|V3[|IDX2] u16 |
                  table_bank u8, table_off u16 | cells...      (9-byte header)
        v3 cell : col,row, bitmap[8], screen, color, idx[w]        (12+w B)
        table   : { bg_bitmap[8], bg_screen, bg_color } x n     (10 B each)

    The DRAW half stays inline, so a v3 cell is byte-for-byte a v2 cell with an
    index appended — the draw path needs no new code (plan §5: keep the hot
    path inline, only the erase learns the table).

    Placement is the caller's job: the table goes into a bank gap and its
    {bank,offset} is patched into every referencing blob afterwards
    (patch_objimg_v3_pointers).  Until then the pointer bytes are zero.

    A room converts only if it comes out SMALLER including its own table, so a
    room whose bg halves are all distinct is left untouched.

    Returns (blobs, tables{scumm_id: table_bytes}); rooms that do not convert
    keep their v1 blobs.
    """
    tables = {}
    conv_rooms = conv_blobs = saved = 0
    for sid in sorted(blobs):
        # Candidates: blobs that still carry a bg half (not v2) and have cells.
        # Empty blobs (cc == 0) are kept for their bbox and have nothing to
        # dedup; v2 blobs already dropped their bg.
        cand = []
        for oid, blob in blobs[sid]:
            (cc,) = struct.unpack_from('<H', blob, 4)
            if cc & OBJIMG_V2_FLAG or cc == 0:
                continue
            assert cc < OBJIMG_CC_MAX, (
                f"room {sid} obj {oid}: {cc} cells collides with the objimg "
                f"format flag bits (max {OBJIMG_CC_MAX - 1})")
            assert len(blob) == 6 + 22 * cc, \
                f"objimg blob size mismatch: room {sid} obj {oid}"
            cand.append((oid, blob, cc))
        if not cand:
            continue
        # Per-room dictionary, in first-seen order (deterministic: blobs are
        # walked in sidecar order and cells in packed (col,row) order).
        order = {}
        for _oid, blob, cc in cand:
            for c in range(cc):
                base = 6 + 22 * c
                bg = blob[base + 12:base + 22]
                if bg not in order:
                    order[bg] = len(order)
        n = len(order)
        if n > 65535:
            continue
        w = 1 if n <= 256 else 2
        before = sum(len(b) for _o, b, _c in cand)
        after = sum(9 + (12 + w) * cc for _o, _b, cc in cand) + n * 10
        if after >= before:
            continue                      # all-distinct room: v1 is cheaper
        table = b''.join(order)           # dict preserves insertion order
        assert len(table) == n * 10
        flag = OBJIMG_V3_FLAG | (OBJIMG_V3_IDX2 if w == 2 else 0)
        rewritten = {}
        for oid, blob, cc in cand:
            b = bytearray(blob[:4])
            b += struct.pack('<H', cc | flag)
            b += b'\x00\x00\x00'          # table_bank, table_off — patched later
            for c in range(cc):
                base = 6 + 22 * c
                b += blob[base:base + 12]                # col,row + object half
                idx = order[blob[base + 12:base + 22]]
                b += bytes((idx,)) if w == 1 else struct.pack('<H', idx)
            b = bytes(b)
            assert objimg_v3_reconstruct(b, table) == blob, (
                f"v3 dereference gate FAILED: room {sid} obj {oid} does not "
                f"reconstruct to its pre-dedup bytes")
            rewritten[oid] = b
        blobs[sid] = [(oid, rewritten.get(oid, blob))
                      for oid, blob in blobs[sid]]
        tables[sid] = table
        conv_rooms += 1
        conv_blobs += len(cand)
        saved += before - after
    print(f"objimg bg dedup: {conv_blobs} blobs in {conv_rooms} rooms -> v3 "
          f"({saved} B saved; {len(tables)} room tables, "
          f"{sum(len(t) for t in tables.values())} B)")
    return blobs, tables


def patch_objimg_v3_pointers(blobs, table_place):
    """Write each placed room table's {bank, offset} into every v3 blob of that
    room.  Runs after the tables are packed, before the blobs are."""
    for sid, (bank, off) in table_place.items():
        out = []
        for oid, blob in blobs[sid]:
            (cc,) = struct.unpack_from('<H', blob, 4)
            if cc & OBJIMG_V3_FLAG:
                b = bytearray(blob)
                b[6] = bank
                struct.pack_into('<H', b, 7, off)
                blob = bytes(b)
            out.append((oid, blob))
        blobs[sid] = out
    # No v3 blob may reach the cart pointing at an unplaced table — its erase
    # would blit whatever lives at bank 0 offset 0 over the room.  Rooms whose
    # table found no gap were reverted to v1 by the caller BEFORE this runs, so
    # any survivor here is a wiring bug, not a capacity problem.
    for sid, objs in blobs.items():
        for oid, blob in objs:
            (cc,) = struct.unpack_from('<H', blob, 4)
            if (cc & OBJIMG_V3_FLAG) and sid not in table_place:
                raise AssertionError(
                    f"room {sid} obj {oid} is v3 but its bg table was never "
                    f"placed — unpatched table pointer would corrupt the erase")


def _label_font_glyphs(font, n):
    """Lay the top recipe's label_font_glyphs.txt over the label charset.

    The label renderer (game/ui_verbimg.s svc_glyph) puts SCUMM pixel x on
    fat pixel x>>1, so neighbouring pixels of the original 320-px charset
    merge.  The glyph file is in ui_font.txt's format (gen_ui_font.parse_font),
    drawn in fat pixels: each one is doubled here, so the halving gives it
    back exactly.  A glyph row holds 8 SCUMM pixels: at most 4 fat pixels of
    ink.  Codes the file does not name keep the charset's own glyph."""
    path = GamePaths().recipe_file('label_font_glyphs.txt')
    if not path.exists():
        return font
    sys.path.insert(0, str(TOOLS / 'graphics'))
    import gen_ui_font
    font = bytearray(font)
    for idx, (bits, adv, width) in gen_ui_font.parse_font(str(path)).items():
        code = gen_ui_font.index_to_code(idx)
        if code >= n:
            raise ValueError(f"{path}: code {code:#x} is past the charset's {n} glyphs")
        if width > 4:
            raise ValueError(f"{path}: glyph {code:#x}: a label glyph has at most 4 fat px of ink")
        font[6 + code] = adv * 2
        for r, b in enumerate(bits):
            row = 0
            for k in range(4):
                if b & (0x80 >> k):
                    row |= 0xC0 >> (2 * k)
            font[6 + n + 8 * code + r] = row
    print(f"Label font: {path.name} over the charset")
    return bytes(font)


def _subtract_range(gaps, bank, start, end):
    """Remove the byte range [start,end) of `bank` from the gap list."""
    out = []
    for gb, gs, gl in gaps:
        ge = gs + gl
        if gb != bank or end <= gs or start >= ge:
            out.append((gb, gs, gl))
            continue
        if gs < start:
            out.append((gb, gs, start - gs))     # head before the cut
        if end < ge:
            out.append((gb, end, ge - end))      # tail after the cut
    return out


def pack_objimg(room_objs, free_ranges):
    """Pack each OBJECT's blob WHOLE into one gap (best-fit) so the runtime can
    read it directly from ROM via a single bank-switch — no decompression, no
    cross-bank object.

    `room_objs` is {scumm_id: [(obj_id, blob_bytes), ...]} (from the
    uncompressed sidecars). `free_ranges` is the authoritative free map from
    build_all_room_chips (space above each bank's high-water mark) minus any
    reserved regions.

    Returns (writes, index, skipped, shared) where
      writes  = [(bank, offset, bytes), ...]                 (apply into banks)
      index   = [(scumm_id, [(obj_id, bank, offset), ...]), ...] sorted by id;
                objects in each room kept in the sidecar's original order.
      skipped = [(scumm_id, obj_id, size), ...] objects that did not fit
                (graceful degradation; excluded from the index).
      shared  = {(scumm_id, obj_id), ...} objects whose blob is byte-identical
                to one already placed: their OG entry points at that copy and
                nothing is written for them.

    Identical blobs are stored ONCE.  A blob is read-only and self-contained
    (a v3 blob's table pointer is part of its bytes, so equal bytes decode
    against the same table), and the runtime keys everything on the object
    id, never on the blob address, so two OG entries may share one offset.
    Planted runs repeat frames (a delta key equal to the rest pose, a cycle
    that returns to an earlier frame): Loom cart 2 had ~14 KB raw of them
    (2026-12-13).  The assembled-cart gate decodes every entry, shared or
    not, so a wrong share fails the build.
    """
    gaps = sorted(free_ranges, key=lambda g: -g[2])

    writes = []
    placed = {}                             # scumm_id -> {obj_id: (bank, off)}
    skipped = []
    by_bytes = {}                           # blob bytes -> (bank, off)
    shared = set()
    # Largest object first so big blobs claim the big gaps before fragmentation.
    work = []
    for sid, objs in room_objs.items():
        for oid, blob in objs:
            work.append((sid, oid, blob))
    work.sort(key=lambda t: (-len(t[2]), t[0], t[1]))
    for sid, oid, blob in work:
        n = len(blob)
        hit = by_bytes.get(bytes(blob))
        if hit is not None:
            placed.setdefault(sid, {})[oid] = hit
            shared.add((sid, oid))
            continue
        # Best-fit: smallest gap that still fits the whole object.
        best = None
        for gi, (bank, start, length) in enumerate(gaps):
            if length >= n and (best is None or length < gaps[best][2]):
                best = gi
        if best is None:
            # No single gap holds this object. Skip it (graceful degradation)
            # rather than crash the build or risk unsafe $FF overwrites. Loudly
            # reported by the caller; excluded from the index.
            skipped.append((sid, oid, n))
            continue
        bank, start, length = gaps[best]
        writes.append((bank, start, blob))
        placed.setdefault(sid, {})[oid] = (bank, start)
        by_bytes[bytes(blob)] = (bank, start)
        gaps[best] = (bank, start + n, length - n)
        gaps.sort(key=lambda g: -g[2])

    # Emit per-room object lists in the sidecar's original order (preserves the
    # room object-table order, useful for future draw/z-ordering).
    index = []
    for sid in sorted(placed):
        ordered = [(oid, placed[sid][oid][0], placed[sid][oid][1])
                   for oid, _ in room_objs[sid] if oid in placed[sid]]
        index.append((sid, ordered))
    return writes, index, skipped, shared


def load_objimg_default_on(dobj_xml=None):
    if dobj_xml is None:
        dobj_xml = str(GP.dobj_xml)
    """Set of scumm_obj_ids drawn at room entry — the objects whose GENUINE
    ScummVM state is nonzero (ScummVM v4 draws iff `state & 0xF`, object.cpp
    drawRoomObjects). Keeps "which objects are on" in DATA, not the engine.

    NIBBLE CAVEAT (the over-draw fix): scummpacker and ScummVM put
    owner/state on OPPOSITE nibbles of the index byte and are exactly swapped:
      scummpacker blockobjectindexes.py:16-17  owner=(b&0xF0)>>4   state=b&0x0F
      ScummVM     resource_v4.cpp:267-268       owner=b&0x0F        state=b>>4
    So dobj.xml's <state> is actually ScummVM's *owner* (=15 for 938 objs, junk
    for drawing) and dobj.xml's <owner> is the GENUINE state. Read <owner>.
    For MI1 the genuine state is 0 for all objects except one (711) — i.e. at
    game start everything is hidden and scripts reveal objects via setState.

    dobj.xml <id>N</id> holds object N-1's data (the extractor off-by-one, same
    correction as class_alloc/build_class_table)."""
    import xml.etree.ElementTree as ET
    out = set()
    try:
        root = ET.parse(dobj_xml).getroot()
    except Exception as e:
        print(f"  !! objimg default-state: could not read {dobj_xml} ({e}); "
              f"all objects treated as default-OFF")
        return out
    for e in root.findall('object-entry'):
        sid = int(e.find('id').text) - 1
        st = e.find('owner')            # <owner> = genuine ScummVM state (swap)
        if sid >= 1 and st is not None and int(st.text) != 0:
            out.add(sid)
    return out


def load_presence_gated_objs():
    """Synthetic obj ids owned by the actor-presence hook: actor_obj_map.json
    entries flagged "presence": true (runtime obj ids by construction — the
    same raw value build_room.py packs into the bundle's actor_obj table).
    The engine reveals/hides these from putActorInRoom via the object-state
    pipeline (drain_putact.s), so build_objimg_index must NOT force them
    default-ON."""
    mappings = GP.actor_obj_map()
    return {e['obj_id'] for entries in mappings.values() for e in entries
            if e.get('presence')}


def build_objimg_index(index, default_on, anim_off=None, presence_gated=None):
    """Serialize the room->objects lookup (Option A: per-object direct map).
    Little-endian.

    OBJIMG_INDEX_MAGIC
    per room:
      scumm_id  u8
      num_objs  u8
      num_objs x { obj_id u16 | flags_bank u8 | offset u16 }
    terminator: scumm_id = 0

    `flags_bank` low 6 bits = EF bank (0..63); bit 7 = default-ON (draw at room
    entry, from DOBJ <state>); bit 6 = a state-image row (OBJIMG_TAGGED). `offset` is the combined
    16K-window offset (ROML 0..8191 -> $8000+off; ROMH 8192..16383 ->
    $A000+(off-8192)). The runtime maps `bank` in 16K mode and reads the
    object's self-describing blob directly from ROM at $8000+offset. No size is
    stored — the blob's changed_count gives its length.
    """
    data = bytearray(OBJIMG_INDEX_MAGIC)
    # ALIAS REDIRECT rows first: {alias u8, $FF, parent u8} for every metaroom
    # pseudo-room whose parent has objimg objects. The runtime room scan
    # (objimg_draw.s @scan_ok) retargets its room id at the parent's on match
    # — without this, entering forest pseudo-room 201..220 found no OG row and
    # every piece blit no-op'd (the fully-black forest). $FF can
    # never be a real num_objs (num_objs is a u8; $FF is reserved for this row
    # type, so a room may carry up to 254 objects).
    # An alias with its OWN row (room-colour variants, merge_objimg_alias_rows)
    # must not also redirect: the redirect would retarget it to the parent.
    rooms_with_objs = {sid for sid, _ in index}
    for parent, aliases in sorted(load_alias_map().items()):
        if parent in rooms_with_objs:
            for alias in sorted(set(aliases) - rooms_with_objs):
                data += struct.pack('<BBB', alias & 0xFF, 0xFF, parent & 0xFF)
    for scumm_id, objs in index:
        # num_objs is a u8 AND the runtime's row skip is `2 + num*5` — see the
        # 16-bit skip in objimg_draw.s @real_row.  Anything that does not fit
        # the byte would make the scan derail into this room's object entries
        # and silently orphan every LATER room's objects (the door
        # bug, when room 28 grew to 52).  Fail the build instead.
        if len(objs) > 0xFF:
            raise ValueError(
                f"room {scumm_id} has {len(objs)} objimg objects — the index "
                f"row's num_objs is a u8 (max 255). Bake fewer synthetic "
                f"frames into this room.")
        data += struct.pack('<BB', scumm_id & 0xFF, len(objs))
        for obj_id, bank, offset in objs:
            assert bank <= 0x3F, f"bank {bank} exceeds 6-bit objimg index field"
            # Synthetic actor-bitmap objects (id >= SYNTHETIC_OBJIMG_BASE, baked
            # by tools/graphics/gen_actor_patches.py) are not real SCUMM objects and have
            # no dobj.xml/obj_state entry, so they are forced DEFAULT-ON: the
            # object-image runtime draws them at room entry (objimg_draw_room)
            # and repaints them on coarse scroll (objimg_draw_column mode 1),
            # exactly like the ambient pirate objects.
            # EXCEPTION: presence-gated synthetics (actor_obj_map.json
            # "presence" entries) are revealed/hidden by the engine's
            # putActorInRoom hook through the object-state pipeline
            # (drain_putact.s) — forcing
            # them ON would repaint them in game states where the placing
            # script removed the actor (the deserted-bar pirates tableau).
            default = obj_id in default_on or (
                SYNTHETIC_OBJIMG_BASE <= obj_id < OBJIMG_POOL_BASE
                and obj_id not in (presence_gated or ()))
            # Planted-bitmap animation frames (past the first) and the static obj
            # an animation replaces are driver-controlled → force default-OFF.
            if anim_off and obj_id in anim_off:
                default = False
            flags_bank = (bank & 0x3F) | (0x80 if default else 0)
            if obj_id >= OBJIMG_TAGGED:
                flags_bank |= 0x40      # a state-image row (_objimg_state_tag)
            data += struct.pack('<HBH', obj_id & 0xFFFF, flags_bank, offset)
    data.append(0)  # terminator
    return bytes(data)


# =============================================================================
# NPC costume pool (actor/costume Slice 4): a per-COSTUME deduplicated frame
# pool packed into the same reclaimable cart space as object images, read at
# render time by the runtime costume loader (sprite_rom.s), generalizing the
# fixed ego region.  Each pooled costume = 4 dirs x (1 stand + 6 walk) = 28
# frames x 128 B (upper64+lower64) = 3584 B, packed WHOLE into one bank's gap so
# the runtime maps one bank and reads any frame at $8000+offset+frame*128.
# The "CP" index (costume_id -> spr_colour, bank, offset) lives in bank 8 ROMH,
# clear of the "OG" object-image index.  Which costumes to bake comes from
# data/actor_config.json (sprite-role actors) — game-agnostic engine, data-
# driven selection.
# =============================================================================
CP_INDEX_OFF = 0x0400                       # bank 8 ROMH offset (=$A400): past the
                                            # column index, below SQ (which follows it); it sat at
                                            # $1B00 until the OG index needed that page
CP_INDEX_MAGIC = b'CP'
# AC table: (room, actor) -> costume_id for sprite-role NPCs, so the runtime
# resolves an NPC slot's costume from ROM (zero persistent RAM) — read at
# render time, scanned for (current_room, slot_actor).  Lives past the OG index
# in bank 8 ROMH.  Per-(room,actor) keying handles actors that wear different
# costumes in different rooms.  Engine twin: sprite_rom.s AC_TABLE.
AC_INDEX_OFF = 0x1D00                       # bank 8 ROMH offset (=$BD00)
AC_INDEX_MAGIC = b'AC'
# CI table: costume -> cx_off (offset of its CX header) for curated sprite
# costumes.  Kept SEPARATE from CP so an un-curated build emits nothing here
# and stays byte-identical to a cart without curation (the CP row and its 5-byte runtime reader are untouched).
# In the top page of bank 8 ROMH, after the verb-image and charset pointers
# ($BF00-$BF05).  AC gets two pages ($BD00-$BEFF, 169 rows): a metaroom
# repeats its rows under every alias, so the forest's two actors alone are 42
# rows, and one page (84 rows) ran out in October 2026.  AC sat at $BC00 and CI
# at $BE00 until 2026-10-31, when the OG index (5 B per object) needed $BC00's
# page.  Engine twin: sprite_rom.s CI_TABLE.
CI_INDEX_OFF = 0x1F08                       # bank 8 ROMH offset (=$BF08)
# Verb-image catalog pointer {bank u8, addr u16} (plan_loom_ega_v3.md M5.1) at
# $BF00, the charset pointer at $BF03; the catalog index itself is packed into
# free space.
VI_PTR_OFF = 0x1F00                         # bank 8 ROMH offset (=$BF00)
CI_INDEX_MAGIC = b'CI'
NPC_POOL_FRAMES_PER_DIR = 1 + 6             # stand + 6 walk (no talk in v1)
NPC_POOL_BLOB_SIZE = 4 * NPC_POOL_FRAMES_PER_DIR * 128   # 3584 B

# RC table: (costume, chore) -> render class for the sprite<->bitmap actor switch
# Built from actor_config.json's render_classes block. The engine draw loop resolves an actor's
# backend by (costume, current chore) at render time — game-agnostic, data-
# driven. Lives in bank 8 ROMH between the column index (<512 B at $A000) and the
# OG index ($B000), so it shares no space with CP/AC/OG.
RC_INDEX_OFF = 0x0800                       # bank 8 ROMH offset (=$A800)
RC_INDEX_MAGIC = b'RC'
RC_CLASS_CODE = {'SPRITE': 0, 'BITMAP_PLANTED': 1, 'BIGSPRITE': 2, 'OPAQUE_BLOB': 3}

# RA table: planted-bitmap actor animations (sprite<->bitmap switch Slice 2c).
# Each entry names a cycle of consecutive synthetic objimg objects (baked by
# gen_actor_patches.py --animations from data/actor_animations.json) that the
# engine driver plays. Lives in bank 8 ROMH between RC ($A800) and OG ($B000).
RA_INDEX_OFF = 0x0A00                       # bank 8 ROMH offset (=$AA00)
RA_INDEX_MAGIC = b'RA'

# SQ table: the frame sequences a kind-2 RA row plays (planted actors as live
# SCUMM actors).  Lives in bank
# 8 ROMH right after the CP index (from $A400), below RC ($A800).  The engine
# never names its base: it reaches each run through the RA row's sq_addr, so
# main() starts it where this cart's CP index ends (it sat at a fixed $A600,
# 84 rows, until room 64's dig took row 85).  SQ_INDEX_OFF is only
# the default for callers that build the table without a CP index (tests).
# Format in tools/graphics/planted_sequences.py.
SQ_INDEX_OFF = 0x0600                       # bank 8 ROMH offset (=$A600)
SQ_ROMH_ADDR = 0xA000 + SQ_INDEX_OFF

# RS table: per-room actor SCALE, the perspective ("the figure shrinks as it
# walks upstage") that SCUMM drives from ROOM data rather than from scripts.
# Two original blocks feed it:
#   * each walkbox carries a 16-bit scale (Box.old.scale, ScummVM boxes.cpp):
#     a literal 1..255, or bit15 set meaning "take my scale from ramp slot
#     (scale & 0x7FFF)"
#   * the room's ramp slots live in its SCAL block — spelled 'SA' in the v4
#     small-header format (newTag2Old, ScummVM resource.cpp) — as
#     {scale1, y1, scale2, y2} quadruples, a linear scale-by-Y ramp.
# The build resolves both onto the tier ladder so the runtime never divides:
# each ramp becomes Y BREAKPOINTS (the Y at which the ramp crosses each tier
# boundary, ascending scale with Y), and each box becomes one byte.
#   'RS' | ver | n_rooms | per room:
#        room | n_boxes | n_ramps | ramp[n_ramps] | box_tier[n_boxes]
#   ramp: 3 Y breakpoints ASCENDING, then a direction byte — 0 = scale grows
#   with Y (tier = 3 - breakpoints_passed), 1 = scale falls with Y (tier =
#   breakpoints_passed).  Both occur in MI1.
#   box_tier: 0..3 = fixed tier index; 0x80|slot = evaluate ramp `slot` at the
#   actor's Y.  A room with no scaled box is omitted entirely (lookup miss =
#   tier 0 = today's rendering).
# Lives in the RA -> OG gap in bank 8 ROMH.  ($AC00 here is bank 8; the ego
# costume region at $AC00 is bank 3 — different bank, no relation.)
RS_INDEX_OFF = 0x0C00                       # bank 8 ROMH offset (=$AC00)
RS_INDEX_MAGIC = b'RS'
# TT table: which pooled costume holds a given costume's scale TIER.  A tier is
# just another pool blob (a 28-frame walker is 3.6 KB and the 8 KB/63-frame blob
# cap forbids stacking 4 tiers in one), registered under a synthetic costume id
# so the whole CP/FD path is reused unchanged.
#   'TT' | ver | n | rows{costume, first_pool_id, n_tiers}
# tier T (1..n_tiers) lives at pool id first_pool_id + T - 1; tier 0 is the
# costume itself (for the ego, its fixed Bank-3 region).
TT_INDEX_OFF = 0x0E00                       # bank 8 ROMH offset (=$AE00)
TT_INDEX_MAGIC = b'TT'
# Synthetic pool ids for tier blobs. MI1's real costume ids top out around 114;
# starting at 200 keeps tier ids clear of them and inside the CP row's u8.
SCALE_TIER_POOL_ID_BASE = 200


_CATALOG_CHECKED = [False]


def _assert_catalog_fresh():
    """The build reads DECISIONS from the emitted animation_catalog.json, but the
    curation GUI writes animation_overrides.json.  If the catalog is older than
    the overrides, every decision made in between — curated frames, facing, the
    sprite colour — is silently absent from the cart, which is exactly how the
    lookout kept its old colour after a rebuild.  Say so, loudly,
    once per build; the catalog stays advisory so this warns rather than fails.
    """
    if _CATALOG_CHECKED[0]:
        return
    _CATALOG_CHECKED[0] = True
    try:
        cat_t = os.path.getmtime(GP.animation_catalog)
    except OSError:
        return                                  # no catalog: already warned
    # Stack stamp (GamePaths.recipe_stack, written by gen_animation_catalog /
    # curate.py).  The mtime test below cannot see a catalog regenerated for
    # ANOTHER recipe stack: a recipe-less MI1 catalog, newer than
    # the overrides, dropped the lookout campfire and 129 planted animations
    # from every cart built on it.  A mismatch fails the build; a catalog from
    # before the stamp existed only warns.
    try:
        stamp = json.load(open(GP.animation_catalog)).get('_stack')
    except Exception:
        stamp = None
    want = GP.recipe_stack()
    if stamp is None:
        print(f"  !! WARNING: animation_catalog.json carries no recipe-stack "
              f"stamp, so this build cannot tell whether it matches {want}. "
              f"Run `python3 tools/curation/gen_animation_catalog.py` to stamp it.")
    elif stamp != want:
        raise SystemExit(
            f"animation_catalog.json was generated for recipe stack {stamp}, "
            f"this build is {want}: its curation decisions do not belong to "
            f"this cart. Regenerate it for this stack "
            f"(`python3 tools/curation/gen_animation_catalog.py`, same SCUMM64_VANILLA / "
            f"SCUMM64_RECIPES / SCUMM64_WITHOUT as the build) and build again.")
    try:
        ov_t = os.path.getmtime(GP.animation_overrides)
    except OSError:
        return
    if ov_t > cat_t + 1:
        import datetime as _dt
        f = lambda t: _dt.datetime.fromtimestamp(t).strftime('%Y-%m-%d %H:%M')
        print(f"  !! WARNING: animation_catalog.json ({f(cat_t)}) is OLDER than "
              f"animation_overrides.json ({f(ov_t)}) — curation decisions made "
              f"since are NOT in this cart (frames_keep / facing / spr). Run "
              f"`python3 tools/curation/gen_animation_catalog.py` (the curation GUI now "
              f"emits it on every save).")


# Curated sprite frames each costume's pool blob actually shipped this build
# ({costume: [fid, ..]}, filled by render_npc_costume_pool), recorded in the
# freemap so the curation GUI's meter counts only curation changes made since
# the pool was measured (a costume nothing pools ships nothing: CO_035).
SHIPPED_SPRITE_KEEP = {}


def _load_curated_frame_shift():
    """{costume_id: {fid: SCUMM px}} from catalog rows' `frame_shift`: frames
    baked with the origin moved back into the 12-px cell, for a chore whose
    cels travel past it and whose script moves the actor along instead
    (anim_frames.render_fid_frame; room 18's climbs, CO_079)."""
    try:
        cat = json.load(open(GP.animation_catalog))
    except Exception:
        return {}
    rows = cat.get('rows', cat) if isinstance(cat, dict) else cat
    return {int(r['costume']): r['frame_shift']
            for r in (rows if isinstance(rows, list) else [])
            if r.get('frame_shift') and r.get('costume') is not None
            and r.get('backend') == 'sprite' and r.get('include')}


def _load_curated_sprite_keep(cfg):
    """Curated per-costume frames_keep for the NPC pool, from the animation
    catalog.

    Returns {costume_id: [<"anim:step">, ...]} for catalog rows with
    backend=='sprite', include==true and a non-empty frames_keep, with chores
    whose (costume, chore) render class is not SPRITE dropped (§2.5 — a chore
    classified for the bitmap backend must not be baked into the sprite pool).

    The catalog is ADVISORY input to the build, never a hard dependency: a
    missing/malformed catalog degrades to no curation (today's fixed blobs) with
    a printed warning, mirroring how render_npc_costume_pool degrades on an
    unreadable actor_config."""
    _assert_catalog_fresh()
    try:
        cat = json.load(open(GP.animation_catalog))
    except Exception as e:
        print(f"  NPC pool: no animation catalog ({e}); no curated frames")
        return {}
    rows = cat.get('rows', cat) if isinstance(cat, dict) else cat
    # render-class table: costume -> (default_class, {anim: class})
    rclasses = cfg.get('render_classes', {}).get('costumes', {})

    def chore_is_sprite(co, anim):
        e = rclasses.get(str(co))
        if not e:
            return True                                # unclassified -> SPRITE
        ae = e.get('anims', {}).get(str(anim))
        cls = (ae or {}).get('class', e.get('default_class', 'SPRITE'))
        return cls == 'SPRITE'

    import anim_frames as _af
    keep_by_co = {}
    for r in rows if isinstance(rows, list) else []:
        if r.get('backend') != 'sprite' or not r.get('include'):
            continue
        keep = r.get('frames_keep')
        co = r.get('costume')
        if not keep or co is None:
            continue
        co = int(co)
        kept = []
        dropped = 0
        for fid in keep:
            # A composite "a+b:step" is classified by its BASE anim (the pose it
            # completes); parse_fid handles both plain and layered ids.
            p = _af.parse_fid(fid)
            if p is None:
                continue
            anim = p[0][0]
            if chore_is_sprite(co, anim):
                kept.append(fid)
            else:
                dropped += 1
        if dropped:
            print(f"  NPC pool: CO_{co:03d} dropped {dropped} non-SPRITE-class "
                  f"curated frame(s)")
        if kept:
            keep_by_co[co] = kept
    return keep_by_co


def _sprite_row_state(co):
    """Why costume `co` has no curated sprite frames, for the pool warning."""
    try:
        cat = json.load(open(GP.animation_catalog))
    except Exception:
        return 'no animation catalog'
    rows = cat.get('rows', cat) if isinstance(cat, dict) else cat
    for r in rows if isinstance(rows, list) else []:
        if r.get('backend') == 'sprite' and r.get('costume') == co:
            n = len(r.get('frames_keep') or [])
            if not r.get('include'):
                return (f"{r['id']} has include=false"
                        + (f" with {n} frames_keep — tick include" if n else
                           " and no frames_keep"))
            return f"{r['id']} keeps no SPRITE-class frames"
    return 'no sprite row in the animation catalog'


def _assert_v3_dereferences(co, v3):
    """The whole correctness argument for the frame directory (§6): every logical
    stand/walk slot dir[i] must reproduce the v1 blob's slot i byte-for-byte, and
    every curated logical slot must land on a real (non-header) physical frame.
    Cheap, and it makes a directory-arithmetic bug a hard BUILD error, never a
    silent wrong-pixel regression on the shipped hot path."""
    import pool_blob as _pb
    if v3['fmt'] == 2:
        # A chore-only prop has NO directory and no stand/walk grid to
        # reproduce — the v1 comparison below would index an empty list. What
        # must hold instead: every CX row addresses real physical frames, since
        # the runtime plays `first + pos` straight into off + slot*128.
        if v3['n_phys'] == 0 or len(v3['cx']) <= 4:
            raise ValueError(
                f"NPC pool: CO_{co:03d} chore-only blob has no frames/CX rows — "
                f"an actor bound to it would draw garbage")
        for i in range(0, len(v3['cx']) - 4, 4):
            first, count = v3['cx'][4 + i + 2], v3['cx'][4 + i + 3]
            if not (1 <= first <= v3['n_phys']) or \
               not (1 <= first + count - 1 <= v3['n_phys']):
                raise ValueError(
                    f"NPC pool: CO_{co:03d} chore-only CX row {i//4} spans "
                    f"physical {first}..{first+count-1} (out of 1..{v3['n_phys']})")
        return
    v1 = v3['v1']
    for i in range(_pb.POOL_FRAMES):
        if _pb.dereference_v3(v3, i) != v1[i * 128:(i + 1) * 128]:
            raise ValueError(f"NPC pool: CO_{co:03d} v3 directory slot {i} does "
                             f"not reproduce its v1 frame — directory bug")
    for i in range(_pb.POOL_FRAMES, len(v3['directory'])):
        if not (1 <= v3['directory'][i] <= v3['n_phys']):
            raise ValueError(f"NPC pool: CO_{co:03d} v3 curated slot {i} points at "
                             f"physical {v3['directory'][i]} (out of 1..{v3['n_phys']})")


def _load_sprite_colors():
    """costume -> curated `spr` override (the per-sprite $D027 colour) from the
    animation catalog.  A multicolour sprite has three inks and TWO of them are
    the shared registers ($D025/$D026, black/white, POKEd once in game.c), so
    the third is the only one that can differ per costume — auto-picked by
    render_costume.pick_actor_sprite_color (most common nearest C64 colour) and
    overridable here, because only a human eye can see that the auto pick reads
    wrong.  Changing it RE-QUANTIZES every frame (quantize_codes maps each pixel
    to the nearest of {mc0, mc1, spr}), so the pool bytes and the curated cost
    both move with it — which is why this is read at bake time, not patched
    into the palette afterwards."""
    _assert_catalog_fresh()
    try:
        cat = json.load(open(GP.animation_catalog))
    except Exception:
        return {}
    rows = cat.get('rows', cat) if isinstance(cat, dict) else cat
    pairs = bool(GP.manifest().get('sprite_ink_pairs'))
    out = {}
    # A costume can sit on several sprite rows (its own coNNN.sprite plus
    # per-room chore rows); the costume's own row wins, else the first row
    # that carries an ink -- the same rule as tools/curation/curate.py _row_spr.
    # `spr_lo` is the LOWER sprite's own ink (the per-half fourth colour,
    # docs/plans/plan_sprite_budget_fourth_colour.md): the value is then an
    # (upper, lower) pair, upper None = the auto pick.
    for r in rows if isinstance(rows, list) else []:
        if r.get('backend') != 'sprite' or r.get('costume') is None:
            continue
        up, lo = r.get('spr'), r.get('spr_lo')
        if up is None and lo is None:
            continue
        co = int(r['costume'])
        if lo is not None and not pairs:
            print(f"Sprite inks: CO_{co:03d} has a lower ink (spr_lo={lo}) but "
                  f"game.json sprite_ink_pairs is off -- baked with one ink")
            lo = None
            if up is None:
                continue
        v = (None if up is None else int(up)) if lo is None else \
            ((None if up is None else int(up)), int(lo))
        if isinstance(v, tuple) and v[0] == v[1]:
            v = v[0]
        if co not in out or r.get('id') == f'co{co:03d}.sprite':
            out[co] = v
    # The ego's inks are game.json ego.spr: game.c sets $D028/$D029 from them
    # (GAME_EGO_SPR/_LO), so every ego frame -- Bank 3 and the pool's chores
    # and tiers -- must be quantized against exactly those.
    ego = GP.manifest()['ego']
    ego_ink = _ego_sprite_ink()
    eco = int(ego['costume'])
    if eco in out and out[eco] != ego_ink:
        print(f"Sprite inks: the catalog gives the ego's costume CO_{eco:03d} "
              f"ink {out[eco]}, game.json ego.spr says {ego_ink} -- game.json "
              f"wins (the curator writes ego.spr for the ego's costume)")
    out[eco] = ego_ink
    return out


def _ego_sprite_ink():
    """game.json ego.spr: one C64 colour (default 10) or an (upper, lower)
    pair for the per-half fourth colour."""
    v = GP.manifest()['ego'].get('spr', 10)
    if isinstance(v, list):
        u, lo = int(v[0]), int(v[1])
        return u if u == lo else (u, lo)
    return int(v)


def sprite_ink_byte(spr):
    """The pool index's ink byte: upper | lower << 4, lower 0 = same as upper
    (game/sprite_rom.s ink_lower).  A one-ink costume's byte is the colour
    itself, so a cart without pairs is byte-identical.  0 can mark "same"
    because black is a shared ink, never a per-sprite one."""
    if isinstance(spr, (tuple, list)):
        up, lo = int(spr[0]), int(spr[1])
        if up == lo:
            return up
        assert 2 <= lo <= 15 and 0 <= up <= 15, f'bad ink pair {spr}'
        return up | (lo << 4)
    return int(spr)


# --- SCUMM actor scale -> per-costume bake scale -----------------------------
# SCUMM lets a script set an actor's scale (o5_actorOps setScale, 1..255 where
# 255 = full).  SCUMM64 renders every pooled costume at ONE scale, so a scaled actor
# is handled by BAKING its costume smaller instead of scaling at run time
# instead.  That works because a costume is only ever drawn at one scale — the
# build ASSERTS it below and refuses to scale a costume whose uses disagree,
# which is exactly the signal that the costume needs per-tier frames.
#
# The pre-baked sizes for PERSPECTIVE scaling (the room ramp).  Even 10% steps
# down to 70%.
#
# Even steps of ~17% down to half height.
# These are deliberately NOT MI1's own scale range.  A first pass fitted the
# ladder to the original's numbers (which run down to 10% of full size) and the
# verdict was that it reads wrong at a 42-px sprite: too extreme at the
# back of a deep room, and "way too small" in the distant-town view.  MI1's
# figures are drawn on a 320x200 screen where a 10% actor still has pixels to
# spare; a C64 sprite cell does not.  So the perspective is COMPRESSED toward
# full size (SCALE_PERSPECTIVE_COMPRESS) and the ladder covers the compressed
# range.  Ordering and relative depth are preserved — the effect is gentler.
SCALE_TIERS = (255, 212, 170, 128)    # 100%, 83%, 67%, 50%
# How much of the original's shrink to keep: rendered = 255 - K*(255 - true).
# 0.55 turns MI1's 10%..100% span into roughly 50%..100%.
SCALE_PERSPECTIVE_COMPRESS = 0.55
# A room whose true scale varies by LESS than this across its walkable boxes has
# perspective the player cannot see (the lookout, room 38, runs 84%..100%), and
# quantizing it just makes the figure pop between sizes for no reason.  Such a
# room renders at ONE size — the one its largest box asks for.
SCALE_FLAT_SPAN = 64                  # 25% of full size
# Boundary between adjacent tiers (midpoints) — a scale >= SCALE_TIER_BOUNDS[i]
# belongs to tier i.  The runtime never sees these: the build turns them into
# per-room Y breakpoints (build_rs_table).
SCALE_TIER_BOUNDS = tuple((SCALE_TIERS[i] + SCALE_TIERS[i + 1]) // 2
                          for i in range(len(SCALE_TIERS) - 1))


def _quantize_scale(b):
    """Snap a raw SCUMM scale byte onto the tier ladder."""
    return min(SCALE_TIERS, key=lambda t: abs(t - b))


def _scale_tier_index(b):
    """Snap a raw SCUMM scale byte onto the tier ladder, as an INDEX (0 = full)."""
    return min(range(len(SCALE_TIERS)), key=lambda i: abs(SCALE_TIERS[i] - b))


def costume_scale_fracs(cfg):
    """{costume_id: SCUMM scale fraction (0..1)} for costumes the game draws at
    an explicit actor scale, from actor_config's per-actor `scale` bytes.

    The caller turns the fraction into a render scale: the WORLD scale (what a
    full-size character renders at — the 42-px cell over the reference figure
    height) times the fraction, capped at the costume's own height-bound cell
    scale, so this can only ever shrink a costume relative to today's bytes.  An
    actor entry with no `scale` counts as 255, so one unscaled use of a costume
    vetoes scaling it."""
    tiers = {}                         # costume -> set of scales it is drawn at
    for rd in cfg.get('rooms', {}).values():
        for a in rd.get('actors', {}).values():
            t = int(a.get('scale', 255))
            for co in a.get('costumes', []):
                tiers.setdefault(int(co), set()).add(t)
    out = {}
    for co, ts in sorted(tiers.items()):
        if ts == {255}:
            continue                   # full size: bake exactly as before
        if max(ts) - min(ts) > 16:     # >6% apart: genuinely two different sizes
            print(f"  NPC pool: CO_{co:03d} drawn at {sorted(ts)} in different "
                  f"rooms — baking at full size (needs per-tier frames)")
            continue
        if max(ts) == 255:
            continue                   # near-full everywhere: leave it alone
        out[co] = max(ts) / 255.0
    return out


# Costumes render_npc_costume_pool left out of this cart (only in other
# carts' rooms, or the cart's pool_exclude); filled when the pool is built.
_POOL_LEFT_OUT = set()


def render_npc_costume_pool(actor_cfg=None):
    """Render the deduplicated set of sprite-NPC costumes named in
    actor_config.json into pool blobs.  Returns
    {costume_id: (blob, spr, cx_rel, fmt)} where cx_rel is the offset of the
    costume's CX header WITHIN its blob (0 = none) and fmt is the blob format
    (0 = legacy v1/v2 fixed grid, 1 = v3 frame directory, 2 = v3 chore-only).
    Skips costumes whose .dmp is absent or that fail to render (engine-only
    builds still work).

    Each costume is emitted in whichever layout is SMALLER:

      * v1/v2 (render_costume.emit_npc_pool_blob [+ Phase 4 CX]) — the fixed
        28-slot grid; wins for real walkers whose 28 frames are all distinct, so
        an all-distinct un-curated costume stays byte-identical to a pre-plan
        cart (fmt 0, bank bits 6-7 clear).
      * v3 frame directory (pool_blob.build_pool_blob_v3) — one 128 B header +
        deduplicated physical frames; wins for non-walkers / prop costumes.

    Costumes listed in actor_config's `chore_only_costumes` carry NO stand/walk
    grid (fmt 2) — a pure sprite prop that only ever plays curated chores."""
    import glob as _g
    if actor_cfg is None:
        actor_cfg = os.path.join(_DATA_ROOT, 'actor_config.json')
    try:
        cfg = json.load(open(actor_cfg))
    except Exception as e:
        print(f"NPC costume pool: no actor_config.json ({e}); pool empty")
        return {}, {}, {}  # (pool, tier_rows, tier_aliases) — the caller unpacks three
    ids = set()
    # Only rooms on this cart.  A room row's sprite costumes can only ever be
    # shown in that room, so another cart's rooms add nothing but bytes: Loom
    # cart 2 baked 19 cart-1-only costumes (28 KB) and overflowed.
    # The same rule as build_ac_table, widened over pseudo-room aliases both
    # ways (a host whose alias is on the cart, an alias of a cart room), so a
    # metaroom can never lose its costume.  Costumes the scripts dress actors
    # in without a room row stay global (pool_costumes / ego / chore_only,
    # below); a cart that cannot reach one lists it in pool_exclude.
    cart_rooms = {int(r['scumm_id']) for r in _CART.get('rooms', [])}
    if cart_rooms:
        for host, al in load_alias_map().items():
            al = {int(a) for a in al}
            if int(host) in cart_rooms or al & cart_rooms:
                cart_rooms |= {int(host)} | al
    off_cart = set()
    # A still-pose costume (scale_tier_poses) is drawn as a pool sprite even
    # where its room row says 'bitmap': MI1's village bouncer (CO_013, room 34
    # actor 8) is one, and with only sprite rows counted cart 3 left CO_013
    # out, so the bouncer drew as the placeholder.
    posed = {int(k) for k in cfg.get('scale_tier_poses', {})}
    for room, rd in cfg.get('rooms', {}).items():
        if cart_rooms and int(room) not in cart_rooms:
            for a in rd.get('actors', {}).values():
                if a.get('role') == 'sprite':
                    off_cart.update(int(c) for c in a.get('costumes', []))
            continue
        for a in rd.get('actors', {}).values():
            for co in a.get('costumes', []):
                if a.get('role') == 'sprite' or int(co) in posed:
                    ids.add(int(co))
    chore_only_ids = {int(c) for c in cfg.get('chore_only_costumes', [])}
    # Tiered costumes whose reduced tiers carry their curated chore frames too
    # (each tier then costs its curated frames as well as the 28-frame grid).
    tier_chore_ids = {int(c) for c in cfg.get('scale_tier_chores', [])}
    ids |= chore_only_ids
    # The ego renders from its own fixed Bank-3 region for the PRIMARY costume
    # only; every other costume its scripts put it in resolves through this pool
    # so those must be baked here.
    ids |= {int(c) for c in cfg.get('ego', {}).get('pool_costumes', [])}
    # Costumes the scripts dress actors in, without a curated room row.
    ids |= {int(c) for c in cfg.get('pool_costumes', [])}
    # Per-cart: costumes no script this cart can actually reach dresses an
    # actor in (game.json carts[].pool_exclude; the AC table and every other
    # pool consumer key off the returned set, so they follow).
    off_cart -= ids
    if off_cart:
        print(f"  NPC pool: {len(off_cart)} costume(s) only in other carts' "
              f"rooms left out: {sorted(off_cart)}")
    excluded = ids & {int(c) for c in _CART.get('pool_exclude', [])}
    if excluded:
        print(f"  NPC pool: cart excludes {sorted(excluded)}")
        ids -= excluded
    # Tables keyed by costume that only matter for pooled ones (the RC
    # render-class table) leave these out too.
    _POOL_LEFT_OUT.clear()
    _POOL_LEFT_OUT.update(off_cart | excluded)
    _t = str(TOOLS)
    if _t not in sys.path:
        sys.path.insert(0, _t)
    import render_costume as _rc
    import anim_frames as _af
    import pool_blob as _pb
    curated = _load_curated_sprite_keep(cfg)
    frame_shift = _load_curated_frame_shift()
    spr_over = _load_sprite_colors()
    scale_fracs = costume_scale_fracs(cfg)
    pool = {}
    reclaimed = 0
    for co in sorted(ids):
        hits = [str(p) for p in GP.costume_files(f'CO_{co:03d}.dmp')]
        if not hits:
            print(f"  NPC pool: CO_{co:03d}.dmp not found; skipped")
            continue
        keep = curated.get(co)
        chore_only = co in chore_only_ids
        if chore_only and not keep:
            # A chore-only prop has no stand/walk grid: with no curated frames
            # its blob is a bare 128 B header with no CX rows, and an actor
            # bound to it reads whatever follows in the bank as frames (room
            # 19's CO_081 fuse: a jumbled sprite).  Leave it out
            # of the pool so no AC row binds an actor to it.
            why = _sprite_row_state(co)
            print(f"  NPC pool: WARNING CO_{co:03d} is chore-only but ships no "
                  f"curated frames ({why}); left out of the pool — its actors "
                  f"get no sprite")
            continue
        # Explicit SCUMM actor scale -> bake this costume smaller (Part C).
        # None keeps the costume's own height-bound cell scale.
        bscale = None
        if co in scale_fracs:
            bscale = min(_rc.costume_cell_scale(hits[0]),
                         (_rc.SPR_H / _rc.REF_FIGURE_HEIGHT) * scale_fracs[co])

        # --- legacy v1/v2 candidate (fixed 28-slot grid) --------------------
        legacy = None                  # (full_bytes, spr, cx_rel)
        if chore_only:
            pass                       # a prop has no stand/walk grid
        elif keep:
            try:
                b, cx, spr, _added, cx_rel = _pb.build_pool_blob(
                    hits[0], keep, spr=spr_over.get(co), scale=bscale,
                    mirror=_af.sprite_mirror(co)[0],
                    frame_shift=frame_shift.get(co))
                if b is not None:
                    legacy = (b + cx, spr, cx_rel)
            except Exception as e:
                print(f"  NPC pool: CO_{co:03d} v2 render failed ({e})")
        else:
            try:
                b, spr = _rc.emit_npc_pool_blob(hits[0], spr=spr_over.get(co),
                                                scale=bscale)
                if b and len(b) == NPC_POOL_BLOB_SIZE:
                    legacy = (b, spr, 0)
            except Exception as e:
                print(f"  NPC pool: CO_{co:03d} v1 render failed ({e})")

        # --- v3 frame-directory candidate -----------------------------------
        v3full = None                  # (full_bytes, spr, cx_rel, fmt)
        try:
            # The X-flip must match what the GAME renders: SCUMM takes it from
            # the actor's FACING, and the anim a chore plays is chore*4 + that
            # facing, so per anim IS per facing.  The cart plays the CX row of
            # the actor's facing (M5), so each curated frame flips by its own
            # anim, by SCUMM's rule (anim_frames.sprite_mirror / flip_for).
            _mir, _why = _af.sprite_mirror(co)
            v3 = _pb.build_pool_blob_v3(hits[0], keep or [], chore_only=chore_only,
                                        mirror=_mir, spr=spr_over.get(co),
                                        scale=bscale,
                                        frame_shift=frame_shift.get(co))
            if v3 is not None:
                _assert_v3_dereferences(co, v3)
                v3full = (v3['blob'] + v3['cx'], v3['spr'], v3['cx_rel'], v3['fmt'])
        except Exception as e:
            print(f"  NPC pool: CO_{co:03d} v3 render failed ({e})")

        # --- pick the smaller (v3 only if it actually wins) -----------------
        if legacy is None and v3full is None:
            print(f"  NPC pool: CO_{co:03d} empty/short; skipped")
            continue
        use_v3 = v3full is not None and (legacy is None
                                         or len(v3full[0]) < len(legacy[0]))
        if use_v3:
            full, spr, cx_rel, fmt = v3full
        else:
            full, spr, cx_rel = legacy
            fmt = 0

        # §4: a blob is packed WHOLE into one bank half and the runtime maps one
        # bank — a deliberately-included costume that overruns is a hard error.
        if len(full) > CHIP_SIZE:
            raise ValueError(
                f"NPC pool: CO_{co:03d} blob {len(full)} B exceeds one bank half "
                f"({CHIP_SIZE} B) — trim frames_keep in the animation catalog")
        pool[co] = (full, spr, cx_rel, fmt)

        v1len = len(legacy[0]) if legacy else NPC_POOL_BLOB_SIZE
        if use_v3 and fmt != 2:
            reclaimed += max(0, v1len - len(full))
        tag = {0: 'v1/v2', 1: 'v3-dir', 2: 'v3-prop'}[fmt]
        note = ''
        if keep:
            SHIPPED_SPRITE_KEEP[co] = list(keep)
            note = f", curated CX {len(full) - cx_rel} B" if cx_rel else ", curated"
        print(f"  NPC pool: CO_{co:03d} {tag} {len(full)} B (was {v1len} B){note}")
    if reclaimed:
        print(f"  NPC pool: frame directory reclaimed {reclaimed} B "
              f"({reclaimed/1024:.1f} KB) vs the fixed 28-slot grid")

    # --- tall T blobs (game.json "tall_sprites".ego_t): id = costume | $80 --
    import tall_sprites as _ts
    if _ts.enabled() and (curated or cfg.get('scale_tiered_costumes')):
        raise SystemExit('tall_sprites: curated chore frames and scale tiers are '
                         '42-row cells; not supported yet')
    for co in _ts.cfg().get('ego_t', []):
        if co not in pool:
            continue                   # not on this cart
        tid = co | _ts.EGO_T_ID
        assert co < _ts.EGO_T_ID and tid not in pool, f'T id of CO_{co:03d}'
        b, spr = _ts.t_blob(str(_af.find_costume(co)), _rc.SHARED_MC0,
                            _rc.SHARED_MC1, spr_over.get(co))
        if len(b) > CHIP_SIZE:
            raise ValueError(f'tall_sprites: CO_{co:03d} T blob {len(b)} B exceeds '
                             f'one bank half ({CHIP_SIZE} B)')
        pool[tid] = (b, spr, 0, 3)
        print(f"  NPC pool: CO_{co:03d} T {len(b)} B (id {tid})")

    # --- scale tiers: the same costume, pre-baked smaller ------------------
    # Perspective needs ONE costume at several sizes in a single room, which
    # a lone blob cannot hold (28 frames per tier vs the 63-frame blob cap).  Each tier is therefore an ordinary
    # pool blob under a synthetic id, and the TT table says where they are; the
    # whole CP/FD lookup is reused untouched.  Which costumes get tiers is data
    # (`scale_tiered_costumes`).  The ego's loader and the NPC pool path
    # (sprite_rom.s npc_pick_size) both read
    # TT; an NPC picks its tier from its own stored box and feet Y.
    tier_rows = {}
    # A tier whose scale is capped at the costume's own cell scale renders the
    # same figure as the full-size blob (Stan, CO_021: cell 0.737 < world x 83%).
    # It gets its pool id and CP row, pointing at the full-size blob: no bytes.
    tier_aliases = {}                  # tier pool id -> costume whose blob it reuses
    next_id = SCALE_TIER_POOL_ID_BASE
    # A costume a script draws at a fixed actor scale (costume_scale_fracs)
    # must not also be tiered: the tier blobs scale from the world scale and
    # ignore that fraction, so a smaller tier would draw at the wrong size.
    poses = {int(k): v for k, v in cfg.get('scale_tier_poses', {}).items()
             if not k.startswith('_')}
    both = sorted(({int(c) for c in cfg.get('scale_tiered_costumes', [])}
                   | set(poses)) & set(scale_fracs))
    if both:
        raise ValueError(
            "actor_config: costume(s) "
            + ", ".join(f"CO_{c:03d}" for c in both)
            + " are in scale_tiered_costumes AND drawn at a fixed actor "
            "scale; tier blobs ignore that scale. Pick one.")
    _POSE_DIR = {'W': 0, 'E': 1, 'S': 2, 'N': 3}      # stand anim 4 + SCUMM oldDir

    def _facing_tier_blob(co, tier, v3, letters):
        """A tier blob that carries only the stand/walk frames of `letters`'
        facings (deduplicated); every other facing's 7 directory entries alias
        the first listed facing's frames, so the figure never goes missing,
        it just faces that way.  Same FD layout the still pose writes."""
        per = _pb.POOL_FRAMES // 4
        dirs = []
        for ch in letters:
            if ch not in _POSE_DIR:
                raise ValueError(f"game.json scale_tier_bake: CO_{co:03d} tier "
                                 f"{tier} facing {ch!r} is not one of W/E/S/N")
            dirs.append(_POSE_DIR[ch])
        phys, slot_of = [], {}
        entries = [0] * _pb.POOL_FRAMES
        for d in dirs:
            for f in range(per):
                frame = bytes(_pb.dereference_v3(v3, d * per + f))
                s = slot_of.get(frame)
                if s is None:
                    phys.append(frame)
                    s = len(phys)                       # 1-based physical slot
                    slot_of[frame] = s
                entries[d * per + f] = s
        for d in range(4):
            if d not in dirs:
                entries[d * per:(d + 1) * per] = entries[dirs[0] * per:(dirs[0] + 1) * per]
        hdr = bytearray(_pb.FD_MAGIC) + bytes([_pb.FD_VERSION, 0, len(phys),
                                                _pb.POOL_FRAMES]) + bytes(entries)
        hdr += b'\x00' * (_pb.FRAME_BYTES - len(hdr))
        return bytes(hdr) + b''.join(phys)

    for co in [int(c) for c in cfg.get('scale_tiered_costumes', [])]:
        if co in excluded:
            # The cart never dresses an actor in this costume (pool_exclude):
            # its reduced sizes are as unreachable as the full one.
            print(f"  NPC pool: CO_{co:03d} excluded on this cart; no scale tiers")
            continue
        hits = [str(p) for p in GP.costume_files(f'CO_{co:03d}.dmp')]
        if not hits:
            print(f"  NPC pool: CO_{co:03d}.dmp not found; no scale tiers")
            continue
        cell = _rc.costume_cell_scale(hits[0])
        world = _rc.SPR_H / _rc.REF_FIGURE_HEIGHT
        _mir, _why = _af.sprite_mirror(co)
        # game.json carts[].scale_tier_bake: the reduced tiers this cart can
        # actually show for this costume (the rest are aliased below, no bytes).
        bake = _CART.get('scale_tier_bake', {}).get(str(co))
        # carts[].scale_tier_scales: this costume's OWN ladder (4 SCUMM scale
        # bytes, tier 0 first), for a figure the SCRIPT scales (actorOps
        # Scale -> vm/conv_actor_scale.s) far below the perspective ladder's
        # 50 % floor: the vista's rock flies off to 6 %.  The engine picks the
        # tier by SCALE_TIER_BOUNDS and never knows the sizes, so only the
        # bake changes.
        ladder = _CART.get('scale_tier_scales', {}).get(str(co), SCALE_TIERS)
        if (len(ladder) != len(SCALE_TIERS) or ladder[0] != 255
                or any(not 1 <= int(v) <= 255 for v in ladder)
                or list(ladder) != sorted(ladder, reverse=True)):
            raise ValueError(f"game.json scale_tier_scales: CO_{co:03d} needs "
                             f"{len(SCALE_TIERS)} scale bytes, 255 first, descending")
        # A dict form names, per baked tier, the FACINGS to render (W/E/S/N
        # letters): the other facings' directory entries alias the first
        # listed facing's frames.  For a figure that is only ever small while
        # walking one way (the monkey up the beach path, room 20: east) that
        # is 7 frames instead of 28.
        # An int value instead names the tier whose blob this tier reuses (0 =
        # full size), overriding the nearest-size rule below: the monkey's
        # tier 1 band is the visible half of its walk-off, and the original
        # is already at 58-82 % there, so it borrows tier 2 rather than full.
        tier_facings, tier_reuse = {}, {}
        if isinstance(bake, dict):
            for t, v in bake.items():
                if isinstance(v, int):
                    tier_reuse[int(t)] = v
                else:
                    tier_facings[int(t)] = str(v).upper()
            bake = set(tier_facings)
            for t, v in tier_reuse.items():
                if not (0 <= v < len(SCALE_TIERS)) or (v and v not in bake):
                    raise ValueError(f"game.json scale_tier_bake: CO_{co:03d} tier "
                                     f"{t} reuses tier {v}, which is not baked")
        elif bake is not None:
            bake = {int(t) for t in bake}
        skipped = []
        first, made = next_id, 0
        for tier in range(1, len(SCALE_TIERS)):
            if bake is not None and tier not in bake:
                skipped.append(tier)
                next_id += 1
                made += 1
                continue
            # A chore-only blob (the ego's CO_001: curated gestures, no grid)
            # cannot stand in for a tier's stand/walk frames — render it.
            if (co in pool and co not in chore_only_ids
                    and world * ladder[tier] / 255.0 >= cell):
                tier_aliases[next_id] = co
                next_id += 1
                made += 1
                continue
            # `scale_tier_chores`: this tier also carries the costume's curated
            # chore frames, at the SAME logical indices as the full-size blob
            # (the chore driver plays the full costume's CX rows; sprite_rom.s
            # draws any logical frame the tier's directory covers).  The
            # Fettucini brothers talk at 83 % in room 51.
            tkeep = curated.get(co) if co in tier_chore_ids else None
            try:
                v3 = _pb.build_pool_blob_v3(hits[0], tkeep or [], mirror=_mir,
                                            spr=spr_over.get(co),
                                            scale=min(cell, world * ladder[tier] / 255.0),
                                            frame_shift=frame_shift.get(co) if tkeep else None,
                                            local_dedup=not tkeep)
            except Exception as e:
                print(f"  NPC pool: CO_{co:03d} tier {tier} render failed ({e})")
                break
            if v3 is None:
                break
            _assert_v3_dereferences(co, v3)
            blob = v3['blob'] + v3['cx']
            if tkeep:
                full_blob, _s, full_cx_rel, _f = pool[co]
                full_cx = full_blob[full_cx_rel:] if full_cx_rel else b''
                if v3['cx'] != full_cx:
                    raise ValueError(
                        f"NPC pool: CO_{co:03d} tier {tier} curated layout "
                        f"{v3['cx'].hex()} != full size {full_cx.hex()}: a chore "
                        "repeats a pose at full size (or a frame renders blank "
                        "smaller); drop it from the curated keep list or from "
                        "actor_config scale_tier_chores")
                # The CX header is read from the FULL costume's blob (CI is
                # keyed by costume id), so the tier ships only the frames.
                blob = v3['blob']
                v3 = dict(v3, cx_rel=0)
            if tier_facings.get(tier):
                blob = _facing_tier_blob(co, tier, v3, tier_facings[tier])
                v3 = dict(v3, cx_rel=0, fmt=1)
            if len(blob) > CHIP_SIZE:
                raise ValueError(f"NPC pool: CO_{co:03d} tier {tier} blob "
                                 f"{len(blob)} B exceeds one bank half")
            pool[next_id] = (blob, v3['spr'], v3['cx_rel'], v3['fmt'])
            next_id += 1
            made += 1
        # An unbaked tier draws at the nearest baked size (tier 0 = the full
        # costume), the larger figure on a tie: if the cart's audit ever missed
        # a case, the actor is one size off, never missing.
        for t in skipped:
            have = [0] + [b for b in range(1, made + 1) if b not in skipped]
            near = min(have, key=lambda b: (abs(b - t), b))
            tid = first + near - 1
            tier_aliases[first + t - 1] = co if near == 0 else tier_aliases.get(tid, tid)
        for t, v in tier_reuse.items():
            tid = first + v - 1
            tier_aliases[first + t - 1] = co if v == 0 else tier_aliases.get(tid, tid)
        if skipped:
            print(f"  NPC pool: CO_{co:03d} tier(s) {skipped} not baked on this cart "
                  f"(game.json scale_tier_bake); they alias the nearest baked size"
                  + ''.join(f", tier {t} -> {'full size' if v == 0 else f'tier {v}'}"
                            for t, v in sorted(tier_reuse.items())))
        if made:
            tier_rows[co] = (first, made)
            same = [t for t in range(1, made + 1) if first + t - 1 in tier_aliases
                    and t not in skipped]
            print(f"  NPC pool: CO_{co:03d} scale tiers -> pool ids "
                  f"{first}..{first + made - 1} "
                  f"({', '.join(str(ladder[t] * 100 // 255) + '%' for t in range(1, made + 1))})"
                  + ('' if ladder is SCALE_TIERS else ' (its own ladder)')
                  + (f"; tier {', '.join(map(str, same))} = the full-size blob"
                     if same else '')
                  + ''.join(f"; tier {t} facing {f} only, "
                            f"{len(pool[first + t - 1][0])} B"
                            for t, f in sorted(tier_facings.items())
                            if first + t - 1 in pool))
    # One still pose for every reduced tier (`scale_tier_poses`): a costume the
    # game shows small only for a moment, standing (Smirk at his door, room 43)
    # does not need three walking copies.  Every tier id gets a CP row; the
    # first owns a blob whose 28 directory entries all name ONE frame, baked at
    # that tier's scale (128 B header + 128 B frame), the others alias it.
    # `from_tier` (default 1) leaves the tiers below it at full size: CO_013 is
    # the village bouncer at tier 2 (room 34) and also Otis, who walks his cell
    # at tier 1 (room 31) and must keep walking.
    for co, spec in sorted(poses.items()):
        if co in tier_rows:
            raise ValueError(f"actor_config: CO_{co:03d} is in scale_tiered_costumes "
                             "AND scale_tier_poses. Pick one.")
        hits = [str(p) for p in GP.costume_files(f'CO_{co:03d}.dmp')]
        if not hits or co not in pool:
            print(f"  NPC pool: CO_{co:03d} not pooled; no still pose")
            continue
        tier = int(spec.get('tier', len(SCALE_TIERS) - 1))
        logical = _POSE_DIR[spec.get('stand_facing', 'S')] * (_pb.POOL_FRAMES // 4)
        cell = _rc.costume_cell_scale(hits[0])
        world = _rc.SPR_H / _rc.REF_FIGURE_HEIGHT
        v3 = _pb.build_pool_blob_v3(hits[0], [], mirror=_af.sprite_mirror(co)[0],
                                    spr=spr_over.get(co),
                                    scale=min(cell, world * SCALE_TIERS[tier] / 255.0))
        if v3 is None:
            raise ValueError(f"NPC pool: CO_{co:03d} still pose failed to render")
        frame = _pb.dereference_v3(v3, logical)
        if not any(frame):
            raise ValueError(f"NPC pool: CO_{co:03d} still pose {logical} is blank")
        hdr = bytearray(_pb.FD_MAGIC) + bytes([_pb.FD_VERSION, 0, 1, _pb.POOL_FRAMES])
        hdr += bytes([1] * _pb.POOL_FRAMES)
        hdr += b'\x00' * (_pb.FRAME_BYTES - len(hdr))
        from_tier = int(spec.get('from_tier', 1))
        if not 1 <= from_tier < len(SCALE_TIERS):
            raise ValueError(f"actor_config: CO_{co:03d} still pose from_tier "
                             f"{from_tier} is not a reduced tier")
        first = next_id
        pose_id = first + from_tier - 1
        pool[pose_id] = (bytes(hdr) + frame, v3['spr'], 0, 1)
        for t in range(1, len(SCALE_TIERS)):
            tid = first + t - 1
            if t < from_tier:
                tier_aliases[tid] = co             # full size, walks as before
            elif tid != pose_id:
                tier_aliases[tid] = pose_id
        next_id += len(SCALE_TIERS) - 1
        tier_rows[co] = (first, len(SCALE_TIERS) - 1)
        print(f"  NPC pool: CO_{co:03d} still pose (stand {spec.get('stand_facing', 'S')}, "
              f"{SCALE_TIERS[tier] * 100 // 255}%) {len(pool[pose_id][0])} B -> pool ids "
              f"{first}..{next_id - 1}, "
              + ("every reduced tier" if from_tier == 1
                 else f"tier {from_tier} and up (below: full size)"))
    return pool, tier_rows, tier_aliases


def pack_pool(items, gaps):
    """Best-fit pack [(key, blob), ...] WHOLE into `gaps` (bank,start,length).
    Returns (writes[(bank,off,blob)], placement{key:(bank,off)}, remaining_gaps,
    skipped[key]).  Largest blob first."""
    gaps = sorted(gaps, key=lambda g: -g[2])
    writes, placement, skipped = [], {}, []
    for key, blob in sorted(items, key=lambda t: -len(t[1])):
        n = len(blob)
        best = None
        for gi, (bank, start, length) in enumerate(gaps):
            if length >= n and (best is None or length < gaps[best][2]):
                best = gi
        if best is None:
            skipped.append(key)
            continue
        bank, start, length = gaps[best]
        writes.append((bank, start, blob))
        placement[key] = (bank, start)
        gaps[best] = (bank, start + n, length - n)
        gaps.sort(key=lambda g: -g[2])
    return writes, placement, gaps, skipped


def _room_block(room_id, name):
    """Raw bytes of an original room block ('BX', 'SA', ...) for a SCUMM room,
    or None.  Reads the extracted originals the same way the costume bake reads
    CO_*.dmp — the converted room data does not carry these blocks."""
    import glob as _g
    hits = _g.glob(os.path.join(_DATA_ROOT, 'unpacked', 'DISK*', 'LE',
                                  f'LF_{room_id:03d}', 'RO', f'{name}.dmp'))
    if not hits:
        return None
    d = open(hits[0], 'rb').read()
    return d[6:] if d[4:6] == name.encode() else None   # 4-byte size + 2-byte tag


# A room whose ego gets at least this close to full size is a normal walking
# room drawn in perspective: its FRONT should read as the full-height figure, so
# the room's own maximum is normalized onto tier 0 (see room_scale_tiers).  Below
# this, the room is a deliberately DISTANT view — the town seen from the path
# (room 34, max 29%), the vista — and its absolute smallness is the point, so it
# is left alone.  Decision: at 42 px a figure that tops out at 79%
# reads as wrong even where the original agrees.
SCALE_NORMALIZE_FLOOR = 153           # 60% of full


def _compress_scale(true_scale, k=SCALE_PERSPECTIVE_COMPRESS):
    """MI1's scale, pulled toward full size (see SCALE_PERSPECTIVE_COMPRESS)."""
    return 255.0 - k * (255.0 - true_scale)


def _room_scale_compress(room_id):
    """The room's own SCALE_PERSPECTIVE_COMPRESS: game.json room key
    `scale_compress` (1.0 = the original's true scale, snapped to the tier
    ladder).  For a room whose far end must look far: MI1 room 78, the church
    seen from the door, puts the altar at 39% and the ego there read twice the
    size of the bride and LeChuck at 0.55."""
    for r in ROOM_DEFS:
        if int(r['scumm_id']) == int(room_id) and 'scale_compress' in r:
            return float(r['scale_compress'])
    return SCALE_PERSPECTIVE_COMPRESS


def _room_scale_extent(n_boxes, boxes, slots, want_min=False):
    """The largest (or smallest) scale an actor can reach anywhere in this room
    (SCUMM extrapolates a ramp past its endpoints, so evaluate at each box's own
    Y span, not just the ramp's)."""
    best = 255 if want_min else 0
    for i in range(n_boxes):
        scale = struct.unpack('<H', boxes[i * 20 + 18:i * 20 + 20])[0]
        if scale & 0x8000:
            slot = scale & 0x7FFF
            if slot >= len(slots) or slots[slot][1] == slots[slot][3]:
                continue
            s1, y1, s2, y2 = slots[slot]
            ys = [struct.unpack('<h', boxes[i * 20 + j:i * 20 + j + 2])[0]
                  for j in (2, 6, 10, 14)]
            for y in (min(ys), max(ys)):
                v = max(1, min(255, (s2 - s1) * (y - y1) // (y2 - y1) + s1))
                best = min(best, v) if want_min else max(best, v)
        else:
            v = scale if scale else 255
            best = min(best, v) if want_min else max(best, v)
    return best


def room_scale_tiers(room_id):
    """(box_tier[], ramp_breakpoints[]) for one room, or None when nothing in it
    is scaled.  See the RS table comment for the encoding; `None` means the
    runtime finds no row and renders everything at tier 0, exactly as today."""
    bx = _room_block(room_id, 'BX')
    sa = _room_block(room_id, 'SA')
    if not bx:
        return None
    n_boxes = bx[0]
    boxes = bx[1:]
    if len(boxes) < n_boxes * 20:           # v3-sized (18 B) boxes carry no scale
        return None
    slots = []
    if sa:
        for i in range(len(sa) // 8):
            slots.append(struct.unpack('<4H', sa[i * 8:i * 8 + 8]))

    # Normalize a near-full room so its front reaches the tallest sprite.  The
    # ladder's top step spans 20% of full size, so a room topping out at 83%
    # (the archway) would otherwise quantize to 79% everywhere in front — the
    # figure never reaches full height anywhere in the game's deep-perspective
    # rooms.  `gain` rescales the room onto the ladder; perspective WITHIN the
    # room is preserved (and gets more contrast, not less).
    k = _room_scale_compress(room_id)
    extent = _room_scale_extent(n_boxes, boxes, slots)
    floor_ = _room_scale_extent(n_boxes, boxes, slots, want_min=True)
    gain = 1.0
    if SCALE_NORMALIZE_FLOOR <= extent < 255:
        gain = 255.0 / extent
        print(f"  room {room_id}: ego tops out at {extent * 100 // 255}% of full "
              f"size — normalized so its front reaches the tallest sprite")

    # A room the player cannot see scaling in renders at ONE size: no ramps, no
    # popping between tiers as the figure crosses a breakpoint.
    if extent - floor_ < SCALE_FLAT_SPAN:
        tier = _scale_tier_index(_compress_scale(min(255, extent * gain), k))
        if floor_ != extent:             # a room with no scale data at all is
            print(f"  room {room_id}: true scale only varies "   # not news
                  f"{floor_ * 100 // 255}%..{extent * 100 // 255}% — the player "
                  f"cannot see that; flat at {SCALE_TIERS[tier] * 100 // 255}%")
        if tier == 0:
            return None                  # flat AND full size: no row at all
        return [tier] * n_boxes, []

    tiers, used = [], set()
    for i in range(n_boxes):
        scale = struct.unpack('<H', boxes[i * 20 + 18:i * 20 + 20])[0]
        if scale & 0x8000:
            slot = scale & 0x7FFF
            # A ramp slot the room never defines (or a degenerate one) is not a
            # scale at all — ScummVM would divide by zero on it.  Treat as full.
            if slot < len(slots) and slots[slot][1] != slots[slot][3]:
                tiers.append(0x80 | slot)
                used.add(slot)
                continue
            tiers.append(0)
        else:
            tiers.append(_scale_tier_index(
                _compress_scale(min(255, (scale if scale else 255) * gain), k)))
    if not any(tiers):
        return None                          # every box full size: no row needed

    bps = []
    for slot in range(max(used) + 1 if used else 0):
        s1, y1, s2, y2 = slots[slot] if slot < len(slots) else (255, 0, 255, 199)
        if s2 == s1 or y1 == y2:            # constant ramp: everything tier 0
            bps += [0] * len(SCALE_TIER_BOUNDS) + [1]
            continue
        # Solve for the Y at which the RENDERED scale crosses each boundary.
        # rendered = compress(true*gain), so invert both: the true scale wanted
        # is (255 - (255-bound)/K) / gain.
        def _true_for(bound):
            return (255.0 - (255.0 - bound) / k) / gain
        ys = sorted(max(0, min(255, int((_true_for(b) - s1) * (y2 - y1) / (s2 - s1) + y1)))
                    for b in SCALE_TIER_BOUNDS)
        # Both directions occur: most rooms grow the figure as it walks DOWN the
        # screen (room 33: 32@y76 -> 210@y131), but a room looked at from above
        # inverts it (room 48: 255@y21 -> 50@y54).  The runtime counts how many
        # breakpoints the actor's Y has passed; `dir` says which end is tier 0.
        grows_with_y = (s2 - s1) * (y2 - y1) > 0
        bps += ys + [0 if grows_with_y else 1]
    return tiers, bps


def build_rs_table(room_ids):
    """Serialize the per-room actor scale table (see the RS comment)."""
    rows = []
    for room in sorted(set(room_ids)):
        got = room_scale_tiers(room)
        if not got:
            continue
        tiers, bps = got
        n_ramps = len(bps) // (len(SCALE_TIER_BOUNDS) + 1)
        rows.append(bytes([room, len(tiers), n_ramps]) + bytes(bps) + bytes(tiers))
    if not rows:
        return b''
    return bytes(RS_INDEX_MAGIC) + bytes([1, len(rows)]) + b''.join(rows)


def build_tt_table(tier_rows):
    """Serialize costume -> tier pool ids (see the TT comment).
    `tier_rows` is {costume: (first_pool_id, n_tiers)}."""
    if not tier_rows:
        return b''
    body = b''.join(bytes([co, first, n])
                    for co, (first, n) in sorted(tier_rows.items()))
    return bytes(TT_INDEX_MAGIC) + bytes([1, len(tier_rows)]) + body


# vm_fetch.s costume_sprsrc (GAME_ACTOR_PALETTE): a 4-byte tag, then one
# nibble per costume id 0..COSTUME_SPRSRC_COUNT-1 (even id = low nibble).
COSTUME_SPRSRC_TAG = bytes([0xC3, 0x53, 0x52, 0xC5])
COSTUME_SPRSRC_COUNT = 128


def costume_main_spr_src(costume_path, spr, mc0=None, mc1=None):
    """The EGA colour a pooled costume's per-sprite (spr) ink stands for: of
    the colours the bake quantises to spr (render_costume.quantize_codes'
    nearest-of-{mc0, mc1, spr} rule), the one with the most stand/walk
    pixels.  actorOps Palette on THAT colour is the only remap a C64 sprite
    can show (romcall.h VM_ACTOR_SPRSRC).  0 when no pixel lands on spr (the
    ink is unused, so any remap is invisible anyway)."""
    import render_costume as _rc
    from collections import Counter
    mc0 = _rc.SHARED_MC0 if mc0 is None else mc0
    mc1 = _rc.SHARED_MC1 if mc1 is None else mc1
    c = _rc.load_costume(costume_path)
    tally = Counter()
    for anim in range(4, 12):                      # stand + walk, all facings
        fig = _rc.render_anim(c, anim)
        for row in (fig.grid if fig else ()):
            for ega in row:
                if ega >= 0 and _rc._nearest_c64(ega, [mc0, mc1, spr]) == spr:
                    tally[ega] += 1
    return tally.most_common(1)[0][0] if tally else 0


def fill_costume_sprsrc(all_banks, pooled_spr):
    """Fill vm_fetch.s' costume_sprsrc table in Bank 17 with each pooled costume's
    main spr-code EGA colour, from the SAME spr colour the pool bake used
    (pooled_spr: costume -> spr).  No tag = GAME_ACTOR_PALETTE is off and the
    table is compiled out: nothing to do."""
    import glob as _g
    roml, romh = _bank_halves(all_banks, 17)
    image = bytearray(bytes(roml) + bytes(romh))
    at = image.find(COSTUME_SPRSRC_TAG)
    if at < 0:
        return
    if image.find(COSTUME_SPRSRC_TAG, at + 1) >= 0:
        raise ValueError("costume_sprsrc tag occurs twice in Bank 17 — "
                         "pick a new COSTUME_SPRSRC_TAG (vm_fetch.s + build_crt)")
    table = bytearray(COSTUME_SPRSRC_COUNT // 2)
    for co, spr in sorted(pooled_spr.items()):
        if co >= COSTUME_SPRSRC_COUNT:
            continue                   # scale-tier pool ids (200+), not costumes
        hits = [str(p) for p in GP.costume_files(f'CO_{co:03d}.dmp')]
        if not hits:
            continue
        if isinstance(spr, (tuple, list)):
            spr = spr[0]               # a Palette remap inks both halves
        src = costume_main_spr_src(hits[0], spr)
        table[co >> 1] |= (src & 0x0F) << (4 * (co & 1))
    body = at + len(COSTUME_SPRSRC_TAG)
    if any(image[body:body + len(table)]):
        raise ValueError("costume_sprsrc in Bank 17 is not the zeroed table "
                         "vm_fetch.s assembles — layout drifted")
    image[body:body + len(table)] = table
    all_banks[17] = (bytes(image[:CHIP_SIZE]), bytes(image[CHIP_SIZE:]))
    print(f"Actor palette: costume -> main spr colour for "
          f"{sum(1 for co in pooled_spr if co < COSTUME_SPRSRC_COUNT)} pooled "
          f"costume(s) at Bank 17 +${body:04X}")


def build_ac_table(pooled_costumes, actor_cfg=None):
    """Serialize (room, actor) -> costume for sprite-role NPCs whose costume is
    actually in the pool (so the runtime never resolves to a missing costume).
    Format: magic | count u8 | per { room u8, actor u8, costume u8 }.
    Each actor's PRIMARY costume in that room = its first listed costume that
    was pooled (costumes the IR lists for the actor, in order).

    A metaroom's rows are repeated under every alias (load_alias_map): inside
    a pseudo-room current_room holds the ALIAS (forest 201..220), and the
    runtime scan compares it raw — so a host-only row missed and every actor
    the scripts left on costume 0 ("room default") drew as the placeholder
    (room 58's fireflies)."""
    if actor_cfg is None:
        actor_cfg = os.path.join(_DATA_ROOT, 'actor_config.json')
    try:
        cfg = json.load(open(actor_cfg))
    except Exception:
        return bytes(AC_INDEX_MAGIC) + b'\x00'
    aliases = load_alias_map()
    # Only rooms on this cart: the runtime scan compares current_room, which is
    # never another cart's room, and a costume pooled on both carts would
    # otherwise ship the other cart's rows too (Loom cart 2: 50 of 169 rows,
    # the 512 B window at $BD00 overflowed).  Aliases follow
    # their host room.
    cart_rooms = {int(r['scumm_id']) for r in _CART.get('rooms', [])}
    rows = []
    for room, rd in cfg.get('rooms', {}).items():
        if cart_rooms and int(room) not in cart_rooms:
            continue
        for actor, e in rd.get('actors', {}).items():
            if e.get('role') != 'sprite':
                continue
            cands = [int(e['costume'])] if 'costume' in e else []
            cands += [int(c) for c in e.get('costumes', [])]
            pick = next((c for c in cands if c in pooled_costumes), None)
            if pick is None:
                continue
            a = int(actor)
            for r in sorted({int(room)} | set(aliases.get(int(room), ()))):
                if r <= 0xFF and a <= 0xFF:
                    rows.append((r, a, pick))
    rows.sort()
    data = bytearray(AC_INDEX_MAGIC)
    data.append(min(len(rows), 255))
    for r, a, co in rows[:255]:
        data += struct.pack('<BBB', r, a, co)
    return bytes(data)


def build_render_class_table(actor_cfg=None, left_out=()):
    """Serialize the per-(costume, chore) render-class table from
    actor_config.json's `render_classes` block (Slice 1) for the engine's
    sprite<->bitmap switch.

    Format: magic 'RC' | count u8 | per costume {
        costume_id u8 | default_class u8 | n_anims u8 |
        n_anims x { chore u8, class u8 }
    }
    class codes: 0=SPRITE 1=BITMAP_PLANTED 2=BIGSPRITE 3=OPAQUE_BLOB.
    The runtime scans `count` variable-length records; a (costume, chore) miss
    falls back to the costume's default_class, and a costume miss to SPRITE.

    `left_out`: costumes the NPC pool left off this cart (only other carts'
    rooms dress actors in them); their rows could never match here, and the
    table has 512 B before the RA table (Loom cart 2 overflowed)."""
    if actor_cfg is None:
        actor_cfg = os.path.join(_DATA_ROOT, 'actor_config.json')
    try:
        cfg = json.load(open(actor_cfg))
    except Exception:
        return bytes(RC_INDEX_MAGIC) + b'\x00'
    costumes = cfg.get('render_classes', {}).get('costumes', {})
    rows = []
    skipped = []
    for co_str, e in costumes.items():
        co = int(co_str)
        if not (0 <= co <= 0xFF):
            continue
        if co in left_out:
            skipped.append(co)
            continue
        dc = RC_CLASS_CODE.get(e.get('default_class', 'SPRITE'), 0)
        anims = []
        for g_str, ae in e.get('anims', {}).items():
            g = int(g_str)
            if 0 <= g <= 0xFF:
                anims.append((g, RC_CLASS_CODE.get(ae.get('class', 'SPRITE'), 0)))
        anims.sort()
        rows.append((co, dc, anims))
    rows.sort()
    if skipped:
        print(f"  Render-class table: {len(skipped)} costume(s) not pooled on "
              f"this cart left out: {sorted(skipped)}")
    data = bytearray(RC_INDEX_MAGIC)
    data.append(min(len(rows), 255))
    for co, dc, anims in rows[:255]:
        data += struct.pack('<BBB', co, dc, min(len(anims), 255))
        for g, cls in anims[:255]:
            data += struct.pack('<BB', g, cls)
    return bytes(data)




_CYCLE_CELLS_CACHE = {}


def _cycle_cells_match(room, obj_ids):
    """Do all these objects in `room` cover EXACTLY the same cells?

    That is what makes a frame swap safe with one blit: the next frame's draw
    overwrites every cell the current one painted, so nothing has to be erased
    first.  Read from the room's baked .objimg — the bytes that ship — rather
    than trusting a flag in actor_animations.json.
    """
    import glob
    if room not in _CYCLE_CELLS_CACHE:
        cells = {}
        for path in glob.glob(os.path.join(_DATA_ROOT, 'rooms',
                                           f'room_{room:03d}_*', '*.objimg')):
            with open(path, 'rb') as f:
                data = f.read()
            # "OB" (u16 offsets) or, past 64 KB of blobs, "OL" (u32 offsets):
            # gen_object_patches.parse_sidecar reads both (the planted cannibals
            # took room 25 past 64 KB; this used to skip "OL",
            # so every cell lookup of such a room came back empty).
            if data[:2] not in (b'OB', b'OL'):
                continue
            import gen_object_patches as _gop
            _room_b, _recs = _gop.parse_sidecar(data)
            for r in _recs:
                cells[r['obj_id']] = frozenset((c['col'], c['row']) for c in r['cells'])
        _CYCLE_CELLS_CACHE[room] = cells
    cells = _CYCLE_CELLS_CACHE[room]
    sets = [cells.get(o) for o in obj_ids]
    return bool(sets[0]) and all(s == sets[0] for s in sets)


def _cycle_cells_of(room, obj_id):
    """The baked cell set of one object in `room` (None if not baked)."""
    if room not in _CYCLE_CELLS_CACHE:
        _cycle_cells_match(room, [obj_id])
    return _CYCLE_CELLS_CACHE[room].get(obj_id)


_cycle_cells_match.cells = _cycle_cells_of


def build_render_anim_table(actor_cfg=None, anim_cfg=None, sq_off=SQ_INDEX_OFF):
    """Serialize planted-bitmap actor animations from data/actor_animations.json
    for the engine driver.

    Format: magic 'RA' | count u8 | per animation a fixed 16-B record:
        room u8 | costume u8 | actor u8 | kind u8 | payload (12 B, kind-specific)
    One live kind:
      * kind 0 — retired at M7 (var-gated guard/eat cycles: the room-36 dogs
        and meat now play script-posted chores as kind 2).
      * kind 1 — retired at M4 (was the ego's throw row; the ego now plays
        through kind 2, costume-gated, on its own player slot).
      * kind 2 — SEQUENCES: the
        actor plays, for each script-posted animate(actor, chore) with a baked
        sequence, that sequence's frames (loop / once-and-hold / once-then-rest,
        paced in main-loop passes), and otherwise its REST sequence.  payload
        (tools/graphics/planted_sequences.ra_kind2_payload) =
          sq_addr u16 | sq_count u8 | rest u8 | presence_obj u16 | listen u8 |
          flags u8 | init chore u8 | 2 B spare
        sq_addr is the bank-8 ROMH address of the row's first SQ row (6 B each,
        see planted_sequences).  Every NPC `chore_map` entry is emitted as kind
        2 (idle -> rest, each mapped chore -> a one-frame hold) with no data
        change; v2 `sequences` entries are the native form.  An ego (actor 1)
        row must be `costume_gated` (flags bit0): the ego is a sprite actor
        planted only while it wears the row's costume (game.c update_actor ->
        sprite_rom.s ego_planted_tick, on its own player slot).  `presence_obj`
        (0 = none) makes the player honour a PRESENCE-GATED actor: the
        engine's presence hook owns that object's live state from putActorInRoom, and the player only
        plays while it is on — erasing its own frame when the actor leaves.
        Rest frame 0 IS that object, so exactly one owner ever draws it.

    Returns (ra_bytes, anim_off, sq_bytes): `anim_off` = synthetic obj ids
    forced DEFAULT-OFF — every frame but rest frame 0 (the rest pose stays ON as the entry draw, player-erased on the
    first chore).  `sq_bytes` is the SQ table for bank 8 ROMH offset `sq_off`."""
    import planted_sequences as ps
    if anim_cfg is None:
        anim_cfg = str(GP.actor_animations)
    if actor_cfg is None:
        actor_cfg = os.path.join(_DATA_ROOT, 'actor_config.json')
    try:
        cfg = json.load(open(anim_cfg))
    except Exception:
        return bytes(RA_INDEX_MAGIC) + b'\x00', set(), bytes(ps.SQ_MAGIC) + b'\x00'
    # Rows another cart owns (`carts`): their frames are not on this cart
    # (planted_foreign_ids), so their RA rows go too.
    elsewhere = [e for e in cfg.get('animations', []) if not planted_row_on_cart(e)]
    if elsewhere:
        print(f"  planted rows owned by other carts (\"carts\"): "
              f"{len(elsewhere)} left out: "
              + ", ".join(f"r{e['room']}/a{e.get('actor')}/CO_{int(e['costume']):03d}"
                          for e in elsewhere))
        cfg['animations'] = [e for e in cfg['animations'] if planted_row_on_cart(e)]
    # Objects the presence hook owns (actor_obj_map "presence": true) — an
    # animation whose frame 0 is one of these gates on its live state instead of
    # claiming its default state.
    presence = load_presence_gated_objs()
    # (room,actor) -> static synthetic_obj_id, so an animation replaces it.
    static_obj = {}
    try:
        acfg = json.load(open(actor_cfg))
        for room, rd in acfg.get('rooms', {}).items():
            for actor, e in rd.get('actors', {}).items():
                if 'synthetic_obj_id' in e:
                    static_obj[(int(room), int(actor))] = e['synthetic_obj_id']
    except Exception:
        pass

    def check_presence(room, actor, pres, static):
        if pres and pres not in presence:
            raise ValueError(
                f"actor_animations room {room} actor {actor}: presence_obj "
                f"{pres} is not flagged \"presence\": true in "
                f"actor_obj_map.json — nothing would ever set its state")
        if pres and static and static != pres:
            raise ValueError(
                f"actor_animations room {room} actor {actor}: presence_obj "
                f"{pres} but the actor's static pose is obj {static} — both "
                f"would draw at the same spot")
        if static and not pres and static in presence:
            raise ValueError(
                f"actor_animations room {room} actor {actor}: obj {static} is "
                f"presence-gated, so this entry must declare "
                f"\"presence_obj\": {static} (frame 0 = that object). Without "
                f"it the driver and the presence hook both claim it")

    # Room gate (planted_sequences.room_gated, on by default): the figure shows
    # only while actor_room[actor] == _current_room.  Inside a pseudo-room
    # _current_room holds the ALIAS while the scripts put actors in the host
    # room, so the raw compare would never match there.
    aliases = load_alias_map()
    aliased = set(aliases) | {a for v in aliases.values() for a in v}
    try:
        import costume_placements as _cp
        put_lit, put_comp = _cp.room_puts()
    except Exception as exc:
        print(f"  planted room gate: no script IR to check against ({exc})")
        put_lit, put_comp = None, set()
    try:
        wears = _cp.room_costumes()
    except Exception as exc:
        print(f"  planted costume gate: no placements to infer from ({exc})")
        wears = {}
    ego_actor = 1
    try:
        ego_actor = int(json.load(open(actor_cfg)).get('ego', {}).get('actor', 1))
    except Exception:
        pass

    def gate_flags(e, room, actor):
        flags = ps.entry_flags(e)
        # Costume gate, INFERRED when the entry does not state it: the scripts
        # dress this actor in another costume in this room, so the figure (a
        # picture of one costume) shows only while the actor wears its own.
        # Not for listen rows (the costume is the row's, not the actor's: the
        # meat plays actor 3's chores while actor 3 wears the dogs') nor the
        # ego (the placement scan does not see its costume; ego rows state it).
        if 'costume_gated' not in e and not e.get('listen') \
                and actor != ego_actor:
            other = sorted(wears.get((room, actor), set())
                           - {int(e['costume'])})
            if other:
                flags |= ps.FLAG_COSTUME_GATED
                print(f"  planted costume gate: room {room} actor {actor} "
                      f"costume {e['costume']} (scripts also dress it in "
                      f"{other}) — inferred")
        if not flags & ps.FLAG_ROOM_GATED:
            return flags
        if room in aliased:
            if e.get('presence') == 'room':
                raise ValueError(
                    f"actor_animations room {room} actor {actor}: \"presence\": "
                    f"\"room\" in an aliased room — the room gate compares the "
                    f"alias in _current_room and would never match")
            print(f"  planted room gate: room {room} actor {actor} is in an "
                  f"aliased room — left ungated (drawn whenever the room is)")
            return flags & ~ps.FLAG_ROOM_GATED
        if put_lit is not None and actor != ego_actor \
                and (room, actor) not in put_lit:
            if room in put_comp:
                print(f"  planted room gate: room {room} actor {actor} — no "
                      f"script puts that actor in the room by number, only a "
                      f"computed actor; check it appears")
            else:
                print(f"  WARNING planted room gate: no script ever puts actor "
                      f"{actor} in room {room}, so its figure never shows — "
                      f"set \"presence\": \"always\" if that is intended")
        return flags

    # One spot group over several COSTUMES: the scripts change the actor's
    # costume and place together (Loom room 9's actor 6 crosses the sky as
    # CO_037..040, each put at its own x), so the place alone says which row
    # plays.  Such rows are `spot` with "costume_gated": false, and carry one
    # shared costume byte: without the gate nothing but the group test
    # (sprite_rom.s ra_lookup_member) reads it.
    spot_key = {}                   # (room, actor) -> the group's costume byte
    for e in cfg.get('animations', []):
        if e.get('spot') and e.get('costume_gated') is False:
            k = (int(e['room']), int(e.get('actor', 0)) & 0xFF)
            spot_key[k] = min(int(e['costume']), spot_key.get(k, 0xFF))

    rows = []                       # (room, costume, actor, kind, payload | seqs)
    anim_off = set()
    for e in cfg.get('animations', []):
        room, costume = int(e['room']), int(e['costume'])
        if not (0 <= room <= 0xFF and 0 <= costume <= 0xFF):
            continue
        actor = int(e.get('actor', 0)) & 0xFF
        static = int(static_obj.get((room, actor), 0)) & 0xFFFF
        pres = int(e.get('presence_obj', 0) or 0)
        if actor == 1 and ('chore_map' in e or ps.is_v2(e)) \
                and not e.get('costume_gated'):
            # The ego is a sprite actor that goes planted only while it wears
            # this row's costume (ego_planted_tick + the player's costume gate,
            # flags bit0).  Ungated, it would be planted for the whole room.
            raise ValueError(
                f"actor_animations room {room} actor 1: an ego entry must be "
                f"\"costume_gated\": true (the ego is planted only in costume "
                f"{costume})")
        if 'chore_map' in e or ps.is_v2(e):
            # kind 2: sequences.  A chore_map entry converts 1:1 (its baked
            # frames are untouched); a v2 entry resolves through the same
            # module the baker used, so the ids here are the ids it baked.
            check_presence(room, actor, pres, static)
            flags = gate_flags(e, room, actor)
            if ps.is_v2(e):
                # the costume is required: the resolver leaves out frames
                # it cannot bake, so without it the ids would not be the
                # baker's
                import gen_actor_patches as gap
                co_path = gap.find_costume(f"CO_{costume:03d}")
                if co_path is None:
                    raise ValueError(f"actor_animations room {room} actor {actor}: "
                                     f"CO_{costume:03d} not found")
                seqs = ps.resolve_sequences(e, gap.load_costume(co_path))
            else:
                seqs = ps.sequences_from_chore_map(e, static)
            objs = ps.frame_objs(e, seqs)
            rest = ps.rest_index(seqs)
            for (i, k), o in objs.items():
                # every frame is player-drawn and default-OFF, except rest
                # frame 0: the entry draw paints it (default-ON), or the
                # presence hook does (then it is the gated object itself and
                # the run's own obj+0 is never rendered — keep that OFF too).
                if i == rest and k == 0:
                    continue
                if seqs[i].get('alias'):
                    continue                # as_rest: the rest run's own ids
                anim_off.add(o)
            if rest != ps.NO_REST and pres:
                anim_off.add(seqs[rest]['obj'])
            if rest != ps.NO_REST and not pres and flags & ps.FLAG_ROOM_GATED:
                # room-gated: the player draws rest frame 0 when the actor
                # is seen in the room, so it must not be on at entry.
                anim_off.add(seqs[rest]['obj'])
            if rest != ps.NO_REST and not pres and static and \
                    static != seqs[rest]['obj']:
                anim_off.add(static)        # superseded by the rest pose
            # Single-blit frame swap (frames bit 7) per sequence: when every
            # frame of a run carries the SAME cells (gen_actor_patches.
            # unify_cycle_cells), the next frame's draw covers the current one
            # whole and the player skips the erase (the room-28 pirates'
            # flicker).  VERIFIED from the baked bytes, never hand-declared.
            for i, sq in enumerate(seqs):
                run = [objs[(i, k)] for k in range(sq['frames'])]
                if sq.get('delta'):
                    # a delta run (gen_actor_patches._bake_delta) swaps by
                    # drawing over, so frame 0, the key, must hold every cell
                    # a later frame draws: the player erases the run through it
                    key = _cycle_cells_match.cells(room, run[0])
                    for o in run[1:]:
                        oc = _cycle_cells_match.cells(room, o)
                        if key is None or oc is None or not oc <= key:
                            raise ValueError(
                                f"actor_animations room {room} actor {actor}: "
                                f"delta frame obj {o} is not inside key frame obj "
                                f"{run[0]}'s cells — re-bake the entry")
                    sq['single_blit'] = True
                    continue
                sq['single_blit'] = sq['frames'] > 1 and _cycle_cells_match(room, run)
                if sq['overlay']:
                    rest_cells = _cycle_cells_match.cells(room, objs[(rest, 0)])
                    for o in run:
                        oc = _cycle_cells_match.cells(room, o)
                        if oc is None or rest_cells is None or not oc <= rest_cells:
                            raise ValueError(
                                f"actor_animations room {room} actor {actor}: "
                                f"overlay frame obj {o} is not baked inside rest "
                                f"frame obj {objs[(rest, 0)]}'s cells")
            if flags & ps.FLAG_UNIFY_ALL:
                # delta frames after the key hold only their changed cells
                # (checked inside the key above)
                tails = ps.delta_tail_objs(seqs)
                allrun = [o for o in objs.values() if o not in tails]
                if not _cycle_cells_match(room, allrun):
                    raise ValueError(
                        f"actor_animations room {room} actor {actor}: unify_all "
                        f"but the baked frames do not share one cell set")
            spot = None
            if flags & ps.FLAG_SPOT:
                # a spot-group member: played
                # only while the actor stands at its place.  The player draws
                # a member's rest when it takes over, as it does for a
                # room-gated row — so it must be room-gated, and the rest is
                # never default-ON (several members, one actor).
                if actor == ego_actor or pres or e.get('listen'):
                    raise ValueError(
                        f"actor_animations room {room} actor {actor}: a \"spot\" "
                        f"row cannot be the ego's, presence-gated or a listen row")
                if not flags & ps.FLAG_ROOM_GATED:
                    raise ValueError(
                        f"actor_animations room {room} actor {actor}: a \"spot\" "
                        f"row must be room-gated (no \"presence\": \"always\")")
                spot = ps.spot_anchor(e)
            if spot is not None and e.get('costume_gated') is False:
                costume = spot_key[(room, actor)]
            rows.append((room, costume, actor, 2, {
                'seqs': seqs, 'rest': rest, 'pres': pres,
                'listen': int(e.get('listen', 0) or 0), 'flags': flags,
                'init': ps.init_chore(e, seqs), 'spot': spot}))
        else:
            # kind 0 (var-gated guard/eat cycles) is retired: the dogs and the meat play
            # the chores room 36's scripts post, as `sequences`.
            raise ValueError(
                f"actor_animations room {room} actor {actor}: a `cycles` / "
                f"`gate` / `trigger_chore` entry is the retired kind 0 — write "
                f"it as v2 `sequences` (planted_sequences.py)")
    rows.sort(key=lambda r: r[:4])
    # Spot groups: one actor's spot rows must be consecutive among the room's
    # rows (the runtime groups them by adjacency — sprite_rom.s
    # ra_lookup_member), with spots further apart than the match tolerance.
    # A group is one (room, actor, costume): the runtime ends a group where the
    # actor or the costume changes, so an actor may own one group per costume
    # (room 59: LeChuck's CO_095 punch spots and CO_115 squeeze spots, which
    # share places -- the costume gate decides which group draws).
    _groups = {}
    for _i, (room, costume, actor, kind, pl) in enumerate(rows):
        if kind == 2 and pl.get('spot') is not None:
            _groups.setdefault((room, actor, costume), []).append(
                (_i, costume, pl['spot']))
    for (room, actor, costume), mem in _groups.items():
        idx = [m[0] for m in mem]
        if idx != list(range(idx[0], idx[0] + len(idx))):
            raise ValueError(f"planted spot group room {room} actor {actor} "
                             f"costume {costume}: rows not consecutive")
        for a in range(len(mem)):
            for b in range(a + 1, len(mem)):
                (xa, ya), (xb, yb) = mem[a][2], mem[b][2]
                if abs(xa - xb) <= ps.SPOT_TOL[0] and abs(ya - yb) <= ps.SPOT_TOL[1]:
                    raise ValueError(
                        f"planted spot group room {room} actor {actor}: spots "
                        f"{mem[a][2]} and {mem[b][2]} are within the match "
                        f"tolerance {ps.SPOT_TOL} — the actor would show both")
        print(f"  planted spot group: room {room} actor {actor} costume "
              f"{costume}, {len(mem)} spot(s) {[m[2] for m in mem]}")
    # Only this cart's rooms (and their pseudo-room aliases): the runtime scans
    # RA by current_room, so a row for a room another cart holds can never
    # match here.  Every row is still validated above.  RA has 512 B in bank 8
    # ROMH ($AA00, below RS) and the whole game's rows reached 515 B when room
    # 19's ego cannon row landed.
    cart_rooms = {int(r['scumm_id']) for r in ROOM_DEFS}
    cart_rooms |= {a for h in list(cart_rooms) for a in aliases.get(h, ())}
    rows = [r for r in rows if r[0] in cart_rooms]
    # A row whose every frame this cart drops (game.json `objimg_drop`: a
    # shared room's scene that plays on another cart) would draw nothing and
    # still take one of the room's anim slots, so it is left out of RA.
    drops = {int(r['scumm_id']): objimg_drop_ids(r) for r in ROOM_DEFS}
    def _all_dropped(r):
        drop = drops.get(r[0])
        if not drop or r[3] != 2:
            return False
        objs = {s['obj'] + k for s in r[4]['seqs'] for k in range(max(1, s['frames']))}
        return bool(objs) and objs <= drop
    gone = [r for r in rows if _all_dropped(r)]
    for r in gone:
        print(f"  planted row room {r[0]} actor {r[2]} costume {r[1]}: every "
              f"frame dropped on this cart (objimg_drop) -- left out of RA")
    rows = [r for r in rows if not _all_dropped(r)]
    # The runtime plays a room's first ANIM_NPC_SLOTS row groups (game.c
    # MAX_ANIMS; sprite_rom.s ra_lookup_member: a spot group is one, the
    # ego's rows are skipped): a room with more silently never plays the rest.
    ANIM_NPC_SLOTS = 6
    groups = {}
    prev = {}
    for r in rows:
        room, costume, actor = r[0], r[1], r[2]
        if actor == ego_actor and r[3] == 2:
            continue                # the ego's rows take no NPC place
        spot = r[3] == 2 and bool(r[4].get('spot'))
        if not (spot and prev.get(room) == (actor, costume)):
            groups.setdefault(room, []).append((actor, costume))
        prev[room] = (actor, costume) if spot else None
    for room, gs in sorted(groups.items()):
        if len(gs) > ANIM_NPC_SLOTS:
            raise ValueError(
                f"planted rows: room {room} has {len(gs)} row groups "
                f"(actor, costume) {gs} but the runtime plays only the first "
                f"{ANIM_NPC_SLOTS} (game.c MAX_ANIMS): drop another cart's rows "
                f"here with objimg_drop, or merge rows")
    # The SQ table: every kind-2 row's sequences, in row order, so a row's
    # SQ rows are consecutive and sq_addr + 6*i addresses its i-th.
    sq = bytearray()
    data = bytearray(RA_INDEX_MAGIC)
    data.append(min(len(rows), 255))
    for room, costume, actor, kind, payload in rows[:255]:
        if kind == 2:
            k2 = payload
            sq_addr = 0xA000 + sq_off + 3 + len(sq)
            for s in k2['seqs']:
                sq += ps.sq_row_bytes(s, s.get('single_blit', False))
            payload = ps.ra_kind2_payload(sq_addr, len(k2['seqs']), k2['rest'],
                                          k2['pres'], k2['listen'], k2['flags'],
                                          k2['init'], k2.get('spot'))
        data += struct.pack('<BBBB', room, costume, actor, kind) + payload
    nsq = len(sq) // ps.SQ_ROW_SIZE
    if nsq > 255:
        raise ValueError(f"SQ table: {nsq} sequences > 255")
    sq_bytes = bytes(ps.SQ_MAGIC) + bytes([nsq]) + bytes(sq)
    return bytes(data), anim_off, sq_bytes


# (bank, roml_offset, mask bytes) of every >8 KB wide-room mask, filled by
# build_all_room_chips Phase 3b; read back from the assembled cart just
# before the .crt is written (the tail lives in ROMH, where the gap pools
# could otherwise reach it).
OVERSIZED_MASK_PLACEMENTS = []

# (scumm_id, bank, offset, in_romh, encoded, raw) of every wide mask (all are
# packed in the column format), filled by Phase 3b; the gate before the .crt
# is written decodes each from the assembled cart and compares every window
# offset with the raw mask (plan_mask_rolling_buffer M1).
MASK_COLUMN_PLACEMENTS = []


def _bank_halves(all_banks, bank):
    """(roml, romh) for a bank, defaulting to UNWRITTEN FLASH.

    A bank nothing claims has no all_banks entry — that is why a fully-freed
    bank drops out of the .crt.  The free-bank sweep in build_all_room_chips
    now offers those banks as gaps, so every consumer has to be able to read
    one, and what it physically holds is $FF.
    """
    return all_banks.get(bank, (b'\xff' * CHIP_SIZE, b'\xff' * CHIP_SIZE))


def og_relocation(num_gscript_ef_banks, lc_banks=()):
    """This cart's OG index region when game.json moves it out of bank 8
    (cart "og_index"; game_paths.og_index_region, the same function
    gen_game_limits emits the engine's GAME_OG_BANK/ADDR from), else None.

    The region's bank is RESERVED from every room packer (extra_reserved of
    build_all_room_chips) so no column, view or bundle can land in it; the
    rest of the bank goes back to the pool via og_offer_rest.  A bank the
    cart needs for anything fixed is refused here, not discovered as
    corruption later."""
    bank, off, size, moved = og_index_region(_CART)
    if not moved:
        return None
    taken = set(FIXED_BANKS) | {GSCRIPT_FIRST_BANK + i
                                for i in range(num_gscript_ef_banks)}
    taken |= set(lc_banks)
    if bank in taken:
        raise ValueError(f"og_index bank {bank} is a fixed/gscript/limb-"
                         f"compositor bank on cart {_CART.get('id')!r}")
    if off < CHIP_SIZE < off + size:
        raise ValueError(f"og_index [{off}:{off + size}] straddles ROML/ROMH")
    for cs, ce in SND_ROMH_CLAIMS.get(bank, ()):
        if off + size > CHIP_SIZE + cs and off < CHIP_SIZE + ce:
            raise ValueError(f"og_index overlaps a SID region in bank {bank}")
    return bank, off, size


def _og_check_engine_constants(og):
    """The engine reads the OG index from compile-time constants; fail the
    build if game_limits.inc (what objimg_draw.s was assembled against)
    disagrees with where this build just wrote it — a stale .inc after a
    game.json og_index edit would otherwise draw no object images at all."""
    lim = game_limits_inc()
    if 'GAME_OG_BANK' not in lim:
        raise ValueError("game_limits.inc has no GAME_OG_BANK — regenerate it "
                         "(tools/build/gen_game_limits.py; make does)")
    if og:
        want = (og[0], 0x8000 + og[1])
    else:
        want = (OBJIMG_INDEX_BANK, 0xA000 + OBJIMG_INDEX_OFF)
    got = (lim['GAME_OG_BANK'], lim.get('GAME_OG_ADDR'))
    if got != want:
        raise ValueError(f"OG index written at bank {want[0]} ${want[1]:04X} but "
                         f"game_limits.inc says bank {got[0]} ${got[1] or 0:04X} — "
                         f"stale engine constants (rebuild with the right CART=)")


def og_offer_rest(objimg_free, og):
    """Offer the OG bank minus the index region to the pool, as separate ROML
    and ROMH ranges (the shape every other gap uses).  The bank is reserved,
    so the free-bank sweep of build_all_room_chips skipped it."""
    if og is None:
        return objimg_free
    bank, off, size = og
    rest = _subtract_range([(bank, 0, CHIP_SIZE), (bank, CHIP_SIZE, CHIP_SIZE)],
                           bank, off, off + size)
    return list(objimg_free) + [g for g in rest if g[2] > 0]


def build_cp_index(placement, spr_colors, fmts=None):
    """Serialize the costume pool index: magic | count | per
    { costume_id u8, spr u8, bank u8, offset u16 }.  offset = combined
    16K-window offset ($8000+offset).

    The blob FORMAT is packed into the spare
    high bits of the `bank` byte — the EF bank is 0..0x3F so bits 6-7 are free:
    bit7 = has a frame directory (v3, fmt 1), bit6 = chore-only prop (fmt 2).
    A pure-v1 pool leaves both bits clear, so the CP index is byte-identical to a
    pre-plan cart.  The runtime MUST mask #$3F before writing EASYFLASH_BANK."""
    keys = sorted(placement)
    data = bytearray(CP_INDEX_MAGIC)
    data.append(len(keys))
    for co in keys:
        bank, off = placement[co]
        assert bank <= 0x3F and co <= 0xFF
        # bit7 = directory (fmt 1), bit6 = chore-only prop (fmt 2). NOT
        # `fmt << 6`: that put fmt 1 on bit6 and fmt 2 on bit7, the opposite of
        # both this docstring and _load_npc_costume_frame, which resolves the
        # directory on bit7 (`bit NPC_BANK / bpl`). Every v3-dir costume was
        # therefore skipping its directory at runtime and indexing physical
        # slots with a logical index. The Python dereference gate could not see
        # it — it checks the blob, not the bits the asm reads.
        fmt = (fmts or {}).get(co, 0)
        # Both bits (fmt 3): a directory of 192 B T frames (tall_sprites.py).
        fmt_bits = {0: 0, 1: 0x80, 2: 0x40, 3: 0xC0}[fmt]
        bank_byte = bank | fmt_bits
        data += struct.pack('<BBBH', co, sprite_ink_byte(spr_colors[co]),
                            bank_byte, off)
    return bytes(data)


def build_ci_index(cx_offsets):
    """Serialize the curated-frame index: magic 'CI' | count u8 | per
    { costume u8, cx_off u16 } (3 B).  cx_off = combined 16K-window offset of the
    costume's CX header ($8000+cx_off).

    Returns b'' when NO costume is curated, so an un-curated build writes nothing
    into bank 8 ROMH here and stays byte-identical to a pre-Phase-4 cart (the
    Slice B regression gate).  The runtime treats an absent/$FF-padded CI region
    as 'no curated costumes' — the legacy stand/walk path is untouched."""
    rows = sorted(cx_offsets.items())
    if not rows:
        return b''
    data = bytearray(CI_INDEX_MAGIC)
    data.append(min(len(rows), 255))
    for co, cx_off in rows[:255]:
        assert co <= 0xFF
        data += struct.pack('<BH', co, cx_off)
    return bytes(data)


GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX = _blob_paths(GP, _CART)
GSCRIPT_PACKED_BIN, GSCRIPT_PACKED_INDEX = _packed_blob_paths(GP, _CART)
_check_adopted_scripts(GP, _CART, ROOM_DEFS, GSCRIPT_PACKED_INDEX)


LC_ROM_BIN = 'lc_bank.bin'                  # Makefile $(LC_ROM), src/lc/lc_bank.s
LC_DIR_OFF = 0x0F80                         # bank 8 ROMH offset (=$AF80), after TT


def limb_compositor_banks(room_defs, num_gscript_ef_banks, with_code=True):
    """The limb compositor banks this cart ships (docs/design_runtime_limb_
    compositor.md §5.4): [{'bank', 'image', 'free', 'costumes'}].

    tools/graphics/limb_compositor.py emit writes whole 16 KB images (absolute CPU
    addresses only, so any bank number works) plus a manifest.  A bank ships
    when one of its costumes is put in a room this cart has.  Bank numbers
    come from the top of the cart down, past the fixed and gscript banks; the
    room packer fills from the bottom.  Stale images (the manifest signature
    differs from the inputs') stop the build."""
    path = os.path.join(GP.base, 'limb_compositor', 'manifest.json')
    if not os.path.exists(path):
        return []
    with open(path) as f:
        manifest = json.load(f)
    rooms = {r['scumm_id'] for r in room_defs}
    cart = (_CART or {}).get('id', '')
    # a costume may also be limited to carts (limb_compositor.json `carts`):
    # CO_092's room 70 is on cart 1 too, as a cameo the head never reaches
    ship = [b for b in manifest['banks']
            if any(set(manifest['costumes'][str(c)]['rooms']) & rooms
                   and cart in manifest['costumes'][str(c)].get('carts', [cart])
                   for c in b['costumes'])]
    if not ship:
        return []
    if _TOOLS_DIR not in sys.path:
        sys.path.insert(0, _TOOLS_DIR)
    import limb_compositor as lc
    if manifest['signature'] != lc.input_signature(GP):
        raise SystemExit(f"{path} is stale (its inputs changed): run "
                         f"python3 tools/graphics/limb_compositor.py emit (make does)")
    taken = set(FIXED_BANKS) | {GSCRIPT_FIRST_BANK + i for i in range(num_gscript_ef_banks)}
    nums = [bn for bn in range(EF_MAX_BANKS - 1, -1, -1) if bn not in taken][:len(ship)]
    lo, hi = manifest['code_window']
    code = b''
    if with_code:                   # --gen-room-table needs the bank numbers only
        with open(LC_ROM_BIN, 'rb') as f:
            code = f.read()
    if len(code) > hi - lo:
        raise SystemExit(f"{LC_ROM_BIN}: {len(code)} B overflows the compositor "
                         f"code window ({hi - lo} B)")
    out = []
    for bn, b in zip(nums, ship):
        with open(os.path.join(GP.base, 'limb_compositor', b['file']), 'rb') as f:
            img = bytearray(f.read())
        assert len(img) == 2 * CHIP_SIZE
        assert all(x == 0xFF for x in img[lo:hi]), 'code window not empty'
        img[lo:lo + len(code)] = code
        out.append({'bank': bn, 'image': bytes(img), 'free': b['free'],
                    'costumes': b['costumes'],
                    'walkers': [c for c in b['costumes']
                                if len(manifest['costumes'][str(c)].get('facings', {})) > 1],
                    # a walker split by axis over two banks: this one holds S/N
                    'sn': [c for c in b['costumes']
                           if len({v['bank'] for v in manifest['costumes'][str(c)]
                                   .get('facings', {}).values()}) > 1
                           and min(b.get('facings', {}).get(str(c), [0])) >= 2]})
    return out


def build_lc_dir(lc_banks):
    """LC directory (bank 8 ROMH, LC_DIR_OFF): 'L' 'C' n, n x (costume, bank)
    — which compositor bank draws a costume (game/lc_draw.s lc_find_bank).
    Bank bit 7: the costume is baked for several facings (it walks), so the
    engine passes the actor's facing and posts the walk / stand chores.  Bit
    6: a walker split over two banks by axis -- this row's bank holds the S/N
    facings, the other row's W/E (lc_draw.s lc_find_bank picks by facing)."""
    rows = [(co, b['bank'] | (0x80 if co in b.get('walkers', ()) else 0)
             | (0x40 if co in b.get('sn', ()) else 0))
            for b in lc_banks for co in b['costumes']]
    return b'LC' + bytes([len(rows)]) + b''.join(bytes(r) for r in rows)


def compute_gscript_ef_banks():
    """Number of EF banks the global-script images occupy.

    Single source of truth so the bank-layout passes (pack_rooms,
    build_all_room_chips) and the gscript emit loop all reserve/use the same
    bank count. Mismatch silently corrupts room columns — see the note in
    build_all_room_chips()."""
    if not _packed_blob_present():
        return 0
    num_images = os.path.getsize(GSCRIPT_PACKED_BIN) // CHIP_SIZE
    return (num_images + 1) // 2


def gscript_romh_scavenge_bank():
    """The global-scripts tail bank whose ROMH is free, or None.

    When the image count is odd the last EF bank carries one image in ROML and
    leaves its ROMH empty — that 8 KB is reclaimable for room views/bundles. An
    even count fills both halves of every gscript bank, so nothing is free."""
    if not _packed_blob_present():
        return None
    num_images = os.path.getsize(GSCRIPT_PACKED_BIN) // CHIP_SIZE
    if num_images % 2 == 0:
        return None
    return GSCRIPT_FIRST_BANK + (num_images // 2)


def _place_16kb_bundle(bundle, used, single_banks, single_romh, single_bank_used, what):
    """Give a bundle over 8 KB a bank of its own (ROML + ROMH), registered as a
    single bank so Phase 4 can share any free ROMH.  One over 16 KB keeps its
    message table in the next bank (build_room), so it takes two adjacent ones.
    Returns the first bank."""
    span = (len(bundle) + 2 * CHIP_SIZE - 1) // (2 * CHIP_SIZE)
    for dbn in range(1, 65 - span):
        banks = range(dbn, dbn + span)
        if not any(b in used or b in SND_ROMH_CLAIMS for b in banks):
            break
    else:
        raise ValueError(f"No {span} adjacent free banks for the bundle of {what}")
    for i, b in enumerate(banks):
        part = bundle[i * 2 * CHIP_SIZE:(i + 1) * 2 * CHIP_SIZE]
        used.add(b)
        roml, romh = bytearray(b'\xFF' * CHIP_SIZE), bytearray(b'\xFF' * CHIP_SIZE)
        roml[0:min(len(part), CHIP_SIZE)] = part[:CHIP_SIZE]
        romh[0:max(0, len(part) - CHIP_SIZE)] = part[CHIP_SIZE:]
        single_banks[b], single_romh[b] = roml, romh
        single_bank_used[b] = min(len(part), CHIP_SIZE) if i else CHIP_SIZE
    return dbn


def _xroom_by_slot_bank():
    """game_limits GAME_XROOM_BY_SLOT_BANK (gen_game_limits.py): the engine
    decides a print belongs to the CURRENT room when the printing script runs
    from the current room's bundle bank, and then ignores the cross-room
    message latch.  Sound only while every room's script bundle has a bank of
    its own (an item's handler from a room sharing that bank would read the
    current room's messages)."""
    m = GP.manifest()
    return bool(m.get('dialect', {}).get('xroom_by_slot_bank',
                                        m.get('scumm_version', 4) >= 5))


def check_bundle_banks_unshared(room_info, room_defs):
    """Fail the build when two rooms' script bundles share a bank under
    GAME_XROOM_BY_SLOT_BANK (see _xroom_by_slot_bank).  A pseudo-room on its
    host's bundle is the host (room_defs here may be the placement copies that
    carry bundle_host: MI2's jungle 140-155 over 96-98); aliases are added
    after this runs."""
    if not _xroom_by_slot_bank():
        return
    host = {r['scumm_id']: r.get('bundle_host') for r in room_defs}
    owners = {}
    for ri in room_info:
        if ri.get('orphan'):
            continue
        rid = host.get(ri['scumm_id']) or ri['scumm_id']
        owners.setdefault(ri['bundle_bank'], set()).add(rid)
    shared = {b: sorted(o) for b, o in owners.items() if len(o) > 1}
    if shared:
        raise SystemExit(
            "bundle banks shared under dialect.xroom_by_slot_bank: "
            + "; ".join(f"bank {b}: rooms {o}" for b, o in sorted(shared.items()))
            + ".  The engine would read an item handler from one of these rooms "
            "as the other room's own script and print the wrong room's "
            "message.  find_romh_bank should have kept them apart: fix the "
            "placement, or turn the dialect flag off for this game.")


def build_all_room_chips(room_defs, num_gscript_ef_banks, gscript_romh_bank=None,
                         persist_page=None, extra_reserved=(), bank4_romh_page=None):
    """Load room data from files and build bank chip tuples.

    Args:
      room_defs: list of room definitions
      num_gscript_ef_banks: number of EF banks the global-script images occupy
        (banks GSCRIPT_FIRST_BANK .. GSCRIPT_FIRST_BANK+N-1). MUST match what the
        gscript emit loop in main() actually writes — otherwise the wide-column
        packer treats a gscript bank as free, allocates room columns into it, and
        the gscript emit silently clobbers those columns during the all_banks
        merge (this is exactly what scrambled the right half of the Alley once
        global scripts grew from 7 to 8 banks).
      gscript_romh_bank: the gscript tail bank whose ROMH is free (odd image
        count), or None. Its 8 KB ROMH is added to the scavengeable pool so room
        views/bundles can drain into it — reclaiming the capacity the extra
        gscript ROML bank would otherwise cost. See gscript_romh_scavenge_bank().

    Returns: (chips, room_info, col_index_romh) where
      chips = list of (bank_num, roml_bytes, romh_bytes)
      room_info = list of dicts with room_table metadata
      col_index_romh = 8KB ROMH data for bank 8 (column range index)
    """
    # Build set of banks reserved by system + single rooms (not available for columns)
    reserved = set(FIXED_BANKS) | set(extra_reserved)
    # Global scripts occupy GSCRIPT_FIRST_BANK .. +num_gscript_ef_banks-1.
    for i in range(num_gscript_ef_banks):
        reserved.add(GSCRIPT_FIRST_BANK + i)
    # The gscript tail bank's ROMH (if free) is scavengeable like the static ones.
    romh_scavengeable = tuple(ROMH_SCAVENGEABLE_BANKS) + (
        (gscript_romh_bank,) if gscript_romh_bank is not None else ())
    # Single room banks
    for rdef in room_defs:
        if rdef['type'] != 'wide' and rdef.get('bank', 0) > 0:
            reserved.add(rdef['bank'])

    # Phase 1: Pack all wide columns across shared banks
    col_banks, room_col_ranges, room_bundles, col_slots_end = pack_wide_columns(room_defs, reserved)

    chips = []
    room_info = []
    # Extra ROML free ranges (bank, start, length) the high-water harvest in
    # Phase 6 can't see: col-bank slot tails, fullscreen-view tails, fallback-
    # mask tails. Exact byte extents from THIS packer's own placement — never
    # an $FF scan.
    extra_roml_free = []

    # Phase 2: Emit column bank chips (with bundle data in base banks)
    for bank_num in sorted(col_banks.keys()):
        roml = col_banks[bank_num]
        romh = bytearray(b'\xFF' * CHIP_SIZE)
        roml_bundle_end = None
        # Check if any room's bundle goes in this bank's ROMH
        for scumm_id, (bbank, bdata, in_romh, is_16kb) in room_bundles.items():
            if bbank == bank_num and bdata:
                if is_16kb:
                    pass  # 16KB bundles get dedicated banks in Phase 3c
                elif in_romh:
                    romh[0:len(bdata)] = bdata
                else:
                    roml[BUNDLE_OFFSET:BUNDLE_OFFSET+len(bdata)] = bdata
                    roml_bundle_end = max(roml_bundle_end or 0,
                                          BUNDLE_OFFSET + len(bdata))
        chips.append((bank_num, bytes(roml), bytes(romh)))
        # Free ROML in a col bank: between the last slot and the ROML bundle
        # (or bank end), plus above the bundle's end.
        slots_end = col_slots_end[bank_num]
        limit = BUNDLE_OFFSET if roml_bundle_end is not None else CHIP_SIZE
        if slots_end < limit:
            extra_roml_free.append((bank_num, slots_end, limit - slots_end))
        if roml_bundle_end is not None and roml_bundle_end < CHIP_SIZE:
            extra_roml_free.append((bank_num, roml_bundle_end,
                                    CHIP_SIZE - roml_bundle_end))

    # Phase 3: Emit mask banks + bundle-only banks + room_info for wide rooms
    wide_room_meta = {}  # scumm_id → (bundle_bank, bundle_in_romh, mask, rdef)
    raw_wide_masks = {}  # scumm_id → raw .mask.bin of a column-packed mask (gate)
    MASK_COLUMN_PLACEMENTS.clear()
    for rdef in room_defs:
        if rdef['type'] != 'wide':
            continue
        base = rdef['base']
        scumm_id = rdef['scumm_id']
        name = rdef['name']
        mask = read_room_mask(rdef)
        if mask:
            # Column format (plan_mask_rolling_buffer §2.3): the blob the cart
            # ships; gfx/mask_wide_rom.s decodes it, one column per scroll
            # step.  The raw mask stays for the read-back gate.  Everything
            # downstream (3b packing, fallback, room_info) just sees a smaller
            # blob; mask_bpr in the room table is unchanged.
            raw_wide_masks[scumm_id] = mask
            mask = mask_columns.encode(mask)

        if scumm_id not in room_bundles:
            # No wide data — bundle-only
            bundle = read_room_bundle(rdef)
            bank = rdef['bank']
            roml = bytearray(b'\xFF' * CHIP_SIZE)
            if bundle:
                roml[BUNDLE_OFFSET:BUNDLE_OFFSET+len(bundle)] = bundle
            chips.append((bank, bytes(roml), pad(bytes(), CHIP_SIZE)))
            room_info.append({
                'scumm_id': scumm_id, 'name': name,
                'view_bank': bank, 'bundle_bank': bank,
                'view_offset_hi': 0, 'mask_bank': 0,
                'mask_bpr': rdef.get('mask_bpr', 0),
                'flags': 'ROOM_FLAG_WIDE',
                'mask_offset_hi': 0,
            })
            continue

        bundle_bank, bundle_data, bundle_in_romh, bundle_is_16kb = room_bundles[scumm_id]
        # Mask info filled in Phase 3b below
        wide_room_meta[scumm_id] = (bundle_bank, bundle_in_romh, mask, rdef, bundle_is_16kb, bundle_data)

    # Phase 3b: Bin-pack wide room masks into ROMH of existing column banks.
    # Masks that fit in 8KB go into column bank ROMH (freeing dedicated mask banks).
    # Oversized masks (>8KB) fall back to a dedicated bank: ROML from the
    # mask's offset, the remainder in the SAME bank's ROMH from $A000.  The
    # copier (scroll_rom.s mask_helper_code) maps the bank in 16K mode, so
    # ROML $9FFF runs straight on into ROMH $A000.  Until 2026-10-20 the
    # remainder was silently dropped and the empty ROMH was handed to the
    # free pool, so rows past byte 8192 read objimg/SID bytes (rooms 012,
    # 033, 065).
    mask_alloc = {}      # scumm_id → (bank_num, offset_hi, in_romh)
    existing_banks = {b for b, _, _ in chips}

    # Identify column banks with free ROMH (no bundle in ROMH)
    col_romh_used = {}   # bank_num → bytes used in ROMH
    for scumm_id, (bbank, bdata, in_romh, is_16kb) in room_bundles.items():
        if in_romh and bdata and not is_16kb:
            col_romh_used[bbank] = len(bdata)

    # Build ROMH packing state for column banks
    romh_banks = {}      # bank_num → bytearray (ROMH content)
    romh_bank_used = {}  # bank_num → bytes used
    for bn in sorted(col_banks.keys()):
        if bn not in col_romh_used:
            romh_banks[bn] = bytearray(b'\xFF' * CHIP_SIZE)
            romh_bank_used[bn] = 0

    # Fallback: dedicated ROML banks for oversized masks
    fallback_mask_banks = {}
    fallback_mask_used = {}
    fallback_mask_romh = {}      # bank → bytearray: tails of >8 KB masks
    fallback_romh_reserved = {}  # bank → ROMH bytes the tail occupies (page-aligned)
    OVERSIZED_MASK_PLACEMENTS.clear()

    # Collect masks sorted by size descending (FFD)
    mask_items = []
    for scumm_id, (_, _, mask, rdef, _, _) in wide_room_meta.items():
        if mask and len(mask) > 0:
            mask_items.append((len(mask), scumm_id, mask))
    mask_items.sort(reverse=True)

    def find_romh_mask_bank(needed):
        """Find a column bank ROMH with room for this mask."""
        aligned = ((needed + 255) // 256) * 256
        for bn in sorted(romh_banks.keys()):
            if (romh_bank_used[bn] + aligned <= CHIP_SIZE
                    and not snd_claim_blocks(bn, romh_bank_used[bn],
                                             romh_bank_used[bn] + aligned)):
                return bn
        return None

    def find_fallback_mask_bank(needed):
        """Allocate a dedicated ROML bank for oversized mask."""
        aligned = ((needed + 255) // 256) * 256
        for bn in sorted(fallback_mask_banks.keys()):
            if fallback_mask_used[bn] + aligned <= CHIP_SIZE:
                return bn
        # A new bank takes the mask at ROML offset 0; anything past 8 KB is
        # its ROMH tail, which must stay clear of the music regions.
        tail = ((max(0, needed - CHIP_SIZE) + 255) // 256) * 256
        for bn in range(1, 64):
            if bn not in col_banks and bn not in reserved and bn not in existing_banks and bn not in fallback_mask_banks and bn not in romh_banks:
                if tail and snd_claim_blocks(bn, 0, tail):
                    continue
                return bn
        raise ValueError("No free banks for oversized mask")

    romh_mask_count = 0
    for sz, scumm_id, mask_data in mask_items:
        aligned_sz = ((sz + 255) // 256) * 256
        if sz <= CHIP_SIZE:
            bn = find_romh_mask_bank(sz)
        else:
            bn = None

        if bn is not None:
            # Pack into column bank ROMH
            offset = romh_bank_used[bn]
            romh_banks[bn][offset:offset + sz] = mask_data
            offset_hi = offset >> 8
            mask_alloc[scumm_id] = (bn, offset_hi, True)
            if scumm_id in raw_wide_masks:
                MASK_COLUMN_PLACEMENTS.append((scumm_id, bn, offset, True, mask_data, raw_wide_masks[scumm_id]))
            romh_bank_used[bn] = offset + aligned_sz
            romh_mask_count += 1
            print(f"Room {scumm_id} mask: {sz}B → bank {bn} ROMH offset ${offset:04X} (offset_hi={offset_hi})")
        else:
            # Fallback: dedicated ROML bank
            fbn = find_fallback_mask_bank(sz)
            if fbn not in fallback_mask_banks:
                fallback_mask_banks[fbn] = bytearray(b'\xFF' * CHIP_SIZE)
                fallback_mask_used[fbn] = 0
            offset = fallback_mask_used[fbn]
            head = mask_data[:CHIP_SIZE - offset]
            tail = mask_data[CHIP_SIZE - offset:]
            fallback_mask_banks[fbn][offset:offset + len(head)] = head
            if tail:
                if len(tail) > CHIP_SIZE:
                    raise ValueError(f"Room {scumm_id} mask: {sz}B does not fit one 16 KB bank")
                if fbn in fallback_mask_romh:
                    raise ValueError(f"Room {scumm_id} mask: bank {fbn} ROMH already holds a mask tail")
                fallback_mask_romh[fbn] = bytearray(b'\xFF' * CHIP_SIZE)
                fallback_mask_romh[fbn][:len(tail)] = tail
                # Reserve by length, not by content: a tail ending in $FF
                # (opaque) bytes must not look free to romh_high_water().
                fallback_romh_reserved[fbn] = ((len(tail) + 255) // 256) * 256
            OVERSIZED_MASK_PLACEMENTS.append((fbn, offset, bytes(mask_data)))
            offset_hi = offset >> 8
            mask_alloc[scumm_id] = (fbn, offset_hi, False)
            if scumm_id in raw_wide_masks:
                MASK_COLUMN_PLACEMENTS.append((scumm_id, fbn, offset, False, mask_data, raw_wide_masks[scumm_id]))
            fallback_mask_used[fbn] = offset + aligned_sz
            print(f"Room {scumm_id} mask: {sz}B → bank {fbn} ROML (oversized fallback) offset ${offset:04X}"
                  + (f" + ROMH {len(tail)}B" if tail else ""))

    # Update column bank chips with ROMH mask data
    for ci, (cb, cr, crh) in enumerate(chips):
        if cb in romh_banks and any(b != 0xFF for b in romh_banks[cb]):
            chips[ci] = (cb, cr, bytes(romh_banks[cb]))

    # Emit fallback mask bank chips (if any)
    for bn in sorted(fallback_mask_banks.keys()):
        chips.append((bn, bytes(fallback_mask_banks[bn]),
                      bytes(fallback_mask_romh.get(bn, pad(bytes(), CHIP_SIZE)))))
        used = min(fallback_mask_used[bn], CHIP_SIZE)
        if used < CHIP_SIZE:
            extra_roml_free.append((bn, used, CHIP_SIZE - used))

    saved_banks = len(mask_items) - len(fallback_mask_banks) - romh_mask_count + romh_mask_count
    print(f"Mask packing: {romh_mask_count} in col ROMH, {len(fallback_mask_banks)} in dedicated banks (freed {len(mask_items) - len(fallback_mask_banks) - romh_mask_count + romh_mask_count} banks vs old scheme)")

    # Phase 3c: Emit room_info for wide rooms.
    # Declare single_* dicts early so 16KB banks can register here for Phase 4 sharing.
    single_banks = {}      # bank_num → bytearray (ROML)
    single_romh = {}       # bank_num → bytearray (ROMH)
    single_bank_used = {}  # bank_num → bytes used

    # Scavenged banks: their ROML is reserved for system use but their ROMH
    # is empty at build time and can host orphan room bundles. Pre-register
    # in single_banks so find_romh_bank considers them, with ROML marked as
    # fully used so find_single_bank never returns them. Their real ROML is
    # merged back in by the assembly phase (see the merge block near the
    # end of main()).
    #   Bank 4-7 ROML = game code copied to RAM at boot (ROMH unused at runtime)
    #   Bank 18 ROML = bmptext ROM; Bank 18 ROMH = all 0xFF (unused)
    #   gscript tail bank ROML = final gscript image; its ROMH = all 0xFF
    for _bn in romh_scavengeable:
        single_banks[_bn] = bytearray(b'\xFF' * CHIP_SIZE)
        single_romh[_bn] = bytearray(b'\xFF' * CHIP_SIZE)
        single_bank_used[_bn] = CHIP_SIZE  # ROML is reserved, no room for view/mask

    # Bank-18 ROMH bottom hosts the persistent ext-state page (conv_persist.s
    # via bmptextcode.cfg ROMH18): seed it so the content-scanning allocators
    # pack bundles page-aligned ABOVE it.  The real (patched) page is passed
    # by the full build so the end-of-main merge sees identical bytes on the
    # room and system sides; layout-only invocations (--gen-room-table) pass
    # None and get a zero placeholder with the same 512-B footprint (the
    # $A1FF sentinel keeps the real page's footprint at exactly 512 B too).
    _pp = persist_page if persist_page is not None else b'\x00' * PERSIST_PAGE_SIZE
    single_romh[18][:len(_pp)] = _pp
    # Bank-4 ROMH bottom: the UI font table of a font with accented letters
    # (ui_font_romh_size).  Same idea: the real bytes in the full build, a
    # placeholder of the same footprint in the layout-only pass (the font
    # never holds a $FF byte: ink <= 5 px, advance <= 8).
    _f4 = (bank4_romh_page if bank4_romh_page is not None
           else b'\x00' * ui_font_romh_size())
    single_romh[4][:len(_f4)] = _f4

    # Fully scavenged banks: entirely empty in the baseline build — available
    # for a complete single-room allocation (view + mask + bundle).
    for _bn in FULLY_SCAVENGEABLE_BANKS:
        single_banks[_bn] = bytearray(b'\xFF' * CHIP_SIZE)
        single_romh[_bn] = bytearray(b'\xFF' * CHIP_SIZE)
        single_bank_used[_bn] = 0

    # Build used-bank set for 16KB bundle allocation (include reserved to avoid gscript conflicts)
    all_used_3c = reserved | set(col_banks.keys()) | set(fallback_mask_banks.keys()) | set(b for b, _, _ in chips)
    for scumm_id, (bundle_bank, bundle_in_romh, mask, rdef, bundle_is_16kb, bundle_data) in wide_room_meta.items():
        name = rdef['name']
        mask_bank_num = 0
        mask_offset_hi = 0
        mask_in_romh = False
        if scumm_id in mask_alloc:
            mask_bank_num, mask_offset_hi, mask_in_romh = mask_alloc[scumm_id]

        # 16KB bundles: allocate dedicated bank with ROML+ROMH.
        # Register in single_banks/single_romh (not chips) so Phase 4 can share
        # the free ROMH with orphan views/bundles — avoids exceeding 64 banks.
        actual_bundle_bank = bundle_bank
        if bundle_is_16kb and bundle_data:
            actual_bundle_bank = _place_16kb_bundle(
                bundle_data, all_used_3c, single_banks, single_romh, single_bank_used,
                f"wide room {scumm_id} ({name})")
            overflow = min(len(bundle_data), 2 * CHIP_SIZE) - CHIP_SIZE
            print(f"  Room {scumm_id} ({name}): 16KB bundle → bank {actual_bundle_bank} (ROML={CHIP_SIZE}, ROMH={overflow})")

        flags = 'ROOM_FLAG_WIDE'
        if mask:
            flags += ' | ROOM_FLAG_HAS_MASK'
        if bundle_is_16kb:
            flags += ' | ROOM_FLAG_ROML_BUNDLE'
        elif bundle_in_romh:
            flags += ' | ROOM_FLAG_ROMH_BUNDLE'
        if mask_in_romh:
            flags += ' | ROOM_FLAG_MASK_IN_ROMH'
        if rdef.get('fullscreen_layout') and not rdef.get('windowed'):
            # Drives _room_fullscreen=1 → load_wide_view sets HELPER_ROWS=25,
            # painting all 25 char rows (200px) instead of the 18-row default.
            # 'windowed' (per cart): keep the 200-px view data but enter the
            # room with the verb panel, as SCUMM does for a 200-tall room when
            # the scripts leave setScreen at (0,144).  MI2's room 87 is the
            # intro on Scabb (SC_001 sets 200 around it) and the Dinky hole on
            # the Finale, where the verbs are needed.
            flags += ' | ROOM_FLAG_FULLSCREEN'

        room_info.append({
            'scumm_id': scumm_id, 'name': name,
            'view_bank': bundle_bank, 'bundle_bank': actual_bundle_bank,
            'view_offset_hi': 0,  # wide rooms: column index handles addressing
            'mask_bank': mask_bank_num,
            'mask_bpr': rdef.get('mask_bpr', 0),
            'flags': flags,
            'mask_offset_hi': mask_offset_hi,
        })

    # Phase 4: Bin-pack single-screen rooms into shared ROML banks
    # Each room's data block: view at offset, mask at offset+$1400, bundle at offset+$1D00 or ROMH
    # Block size = max(view_end, mask_end, bundle_end) rounded up to page boundary
    # Fullscreen rooms can't share (use full ROML + ROMH)

    # Collect single room data and compute block sizes
    single_items = []
    # Pseudo-room views (tools/graphics/fl_alias_views.py, build_room.py): a host
    # room's <base>.view.alias<N>.zx2 (+ .mask.alias<N>.bin) packs as its own
    # single room N with no bundle; after placement its row takes the host's
    # bundle (fix_alias_view_rows), so pseudo-room N loads its own picture
    # and mask over the host's scripts, objects and walkboxes.  A real row
    # for N also stops expand_room_aliases cloning the host's.
    import glob as _glob
    single_defs = []
    for rdef in room_defs:
        if rdef['type'] == 'wide':
            continue
        single_defs.append((rdef, None, None))
        for vpath in sorted(_glob.glob(f"{rdef['base']}.view.alias*.zx2")):
            alias = int(vpath[len(rdef['base']) + len('.view.alias'):-len('.zx2')])
            if rdef.get('fullscreen_layout') or rdef.get('fullscreen_ui'):
                raise ValueError(f"room {rdef['scumm_id']}: pseudo-room view {alias} "
                                 f"needs a windowed host")
            vdef = dict(rdef, scumm_id=alias, bundle_host=rdef['scumm_id'],
                        name=f"{rdef['name']} (pseudo {alias})", romh_masked=False)
            single_defs.append((vdef, read_file(vpath),
                                read_file_or_none(f"{rdef['base']}.mask.alias{alias}.bin")))
    for rdef, alias_view, alias_mask in single_defs:
        base = rdef['base']
        scumm_id = rdef['scumm_id']
        name = rdef['name']
        if rdef.get('bundle_host') is not None:
            view, bundle, mask = alias_view, None, alias_mask
        else:
            view = read_file(rdef.get('view_file') or f"{base}.view.zx2")
            bundle = read_room_bundle(rdef)
            mask = read_room_mask(rdef)
        is_fs = rdef.get('fullscreen_layout', False)
        if mask and not is_fs:
            # Single-screen masks load once at room entry into the $C000 RAM
            # buffer (welded $1400 after the view, read by mask_load_view) and
            # are read per-frame from RAM — so we ZX0-compress the EXACT 2560 B
            # block the loader copies and decode it on the way in
            # (ROOM_FLAG_MASK_ZX0). WIDE rooms never reach here (the loop skips
            # them — their masks stream per-column and MUST stay raw); FULLSCREEN
            # -layout rooms weld the mask elsewhere, so they stay raw too.
            block = (mask + b'\xFF' * 2560)[:2560]
            comp, delta = zx02_compress(block)
            # IN-PLACE decode (no staging buffer): the runtime repositions the
            # stream to $C000 + (2560 - M + delta) and ZX0-decodes forward into
            # $C000 — the delta slack guarantees the write pointer never overtakes
            # the read pointer. compressed_end = $CA00 + delta must stay below
            # SAVE_BUFFER_3 / walkbox state ($CB58/$CB80); delta is ~2-3 B so this
            # always holds. A 3-byte header [M:u16][delta:u8] precedes the stream
            # so the runtime knows where to place it. Works for every room (incl.
            # 83) regardless of stream size.
            comp_end = 0xC000 + 2560 + delta
            if comp_end > 0xCB57:
                raise ValueError(
                    f"Room {scumm_id} ({name}): ZX0 in-place compressed_end "
                    f"${comp_end:04X} exceeds $CB57 (delta={delta}). Mask too "
                    f"incompressible for in-place decode — keep it raw.")
            # The runtime moves the stream up with a forward memcpy (game.c), from
            # $C003 to $C000 + 2560 - M + delta.  Past about 1280 B the two ranges
            # overlap and the copy eats its own source: MI2's room 22 (M = 1597)
            # decoded garbage and flooded RAM.  Such a mask stays raw.
            if 3 + len(comp) > 2560 - len(comp) + delta:
                print(f"  [mask-raw] room {scumm_id} ({name}): ZX0 stream {len(comp)} B "
                      f"would overlap its in-place move")
                mask = block    # the 2560 B the loader copies, no more
            else:
                mask = struct.pack('<HB', len(comp), delta) + comp
                _mask_zx0_rooms.add(scumm_id)
                print(f"  [mask-zx0] room {scumm_id} ({name}): mask {len(block)} -> "
                      f"{len(comp)} B (+3 hdr, delta={delta}, "
                      f"{100*(1-(len(comp)+3)/len(block)):.0f}%)")
        is_fs_ui = rdef.get('fullscreen_ui', False)
        # Always place bundles in ROMH for packing — maximizes ROML sharing
        # (Small bundles that could fit in ROML are forced to ROMH to free ROML space)
        bundle_in_romh = True if (bundle and len(bundle) > 0) else False
        if is_fs:
            bundle_in_romh = True
        bundle_is_16kb = bundle and len(bundle) > CHIP_SIZE

        if is_fs:
            # Fullscreen: view uses full ROML, can't share
            block_size = CHIP_SIZE
        else:
            # Bundle always in ROMH: ROML = view + mask only
            block_size = (max(len(view), mask_weld_offset(len(view)) + len(mask))
                          if mask else len(view))

        # Page-align
        block_size = ((block_size + 255) // 256) * 256
        single_items.append((block_size, scumm_id, name, view, mask, bundle, is_fs, is_fs_ui, bundle_in_romh, rdef, bundle_is_16kb))

    # Sort by block size descending (FFD)
    single_items.sort(reverse=True)

    all_used_banks = set(b for b, _, _ in chips) | set(col_banks.keys()) | set(fallback_mask_banks.keys()) | set(single_banks.keys()) | reserved

    def find_single_bank(needed, uses_romh=False):
        """Find a bank with room for this ROML block, or allocate new.
        uses_romh: the room also writes this bank's ROMH (fullscreen
        bundle+mask, or a ROMH bundle), so a NEW bank must not carry a music
        region -- as the 16 KB-bundle path below already requires."""
        aligned = ((needed + 255) // 256) * 256
        for bn in sorted(single_banks.keys()):
            if single_bank_used[bn] + aligned <= CHIP_SIZE:
                return bn
        for bn in range(1, 64):
            if bn not in all_used_banks and bn not in single_banks:
                if uses_romh and bn in SND_ROMH_CLAIMS:
                    continue
                return bn
        return None  # No ROML banks available — caller should try ROMH

    # Track ROMH view usage in column banks (separate from mask ROMH)
    col_romh_view_used = {}  # bank_num → bytes used for views
    # Oversized-mask tails (Phase 3b) hold their ROMH span by length.
    col_romh_view_used.update(fallback_romh_reserved)

    def romh_high_water(bn):
        """Page-aligned offset of the first free byte in bank bn's ROMH.

        Single source of truth for ROMH packing. Considers data already written
        (in `chips` for column/mask banks, in `single_romh` for single/16KB
        banks) AND view reservations in col_romh_view_used. All three ROMH
        consumers — views, masks, orphan bundles — must allocate from here so a
        bank's ROMH can hold several blobs back-to-back instead of being closed
        off by the first byte written (the old all-or-nothing bug stranded
        ~290 KB of free ROMH; ROML is the scarce side — see docs)."""
        max_used = -1
        for cb, _, crh in chips:
            if cb == bn:
                for i in range(CHIP_SIZE - 1, -1, -1):
                    if crh[i] != 0xFF:
                        max_used = max(max_used, i)
                        break
        if bn in single_romh:
            for i in range(CHIP_SIZE - 1, -1, -1):
                if single_romh[bn][i] != 0xFF:
                    max_used = max(max_used, i)
                    break
        hw = (((max_used + 256) // 256) * 256) if max_used >= 0 else 0
        # The bytes alone under-read a blob that ENDS in $FF: a column mask
        # whose last cells are fully masked (Indy4 room 10: 1296 B at $0700,
        # its tail $FF) read as ending at $0BFF, and room 68's view went to
        # $0C00, over the mask's last 16 bytes (the read-back gate caught
        # it).  The mask allocator's own page-aligned reservation is exact.
        return max(hw, col_romh_view_used.get(bn, 0), romh_bank_used.get(bn, 0))

    def find_romh_view_bank(needed):
        """Find an EXISTING bank whose ROMH has room for a view, packing into
        partially-used ROMH (not only completely-free banks). Prefer column
        banks, then single/16KB-bundle banks. Returns bank_num or None.

        Only existing banks are considered: the point of ROMH-first view
        placement is to fill holes WITHOUT allocating new banks (ROML is the
        scarce side). If every hole is full, the caller falls back to ROML."""
        aligned = ((needed + 255) // 256) * 256
        candidates = sorted(col_banks.keys()) + [
            b for b in sorted(single_banks.keys()) if b not in col_banks]
        for bn in candidates:
            hw = romh_high_water(bn)
            if (hw + aligned <= CHIP_SIZE
                    and not snd_claim_blocks(bn, hw, hw + aligned)):
                return bn
        return None

    def find_romh_bank(bundle_size=0):
        """Find a bank with space in ROMH for an orphaned bundle.
        Returns (bank_num, romh_offset_hi) or (None, 0).
        romh_offset_hi is the page offset within ROMH (0 = start at $A000).
        IMPORTANT: Does NOT create single_banks entries for banks already in
        chips (column/mask banks). The caller must use the 'update chips' path
        for those banks to avoid creating duplicate chip entries that would
        overwrite column/mask ROML data during CRT merge."""
        def romh_is_free(bn):
            """Check if bank bn's ROMH is unused (all 0xFF in both chips and single_romh)."""
            for cb, _, cr in chips:
                if cb == bn and any(b != 0xFF for b in cr):
                    return False
            if bn in single_romh and any(b != 0xFF for b in single_romh[bn]):
                return False
            return True

        def romh_free_offset(bn):
            """Return page-aligned offset of first free area in ROMH, or -1 if no space.
            Checks both chips and single_romh for used bytes."""
            # Find highest used byte in ROMH
            max_used = -1
            for cb, _, cr in chips:
                if cb == bn:
                    for i in range(CHIP_SIZE - 1, -1, -1):
                        if cr[i] != 0xFF:
                            max_used = max(max_used, i)
                            break
            if bn in single_romh:
                for i in range(CHIP_SIZE - 1, -1, -1):
                    if single_romh[bn][i] != 0xFF:
                        max_used = max(max_used, i)
                        break
            if max_used < 0:
                return 0  # completely free
            # Page-align the next free offset
            free_start = ((max_used + 256) // 256) * 256
            if free_start + bundle_size <= CHIP_SIZE:
                return free_start
            return -1  # not enough space

        def bank_in_chips(bn):
            return any(cb == bn for cb, _, _ in chips)

        # Under GAME_XROOM_BY_SLOT_BANK a bank holds one room's script bundle
        # (check_bundle_banks_unshared): skip banks another room's bundle uses.
        _taken = ({ri['bundle_bank'] for ri in room_info}
                  if bundle_size and _xroom_by_slot_bank() else set())

        # Pass 1: prefer completely free ROMH (offset 0)
        def claim_clear(bn, off):
            return not snd_claim_blocks(bn, off, off + max(bundle_size, 1))

        for bn in sorted(col_banks.keys()):
            if bn not in _taken and romh_is_free(bn) and claim_clear(bn, 0):
                return bn, 0
        for bn in sorted(single_banks.keys()):
            if bn not in _taken and romh_is_free(bn) and claim_clear(bn, 0):
                return bn, 0
        for bn in range(1, 64):
            if bn in reserved or bn in _taken:
                continue
            if romh_is_free(bn) and claim_clear(bn, 0):
                if bn not in single_banks and not bank_in_chips(bn):
                    single_banks[bn] = bytearray(b'\xFF' * CHIP_SIZE)
                    single_romh[bn] = bytearray(b'\xFF' * CHIP_SIZE)
                    single_bank_used[bn] = 0
                    all_used_banks.add(bn)
                return bn, 0

        # Pass 2: try partially-used ROMH with enough space (non-zero offset)
        if bundle_size > 0:
            for bn in sorted(col_banks.keys()):
                if bn in _taken:
                    continue
                off = romh_free_offset(bn)
                if off > 0 and claim_clear(bn, off):
                    return bn, off >> 8  # return offset in pages
            for bn in sorted(single_banks.keys()):
                if bn in _taken:
                    continue
                off = romh_free_offset(bn)
                if off > 0 and claim_clear(bn, off):
                    return bn, off >> 8
        return None, 0

    def romh_put(bn, off, data):
        """Write `data` into bank bn's ROMH at byte offset `off`, whether the
        bank lives in `chips` (column/mask banks) or `single_romh`."""
        if not data:
            return
        for ci, (cb, cr, crh) in enumerate(chips):
            if cb == bn:
                m = bytearray(crh)
                m[off:off + len(data)] = data
                chips[ci] = (cb, cr, bytes(m))
                return
        single_romh.setdefault(bn, bytearray(b'\xFF' * CHIP_SIZE))[off:off + len(data)] = data

    # Region a ROMH-masked room reserves in a bank's ROMH: the view sits at
    # offset 0, the mask is welded at +$1400, and the loader stub always copies
    # 10 pages (2560 B) from there — so $0000-$1E00 must be free and reserved.
    ROMH_MASKED_REGION = MASK_OFFSET + 0x0A00  # $1E00 = 7680 B

    def find_free_romh_at_zero(need):
        """Bank whose ROMH is entirely free from offset 0 for `need` bytes.
        Prefers the gscript tail scavenge bank (its ROML holds the final gscript
        image, its ROMH is wholly free), then column banks, then single banks."""
        cands = []
        if gscript_romh_bank is not None:
            cands.append(gscript_romh_bank)
        cands += [b for b in sorted(col_banks.keys()) if b not in cands]
        cands += [b for b in sorted(single_banks.keys()) if b not in cands]
        for bn in cands:
            romh = single_romh.get(bn)
            if romh is None:
                for cb, _, crh in chips:
                    if cb == bn:
                        romh = crh
                        break
            if romh is None:
                continue
            if (all(b == 0xFF for b in romh[0:need])
                    and not snd_claim_blocks(bn, 0, need)):
                return bn
        return None

    for block_size, scumm_id, name, view, mask, bundle, is_fs, is_fs_ui, bundle_in_romh, rdef, bundle_is_16kb in single_items:
        # Opt-in: place a masked single room's view+mask in a free ROMH half
        # (view at $A000, mask welded at $A000+$1400), leaving its ROML bank
        # unallocated. The loader stub reads the mask from ROMH in 16K mode
        # (mask_load_view / mask_sprite.s SINGLE_MASK_BASE_HI). This reclaims a
        # whole ROML bank — the lever that lets all rooms fit once global
        # scripts grew to 8 banks. Constraint: view must be < $1400 compressed
        # so it doesn't overlap the welded mask, and the room sits at ROMH
        # offset 0 so the fixed-$1400 weld + 2560 B copy stay within ROMH.
        if rdef.get('romh_masked') and mask and not is_fs and not is_fs_ui:
            if len(view) > MASK_OFFSET:
                raise ValueError(
                    f"Room {scumm_id} ({name}): romh_masked view {len(view)}B "
                    f"overlaps the welded mask at $1400 — too large for ROMH packing")
            romh_bn = find_free_romh_at_zero(ROMH_MASKED_REGION)
            if romh_bn is None:
                raise ValueError(
                    f"Room {scumm_id} ({name}): no bank with {ROMH_MASKED_REGION}B "
                    f"of free ROMH at offset 0 for romh_masked placement")
            # Build a reserved $1E00 block: view@0, mask@$1400, rest 0x00 so the
            # region reads as used (no later bundle lands inside the mask copy).
            block = bytearray(b'\x00' * ROMH_MASKED_REGION)
            block[0:len(view)] = view
            block[MASK_OFFSET:MASK_OFFSET + len(mask)] = mask
            romh_put(romh_bn, 0, block)

            # Bundle goes into a separate ROMH hole.
            bundle_bank_num, bundle_romh_off = find_romh_bank(len(bundle) if bundle else 0)
            if bundle and len(bundle) > 0:
                if bundle_bank_num is None:
                    raise ValueError(
                        f"Room {scumm_id} ({name}): no ROMH hole for romh_masked bundle")
                romh_put(bundle_bank_num, bundle_romh_off << 8, bundle)

            flags = 'ROOM_FLAG_HAS_MASK | ROOM_FLAG_VIEW_IN_ROMH | ROOM_FLAG_MASK_IN_ROMH'
            if bundle and len(bundle) > 0:
                flags += ' | ROOM_FLAG_ROMH_BUNDLE'
            room_info.append({
                'scumm_id': scumm_id, 'name': name,
                'view_bank': romh_bn, 'bundle_bank': bundle_bank_num,
                'view_offset_hi': 0, 'mask_bank': 0, 'mask_bpr': 0,
                'flags': flags, 'mask_offset_hi': bundle_romh_off,
            })
            bstr = (f"bundle={len(bundle)}(B{bundle_bank_num} off=${bundle_romh_off << 8:04X})"
                    if bundle else "no bundle")
            print(f"Room {scumm_id} ({name}): ROMH-masked → bank {romh_bn} "
                  f"view={len(view)} mask={len(mask)} {bstr} (ROML bank freed)")
            continue

        # ROML is the scarce side: drain MASKLESS rooms into an existing ROMH
        # hole FIRST (VIEW_IN_ROMH), packing at the bank's ROMH high-water mark.
        # This includes maskless *fullscreen* rooms — the fullscreen loader
        # honors VIEW_IN_ROMH too (it patches the ZX0 source base to $A0 + voh,
        # roomload_rom.c:318).  Only MASKED rooms are forced to ROML, because
        # mask_load_view welds the mask to the view in ROML at +$1400.  Fall
        # back to a ROML bank only if no ROMH hole fits.
        view_in_romh = False
        # Not a bundle past 8 KB: this path keeps the bundle in one ROMH half.
        romh_bn = find_romh_view_bank(len(view)) if not mask and not bundle_is_16kb else None
        if romh_bn is not None:
            # Place view in column/single bank ROMH at the high-water mark.
            # The engine's VIEW_IN_ROMH path reads the ZX0 stream from
            # $A000 + view_offset_hi*256 (roomload_rom.c), so any page offset
            # is fine, not just offset 0.
            view_offset = romh_high_water(romh_bn)
            view_offset_hi = view_offset >> 8
            aligned_view = ((len(view) + 255) // 256) * 256

            # Update the ROMH chip with view data (chips or single_romh)
            view_placed = False
            for ci, (cb, cr, crh) in enumerate(chips):
                if cb == romh_bn:
                    romh_mut = bytearray(crh)
                    romh_mut[view_offset:view_offset + len(view)] = view
                    chips[ci] = (cb, cr, bytes(romh_mut))
                    view_placed = True
                    break
            if not view_placed and romh_bn in single_romh:
                single_romh[romh_bn][view_offset:view_offset + len(view)] = view
            col_romh_view_used[romh_bn] = view_offset + aligned_view

            # Find a separate ROMH bank for the bundle (none for a pseudo-room
            # view: fix_alias_view_rows gives it the host's)
            bundle_bank_num, bundle_romh_off = (find_romh_bank(len(bundle)) if bundle
                                                else (romh_bn, 0))
            if bundle_bank_num is None:
                bundle_bank_num = romh_bn  # last resort
                bundle_romh_off = 0
            if bundle and len(bundle) > 0:
                place_off = bundle_romh_off << 8
                romh_placed = False
                for ci, (cb, cr, crh) in enumerate(chips):
                    if cb == bundle_bank_num:
                        romh_mut = bytearray(crh)
                        romh_mut[place_off:place_off+len(bundle)] = bundle
                        chips[ci] = (cb, cr, bytes(romh_mut))
                        romh_placed = True
                        break
                if not romh_placed:
                    single_romh.setdefault(bundle_bank_num, bytearray(b'\xFF' * CHIP_SIZE))[place_off:place_off+len(bundle)] = bundle

            flags_parts = ['ROOM_FLAG_VIEW_IN_ROMH']
            if bundle_in_romh:
                flags_parts.append('ROOM_FLAG_ROMH_BUNDLE')
            if (is_fs or is_fs_ui) and not rdef.get('windowed'):
                flags_parts.append('ROOM_FLAG_FULLSCREEN')
            flags = ' | '.join(flags_parts)

            room_info.append({
                'scumm_id': scumm_id, 'name': name,
                'view_bank': romh_bn, 'bundle_bank': bundle_bank_num,
                'view_offset_hi': view_offset_hi,
                'mask_bank': 0, 'mask_bpr': 0,
                'flags': flags, 'mask_offset_hi': bundle_romh_off,
            })
            bstr = f"bundle={len(bundle)}(B{bundle_bank_num} off=${bundle_romh_off << 8:04X})" if bundle else "no bundle"
            print(f"Room {scumm_id} ({name}): Bank {romh_bn} ROMH view={len(view)} {bstr} offset=${view_offset:04X}")
            continue

        bn = find_single_bank(block_size, uses_romh=bool(is_fs or (bundle_in_romh and bundle)))
        if bn is None:
            raise ValueError(f"No free banks for single room {scumm_id} ({name}) — ROML full and no ROMH hole fits")

        if bn not in single_banks:
            single_banks[bn] = bytearray(b'\xFF' * CHIP_SIZE)
            single_romh[bn] = bytearray(b'\xFF' * CHIP_SIZE)
            single_bank_used[bn] = 0
            all_used_banks.add(bn)

        offset = single_bank_used[bn]
        offset_hi = offset >> 8
        roml = single_banks[bn]

        # A fullscreen view past 8 KB continues at the start of this bank's
        # ROMH: in 16K mode $8000-$BFFF reads as one stream.  Written first, so
        # the bundle check below sees ROMH taken and places the bundle elsewhere.
        # MI2's sea map (room 82) compresses to 9,051 B; before this the loader,
        # in 8K mode, ran off ROML and flooded RAM with no build error.
        if is_fs and len(view) > CHIP_SIZE:
            tail = view[CHIP_SIZE:]
            if mask or len(tail) > CHIP_SIZE or tail[-1] == 0xFF:
                raise ValueError(
                    f"Room {scumm_id} ({name}): fullscreen view of {len(view)} B "
                    f"cannot continue into ROMH (mask={bool(mask)}, tail ends "
                    f"${tail[-1]:02X}; a trailing $FF would read as free space)")
            single_romh[bn][0:len(tail)] = tail
            print(f"  Room {scumm_id} ({name}): fullscreen view {len(view)} B, "
                  f"{len(tail)} B continue in bank {bn} ROMH")

        # Determine bundle_bank BEFORE placing data
        bundle_romh_off = 0  # ROMH page offset (0 = start at $A000)
        if bundle_is_16kb and bundle and len(bundle) > 0:
            # 16KB bundle: allocate dedicated bank with ROML+ROMH.
            # Register as single bank so free ROMH can be shared with orphan data.
            bundle_bank = _place_16kb_bundle(
                bundle, all_used_banks, single_banks, single_romh, single_bank_used,
                f"room {scumm_id} ({name})")
            overflow = min(len(bundle), 2 * CHIP_SIZE) - CHIP_SIZE
            print(f"  Room {scumm_id} ({name}): 16KB bundle → bank {bundle_bank} (ROML={CHIP_SIZE}, ROMH={overflow})")
        elif bundle_in_romh and bundle and len(bundle) > 0:
            # Check if this bank's ROMH is free
            if all(b == 0xFF for b in single_romh.get(bn, b'\xFF' * CHIP_SIZE)):
                bundle_bank = bn
            else:
                # ROMH occupied — MUST find another bank (sharing overwrites bundles)
                orphan_bn, orphan_off = find_romh_bank(len(bundle))
                if orphan_bn is not None:
                    bundle_bank = orphan_bn
                    bundle_romh_off = orphan_off
                    off_str = f" offset=${orphan_off << 8:04X}" if orphan_off else ""
                    print(f"  Room {scumm_id} ({name}): ROMH conflict on bank {bn}, bundle → bank {orphan_bn}{off_str}")
                else:
                    raise ValueError(f"Room {scumm_id} ({name}): ROMH conflict on bank {bn} — no free ROMH banks")
        else:
            bundle_bank = bn

        # Now place data
        if is_fs:
            # Fullscreen: view in ROML (full), bundle+mask in ROMH
            assert offset == 0, f"fullscreen room {scumm_id} not at ROML offset 0"
            roml[0:min(len(view), CHIP_SIZE)] = view[:CHIP_SIZE]
            # The fullscreen loader only reads the ZX0 stream from offset 0;
            # the rest of the reserved 8K block is genuinely free.
            if len(view) < CHIP_SIZE:
                extra_roml_free.append((bn, len(view), CHIP_SIZE - len(view)))
            # romh_put, not single_romh: a bundle moved off this bank (see the
            # view tail above) can land on a column bank single_romh never emits.
            # A bundle past 8 KB is already in its dedicated bank's ROML+ROMH
            # (_place_16kb_bundle), as on the non-fullscreen path below.
            if bundle and not bundle_is_16kb:
                romh_put(bundle_bank, bundle_romh_off << 8, bundle)
            mo = fullscreen_mask_offset(len(bundle) if bundle else 0)
            if mask and mo + len(mask) > CHIP_SIZE:
                # Nothing reads a fullscreen room's mask: game_change_room.s
                # takes @fs_reinstall and never calls mask_load_view.  So a
                # mask that does not fit after the bundle (Indy4 room 7: an
                # 11 KB bundle in a dedicated bank) is left out instead of
                # failing the build; rooms whose mask fits keep their bytes.
                print(f"  Room {scumm_id} ({name}): fullscreen mask left out "
                      f"(bundle={len(bundle)} mask_off=${mo:04X} "
                      f"mask_len={len(mask)}; fullscreen rooms load no mask)")
                mask = None
            if mask:
                romh_data = single_romh.setdefault(bundle_bank, bytearray(b'\xFF' * CHIP_SIZE))
                romh_data[mo:mo+len(mask)] = mask
        else:
            # Place view at offset
            roml[offset:offset+len(view)] = view
            # Place mask at the room's weld offset (MASK_OFFSET unless the
            # compressed view is longer than that — see mask_weld_offset).
            if mask:
                weld = mask_weld_offset(len(view))
                # The guard the romh_masked path has always had, now on this
                # path too: before mask_weld_offset() a view longer than the
                # weld silently overwrote its own tail and shipped a cart that
                # JAMs on room entry.  These must now be structurally
                # impossible, so assert rather than trust.
                if weld < len(view):
                    raise ValueError(
                        f"Room {scumm_id} ({name}): mask weld ${weld:04X} is "
                        f"inside the {len(view)}B compressed view")
                if (weld >> 8) > 0xFF:
                    raise ValueError(
                        f"Room {scumm_id} ({name}): mask weld ${weld:04X} does "
                        f"not fit the room table's 1-byte page offset")
                mo = offset + weld
                if mo + len(mask) > CHIP_SIZE:
                    raise ValueError(
                        f"Room {scumm_id} ({name}): mask at ${mo:04X}+"
                        f"{len(mask)}B overruns the ROML bank")
                roml[mo:mo+len(mask)] = mask
            # The block runs view..weld..mask, but only the view stream and
            # the mask are read: load_view decodes the view straight from ROM
            # and stops at its terminator, and mask_load_view starts at the
            # weld.  So [view end, weld) is never read -- 24 KB over MI1
            # cart 1's single-room banks that no consumer could claim.  The
            # mask TAIL is different: the loader stub copies a fixed 2560 B
            # from the weld whatever the mask's length, so only a ZX0 mask
            # (whose decode moves exactly its own m bytes) gives it up.  A
            # bundle placed in ROML would sit inside the block: harvest
            # nothing then (unreachable today, bundles always go to ROMH).
            if not (bundle and not bundle_in_romh and not bundle_is_16kb):
                block_end = offset + block_size
                gap_end = offset + mask_weld_offset(len(view)) if mask else block_end
                if gap_end > offset + len(view):
                    extra_roml_free.append((bn, offset + len(view),
                                            gap_end - offset - len(view)))
                if mask and scumm_id in _mask_zx0_rooms:
                    tail = offset + mask_weld_offset(len(view)) + len(mask)
                    if block_end > tail:
                        extra_roml_free.append((bn, tail, block_end - tail))
            # Place bundle
            if bundle and len(bundle) > 0:
                if bundle_is_16kb:
                    pass  # Already placed in dedicated bank above
                elif bundle_in_romh:
                    boff = bundle_romh_off << 8
                    if bundle_bank in single_romh:
                        single_romh[bundle_bank][boff:boff+len(bundle)] = bundle
                    else:
                        # Orphan in a column bank — update chips
                        romh_placed = False
                        for ci, (cb, cr, crh) in enumerate(chips):
                            if cb == bundle_bank:
                                romh_mut = bytearray(crh)
                                romh_mut[boff:boff+len(bundle)] = bundle
                                chips[ci] = (cb, cr, bytes(romh_mut))
                                romh_placed = True
                                break
                        if not romh_placed:
                            single_romh.setdefault(bundle_bank, bytearray(b'\xFF' * CHIP_SIZE))[boff:boff+len(bundle)] = bundle
                else:
                    bo = offset + BUNDLE_OFFSET
                    roml[bo:bo+len(bundle)] = bundle

        single_bank_used[bn] = offset + block_size

        flags_parts = []
        if mask:
            flags_parts.append('ROOM_FLAG_HAS_MASK')
        if bundle_is_16kb:
            flags_parts.append('ROOM_FLAG_ROML_BUNDLE')
        elif bundle_in_romh:
            flags_parts.append('ROOM_FLAG_ROMH_BUNDLE')
        if (is_fs or is_fs_ui) and not rdef.get('windowed'):
            flags_parts.append('ROOM_FLAG_FULLSCREEN')
        flags = ' | '.join(flags_parts) if flags_parts else '0'

        # For maskless rooms with ROMH bundle at non-zero offset,
        # store the bundle ROMH page offset in mask_offset_hi
        mohi = bundle_romh_off if (bundle_in_romh and not bundle_is_16kb and not mask and bundle_romh_off > 0) else 0

        room_info.append({
            'scumm_id': scumm_id, 'name': name,
            'view_bank': bn, 'bundle_bank': bundle_bank,
            'view_offset_hi': offset_hi,
            'mask_bank': 0,
            # mask_bpr is read ONLY by load_wide_mask, so for a single room it
            # is dead space — it carries the mask weld page offset instead.
            # 0 keeps the engine's historical $14 default, so every room that
            # welds at MASK_OFFSET emits a byte-identical table row.
            # Pages the weld sits BEYOND the engine's baked-in $14 default,
            # so a room that welds at MASK_OFFSET emits 0 and its table row is
            # byte-identical to before.  game.c adds this straight onto
            # SINGLE_MASK_BASE_HI.
            'mask_bpr': ((mask_weld_offset(len(view)) - MASK_OFFSET) >> 8
                         if mask else 0),
            'flags': flags,
            'mask_offset_hi': mohi,
        })

        bloc = f"offset=${offset:04X}" if offset > 0 else ""
        romh_off_str = f" romh_off=${bundle_romh_off << 8:04X}" if bundle_romh_off else ""
        if is_fs:
            print(f"Room {scumm_id} ({name}): Bank {bn} fullscreen {bloc}{romh_off_str}")
        else:
            bstr = "ROMH" if bundle_in_romh else "ROML"
            print(f"Room {scumm_id} ({name}): Bank {bn} view={len(view)} mask={len(mask) if mask else 0} bundle={len(bundle or b'')}({bstr}) {bloc}{romh_off_str}")

    fix_alias_view_rows(room_info, single_items)

    # Emit single bank chips
    for bn in sorted(single_banks.keys()):
        chips.append((bn, bytes(single_banks[bn]), bytes(single_romh[bn])))

    # Self-check: read back every ROMH-resident view (and its ROMH bundle) from
    # the assembled banks and confirm the bytes survived intact at the declared
    # offset.  This catches intra-bank ROMH packing overlaps — the silent
    # failure mode of the ROMH-first packer, where a later blob written at a
    # mis-computed high-water mark clobbers an earlier one and corrupts a room's
    # bitmap with no other symptom.
    romh_by_bank = {}
    for cb, cr, crh in chips:
        romh_by_bank[cb] = crh   # banks emitted once; last write wins (matches main())
    orig_single = {sid: (v, m, bu) for (_, sid, _, v, m, bu, *_rest) in single_items}
    for info in room_info:
        sid = info['scumm_id']
        if sid not in orig_single:
            continue  # wide room or alias — placed by a different phase
        view, _mask, bundle = orig_single[sid]
        flags = info['flags']
        if 'ROOM_FLAG_VIEW_IN_ROMH' in flags and view:
            vb, voff = info['view_bank'], info['view_offset_hi'] << 8
            if bytes(romh_by_bank.get(vb, b'')[voff:voff + len(view)]) != bytes(view):
                raise ValueError(
                    f"PACKER OVERLAP: room {sid} ({info['name']}) view corrupted "
                    f"in bank {vb} ROMH @ ${voff:04X} ({len(view)} B) — another "
                    f"blob overwrote it")
            if (bundle and 'ROOM_FLAG_ROMH_BUNDLE' in flags
                    and 'ROOM_FLAG_ROML_BUNDLE' not in flags):
                bb, boff = info['bundle_bank'], info['mask_offset_hi'] << 8
                if bytes(romh_by_bank.get(bb, b'')[boff:boff + len(bundle)]) != bytes(bundle):
                    raise ValueError(
                        f"PACKER OVERLAP: room {sid} ({info['name']}) bundle "
                        f"corrupted in bank {bb} ROMH @ ${boff:04X} ({len(bundle)} B)")
    print("ROMH view/bundle read-back self-check: OK")

    packed = sum(1 for _, u in single_bank_used.items() if u > 0)
    total_singles = len(single_items)
    print(f"Single room packing: {total_singles} rooms in {packed} banks (saved {total_singles - packed})")

    # Phase 5: Build column index for bank 8 ROMH
    col_index_romh = build_col_index_romh(room_col_ranges)

    # Phase 6: Harvest the free-space map for object-image packing from THIS
    # packer's own authoritative accounting — single_bank_used (ROML high-water)
    # and romh_high_water() (ROMH high-water), the very functions used to place
    # bundles/views/masks. This is SAFE occupancy, not an $FF scan: a free range
    # is the space ABOVE a bank's high-water mark, so asset bytes that merely
    # happen to be $FF (below the mark) are never reported free. col-bank ROML is
    # treated as fully occupied (densely column-packed; not worth re-deriving).
    # Returned as (bank, combined_16k_offset, length); ROML=0..8191, ROMH=8192..
    objimg_free = []
    managed = set(single_bank_used) | set(col_banks) | {b for b, _, _ in chips}
    for bn in sorted(managed):
        if bn in single_bank_used and bn not in col_banks:
            used = single_bank_used[bn]
            if used < CHIP_SIZE:
                objimg_free.append((bn, used, CHIP_SIZE - used))
        hw = romh_high_water(bn)
        if hw < CHIP_SIZE:
            objimg_free.append((bn, CHIP_SIZE + hw, CHIP_SIZE - hw))
    # Banks NOTHING in this build claims — neither a room chip nor a reservation.
    # The high-water loop above only walks banks that HOLD something, so a bank
    # that reclaim work empties out drops off `managed` and its 16 KB silently
    # leaves both the budget AND the packer: it stops being offered as a gap at
    # all.  Freeing ~20 KB on 2026-08-15 moved the meter by 3.5 KB
    # — the other 16,384 B had become bank 63, absent from the .crt entirely.
    # Safe to offer: every writer of all_banks is either a FIXED/reserved bank
    # (engine images, name bank, global scripts), a room chip counted in
    # `managed`, or a gap-disciplined consumer (pool / objimg / SID streams,
    # each of which claims from THIS list and subtracts what it takes).  Emitted
    # as separate ROML and ROMH ranges, the shape every other gap uses.
    for bn in range(EF_MAX_BANKS):
        if bn not in managed and bn not in reserved:
            objimg_free.append((bn, 0, CHIP_SIZE))
            objimg_free.append((bn, CHIP_SIZE, CHIP_SIZE))

    # Exact ROML slack collected during placement (col slot tails, fullscreen
    # view tails, fallback-mask tails) — invisible to the high-water loop
    # above (col-bank ROML / fullscreen blocks are accounted as full).
    _extra_tot = sum(l for _, _, l in extra_roml_free)
    objimg_free.extend(extra_roml_free)
    print(f"Free-bank harvest: +{_extra_tot} B exact ROML slack in "
          f"{len(extra_roml_free)} range(s) (col/fullscreen/mask-bank tails)")

    check_bundle_banks_unshared(room_info, list(room_defs) + [it[9] for it in single_items])
    return chips, room_info, col_index_romh, objimg_free



def fix_alias_view_rows(room_info, single_items):
    """Point every pseudo-room view row (see single_defs) at its host's
    bundle.  The engine finds a ROMH bundle at page `mask_offset_hi` of
    bundle_bank only when the row has no mask (roomload_rom.c), else at 0:
    a masked pseudo-room needs its host's bundle at offset 0."""
    rows = {r['scumm_id']: r for r in room_info}
    bundle_flags = ('ROOM_FLAG_ROMH_BUNDLE', 'ROOM_FLAG_ROML_BUNDLE')
    for item in single_items:
        rdef = item[9]
        host = rdef.get('bundle_host')
        if host is None:
            continue
        row, h = rows[rdef['scumm_id']], rows[host]
        hparts = [f.strip() for f in h['flags'].split('|')]
        hb = [f for f in hparts if f in bundle_flags]
        if not hb:
            raise ValueError(f"pseudo-room {row['scumm_id']}: host {host} has no "
                             f"ROM bundle ({h['flags']})")
        hoff = (h['mask_offset_hi'] if 'ROOM_FLAG_ROMH_BUNDLE' in hparts
                and 'ROOM_FLAG_HAS_MASK' not in hparts else 0)
        parts = [f.strip() for f in row['flags'].split('|')
                 if f.strip() not in bundle_flags + ('0',)] + hb
        if 'ROOM_FLAG_HAS_MASK' in parts and hoff:
            raise ValueError(f"pseudo-room {row['scumm_id']} has a mask but host "
                             f"{host}'s bundle sits at ROMH page {hoff}, not 0")
        row['flags'] = ' | '.join(parts)
        row['bundle_bank'] = h['bundle_bank']
        if 'ROOM_FLAG_HAS_MASK' not in parts:
            row['mask_offset_hi'] = hoff
        print(f"Room {row['scumm_id']}: pseudo-room view over room {host}'s bundle "
              f"(bank {h['bundle_bank']}, page {hoff})")


_extra_orphans = []   # (bank, data, off) of a cart's further orphan bundles


def _place_orphan_blob(data, donor_rooms, n_objects, free_ranges, room_info):
    """Claim a bank for one orphan bundle and point its donor rooms at it."""
    if len(data) > 2 * CHIP_SIZE:
        raise ValueError(f"orphan bundle {len(data)} B exceeds one bank "
                         f"({2 * CHIP_SIZE} B)")
    # <= 8 KB: ROMH half at $A000.  Larger: whole bank at $8000.
    off, flag = ((CHIP_SIZE, 'ROOM_FLAG_ROMH_BUNDLE') if len(data) <= CHIP_SIZE
                 else (0, 'ROOM_FLAG_ROML_BUNDLE'))

    # A wholly unclaimed bank: both halves offered by the free-bank sweep.
    # Anything less risks sharing a bank with a gscript ROMH image, whose
    # merge treats a non-$FF collision as a packer bug and aborts the build.
    roml_free = {b for b, s_, l in free_ranges if s_ == 0 and l == CHIP_SIZE}
    romh_free = {b for b, s_, l in free_ranges if s_ == CHIP_SIZE and l == CHIP_SIZE}
    # ... and no music region: the SID streams claim those spans out of the
    # same pool later (tracks.json "regions").
    candidates = sorted(b for b in roml_free & romh_free
                        if not snd_claim_blocks(b, 0, CHIP_SIZE))
    if not candidates and len(data) <= CHIP_SIZE:
        # A bundle that fits one half may take a single free half of a bank
        # whose other half is in use, as long as the bank holds no global-
        # script image (the merge hazard above) and no music: ROMH at $A000,
        # else ROML at $8000 (ROOM_FLAG_ROML_BUNDLE, which the cross-room scan
        # already reads from $80).  MI2's Finale splits its carried items'
        # scripts into three bundles and has one wholly free bank (2026-11-23).
        gs = {GSCRIPT_FIRST_BANK + i for i in range(compute_gscript_ef_banks())}
        gs |= set(FIXED_BANKS)
        half = sorted(b for b in romh_free - gs
                      if not snd_claim_blocks(b, 0, CHIP_SIZE))
        if half:
            candidates, off, flag = half, CHIP_SIZE, 'ROOM_FLAG_ROMH_BUNDLE'
        else:
            half = sorted(roml_free - gs)      # music lives in ROMH only
            if half:
                candidates, off, flag = half, 0, 'ROOM_FLAG_ROML_BUNDLE'
    if not candidates:
        raise ValueError(
            f"no free bank for the {len(data)} B orphan object-script bundle "
            f"(needs one bank with both halves unclaimed)")
    bank = candidates[0]
    free_ranges[:] = _subtract_range(free_ranges, bank, off, off + len(data))
    for room_id in donor_rooms:
        room_info.append({
            'scumm_id': room_id, 'view_bank': 0, 'bundle_bank': bank,
            'view_offset_hi': 0, 'mask_bank': 0, 'mask_bpr': 0,
            'flags': flag, 'mask_offset_hi': 0,
            'name': f'orphan scripts (bank {bank})', 'orphan': True,
        })
    print(f"Orphan object scripts: {len(data)} B at bank {bank} "
          f"{'ROMH' if off else 'ROML+ROMH'}, "
          f"{n_objects} object(s), "
          f"donor rooms {donor_rooms}")
    return bank, data, off


def place_orphan_bundle(free_ranges, room_info):
    """Place this cart's ORPHAN OBJECT-SCRIPT bundle and register its rooms.

    MI1's sentence dispatcher (SC_002) only ever runs objA's verb script, so
    "use <inventory item> with <scene object>" reaches the scene object solely
    because the ITEM's own OC re-issues the sentence swapped
    (`doSentence(verb, Local[0], VAR_ME)`).  The engine finds an out-of-room
    object script via obj_get_initial_room() -> lookup_room_bank(); on a SPLIT
    cart an item carried from the other cart has no home-room bundle here, that
    lookup answers 0, and SC_002 falls through to SC_003's "That doesn't seem to
    work."  tools/build/build_orphan_scripts.py re-converts those objects' handlers
    into one scripts-only bundle; this places it and points every donor room's
    room_table entry at it, so both the getVerbEntrypoint probe
    (vm_queries.s svc_getverb) and the dispatch (obj_class.s try_cross_room_verb)
    resolve, and so does the XROOM_SRC message-source latch.

    The bundle is never LOADED as a room — the cross-room scan
    (vm_rom.c vm_cross_room_verb_impl) reads it straight from ROM — so it
    carries no view, mask, objects or walkboxes.

    Placed at offset 0 of a free ROMH half (flags = ROOM_FLAG_ROMH_BUNDLE puts
    the bundle base at $A000); only the bytes used are claimed out of the gap
    pool.  A bundle past 8 KB takes the whole bank from $8000 instead
    (ROOM_FLAG_ROML_BUNDLE, the 16 KB-room encoding, which
    vm_cross_room_verb_impl already resolves to src_hi $80) — cart 3 carries
    only the 16 part-4 rooms, so nearly every ownable item is an orphan there.
    Returns (bank, bundle_bytes, bank_offset) or None when the cart has no
    orphans.
    """
    cart_id = (_CART or {}).get('id', '')
    odir = GP.base / 'orphan' / cart_id
    sidecar, blob = odir / 'orphan.json', odir / 'orphan.bundle'
    if not (sidecar.exists() and blob.exists()):
        print("Orphan object scripts: none for this cart "
              "(run tools/build/build_orphan_scripts.py)")
        return None
    with open(sidecar) as f:
        meta = json.load(f)
    data = blob.read_bytes()
    donor_rooms = meta.get('rooms', [])
    # A cart can need several bundles (a byte counts one bundle's handlers).
    for _x in meta.get('extra_bundles', []):
        _extra_orphans.append(_place_orphan_blob(
            (odir / _x['dir'] / 'orphan.bundle').read_bytes(), _x['rooms'],
            len(_x['objects']), free_ranges, room_info))
    if not donor_rooms or not data:
        print(f"Orphan object scripts: none for this cart "
              f"({meta.get('note', 'empty orphan set')})")
        return None
    if meta.get('cart') != cart_id:
        raise ValueError(f"orphan bundle was built for cart {meta.get('cart')!r}, "
                         f"building {cart_id!r} — re-run build_orphan_scripts.py")
    have = {ri['scumm_id'] for ri in room_info}
    clash = sorted(set(donor_rooms) & have)
    if clash:
        raise ValueError(f"orphan donor room(s) {clash} are packed on this cart — "
                         f"the orphan set is stale, re-run build_orphan_scripts.py")
    return _place_orphan_blob(data, donor_rooms, len(meta.get('objects', [])),
                              free_ranges, room_info)


def load_alias_map():
    """host room id -> [alias room ids] from data/pseudorooms.json (derived)
    unioned with room.json `aliases` overrides — the metaroom knowledge stays
    in the data layer. Shared by expand_room_aliases (room table clones) and
    build_objimg_index (OG alias-redirect rows)."""
    import json as _json
    here = SRC_DIR
    aliases_by_id: dict = {}
    pseudorooms_json = str(GP.pseudorooms)
    if os.path.isfile(pseudorooms_json):
        try:
            with open(pseudorooms_json) as f:
                for host, aliases in _json.load(f).items():
                    aliases_by_id.setdefault(int(host), []).extend(int(a) for a in aliases)
        except (OSError, ValueError):
            pass
    rooms_root = str(GP.rooms)
    if os.path.isdir(rooms_root):
        for entry in os.listdir(rooms_root):
            room_json = os.path.join(rooms_root, entry, 'room.json')
            if not os.path.isfile(room_json):
                continue
            try:
                with open(room_json) as f:
                    meta = _json.load(f)
            except (OSError, ValueError):
                continue
            rid = meta.get('room_id')
            aliases = meta.get('aliases') or []
            if rid is not None and aliases:
                aliases_by_id.setdefault(int(rid), []).extend(int(a) for a in aliases)
    return aliases_by_id


def expand_room_aliases(room_info):
    """For each room with an `aliases` array in its `room.json`, emit an extra
    room_table entry per alias that clones the parent's banks/flags. This is
    how MI1's "metarooms" (e.g. room 58's damn forest with pseudo-rooms
    201..220) get resolved at runtime — `get_room_info(alias)` finds the
    cloned row and returns identical RoomInfo, so the engine loads the same
    physical view/mask/bundle while the SCUMM script keys behavior off
    `current_room` (=alias) and `Var[4]` (=VAR_ROOM).

    The alias map is DERIVED from the original game's `pseudoRoom` opcodes
    (data/pseudorooms.json, written by tools/unpack/extract_pseudorooms.py) — the same
    table the real SCUMM engine builds in `_resourceMapper` at boot. It is not
    hand-authored, so it scales to any v4/v5 title with no per-game edits, and
    regenerating the data no longer silently drops the forest. A room.json
    `aliases` array is still honored (unioned in) as a manual override/escape
    hatch, but the forest no longer relies on it. Both sources keep the
    knowledge in the data layer per CONTRIBUTING.md's "engine must not name specific
    games' rooms" rule.
    """
    aliases_by_id = load_alias_map()

    # De-dup each host's alias list (sources may overlap).
    aliases_by_id = {h: sorted(set(a)) for h, a in aliases_by_id.items()}

    if not aliases_by_id:
        return room_info

    expanded = list(room_info)
    existing_ids = {ri['scumm_id'] for ri in room_info}
    for ri in room_info:
        # Orphan script-shim rows are not loadable rooms — cloning them would
        # advertise every pseudo-room of an off-cart host (room 58's forest is
        # 20 of them) as loadable and buy nothing: the cross-room lookups key
        # on obj_get_initial_room(), which only ever names the real host.
        if ri.get('orphan'):
            continue
        for alias in aliases_by_id.get(ri['scumm_id'], []):
            if alias in existing_ids:
                continue  # don't overwrite a real room
            clone = dict(ri)
            clone['scumm_id'] = alias
            clone['name'] = f"{ri['name']} (alias→{ri['scumm_id']})"
            expanded.append(clone)
            existing_ids.add(alias)
    return expanded


def format_room_table_entries(room_info):
    """Format room_table C initializer lines."""
    lines = []
    for ri in sorted(room_info, key=lambda r: r['scumm_id']):
        vohi = ri.get('view_offset_hi', 0)
        mohi = ri.get('mask_offset_hi', 0)
        lines.append(f"    {{ {ri['scumm_id']:3d}, {ri['view_bank']:2d}, {ri['bundle_bank']:2d}, "
              f"{vohi:2d}, {ri['mask_bank']:2d}, {ri['mask_bpr']:2d}, "
              f"{ri['flags']}, {mohi} }},  // {ri['name']}")
    return lines

def _inject_mask_zx0_flag(room_info):
    """Mask-compression spike: tag the spike room so the runtime decode branch
    fires. Idempotent (both writers call it)."""
    for ri in room_info:
        if ri['scumm_id'] in _mask_zx0_rooms and 'ROOM_FLAG_MASK_ZX0' not in ri['flags']:
            ri['flags'] += ' | ROOM_FLAG_MASK_ZX0'


def write_room_table_inc(room_info, path='game/room_table_gen.inc'):
    """Write room_table entries to an includable C file."""
    _inject_mask_zx0_flag(room_info)
    room_info = expand_room_aliases(room_info)
    lines = format_room_table_entries(room_info)
    content = "// Auto-generated by build_crt.py — do not edit\n"
    content += "// Read by tools/build/build_obj_table.py (active-room filter); not compiled\n"
    for line in lines:
        content += line + "\n"
    with open(path, 'w') as f:
        f.write(content)
    print(f"Wrote {path} ({len(lines)} rooms)")


def write_room_table_bin(room_info, path='game/room_table.bin'):
    """Write room_table as raw binary for embedding in name bank ROM.

    Format: 8 bytes per entry (matches RoomInfo struct), terminated by scumm_id=0.
    Fields: scumm_id, view_bank, bundle_bank, view_offset_hi, mask_bank, mask_bpr, flags, mask_offset_hi
    """
    import struct
    _inject_mask_zx0_flag(room_info)
    room_info = expand_room_aliases(room_info)
    data = bytearray()
    for ri in sorted(room_info, key=lambda r: r['scumm_id']):
        vohi = ri.get('view_offset_hi', 0)
        mohi = ri.get('mask_offset_hi', 0)
        # Parse flags string to u8
        flags_str = ri['flags']
        flags_val = 0
        for flag in flags_str.split('|'):
            flag = flag.strip()
            flag_map = {
                'ROOM_FLAG_WIDE': 0x01, 'ROOM_FLAG_HAS_MASK': 0x02,
                'ROOM_FLAG_ROMH_BUNDLE': 0x04, 'ROOM_FLAG_FULLSCREEN': 0x08,
                'ROOM_FLAG_MASK_IN_ROMH': 0x10, 'ROOM_FLAG_VIEW_IN_ROMH': 0x20,
                'ROOM_FLAG_ROML_BUNDLE': 0x40, 'ROOM_FLAG_MASK_ZX0': 0x80,
            }
            if flag in flag_map:
                flags_val |= flag_map[flag]
            elif flag.startswith('0x'):
                flags_val |= int(flag, 16)
            elif flag.isdigit():
                flags_val |= int(flag)
        data.extend(struct.pack('BBBBBBBB',
            ri['scumm_id'], ri['view_bank'], ri['bundle_bank'],
            vohi, ri['mask_bank'], ri['mask_bpr'], flags_val, mohi))
    data.extend(b'\x00' * 8)  # End marker (scumm_id=0)
    with open(path, 'wb') as f:
        f.write(bytes(data))
    print(f"Wrote {path} ({len(room_info)} rooms, {len(data)} bytes)")

def print_room_table(room_info):
    """Print the C room_table for reference."""
    room_info = expand_room_aliases(room_info)
    lines = format_room_table_entries(room_info)
    for line in lines:
        print(line)


def main():
    global GAME, ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, GLOBAL_SCRIPTS_BIN, \
        GLOBAL_SCRIPTS_INDEX, GSCRIPT_PACKED_BIN, GSCRIPT_PACKED_INDEX, \
        _DATA_ROOT, _CART, HITAIL_WINDOW
    # Parse arguments
    parser = argparse.ArgumentParser(description='Build SCUMM64 EasyFlash CRT')
    parser.add_argument('--test', action='store_true', help='Build ROM function test version')
    parser.add_argument('--anim-test', action='store_true', help='Build animation test version')
    parser.add_argument('--anim-int-test', action='store_true', help='Build animation integration test version')
    parser.add_argument('--gen-room-table', action='store_true',
                        help='Only generate game/room_table_gen.inc (no CRT assembly)')
    parser.add_argument('--game', default=GAME,
                        help='game id (data/<game-id>/game.json); default '
                             '%(default)s or $SCUMM64_GAME')
    parser.add_argument('--cart', default=None,
                        help='cart id from game.json (default: first cart)')
    parser.add_argument('--output', default=None,
                        help='output .crt path (default: scumm64game.crt)')
    parser.add_argument('--hitail-window', type=lambda v: int(v, 0),
                        default=HITAIL_WINDOW,
                        help='HITAIL size the link used (c64_4000.cfg '
                             '__HITAIL_CAP__; the Makefile passes it)')
    args = parser.parse_args()
    HITAIL_WINDOW = args.hitail_window

    # Re-resolve the manifest if --game/--cart override the import-time load.
    if args.game != GAME or args.cart is not None:
        GAME = args.game
        ROOM_DEFS, GSCRIPT_FIRST_BANK, GP, _CART = _load_game(args.game, args.cart)
        GLOBAL_SCRIPTS_BIN, GLOBAL_SCRIPTS_INDEX = _blob_paths(GP, _CART)
        GSCRIPT_PACKED_BIN, GSCRIPT_PACKED_INDEX = _packed_blob_paths(GP, _CART)
        _check_adopted_scripts(GP, _CART, ROOM_DEFS, GSCRIPT_PACKED_INDEX)
        _DATA_ROOT = str(GP.base)

    # Paths
    startup_roml = 'ef_roml.bin'
    startup_romh = 'ef_romh.bin'
    if args.test:
        game_prg = 'game_test.prg'
    elif args.anim_test:
        game_prg = 'anim_test.prg'
    elif args.anim_int_test:
        game_prg = 'anim_integration_test.prg'
    else:
        game_prg = 'game_cc65.prg'
    actor_rom = 'bmpactor_rom.bin'  # ROM module (optional)
    scroll_rom = 'scroll_rom.bin'  # Scroll ROM module (Bank 8)
    vm_rom = 'vm_rom.bin'          # VM ROM module (Bank 17)
    bmptext_rom = 'bmptext_rom.bin'  # Bmptext ROM module (Bank 18)
    name_bank = str(GP.name_bank)  # Object name bank (Bank 25)

    if args.test:
        print("=== BUILDING ROM FUNCTION TEST CRT ===")
    elif args.anim_test:
        print("=== BUILDING ANIMATION TEST CRT ===")
    elif args.anim_int_test:
        print("=== BUILDING ANIMATION INTEGRATION TEST CRT ===")
    # Legacy views (Stan's, Alley) removed - all rooms now use .bundle files

    output_crt = args.output or 'scumm64game.crt'
    out_dir = os.path.dirname(output_crt)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    # Fail loudly if any room's source JSON is newer than its bundle — that
    # means the bundle wasn't rebuilt after a converter/walkbox/object edit
    # and the CRT would silently ship stale bytecode.
    check_bundle_freshness(ROOM_DEFS)

    # --gen-room-table: only compute bank layout and write .inc file.
    # Must use the SAME gscript bank count as the full build, or the embedded
    # room_table banks disagree with where columns actually land.
    if args.gen_room_table:
        gscript_ef_banks = compute_gscript_ef_banks()
        pack_rooms(ROOM_DEFS, gscript_ef_banks)
        _lcb = limb_compositor_banks(ROOM_DEFS, gscript_ef_banks, with_code=False)
        _og = og_relocation(gscript_ef_banks, {b['bank'] for b in _lcb})
        _, room_info, _, _objimg_free = build_all_room_chips(
            ROOM_DEFS, gscript_ef_banks, gscript_romh_scavenge_bank(),
            extra_reserved={b['bank'] for b in _lcb} | ({_og[0]} if _og else set()))
        _objimg_free = og_offer_rest(_objimg_free, _og)
        place_orphan_bundle(_objimg_free, room_info)
        write_room_table_inc(room_info)
        write_room_table_bin(room_info)
        return

    # Check required files
    for f in [startup_roml, startup_romh, game_prg]:
        if not os.path.exists(f):
            print(f"Error: {f} not found")
            print("Run: ca65 -t c64 ef_startup_cc65.s && ld65 -C ef_startup.cfg ef_startup_cc65.o")
            print("And: make -f Makefile.cc65 game_cc65.prg")
            sys.exit(1)

    # Check for optional actor ROM module
    has_actor_rom = os.path.exists(actor_rom)
    if has_actor_rom:
        with open(actor_rom, 'rb') as f:
            actor_data = f.read()
        print(f"Actor ROM module: {len(actor_data)} bytes")
        # 8 KB ROML, then (only with an accented UI font) its table for bank
        # 4 ROMH -- exactly the size game/ui_font_cfg.inc promised the
        # layout pass.
        if len(actor_data) - CHIP_SIZE != ui_font_romh_size() and not (
                len(actor_data) <= CHIP_SIZE and ui_font_romh_size() == 0):
            raise ValueError(
                f"bmpactor_rom.bin is {len(actor_data)} B but game/ui_font_cfg.inc "
                f"says UI_FONT_ROMH = {ui_font_romh_size()} (expected 8192 + that): "
                f"the engine link and the font compile disagree")
    else:
        actor_data = bytes()
        print("Actor ROM module: not present (skipping)")

    # Check for scroll ROM module
    has_scroll_rom = os.path.exists(scroll_rom)
    if has_scroll_rom:
        with open(scroll_rom, 'rb') as f:
            scroll_data = f.read()
        print(f"Scroll ROM module: {len(scroll_data)} bytes")
    else:
        scroll_data = bytes()
        print("Scroll ROM module: not present (skipping)")

    # Check for VM ROM module
    has_vm_rom = os.path.exists(vm_rom)
    if has_vm_rom:
        with open(vm_rom, 'rb') as f:
            vm_data = f.read()
        print(f"VM ROM module: {len(vm_data)} bytes")
    else:
        vm_data = bytes()
        print("VM ROM module: not present (skipping)")

    # Check for bmptext ROM module
    has_bmptext_rom = os.path.exists(bmptext_rom)
    persist_page = None
    if has_bmptext_rom:
        with open(bmptext_rom, 'rb') as f:
            bmptext_data = f.read()
        print(f"Bmptext ROM module: {len(bmptext_data)} bytes")
        # 8 KB ROML + the 512-B persistent ext-state ROMH page appended by
        # bmptextcode.cfg ROMH18 — anything else means the engine link and
        # this packer disagree about the bank-18 layout.
        if len(bmptext_data) != CHIP_SIZE + PERSIST_PAGE_SIZE:
            raise ValueError(
                f"bmptext_rom.bin is {len(bmptext_data)} B, expected "
                f"{CHIP_SIZE + PERSIST_PAGE_SIZE} (8 KB ROML + "
                f"{PERSIST_PAGE_SIZE}-B persist page — see bmptextcode.cfg "
                f"ROMH18 / gfx/conv_persist.s)")
        bmptext_data = patch_objbits_bank18(bmptext_data)
        persist_page = build_persist_page(bmptext_data[CHIP_SIZE:])
        persist_page = build_family_table(persist_page)
        persist_page = build_cl24_table(persist_page)
    else:
        bmptext_data = bytes()
        print("Bmptext ROM module: not present (skipping)")

    # Check for object name bank
    has_name_bank = os.path.exists(name_bank)
    if has_name_bank:
        with open(name_bank, 'rb') as f:
            name_bank_data = f.read()
        print(f"Object name bank: {len(name_bank_data)} bytes")
    else:
        name_bank_data = bytes()
        print("Object name bank: not present (skipping)")

    # Check for global script banks
    global_scripts_bin = GSCRIPT_PACKED_BIN
    has_global_scripts = _packed_blob_present()
    if has_global_scripts:
        with open(global_scripts_bin, 'rb') as f:
            global_scripts_data = f.read()
        num_gscript_images = len(global_scripts_data) // CHIP_SIZE
        num_gscript_ef_banks = (num_gscript_images + 1) // 2
        print(f"Global scripts: {len(global_scripts_data)} bytes ({num_gscript_images} images, {num_gscript_ef_banks} EF banks)")
    else:
        global_scripts_data = bytes()
        num_gscript_images = 0
        num_gscript_ef_banks = 0
        print("Global scripts: not present (skipping)")

    # Read startup code
    with open(startup_roml, 'rb') as f:
        roml_startup = bytearray(f.read())
    with open(startup_romh, 'rb') as f:
        romh_startup = bytearray(f.read())

    print(f"Startup ROML: {len(roml_startup)} bytes")
    print(f"Startup ROMH: {len(romh_startup)} bytes")

    # Read game PRG (skip 2-byte load address)
    with open(game_prg, 'rb') as f:
        game_data = f.read()[2:]  # Skip load address
    # High-RAM step 2 (docs/archive/plan_highram_reclaim.md): c64_4000.cfg MAIN is
    # fill=yes, so game_data[0:0x8000] is exactly $4000-$BFFF and anything
    # beyond is the HITAIL image (RODATA+DATA+HICODE, run at $E000).  It
    # gets injected into Bank 0 ROMH offset 0 below; util/boot0.s copies
    # 20 pages ROMH($A000) -> $E000 at boot.  Keep the 0x1400 cap in
    # lockstep with the cfg HITAIL size, HIRAM's start and BOOT0's page
    # count (5 KB since 2026-10-02, when the VMTRACE ring shrank to
    # $F400-$F7FF; 4.5 KB since 2026-09-12, when BSS moved to $F800 and
    # DLG_DYN_TEXT to $FE00 so neither caps HITAIL any more; 3.5 KB from
    # 2026-09-03; 3.25 KB from 2026-08-13; 2 KB from step 4, 2026-08-04).
    # 0x1400 is the hard ceiling, not just the current setting: the VMTRACE
    # ring owns $F400-$F7FF and the linker cannot see it.  Growing past
    # $F3FF needs the ring to move first.
    hitail = game_data[0x8000:]
    game_data = game_data[:0x8000]
    # The link's cap (cfg __HITAIL_CAP__, passed as --hitail-window) must not
    # exceed what the two copies can deliver: HITAIL_HEAD from bank 0 ROMH
    # plus the bank-4 ROML tail window.
    assert HITAIL_WINDOW <= HITAIL_HEAD + (CHIP_SIZE - HITAIL_TAIL_OFF), (
        f"--hitail-window {HITAIL_WINDOW:#x} exceeds the head ({HITAIL_HEAD:#x}) + "
        f"bank-{HITAIL_TAIL_BANK} tail ({CHIP_SIZE - HITAIL_TAIL_OFF:#x}) the boot can copy")
    assert len(hitail) <= HITAIL_WINDOW, (
        f"HITAIL ({len(hitail)} B) overflows the {HITAIL_WINDOW} B window — "
        "grow c64_4000.cfg HITAIL (and move HIRAM/the per-actor block up) "
        "and this cap together")
    hitail_head = hitail[:HITAIL_HEAD]
    hitail_tail = hitail[HITAIL_HEAD:]
    print(f"Game code: {len(game_data)} bytes (+ HITAIL {len(hitail)} B: "
          f"{len(hitail_head)} B -> bank 0 ROMH, {len(hitail_tail)} B -> "
          f"bank {HITAIL_TAIL_BANK} ROMH ${0xA000 + HITAIL_TAIL_OFF:04X})")

    # Calculate game code distribution across ROML banks
    # Bank 0 ROML: $8100 onwards (after 256-byte header) = 7936 bytes
    # Bank 4: Reserved for Actor ROM module (not copied to RAM)
    # Bank 5 ROML: Game code overflow - Full 8KB
    # Bank 6 ROML: Game code overflow - Full 8KB if needed
    # Bank 7 ROML: Game code overflow - Full 8KB if needed
    # Bank 3 ROML: Game code overflow - up to 256 bytes ($BF00-$BFFF)
    # Bank 2 ROML: ONCE segment overflow - up to 256 bytes ($C000+, runs once at init)

    roml0_game_space = 0x2000 - 0x100  # 7936 bytes (starts at $8100)
    roml5_game_space = 0x2000          # 8192 bytes
    roml6_game_space = 0x2000          # 8192 bytes
    roml7_game_space = 0x2000          # 8192 bytes
    roml3_game_space = 0x0100          # 256 bytes ($BF00-$BFFF)
    roml2_once_space = 0x0200          # 512 bytes (INIT+ONCE at $C000+)

    total_space = roml0_game_space + roml5_game_space + roml6_game_space + roml7_game_space + roml3_game_space + roml2_once_space
    print(f"Available RAM code space: {total_space} bytes ({total_space/1024:.1f}KB)")

    if len(game_data) > total_space:
        print(f"ERROR: Game too large! {len(game_data)} > {total_space}")
        sys.exit(1)

    # Split game into chunks (ROML only, banks 0, 5, 6, 7, 3)
    chunk1_size = min(len(game_data), roml0_game_space)
    chunk1 = game_data[:chunk1_size]

    remaining = game_data[chunk1_size:]
    chunk2_size = min(len(remaining), roml5_game_space)
    chunk2 = remaining[:chunk2_size]

    remaining = remaining[chunk2_size:]
    chunk3_size = min(len(remaining), roml6_game_space)
    chunk3 = remaining[:chunk3_size]

    remaining = remaining[chunk3_size:]
    chunk4_size = min(len(remaining), roml7_game_space)
    chunk4 = remaining[:chunk4_size]

    remaining = remaining[chunk4_size:]
    chunk5_size = min(len(remaining), roml3_game_space)
    chunk5 = remaining[:chunk5_size]  # Bank 3: $BF00 overflow

    remaining = remaining[chunk5_size:]
    chunk6 = remaining  # Bank 2: ONCE segment overflow ($C000+)

    print(f"Bank 0 ROML game: {len(chunk1)} bytes (at $8100)")
    print(f"Bank 5 ROML game: {len(chunk2)} bytes (at $8000)")
    print(f"Bank 6 ROML game: {len(chunk3)} bytes (at $8000)")
    print(f"Bank 7 ROML game: {len(chunk4)} bytes (at $8000)")
    if len(chunk5) > 0:
        print(f"Bank 3 ROML game: {len(chunk5)} bytes (at $8000, overflow $BF00)")
    if len(chunk6) > 0:
        print(f"Bank 2 ROML ONCE: {len(chunk6)} bytes (at $8000, overflow $C000)")

    # Build Bank 0 ROML: 256-byte header area + game chunk 1
    bank0_roml = bytearray(CHIP_SIZE)
    for i in range(CHIP_SIZE):
        bank0_roml[i] = 0xFF
    # Copy cart header (9 bytes)
    bank0_roml[0:9] = roml_startup[:9]
    # Game code starts at offset $100 (address $8100)
    bank0_roml[0x100:0x100+len(chunk1)] = chunk1

    # Build Bank 0 ROMH: startup code + the HITAIL image at offset 0
    bank0_romh = bytearray(CHIP_SIZE)
    for i in range(CHIP_SIZE):
        bank0_romh[i] = 0xFF
    # Copy startup code at offset $1C00 (for $FC00 in Ultimax mode)
    startup_offset = 0x1C00
    startup_code = romh_startup[startup_offset:]
    bank0_romh[startup_offset:startup_offset+len(startup_code)] = startup_code
    # HITAIL head (RODATA+DATA+HICODE -> $E000, see slice above): the boot
    # bank's unused head, never packer-managed.  Assert the ef_romh image
    # really left it free before claiming it.
    #
    # Checked over the whole HITAIL_HEAD, not just len(hitail_head): boot0.s
    # copies a fixed PAGE COUNT, so it reads every byte of the head window
    # even though the payload is shorter.  NOT checked past HITAIL_HEAD:
    # $1800-$1AFF is the EAPI slot (see the HITAIL_HEAD comment at the top),
    # which ef_romh.bin leaves at $FF but the emulator/programmer fills.
    assert all(b == 0xFF for b in romh_startup[0:HITAIL_HEAD]), (
        "bank 0 ROMH head is not free — ef_romh.bin grew below $1800; "
        "find a new HITAIL home")
    bank0_romh[0:len(hitail_head)] = hitail_head
    print(f"Bank 0 ROMH: HITAIL head {len(hitail_head)} B at offset 0 "
          f"(BOOT0 copies -> $E000)")

    # Bank 3: Game code chunk 5 (overflow $BF00, up to 256 bytes) at offset 0,
    # then the SID music driver + its stream data at $0100+ ($8100-$9FFF).
    # The driver bank must be constant and
    # always mappable — the raster IRQ stub hardcodes bank 3.
    assert len(chunk5) <= 0x100, (
        f"chunk5 ({len(chunk5)} B) overflows the bank-3 ROML valve — the SID "
        "driver sits at $8100; grow the valve only in lockstep with "
        "snd/sndrom.cfg's start address")
    bank3_roml = bytearray(pad(chunk5, CHIP_SIZE))
    snd_rom_path = os.path.join(SRC_DIR, 'snd_rom.bin')
    with open(snd_rom_path, 'rb') as f:
        snd_rom = f.read()
    assert len(snd_rom) <= CHIP_SIZE - 0x100, (
        f"snd_rom.bin ({len(snd_rom)} B) overflows bank 3 ROML")
    if not _CART.get('audio', True):
        # No streams are placed on this cart (see "SID streams: SKIPPED"
        # below), but the driver's sound table still holds cart-1 stream
        # addresses -- on this cart they point into room data.  A
        # startSound then fetched garbage records: cart 2 hung at its
        # door creak (record length $76, a 237-byte copy past snd_rec_buf
        # into $E000 high RAM).  Zero the id table so every
        # sound id is "absent": the driver ignores the start and
        # isSoundRunning reports 0.  $8106 holds the table's address.
        tbl = (snd_rom[6] | (snd_rom[7] << 8)) - 0x8100
        assert 8 <= tbl and tbl + 128 <= len(snd_rom), \
            f"snd_rom.bin $8106 table pointer ${tbl + 0x8100:04X} is not inside the driver"
        snd_rom = snd_rom[:tbl] + bytes(128) + snd_rom[tbl + 128:]
        print(f"Bank 3 ROML: sound table at ${tbl + 0x8100:04X} zeroed "
              "(cart 'audio': false -- every sound id ignored)")
    bank3_roml[0x100:0x100 + len(snd_rom)] = snd_rom
    bank3_roml = bytes(bank3_roml)
    print(f"Bank 3 ROML: SID driver + embedded track {len(snd_rom)} B at $8100 "
          f"({CHIP_SIZE - 0x100 - len(snd_rom)} B free)")
    # Bank 3 ROMH: Actor/NPC sprite data at $A000 (256 bytes)
    # Layout: actor_upper(64) + actor_lower(64) + pirate_upper(64) + pirate_lower(64)
    # Read at runtime by copy_sprite_from_rom (LOWCODE helper in sprite_rom.s)
    sprite_rom_data = bytes([
        # actor_sprite_upper (64 bytes) — Guybrush standing, upper body
        0x00,0x00,0x00, 0x00,0x3C,0x00, 0x00,0x7E,0x00,
        0x00,0xFF,0x00, 0x00,0xFF,0x00, 0x00,0xFF,0x00,
        0x00,0xFF,0x00, 0x00,0xFF,0x00, 0x00,0xFF,0x00,
        0x00,0x7E,0x00, 0x00,0x3C,0x00, 0x00,0x18,0x00,
        0x01,0xFF,0x80, 0x03,0xFF,0xC0, 0x07,0xFF,0xE0,
        0x06,0x7E,0x60, 0x06,0x7E,0x60, 0x00,0x7E,0x00,
        0x00,0x7E,0x00, 0x00,0x7E,0x00, 0x00,0x7E,0x00,
        0x00,
        # actor_sprite_lower (64 bytes) — Guybrush standing, lower body
        0x00,0x7E,0x00, 0x00,0x7E,0x00, 0x00,0x7E,0x00,
        0x00,0x7E,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0xE7,0x00, 0x00,0xE7,0x00, 0x00,0x00,0x00,
        0x00,
        # pirate_sprite_upper (64 bytes) — Pirate NPC, upper body
        0x00,0x00,0x00, 0x00,0xFF,0x00, 0x01,0xFF,0x80,
        0x01,0xFF,0x80, 0x00,0xFF,0x00, 0x00,0xFF,0x00,
        0x01,0xFF,0x80, 0x01,0xFF,0x80, 0x00,0xFF,0x00,
        0x00,0x7E,0x00, 0x00,0x3C,0x00, 0x03,0xFF,0xC0,
        0x07,0xFF,0xE0, 0x0F,0xFF,0xF0, 0x0F,0xFF,0xF0,
        0x0E,0xFF,0x70, 0x0C,0xFF,0x30, 0x00,0xFF,0x00,
        0x00,0xFF,0x00, 0x00,0xFF,0x00, 0x00,0xFF,0x00,
        0x00,
        # pirate_sprite_lower (64 bytes) — Pirate NPC, lower body
        0x00,0xFF,0x00, 0x00,0xFF,0x00, 0x00,0xFF,0x00,
        0x00,0xE7,0x00, 0x00,0xE7,0x00, 0x00,0xE7,0x00,
        0x00,0xE7,0x00, 0x00,0xE7,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0x66,0x00,
        0x00,0x66,0x00, 0x00,0x66,0x00, 0x00,0xE7,0x00,
        0x01,0xE7,0x80, 0x01,0xE7,0x80, 0x00,0x00,0x00,
        0x00,
    ])
    assert len(sprite_rom_data) == 256, f"Sprite ROM data is {len(sprite_rom_data)} bytes, expected 256"

    # --- Actor/costume rendering, Slice 1 ---------------------------------
    # Override the ego sprite cells (first 128 B: upper64+lower64) with the real
    # Guybrush stand frame, rendered AT BUILD TIME from the user-provided
    # (unshipped) SCUMM costume data.  Falls back to the hand-made placeholder
    # above when the costume data or tooling is unavailable, so engine-only
    # builds with no game data still succeed.  Shared multicolor colours are
    # $D025=black(0)/$D026=white(1) (see game.c setup_sprites); ego per-sprite
    # colour is light-red(10).  These must stay in sync with game.c.
    # The boot costume and its front-facing stand anim are GAME facts: they
    # come from game.json "ego" (MI1: CO_001 = the costume SC_001 loads for
    # Guybrush, anim 6).  The costume will become fully script-driven when
    # setCostume is wired in a later slice; for now the boot costume is baked.
    _ego_cfg = GP.manifest()['ego']
    EGO_COSTUME = 'CO_%03d' % _ego_cfg['costume']
    EGO_STAND_ANIM = _ego_cfg['stand_anim']
    # The third ink (game.json ego.spr, generated into GAME_EGO_SPR for game.c,
    # so bake and runtime agree); the other two are the shared registers.
    import render_costume as _rc_mc
    EGO_MC0, EGO_MC1 = _rc_mc.SHARED_MC0, _rc_mc.SHARED_MC1
    EGO_SPRITE = _ego_sprite_ink()
    try:
        import glob as _glob
        _tools = str(TOOLS)
        if _tools not in sys.path:
            sys.path.insert(0, _tools)
        import render_costume as _rc
        _hits = _glob.glob(os.path.join(_DATA_ROOT,
                                        'unpacked', 'DISK*', 'LE', 'LF_*',
                                        EGO_COSTUME + '.dmp'))
        if _hits:
            # The boot stand is drawn as SCUMM draws it: as stored unless it
            # is a West anim (render_costume.scumm_facing_render).
            _ego = _rc.emit_actor_sprite(_hits[0], EGO_STAND_ANIM,
                                         EGO_MC0, EGO_MC1, EGO_SPRITE,
                                         mirror=_rc.scumm_facing_render(
                                             _rc.load_costume(_hits[0]),
                                             _rc.FACING_OF_OLDDIR[EGO_STAND_ANIM & 3])[1])
            if _ego and len(_ego) == 128:
                sprite_rom_data = _ego + sprite_rom_data[128:]
                print(f"Actor sprites: ego from {EGO_COSTUME} anim {EGO_STAND_ANIM} "
                      f"(multicolor, mc0={EGO_MC0} mc1={EGO_MC1} spr={EGO_SPRITE})")
            else:
                print(f"Actor sprites: {EGO_COSTUME} anim {EGO_STAND_ANIM} empty; "
                      f"keeping placeholder ego")
        else:
            print(f"Actor sprites: {EGO_COSTUME}.dmp not found; keeping placeholder ego")
    except Exception as _e:
        print(f"Actor sprites: costume render unavailable ({_e}); keeping placeholder ego")
    assert len(sprite_rom_data) == 256

    # Machine code blobs for load_view (installed at $0300 before use)
    # Stored at $A100+ to keep page-aligned after sprite data
    #
    # SID-audio M1: the epilogues of fullscreen_loader and
    # rom_copier used to end LDA #$04 / STA $DE02 / PLA / STA $01 / CLI /
    # RTS.  That CLI enabled IRQs while the blob's own bytes still covered
    # the KERNAL IRQ vector at $0314 (blobs install at $0300+) — fatal once
    # the SID raster IRQ is armed, since a latched IRQ fires the instant
    # CLI executes.  The CLI byte ($58) in both blobs is now NOP ($EA);
    # interrupts stay disabled until roomload_rom.c has restored the
    # vectors and set the EF bank shadows (see rom/efshadow.inc).
    fullscreen_loader_blob = bytes([  # 249 bytes at $A100
        0x78,0xA5,0x01,0x48,0xA9,0x37,0x85,0x01,0xAD,0xF0,0xCF,0x8D,0x00,0xDE,0xA9,0x06,
        0x8D,0x02,0xDE,0xA9,0x00,0x85,0x51,0xA9,0x80,0x85,0x52,0xA9,0x00,0x85,0x53,0xA9,
        0x20,0x85,0x54,0x20,0x76,0x03,0xA9,0x00,0x85,0x53,0xA9,0xC0,0x85,0x54,0x20,0x76,
        0x03,0xA9,0x04,0x8D,0x02,0xDE,0xA9,0x00,0x85,0xFB,0xA9,0xC0,0x85,0xFC,0xA9,0x00,
        0x85,0xFD,0xA9,0x04,0x85,0xFE,0xA2,0x04,0x20,0x65,0x03,0xA9,0xE8,0x85,0xFB,0xA9,
        0xC3,0x85,0xFC,0xA9,0x00,0x85,0xFD,0xA9,0xD8,0x85,0xFE,0xA2,0x04,0x20,0x65,0x03,
        0x68,0x85,0x01,0xEA,0x60,0xA0,0x00,0xB1,0xFB,0x91,0xFD,0xC8,0xD0,0xF9,0xE6,0xFC,
        0xE6,0xFE,0xCA,0xD0,0xF0,0x60,0xA9,0x00,0x85,0x50,0xA9,0x80,0x85,0x55,0xA9,0xFF,
        0x85,0x56,0xA2,0x00,0xA0,0x00,0xE8,0x20,0xE6,0x03,0xB1,0x51,0xE6,0x51,0xD0,0x02,
        0xE6,0x52,0x91,0x53,0xE6,0x53,0xD0,0x02,0xE6,0x54,0xCA,0xD0,0xED,0x06,0x55,0xB0,
        0x21,0xE8,0x20,0xE6,0x03,0xA5,0x54,0xE5,0x50,0x85,0x57,0xA4,0x53,0xB1,0x56,0xA0,
        0x00,0x91,0x53,0xE6,0x53,0xD0,0x04,0xE6,0x54,0xE6,0x57,0xCA,0xD0,0xED,0x06,0x55,
        0x90,0xC4,0xE8,0x20,0xE6,0x03,0xF0,0x30,0xCA,0x8A,0x4A,0x85,0x50,0xB1,0x51,0xE6,
        0x51,0xD0,0x02,0xE6,0x52,0x6A,0x49,0xFF,0x85,0x56,0xA2,0x01,0x20,0xF5,0x03,0xE8,
        0x90,0xC3,0x06,0x55,0x2A,0xAA,0x06,0x55,0xD0,0x0B,0xB1,0x51,0xE6,0x51,0xD0,0x02,
        0xE6,0x52,0x2A,0x85,0x55,0x8A,0xB0,0xEA,0x60,
    ])
    # Offset 15 is the cart mode the blob decodes in.  16K when some fullscreen
    # view runs past ROML (build_all_room_chips puts its tail in ROMH), so other
    # carts stay byte-identical.  Read from the files: this runs before the packer.
    if any(r.get('fullscreen_layout')
           and len(read_file(f"{r['base']}.view.zx2")) > CHIP_SIZE for r in ROOM_DEFS):
        assert fullscreen_loader_blob[15] == 0x06
        fullscreen_loader_blob = (fullscreen_loader_blob[:15] + b'\x07'
                                  + fullscreen_loader_blob[16:])
    # rom_copier is DEAD as of the direct-decompress change (its 17-page
    # staging window is what truncated oversized views).  The bytes stay so
    # screen_mover, color_mover and obj_table keep their addresses --
    # sprite_rom.s hardcodes OBJ_TABLE_ROMH = $A27D.  Do not delete without
    # updating those in lockstep.
    rom_copier_blob = bytes([  # 62 bytes at $A1F9 (unused; layout ballast)
        0x78,0xA5,0x01,0x48,0xA9,0x37,0x85,0x01,0xA9,0x00,0x8D,0x00,0xDE,0xA9,0x06,0x8D,
        0x02,0xDE,0xA9,0x00,0x85,0xFB,0xA9,0x80,0x85,0xFC,0xA9,0x40,0x85,0xFD,0xA9,0x0B,
        0x85,0xFE,0xA2,0x11,0xA0,0x00,0xB1,0xFB,0x91,0xFD,0xC8,0xD0,0xF9,0xE6,0xFC,0xE6,
        0xFE,0xCA,0xD0,0xF0,0xA9,0x04,0x8D,0x02,0xDE,0x68,0x85,0x01,0xEA,0x60,
    ])
    screen_mover_blob = bytes([  # 35 bytes at $A237
        0xA9,0x80,0x85,0xFB,0xA9,0x36,0x85,0xFC,0xA9,0x00,0x85,0xFD,0xA9,0x04,0x85,0xFE,
        0xA2,0x03,0xA0,0x00,0xB1,0xFB,0x91,0xFD,0xC8,0xD0,0xF9,0xE6,0xFC,0xE6,0xFE,0xCA,
        0xD0,0xF0,0x60,
    ])
    color_mover_blob = bytes([  # 35 bytes at $A25A
        0xA9,0x50,0x85,0xFB,0xA9,0x39,0x85,0xFC,0xA9,0x00,0x85,0xFD,0xA9,0xD8,0x85,0xFE,
        0xA2,0x03,0xA0,0x00,0xB1,0xFB,0x91,0xFD,0xC8,0xD0,0xF9,0xE6,0xFC,0xE6,0xFE,0xCA,
        0xD0,0xF0,0x60,
    ])
    # view_loader: the non-fullscreen twin of fullscreen_loader.
    #
    # Non-fullscreen rooms used to reach their view through rom_copier, which
    # stages the COMPRESSED stream into a fixed 17-page window at $0B40-$1C3F
    # and truncates anything longer -- zx0 then ran off the end and flooded RAM
    # over MAIN (room 18, the crack).  The staging exists purely as a BANKING
    # hand-off: zx0_decompress_raw lives in Bank 18 and cannot read another
    # cart bank.  fullscreen_loader already solves that by carrying its own
    # copy of zx0, so it decompresses straight from the cart -- which is why
    # fullscreen rooms hold far larger views safely.  This blob gives the
    # non-fullscreen path the same treatment.
    #
    # DERIVED, never hand-typed: zx0's internal JSRs ($0376, $03E6, $03F5) are
    # absolute addresses baked into these bytes, so the zx0 body must land at
    # $0376 again.  Slicing the known-good blob guarantees that and keeps the
    # two from drifting apart.  The non-fullscreen output is a single stream
    # that fits below $4000 -- bitmap 5760 + screen 720 + colour 720 + bgcolor
    # = 7201 B at $2000-$3C20 -- so we keep the first decompress (dst $2000)
    # and cut the fullscreen blob's second stream and its two page copies,
    # which the separate screen_mover/color_mover blobs already do.
    #
    # Patch points are inherited unchanged: offset 15 = cart mode byte,
    # offset 24 = view base page (base + voh), and $CFF0 = view bank.
    _VIEW_LOADER_CUT   = 0x26   # end of the first `JSR zx0` call
    _VIEW_LOADER_ZX0   = 0x76   # zx0 body, must stay at $0300 + $76 = $0376
    _view_loader_exit = bytes([
        0xA9, 0x04, 0x8D, 0x02, 0xDE,   # LDA #$04 / STA $DE02   (cart off)
        0x68, 0x85, 0x01,               # PLA / STA $01          (restore)
        0xEA,                           # NOP (was CLI -- SID-audio M1)
        0x60,                           # RTS
    ])
    view_loader_blob = (
        fullscreen_loader_blob[:_VIEW_LOADER_CUT]
        + _view_loader_exit
        + b'\xEA' * (_VIEW_LOADER_ZX0 - _VIEW_LOADER_CUT - len(_view_loader_exit))
        + fullscreen_loader_blob[_VIEW_LOADER_ZX0:])
    assert len(view_loader_blob) == len(fullscreen_loader_blob) == 249
    # The zx0 body must be byte-identical and at the same offset, or its
    # internal absolute JSRs point into the wrong place.
    assert (view_loader_blob[_VIEW_LOADER_ZX0:]
            == fullscreen_loader_blob[_VIEW_LOADER_ZX0:])
    assert (view_loader_blob[:_VIEW_LOADER_CUT]
            == fullscreen_loader_blob[:_VIEW_LOADER_CUT])

    assert len(fullscreen_loader_blob) == 249
    assert len(rom_copier_blob) == 62
    assert len(screen_mover_blob) == 35
    assert len(color_mover_blob) == 35
    # Object table binary (generated by build_obj_table.py)
    obj_table_bin_path = os.path.join(SRC_DIR, 'game', 'obj_table_gen.bin')
    with open(obj_table_bin_path, 'rb') as f:
        obj_table_bin = f.read()
    assert len(obj_table_bin) % 4 == 0, f"obj_table.bin size {len(obj_table_bin)} not multiple of 4"
    # Pack: sprites at $A000 (256b), pad to $A100, blobs, then obj_table
    bank3_romh_data = sprite_rom_data + bytes([0xFF] * (0x100 - len(sprite_rom_data)))
    bank3_romh_data += fullscreen_loader_blob + rom_copier_blob + screen_mover_blob + color_mover_blob
    obj_table_offset = len(bank3_romh_data)
    # sprite_rom.s hardcodes OBJ_TABLE_ROMH = $A27D, which is exactly the sum
    # of the four blob lengths above -- and nothing used to check it.  Adding a
    # blob AHEAD of the object table would shift it and break every object
    # lookup silently, which is why view_loader goes in the gap after the table
    # instead.  Assert the coupling so a future blob edit fails the build.
    assert obj_table_offset == 0x27D, (
        f"obj_table moved to $A{obj_table_offset:03X}; sprite_rom.s "
        f"OBJ_TABLE_ROMH = $A27D must be updated in lockstep")
    bank3_romh_data += obj_table_bin

    # view_loader at a fixed page in the free gap between the object table and
    # the ego costume frames ($AC00).  Fixed so roomload_rom.c's installer can
    # name it, and placed AFTER obj_table so the address above cannot move.
    # Parked as HIGH as it fits ($AB00 + 249 B = $ABF9, 7 B under $AC00) so the
    # object table gets the WHOLE gap: it grows with every packed room, and at
    # $A500 it ran out the moment room 39 (52 image objects) joined cart 2.
    # roomload_rom.c's install_view_loader() names this page — change both.
    VIEW_LOADER_OFF = 0xB00          # -> $AB00
    assert len(bank3_romh_data) <= VIEW_LOADER_OFF, (
        f"obj_table now ends at $A{len(bank3_romh_data):03X}, past the "
        f"view_loader slot at $A{VIEW_LOADER_OFF:03X} — the Bank-3 ROMH gap "
        f"between OBJ_TABLE_ROMH ($A27D) and the ego frames ($AC00) is full")
    bank3_romh_data += bytes([0xFF] * (VIEW_LOADER_OFF - len(bank3_romh_data)))
    bank3_romh_data += view_loader_blob
    assert len(bank3_romh_data) <= 0x0C00, (
        "view_loader overruns the ego costume region at $AC00")

    # --- Actor/costume rendering (Slice 2): 4-directional ego frame set -------
    # Pack ego frames (128 B each: upper64 + lower64) into a fixed Bank-3 ROMH
    # region at $AC00 (offset 0x0C00).  Layout: direction d in 0..3, then frame
    # f in 0..6 -> region index (d*FRAMES_PER_DIR + f); f=0 = stand, 1.. = walk.
    # Directions (verified against the actual multicolor sprites, which match the
    # C64 display): 0=East(right), 1=West(left), 2=South(front), 3=North(back);
    # each row renders its SCUMM anim (render_costume.scumm_facing_render:
    # oldDir 1/0/2/3) with SCUMM's flip -- as stored, West flipped.  Until
    # 2026-11-03 the rows used the legacy per-anim default, which mirrored the
    # S/N rows (the E/W rows cancelled it by reading the other anim).
    # Loaded at runtime by load_ego_frame (sprite_rom.s) with index = facing*7+f;
    # COSTUME_BASE_HI there MUST match this offset.  Generated at build time from
    # the user's unshipped costume; falls back to replicating the $A000 ego stand
    # when absent (engine-only builds).  Reserving the region here keeps the
    # objimg free-space harvest from claiming it.
    COSTUME_REGION_OFF = 0x0C00
    EGO_WALK_FRAMES = 6
    EGO_TALK_FRAMES = 2
    FRAMES_PER_DIR = 1 + EGO_WALK_FRAMES + EGO_TALK_FRAMES   # 9: stand,6 walk,2 talk
    EGO_DIRS = 4
    ego_frames = None
    try:
        import glob as _g2
        _t2 = str(TOOLS)
        if _t2 not in sys.path:
            sys.path.insert(0, _t2)
        import render_costume as _rc2
        _h2 = _g2.glob(os.path.join(_DATA_ROOT,
                                    'unpacked', 'DISK*', 'LE', 'LF_*',
                                    EGO_COSTUME + '.dmp'))
        if _h2:
            # One scale for ALL of ego's frames (stand/walk/talk, every dir) so
            # the figure doesn't pulse size across the walk cycle.
            _escale = _rc2.costume_cell_scale(_h2[0])
            frames = []
            _eco = _rc2.load_costume(_h2[0])
            for d in range(EGO_DIRS):
                _od, _mir = _rc2.scumm_facing_render(_eco, d)
                stand = _rc2.emit_actor_sprite(_h2[0], 4 + _od, EGO_MC0, EGO_MC1, EGO_SPRITE, _escale, mirror=_mir)
                walk = _rc2.emit_actor_frame_set(_h2[0], 8 + _od, EGO_MC0, EGO_MC1, EGO_SPRITE, _escale, mirror=_mir)
                talk_a, talk_b = _rc2.emit_actor_talk_pair(_h2[0], d, EGO_MC0, EGO_MC1, EGO_SPRITE, _escale)
                if not (stand and walk and talk_a and talk_b):
                    frames = None
                    break
                # pad/truncate this direction's walk to exactly EGO_WALK_FRAMES
                dwalk = (walk + [walk[-1]] * EGO_WALK_FRAMES)[:EGO_WALK_FRAMES]
                frames.extend([stand] + dwalk + [talk_a, talk_b])
            if frames and len(frames) == EGO_DIRS * FRAMES_PER_DIR:
                ego_frames = frames
    except Exception as _e2:
        print(f"Actor costume region: render failed ({_e2}); using stand fallback")
    if not ego_frames:
        ego_frames = [sprite_rom_data[0:128]] * (EGO_DIRS * FRAMES_PER_DIR)  # fallback: $A000 stand
    costume_region = b''.join(ego_frames)
    assert len(bank3_romh_data) <= COSTUME_REGION_OFF, (
        f"Bank 3 ROMH data ({len(bank3_romh_data)} B) overruns the costume "
        f"region at $A000+${COSTUME_REGION_OFF:04X}")
    assert COSTUME_REGION_OFF + len(costume_region) <= CHIP_SIZE, (
        f"Costume region ({len(costume_region)} B at ${COSTUME_REGION_OFF:04X}) "
        f"overruns Bank 3 ROMH")
    bank3_romh_data += bytes([0xFF] * (COSTUME_REGION_OFF - len(bank3_romh_data)))
    bank3_romh_data += costume_region
    print(f"Actor costume region: {EGO_DIRS} dirs x {FRAMES_PER_DIR} frames "
          f"({len(costume_region)} B) at $A000+${COSTUME_REGION_OFF:04X} = "
          f"${0xA000+COSTUME_REGION_OFF:04X}")

    # The HITAIL tail (see HITAIL_TAIL_OFF): the top 512 B, above the costumes.
    assert len(bank3_romh_data) <= HITAIL_TAIL_OFF, (
        f"Bank 3 ROMH data ({len(bank3_romh_data)} B) runs into the HITAIL tail "
        f"at $A000+${HITAIL_TAIL_OFF:04X}")
    assert len(hitail_tail) <= CHIP_SIZE - HITAIL_TAIL_OFF
    bank3_romh_data += bytes([0xFF] * (HITAIL_TAIL_OFF - len(bank3_romh_data)))
    bank3_romh_data += hitail_tail
    bank3_romh = pad(bank3_romh_data, CHIP_SIZE)
    print(f"Bank 3 ROMH: {len(bank3_romh_data)} bytes at $A000 (sprites + blobs + obj_table)")
    print(f"  obj_table: {len(obj_table_bin)} bytes ({len(obj_table_bin)//4} entries) at $A000+${obj_table_offset:03X} = ${0xA000+obj_table_offset:04X}")

    # Bank 2: ONCE segment overflow ($C000, up to 256 bytes)
    bank2_roml = pad(chunk6, CHIP_SIZE)
    bank2_romh = pad(bytes(), CHIP_SIZE)

    # Bank 4: Actor ROM module (runs from ROM), the whole ROML.  (The HITAIL
    # tail lived in its top 512 B until 2026-11-10; it is in bank 3 ROMH now.)
    bank4_roml = pad(actor_data[:CHIP_SIZE], CHIP_SIZE)
    bank4_romh = pad(actor_data[CHIP_SIZE:], CHIP_SIZE)

    # Bank 5: Game code chunk 2 (copied to RAM)
    bank5_roml = pad(chunk2, CHIP_SIZE)
    bank5_romh = pad(bytes(), CHIP_SIZE)

    # Bank 6: Game code chunk 3
    bank6_roml = pad(chunk3, CHIP_SIZE)
    bank6_romh = pad(bytes(), CHIP_SIZE)

    # Bank 7: Game code chunk 4 (remaining)
    bank7_roml = pad(chunk4, CHIP_SIZE)
    bank7_romh = pad(bytes(), CHIP_SIZE)

    # Bank 8: Scroll ROM module
    bank8_roml = pad(scroll_data, CHIP_SIZE)
    bank8_romh = pad(bytes(), CHIP_SIZE)

    # ===================================================================
    # Pack rooms into banks and build chips
    # ===================================================================
    pack_rooms(ROOM_DEFS, num_gscript_ef_banks)
    gscript_romh_bank = gscript_romh_scavenge_bank()
    lc_banks = limb_compositor_banks(ROOM_DEFS, num_gscript_ef_banks)
    og_reloc = og_relocation(num_gscript_ef_banks, {b['bank'] for b in lc_banks})
    room_chips, room_info, col_index_romh, objimg_free = build_all_room_chips(
        ROOM_DEFS, num_gscript_ef_banks, gscript_romh_bank,
        persist_page=persist_page,
        extra_reserved={b['bank'] for b in lc_banks} | ({og_reloc[0]} if og_reloc else set()),
        bank4_romh_page=actor_data[CHIP_SIZE:])
    objimg_free = og_offer_rest(objimg_free, og_reloc)

    # Orphan object scripts (split-cart inventory) — MUST run before the
    # room_table writers: it appends one entry per donor room.
    orphan_place = place_orphan_bundle(objimg_free, room_info)

    # Write room_table files (also written by --gen-room-table, but
    # regenerate here too so a full build always produces a fresh copy)
    write_room_table_inc(room_info)
    write_room_table_bin(room_info)

    # Bank 17: VM ROM module (may be 16KB with ROMH)
    if len(vm_data) > CHIP_SIZE:
        bank17_roml = pad(vm_data[:CHIP_SIZE], CHIP_SIZE)
        bank17_romh = pad(vm_data[CHIP_SIZE:], CHIP_SIZE)
        print(f"VM ROM module: {len(vm_data)} bytes (ROML: {CHIP_SIZE}, ROMH: {len(vm_data) - CHIP_SIZE})")
    else:
        bank17_roml = pad(vm_data, CHIP_SIZE)
        bank17_romh = pad(bytes(), CHIP_SIZE)

    # Bank 18: Bmptext ROM module (8 KB ROML) + persistent ext-state page
    # (first 512 B of ROMH — patched by build_persist_page after the read
    # above; the rest of ROMH stays $FF for the scavenge merge to fill).
    bank18_roml = pad(bmptext_data[:CHIP_SIZE], CHIP_SIZE)
    bank18_romh = pad(persist_page if persist_page is not None else bytes(),
                      CHIP_SIZE)

    # Name bank: Bank 25 (ROML + ROMH) = 16KB cap. romcall_asm.s reads MS64/CL64
    # tail pointers from Bank 25 $BFFE/$BFFC.
    if len(name_bank_data) > 2 * CHIP_SIZE:
        raise ValueError(
            f"Name bank is {len(name_bank_data)}B, exceeds 16KB cap (Bank 25 ROML+ROMH). "
            f"Either shrink it or restore the multi-bank layout (and reinstate the "
            f"@btbl/@coi_btbl entries in romcall_asm.s and FIXED_BANKS reservations)."
        )
    bank25_roml = pad(name_bank_data[:CHIP_SIZE], CHIP_SIZE)
    bank25_romh = pad(name_bank_data[CHIP_SIZE:2*CHIP_SIZE] if len(name_bank_data) > CHIP_SIZE else bytes(), CHIP_SIZE)

    # Banks GSCRIPT_FIRST_BANK+: Global script ROM banks (from game.json;
    # this used to be a shadowing local `= 34` — now the module global rules)
    # Each pair of 8KB images maps to ROML + ROMH of one EasyFlash bank
    gscript_chips = []  # list of (bank, addr, data) tuples
    if has_global_scripts:
        # Image slack -> pool.  The blob is zero-padded, so the pool never saw
        # the tail of an image the first-fit packer left short (MI1 cart 1:
        # 7 KB of bank 39 ROMH, which holds 1.2 KB of scripts).  The VM only
        # reads a script inside its index extent (the stream window may read
        # past a script's end into whatever follows, but never runs it), and
        # the index table is the first INDEX_SIZE bytes of image 0, so every
        # other byte is free: set it to $FF and offer it as a gap.  The
        # odd-count tail ROMH pad below stays the room packer's scavenge bank.
        with open(GSCRIPT_PACKED_INDEX) as f:
            _gs_index = json.load(f)
        _gs_used = [bytearray(CHIP_SIZE) for _ in range(num_gscript_images)]
        _gs_used[0][:GSCRIPT_INDEX_SIZE] = b'\x01' * GSCRIPT_INDEX_SIZE
        for _e in _gs_index.values():
            if _e['bank'] < GSCRIPT_FIRST_BANK:
                continue                     # bank 0 = not on this cart
            _lin = (_e['bank'] - GSCRIPT_FIRST_BANK) * 2 * CHIP_SIZE + _e['offset']
            for _p in range(_lin, _lin + _e['size']):
                _gs_used[_p // CHIP_SIZE][_p % CHIP_SIZE] = 1
        _gs_slack = 0
        for img_idx in range(num_gscript_images):
            ef_bank = GSCRIPT_FIRST_BANK + (img_idx // 2)
            if img_idx % 2 == 0:
                addr = 0x8000  # ROML
            else:
                addr = 0xA000  # ROMH
            chunk = bytearray(pad(global_scripts_data[img_idx * CHIP_SIZE:
                                                      (img_idx + 1) * CHIP_SIZE],
                                  CHIP_SIZE))
            used, i = _gs_used[img_idx], 0
            while i < CHIP_SIZE:
                if used[i]:
                    i += 1
                    continue
                j = i
                while j < CHIP_SIZE and not used[j]:
                    j += 1
                if any(chunk[i:j]):
                    raise ValueError(
                        f"gscript image {img_idx} [{i}:{j}] is outside every "
                        f"index extent but not zero padding — the index and "
                        f"the blob disagree")
                chunk[i:j] = b'\xFF' * (j - i)
                if j - i >= GSCRIPT_SLACK_MIN:
                    objimg_free.append((ef_bank, (img_idx % 2) * CHIP_SIZE + i, j - i))
                    _gs_slack += j - i
                i = j
            gscript_chips.append((ef_bank, addr, bytes(chunk)))
        print(f"Global-script slack: +{_gs_slack} B image tails offered to the pool")
        # Pad incomplete EF bank (if odd number of images, add empty ROMH)
        if num_gscript_images % 2 == 1:
            last_ef_bank = GSCRIPT_FIRST_BANK + (num_gscript_images // 2)
            gscript_chips.append((last_ef_bank, 0xA000, pad(bytes(), CHIP_SIZE)))

    # ===================================================================
    # Merge all banks into a unified dict: bank_num → (roml, romh)
    # ===================================================================
    all_banks = {}

    # System banks
    all_banks[0] = (bytes(bank0_roml), bytes(bank0_romh))
    all_banks[2] = (bank2_roml, bank2_romh)
    all_banks[3] = (bank3_roml, bank3_romh)
    all_banks[4] = (bank4_roml, bank4_romh)
    all_banks[5] = (bank5_roml, bank5_romh)
    all_banks[6] = (bank6_roml, bank6_romh)
    all_banks[7] = (bank7_roml, bank7_romh)
    all_banks[8] = (bank8_roml, col_index_romh)  # ROMH = column range index
    all_banks[17] = (bank17_roml, bank17_romh)
    all_banks[18] = (bank18_roml, bank18_romh)
    all_banks[25] = (bank25_roml, bank25_romh)

    # Limb compositor banks: whole images.  Their free middle (manifest 'free',
    # between the costume data and the end of the image) goes to the gap pool
    # below with the other system-bank tails; the bank itself stays reserved
    # from the room packers.
    for _lb in lc_banks:
        all_banks[_lb['bank']] = (_lb['image'][:CHIP_SIZE], _lb['image'][CHIP_SIZE:])
        print(f"Limb compositor: bank {_lb['bank']} costumes {_lb['costumes']}, "
              f"{sum(l for _, l in _lb['free'])} B free (offered to the pool)")

    # Room banks. For banks where room_chips only wrote data into the "empty
    # side" of a system bank (e.g. bundle in bank 18 ROMH while bmptext lives
    # in ROML), MERGE: system ROML/ROMH wins where it has data (non-FF), and
    # room_chips ROML/ROMH fills the empty side. For other banks, overwrite.
    _MERGE_BANKS = set(ROMH_SCAVENGEABLE_BANKS) | set(FULLY_SCAVENGEABLE_BANKS)
    if gscript_romh_bank is not None:
        _MERGE_BANKS.add(gscript_romh_bank)
    for bank_num, roml, romh in room_chips:
        if bank_num in _MERGE_BANKS and bank_num in all_banks:
            existing_roml, existing_romh = all_banks[bank_num]
            # GUARD: both sides claiming the same byte means a system chunk
            # (e.g. bank-2 ONCE overflow) grew into a scavenged bank that room
            # data already occupies — the old merge silently let room bytes
            # win, corrupting the code.
            for side, new, old in (('ROML', roml, existing_roml),
                                   ('ROMH', romh, existing_romh)):
                clash = next((i for i, (r, e) in enumerate(zip(new, old))
                              if r != 0xFF and e != 0xFF and r != e), None)
                if clash is not None:
                    raise ValueError(
                        f"scavenge merge conflict: bank {bank_num} {side} offset "
                        f"${clash:04X} holds both system and room data — did a "
                        f"code overflow chunk grow into a scavenged bank?")
            # For each side, prefer the non-FF bytes (room data vs system data).
            merged_roml = bytes(r if r != 0xFF else e for r, e in zip(roml, existing_roml))
            merged_romh = bytes(r if r != 0xFF else e for r, e in zip(romh, existing_romh))
            all_banks[bank_num] = (merged_roml, merged_romh)
        else:
            all_banks[bank_num] = (roml, romh)

    # Global script banks
    for ef_bank, addr, data in gscript_chips:
        if ef_bank not in all_banks:
            all_banks[ef_bank] = (pad(bytes(), CHIP_SIZE), pad(bytes(), CHIP_SIZE))
        roml, romh = all_banks[ef_bank]
        if addr == 0x8000:
            all_banks[ef_bank] = (data, romh)
        else:
            # MERGE into ROMH rather than overwrite: when the image count is odd,
            # the tail bank's last gscript chip is an EMPTY ($FF) ROMH pad, and
            # that bank's free ROMH may host a scavenged room (romh_masked view+
            # mask, orphan bundle). A blind overwrite would wipe it. A real
            # gscript ROMH image lands on empty room ROMH, so the merge is a
            # no-op there. (gscript bytes win where present; room data fills $FF.)
            clash = next((i for i, (g, e) in enumerate(zip(data, romh))
                          if g != 0xFF and e != 0xFF and g != e), None)
            if clash is not None:
                raise ValueError(
                    f"gscript ROMH merge conflict: bank {ef_bank} offset "
                    f"${clash:04X} holds both gscript and room data — the "
                    f"gscript bank reservation is short (CONTRIBUTING.md 'Critical "
                    f"Cart-Packer Invariant')")
            merged = bytes(g if g != 0xFF else e for g, e in zip(data, romh))
            all_banks[ef_bank] = (roml, merged)

    # Orphan object-script bundle: offset 0 of its bank's ROMH ($A000), which
    # place_orphan_bundle() already claimed out of the gap pool. Spliced with
    # the same read-modify-write every gap consumer below uses, so a later
    # pool/objimg/SID placement into the same bank's other half survives.
    for _ob_bank, _ob_data, _ob_off in ([orphan_place] if orphan_place else []) + _extra_orphans:
        _ob_roml, _ob_romh = _bank_halves(all_banks, _ob_bank)
        _ob_buf = bytearray(bytes(_ob_roml) + bytes(_ob_romh))
        _ob_buf[_ob_off:_ob_off + len(_ob_data)] = _ob_data
        all_banks[_ob_bank] = (bytes(_ob_buf[:CHIP_SIZE]),
                               bytes(_ob_buf[CHIP_SIZE:]))

    # ===================================================================
    # Object-image (drawObject) packing — runs LAST over banks the rest of
    # the build left free, so it cannot disturb column/mask/bundle/gscript
    # layout. See pack_objimg().
    # ===================================================================
    objimg_blobs = strip_objimg_bg(sort_objimg_cells(union_family_cells(
        read_objimg_blobs(ROOM_DEFS), ROOM_DEFS)))
    # v3 bg dictionary runs on what the strip leaves (the two are mutually
    # exclusive per object — a never-hidden object goes v2 and carries no bg at
    # all, which is cheaper than any index). The room tables are placed further
    # down, once the gap pool exists, and their pointers patched in then.
    objimg_v1_blobs = {sid: list(objs) for sid, objs in objimg_blobs.items()}
    objimg_blobs, objimg_bg_tables = dedup_objimg_bg(objimg_blobs)

    # System-bank halves the room packer never manages, whitelisted for the
    # gap pool. Floors come from THIS
    # build's own chunk/blob sizes, so code growth shrinks the gaps instead of
    # colliding; the $FF safety net below verifies every claimed byte anyway.
    #   Bank 3 ROML: NOT claimed — $8100+ is the SID music
    #   driver + audio stream space; the
    #   overflow valve below $8100 stays reserved for chunk5 as before.
    #   Bank 7 ROML: tail above game code chunk4.
    if len(chunk4) < CHIP_SIZE:
        objimg_free.append((7, len(chunk4), CHIP_SIZE - len(chunk4)))
    #   Bank 3 ROMH: tail above the sprite/loader blobs.
    #   (bank3_romh_data now ends with the HITAIL tail at HITAIL_TAIL_OFF, so
    #   this claims nothing while the costume region reaches the tail.)
    if len(bank3_romh_data) < CHIP_SIZE:
        objimg_free.append((3, CHIP_SIZE + len(bank3_romh_data),
                            CHIP_SIZE - len(bank3_romh_data)))
    #   Bank 4 ROML: above the actor ROM module.  romcode.cfg fills the
    #   module to $9FFF with $FF, so its size comes from the ld65 map.
    _actor_end = ld65_map_end('bmpactor_map.txt') if has_actor_rom else None
    if _actor_end is not None and _actor_end - 0x8000 < CHIP_SIZE:
        objimg_free.append((4, _actor_end - 0x8000,
                            CHIP_SIZE - (_actor_end - 0x8000)))
    #   Bank 25: name bank tail [payload end, $BFFA) — build_name_bank.py
    #   records the end at $3FFA and pads with $FF.  An older name bank
    #   (zero padding, no end field) fails the $FF check and offers nothing.
    if len(name_bank_data) == 2 * CHIP_SIZE:
        _nb_end = struct.unpack_from('<H', name_bank_data, 0x3FFA)[0]
        _nb_pad = name_bank_data[_nb_end:0x3FFA]
        if 0 < _nb_end < 0x3FFA and _nb_pad.count(0xFF) == len(_nb_pad):
            if _nb_end < CHIP_SIZE:
                objimg_free.append((25, _nb_end, CHIP_SIZE - _nb_end))
            _nb_h = max(_nb_end, CHIP_SIZE)
            objimg_free.append((25, _nb_h, 0x3FFA - _nb_h))
    #   Limb compositor banks: the free middle of each image (whose bytes
    #   are $FF, which the safety net checks), split at the ROML/ROMH line
    #   like every other gap.
    for _lb in lc_banks:
        for _o, _l in _lb['free']:
            if _o < CHIP_SIZE < _o + _l:
                objimg_free.append((_lb['bank'], _o, CHIP_SIZE - _o))
                objimg_free.append((_lb['bank'], CHIP_SIZE, _o + _l - CHIP_SIZE))
            elif _l > 0:
                objimg_free.append((_lb['bank'], _o, _l))
    # NOT claimed (documented headroom): bank 8 ROML/ROMH scraps (index bank —
    # OG/CP/AC/RC/RA growth), bank 0 ROMH below $1C00 (boot bank; claim last).

    # Build the usable free map from the packer's harvested accounting, minus
    # the objimg index region in bank 8 ROMH.
    objimg_gaps = _subtract_range(
        objimg_free, OBJIMG_INDEX_BANK,
        CHIP_SIZE + OBJIMG_INDEX_OFF, 2 * CHIP_SIZE)

    # --- SID music streams (gen_snd_tracks.py):
    # every chunk in snd/snd_parts.json is a Format-A stream piece at an
    # absolute cart location, chained by `$80 bank page` jump records
    # (snd_irq.s fetch).  Chunks in bank 3 ROML land behind the driver
    # (that half-bank is NOT pool-visible — it was withdrawn for audio);
    # all other chunks must sit inside free pool gaps and are claimed out
    # of the pool BEFORE the $FF safety net runs.
    # snd_parts.json is generated PER CART (gen_snd_tracks.py --cart, run by
    # the Makefile for this cart): only the tracks whose home room this cart
    # packs, placed in the manifest's regions, which SND_ROMH_CLAIMS keeps
    # free of rooms on every cart.  A cart with "audio": false (cart2min)
    # gets an empty table from the generator and skips placement here — it
    # boots silent; the driver still ships (fixed bank 3).
    snd_parts_json = os.path.join(SRC_DIR,
                                  'snd', 'snd_parts.json')
    if not _CART.get('audio', True):
        print("  SID streams: SKIPPED (cart 'audio': false — boots silent)")
    elif os.path.exists(snd_parts_json):
        with open(snd_parts_json) as f:
            _sparts = json.load(f)
        _sp_total = 0
        for _sp in _sparts:
            with open(os.path.join(SRC_DIR,
                                   'snd', _sp['file']), 'rb') as f:
                _sp_data = f.read()
            assert len(_sp_data) == _sp['size'], \
                f"snd part {_sp['file']} bin/json desync"
            _sp_bank = _sp['bank']
            _sp_off = _sp['addr'] - 0x8000      # offset into the 16K bank
            assert 0 <= _sp_off and _sp_off + _sp['size'] <= 2 * CHIP_SIZE, \
                f"snd part {_sp['file']} leaves the 16K bank"
            if _sp_bank == 3 and _sp_off < CHIP_SIZE:
                # driver bank ROML: not in the pool; just prove it clears
                # the driver module (sndrom.cfg caps it at $8900 = off $900)
                assert _sp_off >= 0x100 + len(snd_rom), \
                    f"snd part {_sp['file']} at ${_sp['addr']:04X} overlaps " \
                    f"the SID driver (ends ${0x8100 + len(snd_rom):04X})"
            else:
                _sp_gap_ok = any(gb == _sp_bank and gs <= _sp_off and
                                 _sp_off + _sp['size'] <= gs + gl
                                 for gb, gs, gl in objimg_gaps)
                assert _sp_gap_ok, \
                    f"snd part {_sp['file']} target bank {_sp_bank} " \
                    f"[{_sp_off}:{_sp_off + _sp['size']}] is not a free " \
                    "pool gap"
            roml, romh = _bank_halves(all_banks, _sp_bank)
            _sp_buf = bytearray(bytes(roml) + bytes(romh))
            if not (_sp_bank == 3 and _sp_off < CHIP_SIZE):
                # the gap check above trusts the packer's accounting; this
                # checks the bytes, so a stream can never land on room data
                _sp_old = _sp_buf[_sp_off:_sp_off + _sp['size']]
                assert _sp_old.count(0xFF) == len(_sp_old), \
                    f"snd part {_sp['file']} would overwrite " \
                    f"{len(_sp_old) - _sp_old.count(0xFF)} non-empty byte(s) " \
                    f"in bank {_sp_bank} at ${_sp['addr']:04X}"
            _sp_buf[_sp_off:_sp_off + _sp['size']] = _sp_data
            all_banks[_sp_bank] = (bytes(_sp_buf[:CHIP_SIZE]),
                                   bytes(_sp_buf[CHIP_SIZE:]))
            objimg_gaps = _subtract_range(objimg_gaps, _sp_bank, _sp_off,
                                          _sp_off + _sp['size'])
            _sp_total += _sp['size']
        print(f"SID streams: {len(_sparts)} chunk(s), {_sp_total} B placed "
              "(withdrawn from the pool)")
    # Freemap sidecar: record what the
    # pool can SEE, so tools/curation/measure_cart_free.py can diff it against the
    # $FF scan of the assembled cart and report free-but-invisible halves.
    _freemap = {
        'harvested': sorted(objimg_free),   # raw high-water harvest
        'pool_gaps': sorted(objimg_gaps),   # minus reserved index regions
    }

    # SAFETY NET: every harvested free byte MUST actually be $FF in the
    # assembled cart. If the packer's accounting ever disagreed with reality,
    # this fails the build BEFORE anything claims a gap — no silent corruption
    # (the footgun class CONTRIBUTING.md warns about). Runs on the FULL gap map,
    # before the NPC pool and objimg writes, so pool-claimed ranges are
    # verified too.
    for bank, start, length in objimg_gaps:
        roml, romh = _bank_halves(all_banks, bank)
        chunk = (bytes(roml) + bytes(romh))[start:start + length]
        if chunk.count(0xFF) != len(chunk):
            raise AssertionError(
                f"objimg free-map disagrees with cart: bank {bank} "
                f"[{start}:{start+length}] is not all $FF — packer accounting bug")

    # --- NPC costume pool: claim its space FIRST (before objimg), out of the
    #     same reclaimable gaps.  Each costume blob is packed whole into one bank
    #     so the runtime maps one bank and reads any frame directly from ROM. ---
    npc_pool, scale_tier_rows, tier_aliases = render_npc_costume_pool()
    cp_writes, cp_place, objimg_gaps, cp_skipped = pack_pool(
        [(co, blob) for co, (blob, _spr, _cx, _fmt) in npc_pool.items()], objimg_gaps)
    cp_spr = {co: spr for co, (_b, spr, _cx, _fmt) in npc_pool.items()}
    cp_fmt = {co: fmt for co, (_b, _spr, _cx, fmt) in npc_pool.items()}
    # A tier equal to full size: its own CP row, the full-size blob's address
    # (no CI row, so it plays stand/walk only, as every reduced tier does).
    for tid, co in tier_aliases.items():
        if co in cp_place:
            cp_place[tid] = cp_place[co]
            cp_spr[tid], cp_fmt[tid] = cp_spr[co], cp_fmt[co]
    # cx_off (combined-window) = placed offset + CX-within-blob offset; 0 = none.
    cp_cx = {co: (cp_place[co][1] + cx_rel)
             for co, (_b, _spr, cx_rel, _fmt) in npc_pool.items()
             if cx_rel and co in cp_place}
    if cp_skipped:
        print(f"  !! WARNING: {len(cp_skipped)} NPC costume(s) did not fit a gap "
              f"and were SKIPPED: {sorted(cp_skipped)}")
    for bank, offset, blob in cp_writes:
        roml, romh = _bank_halves(all_banks, bank)
        buf = bytearray(bytes(roml) + bytes(romh))
        buf[offset:offset + len(blob)] = blob
        all_banks[bank] = (bytes(buf[:CHIP_SIZE]), bytes(buf[CHIP_SIZE:]))
    fill_costume_sprsrc(all_banks, {co: cp_spr[co] for co in cp_place})
    cp_idx_bytes = build_cp_index(cp_place, cp_spr, cp_fmt)
    if CP_INDEX_OFF + len(cp_idx_bytes) > CHIP_SIZE:
        raise ValueError(f"CP index ({len(cp_idx_bytes)} B at ${CP_INDEX_OFF:04X}) "
                         f"overruns bank 8 ROMH")
    _cp_baked = sum(len(blob) for _b, _o, blob in cp_writes)
    print(f"NPC costume pool: {len(cp_place)} costumes baked "
          f"({_cp_baked} B, {len(cp_cx)} curated), CP index {len(cp_idx_bytes)} B "
          f"at bank 8 ROMH ${CP_INDEX_OFF:04X}")
    # ($FF safety net already ran above, over the full pre-pool gap map.)
    # --- v3 background tables: claim their space BEFORE the blobs, so a room's
    #     dictionary can never be crowded out by the blobs that depend on it.
    #     A room whose table finds no gap reverts to its v1 blobs wholesale
    #     (graceful degradation — bigger, but correct). ---
    if objimg_bg_tables:
        bgt_writes, bgt_place, objimg_gaps, bgt_skipped = pack_pool(
            list(objimg_bg_tables.items()), objimg_gaps)
        for sid in bgt_skipped:
            objimg_blobs[sid] = objimg_v1_blobs[sid]
        if bgt_skipped:
            print(f"  !! WARNING: {len(bgt_skipped)} objimg bg table(s) did not "
                  f"fit a gap; rooms {sorted(bgt_skipped)} reverted to v1")
        patch_objimg_v3_pointers(objimg_blobs, bgt_place)
        for bank, offset, blob in bgt_writes:
            roml, romh = _bank_halves(all_banks, bank)
            buf = bytearray(bytes(roml) + bytes(romh))
            buf[offset:offset + len(blob)] = blob
            all_banks[bank] = (bytes(buf[:CHIP_SIZE]), bytes(buf[CHIP_SIZE:]))
        print(f"objimg bg tables: {len(bgt_place)} placed "
              f"({sum(len(objimg_bg_tables[s]) for s in bgt_place)} B)")
    if OBJIMG_SOLID:
        objimg_blobs = solidify_objimg_cells(
            objimg_blobs, {sid: t for sid, t in objimg_bg_tables.items()
                           if sid not in (bgt_skipped if objimg_bg_tables else ())})
    _gtot = sum(g[2] for g in objimg_gaps)
    _nobj = sum(len(objs) for objs in objimg_blobs.values())
    _need = sum(len(b) for objs in objimg_blobs.values() for _, b in objs)
    print(f"Object images: need {_need} B for {_nobj} objects in "
          f"{len(objimg_blobs)} rooms; {_gtot} B safe free space (verified $FF), "
          f"largest gap {max((g[2] for g in objimg_gaps), default=0)} B")
    objimg_writes, objimg_index, objimg_skipped, objimg_shared = pack_objimg(
        objimg_blobs, objimg_gaps)
    if objimg_shared:
        _sh_b = sum(len(b) for sid, objs in objimg_blobs.items() for oid, b in objs
                    if (sid, oid) in objimg_shared)
        _sh_rooms = {}
        for _sid, _oid in objimg_shared:
            _sh_rooms[_sid] = _sh_rooms.get(_sid, 0) + 1
        print(f"objimg blob dedup: {len(objimg_shared)} object(s) share a "
              f"byte-identical blob ({_sh_b} B not stored twice); per room "
              + ", ".join(f"{r}:{n}" for r, n in sorted(_sh_rooms.items())))
    # Per host room, what its object images took from the pool (blobs + its
    # v3 table + 5 B of OG entry per object) and the sidecar files they came
    # from — the freemap's record of what this measurement already holds.
    _oi_alias_host = dict(OBJIMG_ALIAS_PARENT)
    _oi_tables = {sid: t for sid, t in objimg_bg_tables.items()
                  if sid not in (bgt_skipped if objimg_bg_tables else ())}
    _oi_rooms = {}
    for sid, objs in objimg_blobs.items():
        host = _oi_alias_host.get(sid, sid)
        _oi_rooms[host] = _oi_rooms.get(host, 0) + sum(
            len(b) for _o, b in objs if (sid, _o) not in objimg_shared) \
            + len(_oi_tables.get(sid, b'')) + 5 * len(objs)
    objimg_index = merge_objimg_alias_rows(objimg_index)
    if objimg_skipped:
        sk = ", ".join(f"room {sid} obj {oid} ({sz}B)"
                       for sid, oid, sz in objimg_skipped)
        print(f"  !! WARNING: {len(objimg_skipped)} object image(s) SKIPPED "
              f"(no single gap fit): {sk}")
    # Freemap sidecar: leftover = pool gaps minus every objimg placement
    # (pack_pool already removed CP-claimed ranges from objimg_gaps).
    _leftover = list(objimg_gaps)
    for bank, offset, blob in objimg_writes:
        _leftover = _subtract_range(_leftover, bank, offset, offset + len(blob))
    # --- Label font (plan_loom_ega_v3.md M5.4/M5.5) -------------------------
    # game.json "label_font": {"charset": N}: OP_PRINT_GLYPH renders labels
    # from the game's own charset CH_NNN (v3 layout after its 6-byte block
    # header: 4 bytes, num_chars, height, width[num], 8 bytes per glyph).
    # Packed whole into one gap, BEFORE the verb images: best-fit hands the
    # one ~1.2 KB blob a real gap instead of the scraps the many small verb
    # images leave (Loom cart 2).  {bank, addr u16} goes right
    # after the verb-image pointer (game/ui_verbimg.s reads both).
    _lf = GP.manifest().get('label_font')
    if _lf:
        _ch_path = (GP.manifest_path.parent / 'unpacked' / 'charsets'
                    / f"CH_{int(_lf['charset']):03d}.dmp")
        _font = _ch_path.read_bytes()[6:]
        _fn = _font[4]
        if _font[5] != 8 or len(_font) < 6 + _fn + 8 * _fn:
            raise ValueError(f"{_ch_path}: not an 8-px v3 charset "
                             f"({_fn} chars, height {_font[5]}, {len(_font)} B)")
        _font = _font[:6 + _fn + 8 * _fn]
        _font = _label_font_glyphs(_font, _fn)
        _fw, _fp, _leftover, _fsk = pack_pool([('FONT', _font)], _leftover)
        if _fsk:
            raise ValueError("label font: no gap for the charset")
        for _b, _o, _blob in _fw:
            _roml, _romh = _bank_halves(all_banks, _b)
            _buf = bytearray(bytes(_roml) + bytes(_romh))
            if _buf[_o:_o + len(_blob)].count(0xFF) != len(_blob):
                raise ValueError(f"label font write bank {_b} ${_o:04X} is not free $FF")
            _buf[_o:_o + len(_blob)] = _blob
            all_banks[_b] = (bytes(_buf[:CHIP_SIZE]), bytes(_buf[CHIP_SIZE:]))
        _flb, _flo = _fp['FONT']
        _roml, _romh = _bank_halves(all_banks, OBJIMG_INDEX_BANK)
        _romh = bytearray(_romh)
        if _romh[VI_PTR_OFF + 3:VI_PTR_OFF + 6] != b'\xff\xff\xff':
            raise ValueError(f"bank {OBJIMG_INDEX_BANK} ROMH ${VI_PTR_OFF + 3:04X} "
                             "(label-font pointer) is not free")
        _romh[VI_PTR_OFF + 3:VI_PTR_OFF + 6] = struct.pack('<BH', _flb, 0x8000 + _flo)
        all_banks[OBJIMG_INDEX_BANK] = (bytes(_roml), bytes(_romh))
        _s0, _s1 = all_banks[_flb]
        if (bytes(_s0) + bytes(_s1))[_flo:_flo + len(_font)] != _font:
            raise AssertionError("label font reads back wrong")
        print(f"Label font: CH_{int(_lf['charset']):03d}, {_fn} glyphs, "
              f"{len(_font)} B at bank {_flb} ${0x8000 + _flo:04X}; pointer at "
              f"bank {OBJIMG_INDEX_BANK} ROMH ${VI_PTR_OFF + 3:04X}")
    # --- Verb-image catalog (plan_loom_ega_v3.md M5.1-5.3) -----------------
    # tools/build/build_verb_images.py converted every object a script can bind as
    # an IMAGE VERB (VerbOps SO_VERB_IMAGE) into raw UI-strip cells.  Only the
    # images of rooms on THIS cart can ever bind (ScummVM setVerbObject binds
    # only an object of the current room), so the rest are dropped.  Each
    # image is packed WHOLE into one gap (the runtime reads it with a single
    # bank switch); the runtime index - count u8, then per image
    # { obj u16, room u8, w u8, h u8, bank u8, off u16 } - is packed the same
    # way, and its location goes into a 3-byte pointer at bank 8 ROMH
    # VI_PTR_OFF ({bank, addr u16}; still $FF = no catalog).  A game without the
    # file (MI1) gets no writes at all.
    _vi_path = GP.manifest_path.parent / 'verb_images' / 'verb_images.bin'
    if _vi_path.exists():
        _vi = _vi_path.read_bytes()
        if _vi[:3] != b'VI\x01':
            raise ValueError(f"{_vi_path}: not a v1 verb-image catalog")
        (_vin,) = struct.unpack_from('<H', _vi, 3)
        _p, _hdr = 5, []
        for _ in range(_vin):
            _hdr.append(struct.unpack_from('<HBBBH', _vi, _p))
            _p += 7
        # verb_slots.image_rooms: image libraries no script ever enters (MI2's
        # room 94 icons) ship on every cart that has a catalog.
        # A room entry marked `view_only` is only ever SHOWN on this cart
        # (a cutscene loadRoom: tools/convert/room_graph.py's 'V' nodes); the ego is
        # never in it, so none of its objects can be clicked and the OC
        # handlers that bind its icons never run here.
        _cart_rooms = ({r['scumm_id'] for r in ROOM_DEFS if not r.get('view_only')}
                       | set(GP.manifest()['verb_slots'].get('image_rooms', [])))
        # `verb_image_drop` (room entry): icons of objects this cart's
        # scripts keep untouchable whenever the ego is there (Loom cart 2:
        # room 9's endgame entry hides the egg and the distaff).
        _vi_drop = {o for r in ROOM_DEFS for o in r.get('verb_image_drop', ())}
        _vi_items = []
        for _obj, _room, _w, _h, _ln in _hdr:
            if _room in _cart_rooms and _obj not in _vi_drop:
                _vi_items.append(((_obj, _room, _w, _h), _vi[_p:_p + _ln]))
            _p += _ln
        if len(_vi_items) > 255:
            raise ValueError(f"verb-image catalog: {len(_vi_items)} images on "
                             "this cart, the index holds 255")
        _vi_writes, _vi_place, _leftover, _vi_skip = pack_pool(_vi_items, _leftover)
        if _vi_skip:
            raise ValueError(f"verb-image catalog: no gap for {_vi_skip}")
        # Index order = sorted by (room, obj): the runtime scans it linearly.
        _vi_keys = sorted(_vi_place, key=lambda k: (k[1], k[0]))
        _vi_idx = bytearray([len(_vi_keys)])
        for _k in _vi_keys:
            _b, _o = _vi_place[_k]
            _vi_idx += struct.pack('<HBBBBH', _k[0], _k[1], _k[2], _k[3], _b,
                                   0x8000 + _o)
        _iw, _ip, _leftover, _isk = pack_pool([('VIX', bytes(_vi_idx))], _leftover)
        if _isk:
            raise ValueError("verb-image catalog: no gap for the index")
        for _b, _o, _blob in _vi_writes + _iw:
            _roml, _romh = _bank_halves(all_banks, _b)
            _buf = bytearray(bytes(_roml) + bytes(_romh))
            if _buf[_o:_o + len(_blob)].count(0xFF) != len(_blob):
                raise ValueError(f"verb-image write bank {_b} ${_o:04X} is not "
                                 "free $FF")
            _buf[_o:_o + len(_blob)] = _blob
            all_banks[_b] = (bytes(_buf[:CHIP_SIZE]), bytes(_buf[CHIP_SIZE:]))
        _ib, _io = _ip['VIX']
        _roml, _romh = _bank_halves(all_banks, OBJIMG_INDEX_BANK)
        _romh = bytearray(_romh)
        if _romh[VI_PTR_OFF:VI_PTR_OFF + 3] != b'\xff\xff\xff':
            raise ValueError(f"bank {OBJIMG_INDEX_BANK} ROMH ${VI_PTR_OFF:04X} "
                             "(verb-image pointer) is not free")
        _romh[VI_PTR_OFF:VI_PTR_OFF + 3] = struct.pack('<BH', _ib, 0x8000 + _io)
        all_banks[OBJIMG_INDEX_BANK] = (bytes(_roml), bytes(_romh))
        # Self-check: re-read every image through the shipped index.
        _r0, _r1 = all_banks[_ib]
        _ix = bytes(_r0) + bytes(_r1)
        for _n in range(_ix[_io]):
            _obj, _room, _w, _h, _b, _off = struct.unpack_from(
                '<HBBBBH', _ix, _io + 1 + 8 * _n)
            _s0, _s1 = all_banks[_b]
            _img = (bytes(_s0) + bytes(_s1))[_off - 0x8000:_off - 0x8000 + _w * _h * 10]
            if _img != dict(_vi_items)[(_obj, _room, _w, _h)]:
                raise AssertionError(f"verb image obj {_obj} reads back wrong")
        print(f"Verb images: {len(_vi_keys)} of {_vin} on this cart "
              f"({sum(len(b) for _, b in _vi_items)} B), index "
              f"{len(_vi_idx)} B at bank {_ib} ${0x8000 + _io:04X}; pointer at "
              f"bank {OBJIMG_INDEX_BANK} ROMH ${VI_PTR_OFF:04X}")
    _freemap['leftover'] = sorted(_leftover)
    # What this measurement already contains, so the curation GUI's meter can
    # charge only what changed since (tools/curation/curate.py totals): every room
    # .objimg sidecar's size (planted bakes land there) and the curated
    # sprite frames each pooled costume shipped.
    _freemap['shipped'] = {
        'objimg_rooms': {str(_rd['scumm_id']): {
                             'packed': _oi_rooms.get(_rd['scumm_id'], 0),
                             'sidecars': objimg_sidecar_signature(_rd)}
                         for _rd in ROOM_DEFS},
        'sprite_keep': {str(co): k for co, k in sorted(SHIPPED_SPRITE_KEEP.items())},
    }
    # Apply the writes into the assembled banks (per bank, splice the 16 KB).
    _by_bank = {}
    for bank, offset, blob in objimg_writes:
        _by_bank.setdefault(bank, []).append((offset, blob))
    for bank, wlist in _by_bank.items():
        roml, romh = _bank_halves(all_banks, bank)
        buf = bytearray(bytes(roml) + bytes(romh))
        for offset, blob in wlist:
            buf[offset:offset + len(blob)] = blob
        all_banks[bank] = (bytes(buf[:CHIP_SIZE]), bytes(buf[CHIP_SIZE:]))

    # --- ASSEMBLED-CART GATE ----------------------------------------------
    # Read EVERY blob back out of the assembled banks and decode it exactly as
    # gfx/objimg_draw.s will — expand the solid section, follow a v3 blob's
    # {table_bank, table_off} to its placed table — and compare with the blob
    # the bg strip left (objimg_v1_blobs).  The encoders' own asserts only prove
    # them self-consistent; this proves the bytes that ship, so a placement,
    # pointer-patch or format bug fails the build instead of corrupting a room
    # the first time an object is drawn or hidden.
    _gn = _v3n = _sn = 0
    for _sid, _objs in objimg_index:
        # an alias row (merge_objimg_alias_rows) shares its host's blobs and
        # overrides only its room-colour variants
        _pre = {o: b for o, b in
                objimg_v1_blobs.get(OBJIMG_ALIAS_PARENT.get(_sid), [])}
        _pre.update({o: b for o, b in objimg_v1_blobs.get(_sid, [])})
        for _oid, _bank, _off in _objs:
            _roml, _romh = _bank_halves(all_banks, _bank)
            _img = bytes(_roml) + bytes(_romh)
            _blob = _img[_off:]
            _blob = _blob[:objimg_blob_len(_blob)]
            (_cc,) = struct.unpack_from('<H', _blob, 4)
            _table = None
            if _cc & OBJIMG_V3_FLAG:
                _tb = _blob[6]
                (_to,) = struct.unpack_from('<H', _blob, 7)
                _troml, _tromh = all_banks[_tb]
                # the table is only as long as the highest index used; slice to
                # the end of the bank and let the decoder index into it
                _table = (bytes(_troml) + bytes(_tromh))[_to:]
                _v3n += 1
            if _cc & OBJIMG_SOLID_FLAG:
                _sn += 1
            if objimg_unpack(_blob, _table) != _pre.get(_oid):
                raise AssertionError(
                    f"objimg assembled-cart gate FAILED: room {_sid} obj {_oid} "
                    f"(blob bank {_bank} off ${_off:04X}, flags ${_cc & 0xF000:04X})")
            _gn += 1
    print(f"objimg assembled-cart gate: {_gn} blobs ({_v3n} v3, {_sn} with solid "
          f"cells) decoded from the cart, all byte-identical to pre-pack")

    # Splice the room->[(obj_id,bank,offset)] index into bank 8 ROMH at a fixed
    # offset, clear of the column range index at $A000. Per-object default-ON
    # bit is sourced from DOBJ <state> (data-driven; engine stays game-agnostic).
    _og_idm = objimg_runtime_id_map()
    objimg_default_on = {_og_idm.get(o, o) for o in load_objimg_default_on()}
    # Planted-bitmap animations: the RA table + the set of synthetic obj ids that
    # must be default-OFF (driver-controlled frames past the first, and the static
    # obj each animation replaces). Frame 0 stays ON so the cart shows a resting
    # dog even with no runtime driver yet.
    # RA / SQ placement: game_paths.planted_tables_layout (a cart whose OG
    # index left bank 8 puts them in its old home, RA $B000 + SQ $B800).
    ra_off, _sq_fixed, sq_end = planted_tables_layout(_CART)
    sq_off = _sq_fixed if _sq_fixed is not None \
        else CP_INDEX_OFF + len(cp_idx_bytes)   # SQ follows the CP index
    ra_bytes, anim_off, sq_bytes = build_render_anim_table(sq_off=sq_off)
    if _sq_fixed is not None and ra_off + len(ra_bytes) < sq_off:
        # The engine reaches SQ only through each RA row's sq_addr, so SQ can
        # start right where RA ends instead of at the fixed $B800: the RA
        # home's unused tail (128 rows reserved) becomes SQ room.  RA's length
        # does not depend on sq_off; rebuild with the packed base.
        sq_off = ra_off + len(ra_bytes)
        ra_bytes, anim_off, sq_bytes = build_render_anim_table(sq_off=sq_off)
    # Orphan synthetic records (no RA row, static pose or presence map refers to
    # them) still cost cart bytes and OG index entries; nothing draws them.
    # Warn rather than fail — the cart is still correct, just fatter.
    # tools/graphics/synthetic_objs.py --purge drops them.
    import synthetic_objs
    for _p, (_room, _recs) in synthetic_objs.all_orphans(GP).items():
        print(f"WARNING: room {_room}: {len(_recs)} orphan synthetic objimg "
              f"record(s) {sorted(r['obj_id'] for r in _recs)[:8]}"
              f"{'…' if len(_recs) > 8 else ''} — run "
              f"tools/graphics/synthetic_objs.py --purge")
    # Presence-gated synthetics (engine-revealed via putActorInRoom) must not
    # collide with RA driver-owned frames — one owner per object.
    presence_gated = load_presence_gated_objs()
    ra_overlap = presence_gated & anim_off
    if ra_overlap:
        raise ValueError(
            f"presence-gated obj(s) {sorted(ra_overlap)} are also RA "
            f"animation-driven (anim_off) — pick ONE owner per object")
    if presence_gated:
        print(f"Presence-gated synthetics (state-driven, not default-ON): "
              f"{sorted(presence_gated)}")
    idx_bytes = build_objimg_index(objimg_index, objimg_default_on, anim_off,
                                   presence_gated)
    b8_roml, b8_romh = all_banks[OBJIMG_INDEX_BANK]
    b8_romh = bytearray(b8_romh)
    if og_reloc:
        # Relocated (game.json cart "og_index"): its own reserved region.  The
        # old bank-8 home ($B000-$BCFF) stays empty and held back from the
        # pool (index-bank growth for the RC/RA/SQ/AC tables).
        _ogb, _ogo, _ogs = og_reloc
        if len(idx_bytes) > _ogs:
            raise ValueError(f"OG index ({len(idx_bytes)} B) overflows its "
                             f"og_index region ({_ogs} B, bank {_ogb}) — "
                             f"grow og_index.size in game.json")
        _r, _h = _bank_halves(all_banks, _ogb)
        _buf = bytearray(bytes(_r) + bytes(_h))
        if _buf[_ogo:_ogo + _ogs].count(0xFF) != _ogs:
            raise ValueError(f"og_index region bank {_ogb} [{_ogo}:{_ogo + _ogs}] "
                             f"is not free $FF — something else wrote it")
        _buf[_ogo:_ogo + len(idx_bytes)] = idx_bytes
        all_banks[_ogb] = (bytes(_buf[:CHIP_SIZE]), bytes(_buf[CHIP_SIZE:]))
        _og_where = f"bank {_ogb} ${0x8000 + _ogo:04X} ({len(idx_bytes)}/{_ogs} B)"
    else:
        if OBJIMG_INDEX_OFF + len(idx_bytes) > CHIP_SIZE:
            raise ValueError(f"objimg index ({len(idx_bytes)} B) overruns bank 8 ROMH "
                             f"at offset ${OBJIMG_INDEX_OFF:04X}")
        b8_romh[OBJIMG_INDEX_OFF:OBJIMG_INDEX_OFF + len(idx_bytes)] = idx_bytes
        if OBJIMG_INDEX_OFF + len(idx_bytes) > AC_INDEX_OFF:
            raise ValueError(f"OG index ({len(idx_bytes)} B at ${OBJIMG_INDEX_OFF:04X}) "
                             f"collides with the AC table at ${AC_INDEX_OFF:04X}")
        _og_where = (f"bank {OBJIMG_INDEX_BANK} ROMH ${OBJIMG_INDEX_OFF:04X} "
                     f"({len(idx_bytes)}/{AC_INDEX_OFF - OBJIMG_INDEX_OFF} B)")
    _og_check_engine_constants(og_reloc)
    # CP (costume pool) index — same bank 8 ROMH, between the column index
    # (from $0000) and the SQ table.
    _col_end = next((i for i in range(CP_INDEX_OFF - 1, -1, -1)
                     if b8_romh[i] != 0xFF), -1) + 1
    if _col_end > CP_INDEX_OFF:
        raise ValueError(f"column index reaches ${_col_end:04X}, past the CP index")
    b8_romh[CP_INDEX_OFF:CP_INDEX_OFF + len(cp_idx_bytes)] = cp_idx_bytes
    # AC (room,actor)->costume table — same bank 8 ROMH, past OG.
    ac_bytes = build_ac_table(set(cp_place.keys()))
    if AC_INDEX_OFF + len(ac_bytes) > VI_PTR_OFF:
        raise ValueError(f"AC table ({len(ac_bytes)} B, "
                         f"{(len(ac_bytes) - 3) // 3} rows) collides with the "
                         f"verb-image pointer at ${VI_PTR_OFF:04X}")
    b8_romh[AC_INDEX_OFF:AC_INDEX_OFF + len(ac_bytes)] = ac_bytes
    # CI (curated-frame) index — past AC in bank 8 ROMH. Empty (b'') when no
    # costume is curated, so nothing is written and the cart stays byte-identical
    # to a pre-Phase-4 build (Slice B regression gate).
    ci_bytes = build_ci_index(cp_cx)
    if ci_bytes:
        assert CI_INDEX_OFF >= VI_PTR_OFF + 6     # past the VI + charset pointers
        if CI_INDEX_OFF + len(ci_bytes) > CHIP_SIZE:
            raise ValueError(f"CI index ({len(ci_bytes)} B at ${CI_INDEX_OFF:04X}) "
                             f"runs past the end of bank {OBJIMG_INDEX_BANK} ROMH")
        b8_romh[CI_INDEX_OFF:CI_INDEX_OFF + len(ci_bytes)] = ci_bytes
        print(f"NPC curated-frame CI index: {(len(ci_bytes)-3)//3} costume(s) "
              f"at bank 8 ROMH ${CI_INDEX_OFF:04X}")
    print(f"NPC costume AC table: {(len(ac_bytes)-3)//3} (room,actor) entries "
          f"at bank 8 ROMH ${AC_INDEX_OFF:04X}")
    # RS (per-room actor scale) + TT (costume -> tier pool ids) — bank 8 ROMH in
    # the RA -> OG gap.  Both are omitted entirely when the game has no scaled
    # walkbox / no tiered costume, leaving the cart byte-identical.
    rs_bytes = build_rs_table(r['scumm_id'] for r in ROOM_DEFS)
    if rs_bytes:
        if ra_off == RA_INDEX_OFF and RA_INDEX_OFF + len(ra_bytes) > RS_INDEX_OFF:
            raise ValueError(f"RA table collides with RS table at ${RS_INDEX_OFF:04X}")
        if RS_INDEX_OFF + len(rs_bytes) > TT_INDEX_OFF:
            raise ValueError(f"RS table ({len(rs_bytes)} B) collides with TT at "
                             f"${TT_INDEX_OFF:04X}")
        b8_romh[RS_INDEX_OFF:RS_INDEX_OFF + len(rs_bytes)] = rs_bytes
        print(f"Room actor-scale RS table: {rs_bytes[3]} scaled room(s), "
              f"{len(rs_bytes)} B at bank 8 ROMH ${RS_INDEX_OFF:04X}")
    tt_bytes = build_tt_table(scale_tier_rows)
    if tt_bytes:
        if TT_INDEX_OFF + len(tt_bytes) > OBJIMG_INDEX_OFF:
            raise ValueError(f"TT table ({len(tt_bytes)} B) collides with OG at "
                             f"${OBJIMG_INDEX_OFF:04X}")
        b8_romh[TT_INDEX_OFF:TT_INDEX_OFF + len(tt_bytes)] = tt_bytes
    if TT_INDEX_OFF + len(tt_bytes) > LC_DIR_OFF:
        raise ValueError(f"TT table collides with the LC directory at ${LC_DIR_OFF:04X}")
    if lc_banks:                    # absent ($FF) = no composited costume
        lc_dir = build_lc_dir(lc_banks)
        if LC_DIR_OFF + len(lc_dir) > OBJIMG_INDEX_OFF:
            raise ValueError("LC directory collides with the objimg index")
        if any(x != 0xFF for x in b8_romh[LC_DIR_OFF:LC_DIR_OFF + len(lc_dir)]):
            raise ValueError(f"bank 8 ROMH ${LC_DIR_OFF:04X} is not free for the LC directory")
        b8_romh[LC_DIR_OFF:LC_DIR_OFF + len(lc_dir)] = lc_dir
        print(f"Limb compositor LC directory: {lc_dir[2]} costume(s) at bank 8 "
              f"ROMH ${LC_DIR_OFF:04X}")
        print(f"Costume scale-tier TT table: {tt_bytes[3]} costume(s), "
              f"{len(tt_bytes)} B at bank 8 ROMH ${TT_INDEX_OFF:04X}")

    # RC (costume,chore)->render-class table — bank 8 ROMH at $A800, between the
    # column index (<512 B at $A000) and OG ($B000); shares no space with OG/CP/AC.
    rc_bytes = build_render_class_table(left_out=_POOL_LEFT_OUT)
    if RC_INDEX_OFF + len(rc_bytes) > OBJIMG_INDEX_OFF:
        raise ValueError(f"RC table ({len(rc_bytes)} B at ${RC_INDEX_OFF:04X}) "
                         f"collides with OG index at ${OBJIMG_INDEX_OFF:04X}")
    # The target region must be untouched $FF padding (the column index lives at
    # $A000 and is tiny; everything between it and OG is free) — same safety-net
    # discipline as the objimg packer: fail the build before clobbering anything.
    rc_region = bytes(b8_romh[RC_INDEX_OFF:RC_INDEX_OFF + len(rc_bytes)])
    if rc_region.count(0xFF) != len(rc_region):
        raise ValueError(f"RC table region ${RC_INDEX_OFF:04X} is not free $FF — "
                         f"column index grew past it? ({len(rc_region)} B)")
    b8_romh[RC_INDEX_OFF:RC_INDEX_OFF + len(rc_bytes)] = rc_bytes
    print(f"Render-class table: {rc_bytes[2] if len(rc_bytes) > 2 else 0} costumes "
          f"({len(rc_bytes)} B) at bank 8 ROMH ${RC_INDEX_OFF:04X}")
    # RA (planted-bitmap animation) table — bank 8 ROMH at $AA00 between RC
    # and RS, or at $B000 below SQ on a cart whose OG index left bank 8.
    ra_top = (0x1800 if ra_off != RA_INDEX_OFF else RS_INDEX_OFF)
    if ra_off + len(ra_bytes) > ra_top:
        raise ValueError(f"RA table ({len(ra_bytes)} B at ${ra_off:04X}) runs past "
                         f"${ra_top:04X}")
    # RC may grow into $AA00 when RA moved to $B000 (og_index carts,
    # planted_tables_layout): RA's old home is free up to RS.  The $FF check
    # above still refuses anything already written there.
    rc_top = RA_INDEX_OFF if ra_off == RA_INDEX_OFF else RS_INDEX_OFF
    if RC_INDEX_OFF + len(rc_bytes) > rc_top:
        raise ValueError(f"RC table ({len(rc_bytes)} B) runs past ${rc_top:04X} "
                         f"({'RA table' if rc_top == RA_INDEX_OFF else 'RS table'})")
    ra_region = bytes(b8_romh[ra_off:ra_off + len(ra_bytes)])
    if ra_region.count(0xFF) != len(ra_region):
        raise ValueError(f"RA table region ${ra_off:04X} is not free $FF")
    b8_romh[ra_off:ra_off + len(ra_bytes)] = ra_bytes
    _lim = game_limits_inc()
    if _lim.get('GAME_RA_ADDR', 0xA000 + RA_INDEX_OFF) != 0xA000 + ra_off:
        raise ValueError(f"RA table written at ${0xA000 + ra_off:04X} but "
                         f"game_limits.inc says ${_lim.get('GAME_RA_ADDR'):04X} — "
                         f"stale engine constants (rebuild with the right CART=)")
    print(f"Render-anim table: {ra_bytes[2] if len(ra_bytes) > 2 else 0} animations "
          f"({len(ra_bytes)} B) at bank 8 ROMH ${ra_off:04X}; "
          f"{len(anim_off)} obj(s) forced default-OFF")
    # SQ (planted frame sequences) table — bank 8 ROMH right after the CP
    # index (sq_off, above), below RC ($A800).  The region must still be $FF
    # padding on EVERY cart.
    if sq_off + len(sq_bytes) > sq_end:
        raise ValueError(f"SQ table ({len(sq_bytes)} B at ${sq_off:04X}) runs past "
                         f"${sq_end:04X} (RC, or AC on a cart whose OG index moved)")
    sq_region = bytes(b8_romh[sq_off:sq_off + len(sq_bytes)])
    if sq_region.count(0xFF) != len(sq_region):
        raise ValueError(f"SQ table region ${sq_off:04X} is not free $FF")
    _ci_end = next((i for i in range(CP_INDEX_OFF - 1, -1, -1)
                    if b8_romh[i] != 0xFF), -1) + 1
    b8_romh[sq_off:sq_off + len(sq_bytes)] = sq_bytes
    print(f"Planted sequence SQ table: {sq_bytes[2]} sequence(s) "
          f"({len(sq_bytes)} B) at bank 8 ROMH ${sq_off:04X}; "
          f"column index ends at ${_ci_end:04X}")
    all_banks[OBJIMG_INDEX_BANK] = (b8_roml, bytes(b8_romh))

    # Self-check: every indexed object must read back byte-exact from ROM at
    # its (bank, offset). Length comes from the source blob (the index stores
    # no size — the on-cart blob is self-describing via changed_count).
    _src = {(sid, oid): blob
            for sid, objs in objimg_blobs.items() for oid, blob in objs}
    # an alias row's shared entries are its host room's blobs
    for _alias, _parent in OBJIMG_ALIAS_PARENT.items():
        for (_sid, _oid), _blob in list(_src.items()):
            if _sid == _parent:
                _src.setdefault((_alias, _oid), _blob)
    for scumm_id, objs in objimg_index:
        for obj_id, bank, offset in objs:
            src = _src[(scumm_id, obj_id)]
            roml, romh = _bank_halves(all_banks, bank)
            got = (bytes(roml) + bytes(romh))[offset:offset + len(src)]
            if got != src:
                raise AssertionError(f"objimg self-check failed for room "
                                     f"{scumm_id} obj {obj_id} (bank {bank} "
                                     f"off ${offset:04X})")
    if objimg_index:
        obanks = sorted({b for _, objs in objimg_index for _, b, _ in objs})
        # unique placements: an alias row repeats its host's (bank, offset)s
        _uniq = {(b, o): len(_src[(sid, oid)])
                 for sid, objs in objimg_index for oid, b, o in objs}
        on = len(_uniq)
        otot = sum(_uniq.values())
        print(f"Object images: {on} objects in {len(objimg_index)} rooms, "
              f"{otot} B across {len(obanks)} banks; OG index at {_og_where}")

    # Freemap sidecar for tools/curation/measure_cart_free.py (handoff §5.1): what the
    # pool harvested, what it could use, and what remains after packing.
    freemap_path = output_crt.rsplit('.', 1)[0] + '.freemap.json'
    with open(freemap_path, 'w') as f:
        json.dump(_freemap, f, indent=1)
    print(f"Freemap sidecar: {freemap_path} "
          f"(leftover {sum(g[2] for g in _freemap['leftover'])} B in "
          f"{len(_freemap['leftover'])} gaps)")

    # Self-check: every >8 KB mask reads back whole across ROML -> ROMH.
    for bank, offset, mask in OVERSIZED_MASK_PLACEMENTS:
        roml, romh = _bank_halves(all_banks, bank)
        if (bytes(roml) + bytes(romh))[offset:offset + len(mask)] != mask:
            raise AssertionError(f"oversized mask in bank {bank} @ ${offset:04X} "
                                 f"({len(mask)} B) does not read back — its ROMH "
                                 f"tail was overwritten")
    if OVERSIZED_MASK_PLACEMENTS:
        print(f"Oversized-mask read-back self-check: OK "
              f"({len(OVERSIZED_MASK_PLACEMENTS)} mask(s) spanning ROML+ROMH)")

    # Gate (plan_mask_rolling_buffer M1): every column-format wide mask reads
    # back from the assembled cart and decodes, for every window offset the
    # camera can reach, to the bytes the raw mask's row copy would give.
    for scumm_id, bank, offset, in_romh, enc, raw in MASK_COLUMN_PLACEMENTS:
        roml, romh = _bank_halves(all_banks, bank)
        start = (CHIP_SIZE if in_romh else 0) + offset
        got = (bytes(roml) + bytes(romh))[start:start + len(enc)]
        if got != enc:
            raise AssertionError(f"room {scumm_id} column mask in bank {bank} "
                                 f"{'ROMH' if in_romh else 'ROML'} @ ${offset:04X} "
                                 f"({len(enc)} B) does not read back")
        try:
            mask_columns.check(raw, got)
        except AssertionError as e:
            raise AssertionError(f"room {scumm_id} column mask decode: {e}") from e
    if MASK_COLUMN_PLACEMENTS:
        raw_tot = sum(len(p[5]) for p in MASK_COLUMN_PLACEMENTS)
        enc_tot = sum(len(p[4]) for p in MASK_COLUMN_PLACEMENTS)
        print(f"Column-mask gate: OK ({len(MASK_COLUMN_PLACEMENTS)} wide masks, "
              f"{raw_tot} -> {enc_tot} B, {raw_tot - enc_tot} B saved)")

    # Write CRT
    with open(output_crt, 'wb') as f:
        f.write(make_crt_header('SCUMM64 Game'))
        for bank_num in sorted(all_banks.keys()):
            roml, romh = all_banks[bank_num]
            romh_addr = 0xE000 if bank_num == 0 else 0xA000
            f.write(make_chip(bank_num, 0x8000, roml))
            f.write(make_chip(bank_num, romh_addr, romh))

    # Summary
    total_data = sum(
        sum(1 for b in roml if b != 0xFF) + sum(1 for b in romh if b != 0xFF)
        for roml, romh in all_banks.values()
    )
    print(f"\nCreated {output_crt}")
    print(f"  {len(all_banks)} banks used of 64 ({len(all_banks) * 16}KB / 1024KB)")
    print(f"  {len(room_chips)} room bank(s) from {len(ROOM_DEFS)} room definitions")
    if has_global_scripts:
        print(f"  {num_gscript_ef_banks} global script bank(s) ({len(global_scripts_data)} bytes)")

    # Print auto-generated room_table for game.c
    print_room_table(room_info)


if __name__ == '__main__':
    main()
