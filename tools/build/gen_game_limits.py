#!/usr/bin/env python3
"""Generate src/game/game_limits.{h,inc} from the active game's game.json
"limits" section (roadmap Phase 3 item 6).

One source of truth for game-tuned engine capacities. Replaces the
hand-synced constants that previously lived in objects.h / ui.h and the
EXT_SLOTS / PACKED_BIT_BASE equates duplicated across asm modules (a
documented landmine: the obj-state sizes had to be kept in sync across four
files by hand).

RAM-layout consequences of changing any of these must be re-checked with
tools/checks/check_mem_collisions.py (CONTRIBUTING.md standing rule).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(TOOLS))


def persist_boot_seeds(gp, max_objects, cart):
    """build_crt.persist_boot_seeds: PERSIST_VAL slots to seed at boot.  The
    allowlist is build_crt's own scan, so import it from there.  It
    filters by SCUMM64_CART (limits.stable_needs_cart), as build_crt sees it."""
    import os
    if cart:
        os.environ['SCUMM64_CART'] = os.environ['MI64_CART'] = cart
    import build_crt
    # As build_crt's main does for --cart: the cart's own global-script blob
    # (Mars boots global_scripts_marsboot), which decides what is read where.
    (build_crt.ROOM_DEFS, build_crt.GSCRIPT_FIRST_BANK, build_crt.GP,
     build_crt._CART) = build_crt._load_game(gp.game, cart)
    build_crt.GLOBAL_SCRIPTS_BIN, build_crt.GLOBAL_SCRIPTS_INDEX = \
        build_crt._blob_paths(build_crt.GP, build_crt._CART)
    return build_crt.persist_boot_seeds(max_objects)
from game_paths import (apply_cart_ids, og_index_region, planted_tables_layout, object_store_layout, GamePaths, add_game_arg, add_cart_arg,  # noqa: E402
                        load_object_defs)
# Class-table geometry: one source of truth, consumed by the engine through
# the .inc emitted below so no 6502 module hardcodes the pool id base.
from build_class_table import (NUM_OBJECTS as CLASS_ROWS_COMPACT,  # noqa: E402
                               POOL_BASE as CLASS_POOL_BASE,
                               POOL_ROWS as CLASS_POOL_ROWS)

GLOBALS_BASE = 0xCC20  # SCUMM globals array (engine memory map)
# Local[7+] frame region, $1D46-$1D9F (vm/vm_local_frames.inc LF_BASE/LF_SIZE)
LOCAL_FRAMES_SIZE = 90


def compute_save_map_hash(defs, max_objects):
    """8-bit fingerprint of the obj_state id-space — which SCUMM object
    occupies which persistent state slot (id < MAX_OBJECTS).  Baked into the
    cart (SAVE_MAP_HASH) and written into the v4 save header; on load a
    mismatch means the save was built against a different cart's id-space,
    so loading it would corrupt state — the engine answers ERR_FORMAT
    instead (docs/archive/plan_save_load_and_cart_handoff.md, 3c map-hash byte).

    Stable across rebuilds (sorted, deterministic); changes only when the
    stateful id assignment changes — e.g. the 3c per-cart id remap, which is
    exactly the incompatibility this guards.  Never returns 0 (0 is reserved
    as 'no defs / hash disabled').  1/256 aliasing is acceptable for a safety
    check; widen to two bytes if a real collision ever appears.

    NOTE (3c): pass the CART-EFFECTIVE defs (game_paths.load_object_defs(
    game, cart)) so each cart's reused 20..57 id-space produces a DISTINCT
    hash — the divergence is exactly what makes the load-time guard reject a
    cart-1 save on cart-2 and vice-versa.  `defs` is the resolved list (may be
    empty/None for an engine-only build → hash disabled)."""
    if not defs:
        return 0  # engine-only build without defs → hash disabled
    items = sorted((o['id'], o.get('scumm_id', o['id']))
                   for o in defs if o.get('id', 1 << 30) < max_objects)
    blob = ';'.join(f'{i}:{s}' for i, s in items).encode()
    h = hashlib.sha256(blob).digest()[0]
    return h if h != 0 else 1


# SCUMM64's built-in crosshair (gfx/scroll_cursor.s before plan M5.6), hotspot
# at its centre.
CROSSHAIR = bytes([
    0x00, 0x00, 0x00, 0x00, 0x18, 0x00, 0x00, 0x18,
    0x00, 0x00, 0x18, 0x00, 0x00, 0x18, 0x00, 0x00,
    0x18, 0x00, 0x00, 0x18, 0x00, 0x00, 0x18, 0x00,
    0x1F, 0xE7, 0xF8, 0x1F, 0xE7, 0xF8, 0x00, 0x18,
    0x00, 0x00, 0x18, 0x00, 0x00, 0x18, 0x00, 0x00,
    0x18, 0x00, 0x00, 0x18, 0x00, 0x00, 0x18, 0x00,
    0x00, 0x18, 0x00, 0x00, 0x18, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
CROSSHAIR_HOTSPOT = (12, 10)


def cursor_sprite(gp, spec):
    """(64 sprite bytes, (hot_x, hot_y)) for game.json "cursor"."""
    if not spec:
        return CROSSHAIR, CROSSHAIR_HOTSPOT
    ch = gp.manifest_path.parent / 'unpacked' / 'charsets' / f"CH_{int(spec['charset']):03d}.dmp"
    font = ch.read_bytes()[6:]          # v3 charset after its block header
    num, height = font[4], font[5]
    glyph = int(spec['glyph'])
    if glyph >= num or height > 21:
        sys.exit(f"gen_game_limits: cursor glyph {glyph} / height {height} "
                 f"does not fit ({ch})")
    width = font[6 + glyph]
    rows = font[6 + num + 8 * glyph:6 + num + 8 * glyph + height]
    spr = bytearray(64)
    for r, bits in enumerate(rows):     # hires sprite: 3 bytes per row
        spr[3 * r] = bits & (0xFF << (8 - min(width, 8))) & 0xFF
    hx, hy = spec.get('hotspot', [0, 0])
    return bytes(spr), (int(hx), int(hy))


def main():
    import argparse
    ap = argparse.ArgumentParser()
    add_game_arg(ap)
    add_cart_arg(ap)
    ap.add_argument('--out-dir', default=None,
                    help='output dir (default: src/game/)')
    args = ap.parse_args()

    gp = GamePaths(args.game)
    manifest = gp.manifest()
    lim = manifest['limits']
    # The ego's per-sprite ink: one C64 colour, or [upper, lower] for the
    # per-half fourth colour (docs/plans/plan_sprite_budget_fourth_colour.md s.1),
    # which needs "sprite_ink_pairs".  The bake (build_crt) reads the same key.
    # The costumes whose raised cell origin (actor_config cell_anchor_drop)
    # the ENGINE compensates, in npc_dy.s (a table: costume, rows);
    # every other entry is compensated by the game's data (a source patch
    # lowers the actor).  cell_anchor_drop_engine: one costume id or a list
    # (Loom: CO_004, the sparkles, and CO_007, placed and walked from too
    # many scripts to patch).
    anchor_pairs = []
    if gp.actor_config.exists():
        acfg = json.loads(gp.actor_config.read_text())
        eng = acfg.get('cell_anchor_drop_engine') or []
        for c in (eng if isinstance(eng, list) else [eng]):
            c = int(c)
            rows = int(acfg.get('cell_anchor_drop', {}).get(str(c), 0))
            if not 0 < rows < 42:
                sys.exit(f'gen_game_limits: cell_anchor_drop_engine names CO_'
                         f'{c:03d} but cell_anchor_drop gives it '
                         f'{rows} rows (1..41)')
            anchor_pairs.append((c, rows))
    if len(anchor_pairs) > 16:
        sys.exit('gen_game_limits: at most 16 engine-compensated cell_anchor_drop costumes')
    anchor_n = len(anchor_pairs)
    anchor_costumes = ', '.join(str(c) for c, _ in anchor_pairs) or '0'
    anchor_rows = ', '.join(str(r) for _, r in anchor_pairs) or '0'
    ego_spr = manifest.get('ego', {}).get('spr', 10)
    spr_pairs = 1 if manifest.get('sprite_ink_pairs') else 0
    if isinstance(ego_spr, list):
        ego_spr, ego_spr_lo = (int(v) for v in ego_spr)
        if ego_spr != ego_spr_lo and not spr_pairs:
            sys.exit('gen_game_limits: ego.spr is an [upper, lower] pair but '
                     'game.json "sprite_ink_pairs" is off')
    else:
        ego_spr_lo = ego_spr
    # The two shared sprite inks $D025/$D026 (bit-pairs 01/11); the bake reads
    # the same key (render_costume.SHARED_MC0/MC1).  Default black + white.
    spr_mc0, spr_mc1 = (int(v) for v in manifest.get('sprite_shared_inks', [0, 1]))
    if not (0 <= spr_mc0 <= 15 and 0 <= spr_mc1 <= 15):
        sys.exit('gen_game_limits: sprite_shared_inks must be two C64 colours 0-15')
    ui_pers = manifest['ui_personality']  # REQUIRED (no silent default)
    # A cart may override it — Loom's room-viewer cart links the MI1
    # personality as its temporary debug click path (scene click = walk)
    # until the Loom personality exists (plan_loom_ega_v3.md M4.5 / M5.7).
    try:
        ui_pers = gp.cart(args.cart).get('ui_personality', ui_pers)
    except (KeyError, IndexError):
        pass
    if not re.fullmatch(r'[a-z0-9_]+', ui_pers):
        sys.exit(f"gen_game_limits: bad ui_personality {ui_pers!r} "
                 "(must be a safe dir-name token)")
    boot_vars = manifest['boot_vars']['vars']  # REQUIRED (no silent default)
    # A cart may seed one differently: its "boot_vars" replace the game's, var by var.
    try:
        cart_vars = gp.cart(args.cart).get('boot_vars', [])
    except (KeyError, IndexError):
        cart_vars = []
    over = {e['var'] for e in cart_vars}
    boot_vars = [e for e in boot_vars if e['var'] not in over] + cart_vars
    out_dir = Path(args.out_dir) if args.out_dir else \
        gp.root / 'src' / 'game'

    # Reserved-global placement (game.json "global_space", plan M2.5) — the
    # same section tools/convert/scumm2mi64/global_space.py feeds the converter from.
    gspace = manifest['global_space']  # REQUIRED (no silent default)
    bit_var_base = gspace['bit_vars']['base']
    # RAM homes of globals that left the table (global_map.json,
    # tools/convert/gen_global_map.py): saved regions, and what MAIN has to reserve.
    var_regions = []
    if gp.global_map.exists():
        var_regions = [(int(r['addr'], 16), r['bytes'])
                       for r in json.loads(gp.global_map.read_text())['ram_regions']]
    if len(var_regions) > 4:
        sys.exit("gen_game_limits: more than 4 global_map ram_regions")
    var_main = [r for r in var_regions if r[0] >= 0x4000]
    var_main_addr, var_main_bytes = var_main[0] if var_main else (0, 0)
    var_region_lines = ''.join(
        f"GAME_VAR_REG{i}_ADDR = ${a:04X}\nGAME_VAR_REG{i}_BYTES = {n}\n"
        for i, (a, n) in enumerate(var_regions))
    packed_bit_base = GLOBALS_BASE + 2 * bit_var_base
    # A bits-identity game (patches.json global_map.bits_identity: Bit[n] is
    # bit n&15 of Var[n>>4], Zak) addresses bits across the whole table, so
    # a runtime-indexed bit's byte offset reaches past 255; the window games
    # (MI1 Var[140..175]) never do.  vm_fetch.s picks the page when set.
    _gm = ((json.loads(gp.patches.read_text()).get('global_map') or {})
           if gp.patches.exists() else {})
    packed_bit_wide = 1 if _gm.get('bits_identity') else 0
    # Engine-facing roles.  The MI1-personality code that writes the verb
    # mailbox / dialogue slot is compiled into every cart today, so both must
    # be real slots (a game without that protocol pins them to free slots)
    # — an address of 0 would make the engine poke the 6510 port register.
    gs_mouse_x, gs_mouse_y = gspace['mouse_mirror']
    gs_ldroom_scratch = gspace['conv_scratch'][0]
    gs_dlg_slot = gspace['dialogue_slot']
    gs_verb_mailbox = gspace['verb_mailbox']
    gs_cursor_state = gspace['cursor_state']
    gs_userput = gspace['userput']
    for name, v in (('cursor_state', gs_cursor_state),
                    ('userput', gs_userput),
                    ('mouse_mirror[0]', gs_mouse_x),
                    ('mouse_mirror[1]', gs_mouse_y),
                    ('conv_scratch[0]', gs_ldroom_scratch),
                    ('dialogue_slot', gs_dlg_slot),
                    ('verb_mailbox', gs_verb_mailbox)):
        if not isinstance(v, int) or not 0 < v <= 255:
            sys.exit(f"gen_game_limits: global_space.{name} must be a slot "
                     f"1..255 (the engine writes it unconditionally), got {v!r}")
    gs_dlg_addr = GLOBALS_BASE + 2 * gs_dlg_slot
    # Both converter scratch cells: drawObject(obj, var x, var y) stages its
    # position there for the Bank-18 body (gfx/conv_drawobj.s).
    gs_conv_scratch = gspace['conv_scratch'][:2]
    gs_conv_scratch_addr = [GLOBALS_BASE + 2 * v for v in gs_conv_scratch]
    gs_verb_addr = GLOBALS_BASE + 2 * gs_verb_mailbox
    gs_cursor_addr = GLOBALS_BASE + 2 * gs_cursor_state
    gs_userput_addr = GLOBALS_BASE + 2 * gs_userput
    # The engine's print-time snapshot of the last written global (two
    # engine-private bytes the game never touches; global_space.print_capture).
    gs_print_capture = gspace['print_capture']
    if not isinstance(gs_print_capture, int) or not 0 < gs_print_capture <= 255:
        sys.exit("gen_game_limits: global_space.print_capture must be a slot "
                 f"1..255, got {gs_print_capture!r}")
    gs_print_capture_addr = GLOBALS_BASE + 2 * gs_print_capture
    # VAR_TALK_ACTOR (ScummVM setTalkingActor): the game's own engine var the
    # engine keeps as the current speaker.  OPTIONAL — null/absent = no game
    # script reads it, and every write compiles out (address 0).
    gs_talk_actor = gspace.get('talk_actor')
    if gs_talk_actor is not None and not (
            isinstance(gs_talk_actor, int) and 0 < gs_talk_actor <= 255):
        sys.exit("gen_game_limits: global_space.talk_actor must be a slot "
                 f"1..255 or null, got {gs_talk_actor!r}")
    gs_talk_actor_addr = GLOBALS_BASE + 2 * gs_talk_actor if gs_talk_actor else 0
    # A cart that plays compiled iMUSE songs (src/snd/fmtc_core.s).
    audio_imuse = 1 if args.cart and gp.cart(args.cart).get('audio') == 'imuse' else 0

    gs_sound_result = gspace.get('sound_result')
    if gs_sound_result is not None and not (
            isinstance(gs_sound_result, int) and 0 < gs_sound_result <= 255):
        sys.exit("gen_game_limits: global_space.sound_result must be a slot "
                 f"1..255 or null, got {gs_sound_result!r}")
    if manifest.get('dialect', {}).get('sound_kludge') and not gs_sound_result:
        sys.exit("gen_game_limits: dialect.sound_kludge needs "
                 "global_space.sound_result (OP_SOUND_KLUDGE answers there)")
    gs_sound_result_addr = GLOBALS_BASE + 2 * gs_sound_result if gs_sound_result else 0

    # The game's OWN live sentence globals (game.json "sentence_vars"; the
    # converter reads the same section through game_config.sentence_var).
    # SCUMM v3-v5 keep none of these in the engine; SCUMM64's sentence code
    # mirrors / resets / clears them where a game declares them (MI1: SC_004's
    # Var[107..111], SC_023's hover Var[180], the remembered verb Var[181])
    # and compiles each write out where it does not (null).  0 = none.
    sent = manifest['sentence_vars']  # REQUIRED (no silent default)
    sent_addr = {}
    for key in ('verb', 'obj1', 'obj2', 'awaiting', 'default_verb',
                'hover_obj', 'remembered_verb'):
        v = sent.get(key)
        if v is not None and (not isinstance(v, int) or not 0 < v <= 255):
            sys.exit(f"gen_game_limits: sentence_vars.{key} must be a global "
                     f"1..255 or null, got {v!r}")
        sent_addr[key] = GLOBALS_BASE + 2 * v if v else 0
    if len({bool(sent_addr[k]) for k in ('verb', 'obj1', 'obj2')}) != 1:
        sys.exit("gen_game_limits: sentence_vars verb/obj1/obj2 must be all "
                 "set or all null (bare OP_DO_SENTENCE reads the three)")
    if sent_addr['default_verb'] and not sent_addr['verb']:
        sys.exit("gen_game_limits: sentence_vars.default_verb needs .verb "
                 "(the reset writes verb = default_verb)")
    try:
        cart_defs = load_object_defs(args.game, args.cart)
        raw_defs = json.loads(gp.object_defs.read_text())
    except (FileNotFoundError, OSError):
        cart_defs, raw_defs = [], []  # engine-only build without defs → hash disabled
    # Stable / cart-local object ids (game.json limits.object_ids "per_cart";
    # gen_object_defs_wholegame.py): ids below GAME_STABLE_OBJECTS are the
    # same on every cart, the rest belong to the cart that wrote a save, so
    # the state-only seam load clears them (saveload.s) and the map hash
    # fingerprints the stable range only.  Whole-game ids: the whole table
    # is stable and nothing is cleared (MI1/Loom byte-identical).
    stable_end = lim['max_objects']
    if lim.get('object_cart_plan'):
        # Hub carts: one id per object on every cart that has it, so all carts
        # hash the same map and a trip's save loads on the destination.  No
        # contiguous local range to clear either.
        if not args.cart:
            sys.exit("gen_game_limits: limits.object_ids is per_cart — build "
                     "with CART=<cart id> (cart-local object ids)")
        cart_defs_for_hash = apply_cart_ids(raw_defs, None)
    elif lim.get('object_ids', 'whole_game') == 'per_cart':
        if not args.cart:
            sys.exit("gen_game_limits: limits.object_ids is per_cart — build "
                     "with CART=<cart id> (cart-local object ids)")
        stable_ids = [e['id'] for e in raw_defs
                      if 'id_by_cart' not in e and e['id'] < lim['max_objects']]
        stable_end = (max(stable_ids) + 1 if stable_ids
                      else lim.get('compact_id_base', 20))
    # Objects the original starts in a nonzero state (DOBJ; dobj.xml's
    # <owner> is the genuine state, see build_crt.load_objimg_default_on).
    # The objimg index already draws them at room entry; a COMPACT id also
    # keeps its state in obj_state[], which obj_init() zeroes, so seed it
    # there or getObjectState() answers 0 while the picture shows it set
    # (MI2 room 60: the plank in hole 668, renamed "hole").  Per cart: the
    # compact ids are the cart's.
    boot_states = []
    try:
        import xml.etree.ElementTree as _ET
        _root = _ET.parse(str(gp.dobj_xml)).getroot()
        _by_sid = {e['scumm_id']: e['id'] for e in cart_defs if 'scumm_id' in e}
        for _e in _root.findall('object-entry'):
            _sid = int(_e.find('id').text) - 1      # extractor off-by-one
            _st = _e.find('owner')
            if _st is None or int(_st.text) == 0:
                continue
            _cid = _by_sid.get(_sid)
            if _cid is not None and 0 < _cid < lim['max_objects']:
                boot_states.append((_cid, int(_st.text) & 0x0F))
    except (FileNotFoundError, OSError):
        pass
    boot_states.sort()
    obj_boot_seeds = ''.join(f'        .word ${0x1DF4 + 2 * i:04X}\n        .byte {st}\n'
                             for i, st in boot_states)
    save_map_hash = compute_save_map_hash(
        cart_defs_for_hash if lim.get('object_cart_plan') else cart_defs, stable_end)

    # Script-facing save/load var-mailbox (see game.json _saveload_vars_note
    # and game/saveload.s).  REQUIRED keys; 0 = feature disabled (saveload.s
    # compiles the mailbox check out).  Non-zero ids must be distinct,
    # engine-var-range-free (>= 54) globals — free-slot vetting is the data
    # layer's job (script_scan + global_registry, which enforces the claim).
    sl_req = lim['saveload_req_var']
    sl_res = lim['saveload_res_var']
    for name, v in (('saveload_req_var', sl_req), ('saveload_res_var', sl_res)):
        if not (v == 0 or 54 <= v <= 255):
            sys.exit(f"gen_game_limits: {name} must be 0 (disabled) or "
                     f"54..255, got {v}")
    if (sl_req == 0) != (sl_res == 0) or (sl_req and sl_req == sl_res):
        sys.exit("gen_game_limits: saveload_req_var/saveload_res_var must be "
                 "both 0 or both set, and distinct")
    # $20|slot = delete the slot's file (DOS scratch).  Opt-in, so games that
    # never consume a save keep their engine bytes; a hub game consumes its
    # travel save once loaded, or every boot would resume the last trip.
    save_delete = 1 if lim.get('save_delete', False) else 0
    if save_delete and not sl_req:
        sys.exit("gen_game_limits: save_delete needs the save/load var mailbox")
    # Hub carts (docs/plans/plan_mi2_hub_carts.md 9).  save_cart_id: a save records
    # the cart that wrote it (header flags, high nibble = plan index + 1) and a
    # full load refuses another cart's (ERR_OTHER_CART); state-only loads, the
    # trip between carts, skip the check.  The id is this cart's entry in
    # limits.object_cart_plan (aliases share it: same objects, same rooms).
    # boot_menu: $10 on the mailbox opens the F5 menu in boot mode ($11 adds
    # "New game"), answered when it closes.  Both opt-in: other games keep
    # their engine bytes.
    save_cart_id = 0
    if lim.get('save_cart_id', False):
        _plan = lim.get('object_cart_plan')
        if not _plan or not args.cart:
            sys.exit("gen_game_limits: save_cart_id needs limits.object_cart_plan "
                     "and a CART= build")
        _me = _plan.get('aliases', {}).get(args.cart, args.cart)
        _ids = list(_plan['carts'])
        if _me not in _ids:
            sys.exit(f"gen_game_limits: cart {args.cart!r} is not in object_cart_plan.carts")
        save_cart_id = _ids.index(_me) + 1
        if save_cart_id > 15:
            sys.exit("gen_game_limits: save_cart_id: more than 15 planned carts")
    boot_menu = 1 if lim.get('boot_menu', False) else 0
    # limits.trip_save_in_cutscene: the mailbox's $90|slot (trip save) and
    # $C0|slot (probe) skip the cutscene ERR_BUSY rule (saveload.s).
    trip_save_cut = 1 if lim.get('trip_save_in_cutscene', False) else 0
    if boot_menu and not sl_req:
        sys.exit("gen_game_limits: boot_menu needs the save/load var mailbox")
    # SCUMM Local[7..max_local]: a pool of local_frames frames at
    # LOCAL_FRAMES_BASE (vm/vm_local_frames.inc; docs/archive/plan_vm_high_locals.md).
    # REQUIRED keys.  Every frame must sit in one page: the slot map holds
    # only a frame's low address byte.
    max_local = lim['max_local']
    local_frames = lim['local_frames']
    if not 7 <= max_local <= 15:
        sys.exit(f"gen_game_limits: limits.max_local must be 7..15 (SCUMM "
                 f"v3-v5 have 16 locals; 6 and below need no frames), got "
                 f"{max_local}")
    local_frame_bytes = 2 * (max_local - 6)
    if not 1 <= local_frames or local_frames * local_frame_bytes > \
            LOCAL_FRAMES_SIZE:
        sys.exit(f"gen_game_limits: limits.local_frames {local_frames} x "
                 f"{local_frame_bytes} B (max_local {max_local}) must fit "
                 f"the {LOCAL_FRAMES_SIZE}-byte frame region")
    sl_req_addr = GLOBALS_BASE + 2 * sl_req if sl_req else 0
    sl_res_addr = GLOBALS_BASE + 2 * sl_res if sl_res else 0
    banner = (f"Generated by tools/build/gen_game_limits.py from "
              f"{gp.manifest_path.name} (game {gp.game}) — DO NOT EDIT")

    # Boot-var seed statements, run by game.c main() right after vm_init
    # zeroes the globals range. Emitted as direct stores (not a data table +
    # loop) because cc65's loop/pointer codegen costs more MAIN bytes than
    # it saves; hi-byte stores are skipped when the value is < 256 since the
    # range was just cleared — game.c documents that ordering requirement.
    rows = []
    for e in boot_vars:
        var, val = e['var'], e['value']
        if not (0 <= var <= 255 and 0 <= val <= 0xFFFF):
            sys.exit(f"gen_game_limits: boot_var out of range: {e}")
        why = f" ({e['why']})" if 'why' in e else ''
        addr = GLOBALS_BASE + 2 * var
        rows.append(f"    *(volatile unsigned char*)0x{addr:04X}u "
                    f"= 0x{val & 0xFF:02X}u; "
                    f" /* Var[{var}] {e['name']} = {val}{why} */")
        if val >> 8:
            rows.append(f"    *(volatile unsigned char*)0x{addr + 1:04X}u "
                        f"= 0x{val >> 8:02X}u;  /* Var[{var}] hi */")
    boot_var_seed = ' \\\n'.join(rows)

    # VAR_EGO's storage address.  The engine needs to ask "which actor is the
    # player?" at runtime (ScummVM's VAR(VAR_EGO)) — e.g. to look up the ego's
    # _ignoreBoxes bit before an adjustActorPos.  The *index* of VAR_EGO is a
    # dialect fact, so it comes from the manifest, never from a constant in C
    # or asm.  Absent (a game whose boot_vars don't name it) → 0, and callers
    # treat that as "unknown ego, skip the per-actor lookup".
    ego_var = next((e['var'] for e in boot_vars if e.get('name') == 'VAR_EGO'), None)
    var_ego_addr = GLOBALS_BASE + 2 * ego_var if ego_var is not None else 0

    # VAR_CURRENT_LIGHTS's storage address (ScummVM setupScummVars: Var[12]
    # in v1-v2, vars.cpp:137; Var[9] in v3-v5, vars.cpp:168).  A dialect
    # fact, so it follows scumm_version; game.c seeds it with 11 at boot
    # (resetScummVars, vars.cpp:618) and the lights watcher reads it.
    _sv = int(manifest['scumm_version'])  # REQUIRED
    var_current_lights = 12 if _sv <= 2 else 9
    var_current_lights_addr = GLOBALS_BASE + 2 * var_current_lights
    _remap = (json.loads(gp.patches.read_text()).get('global_remap', {})
              if gp.patches.exists() else {})
    for _k, _v in _remap.items():
        if _k.isdigit() and var_current_lights in (int(_k), _v):
            sys.exit(f"gen_game_limits: global_remap touches "
                     f"VAR_CURRENT_LIGHTS (Var[{var_current_lights}])")

    # game.json dialect.room_resource: the game reads VAR_ROOM_RESOURCE
    # (ScummVM setupScummVars: Var[22] in v3-v5), which startScene sets to the
    # room actually loaded -- a pseudo-room's host.  The engine copies the
    # bundle's room id there on every room change.  Opt-in: MI1 keeps its
    # script-argument staging in Var[20..25].  The slot goes through the
    # global map (MI2: shares the write-only sink slot).
    gs_room_resource_addr = 0
    if manifest.get('dialect', {}).get('room_resource'):
        _slot = 22
        if gp.global_map.exists():
            _slot = int(json.loads(gp.global_map.read_text())['global_remap']
                        .get('22', 22))
        _arg = manifest.get('global_space', {}).get('arg_staging', [0, -1])
        if _arg[0] <= _slot <= _arg[1]:
            sys.exit(f"gen_game_limits: VAR_ROOM_RESOURCE lands on Var[{_slot}], "
                     f"an arg staging slot; map Var[22] elsewhere (global_map)")
        gs_room_resource_addr = GLOBALS_BASE + 2 * _slot

    # game.json "lights" (docs/archive/plan_lights.md §4.2): the game renders dark
    # rooms / a flashlight.  Absent -> GAME_LIGHTS 0, the converter keeps
    # dropping lights() and the engine compiles nothing (MI1).
    lights = manifest.get('lights')
    # game.json "cl24_classofis": classOfIs(obj, [24]) answers from the global
    # class-24 store (gfx/conv_class24.s) when the object has a runtime value
    # there, as ScummVM's getClass reads the live _classData.  Off (0) leaves
    # classOfIs on the static class table (MI1, kept byte-identical).
    cl24_classofis = 1 if manifest.get('cl24_classofis') else 0
    # patches.json string_slots.store:
    # SCUMM string slots the converter keeps in the engine's string store,
    # which reuses str29_buf -- so only a game with no byte-array slot.
    _ss = ((json.loads(gp.patches.read_text()).get('string_slots') or {})
           if gp.patches.exists() else {})
    _store = [x for x in (_ss.get('store') or []) if isinstance(x, int)]
    if _store and _ss.get('byte_array_slot') is not None:
        sys.exit("gen_game_limits: string_slots.store needs byte_array_slot null "
                 "(both live in str29_buf)")
    string_store = 1 if _store else 0
    # Its 112 B follow VMSTATE's MAIN globals (vm/vm_main_state.s
    # vm_str_store; the .assert there checks this address).
    vmstate_end = 0x4171 + (4 if manifest.get('ego_silhouette') else 0)
    # Painted extra NPCs: slotless actors drawn
    # with the ego's sprite pair while the ego is in another room, and with
    # sprites 0 + 7 while the pointer is hidden too.  Two bytes: their actors.
    xnpc = 1 if manifest.get('limits', {}).get('extra_npc_sprites') else 0
    # game.json limits.yield_costume: an effect costume (Loom's sparkles) that
    # takes costume 0's NPC-slot rules: never evicts, yields to a visible
    # actor (game/actor_pos.s apos_hid).  0 = none.
    # A number or a list of up to two (Loom: the sparkle and room 47's ripples).
    _yc = manifest.get('limits', {}).get('yield_costume', 0) or 0
    _yc = [int(v) for v in (_yc if isinstance(_yc, list) else [_yc]) if int(v)]
    if len(_yc) > 2 or not all(1 <= v <= 254 for v in _yc):
        raise SystemExit(f"limits.yield_costume = {_yc}: up to two costumes, each 1..254 (0 = none)")
    yield_costume, yield_costume2 = (_yc + [0, 0])[:2]
    # game.json limits.debug_bss_in_hiram: the DEBUG_STEP build's state
    # (game/dbg_step.s, ~335 B) joins the release BSS in HIRAM instead of
    # DBGBSS in MAIN.  For a game whose HIRAM (sized up to the object store)
    # has the room and whose MAIN has not (Loom: MAIN ~0.2 KB free, HIRAM
    # ~0.5 KB slack).  The linker says when HIRAM overflows.
    dbg_hiram = 1 if manifest.get('limits', {}).get('debug_bss_in_hiram') else 0
    # game.json limits.debug_cpath_n (default 64): entries in the DEBUG_STEP
    # cursor-path ring (5 B each; a power of two, the index is masked).  The
    # replay tools read the size back from game.lbl (_dbg_cpath_end).
    # limits.debug_gate_in_main: the step gate's park/settle code links in
    # CODE (MAIN) instead of HICODE, for a game whose debug HITAIL is the
    # tighter region (MI2).  Both cost a release build nothing.
    dbg_cpath_n = int(manifest.get('limits', {}).get('debug_cpath_n', 64))
    if dbg_cpath_n < 2 or dbg_cpath_n > 128 or dbg_cpath_n & (dbg_cpath_n - 1):
        raise SystemExit(f"limits.debug_cpath_n = {dbg_cpath_n}: must be a power of two, 2..128")
    dbg_gate_main = 1 if manifest.get('limits', {}).get('debug_gate_in_main') else 0
    # game.json limits.spawn_edge_clamp (default on): after loadRoomWithEgo
    # game_change_room.s keeps the ego 13 units from the room edges so its
    # sprite shows whole (MI1's forest).  ScummVM has no such clamp, and it
    # moves the ego's real position: Zak's Shuttle Bug (room 30) puts the ego
    # at the door's walk point (0,0) -> box 0's (4,0), where every object's
    # (0,0) snaps too; clamped to 13, getDist read 18 > 16 and the glove
    # compartment answered "I can't reach it".
    spawn_clamp = 0 if manifest.get('limits', {}).get('spawn_edge_clamp', True) is False else 1
    xn_actor_addr = vmstate_end
    # Then their walks (the straight-line walkers 2 and 3 of gfx/walkbox_asm.s,
    # IgnoreBoxes actors only): VM_XN_WALK[2] 1 = walking, read by Bank 17's
    # WaitForActor; the two walkers' scalar backing (26 B each), MAIN's lower
    # half so Bank 8 reads them; and one shared path backing (31 B: an
    # IgnoreBoxes walk has no path) in the dead actor save buffer 3 at
    # $CC00-$CC1E, right after the other walkers' path backing (MAIN is full).
    xn_walk_addr = xn_actor_addr + 2
    xn_ws_addr = xn_actor_addr + 4
    xn_wspath_addr = 0xCC00
    vmstate_end += (4 + 52) * xnpc
    str_store_addr = ((var_main_addr + var_main_bytes) if var_main_bytes
                      else vmstate_end) if string_store else 0
    # game.json "ego": {"dynamic": true, "playable": [actors]} -- the ego
    # object can be handed to another playable actor (game/ego_bound.inc,
    # docs/plans/plan_zak_fmtowns_v3.md section 2).  VM_EGO_BOUND, the actor it
    # represents, is the last VMSTATE byte (vm/vm_main_state.s vm_ego_bound):
    # MAIN's lower half, so every bank reads it.
    _ego = manifest.get('ego', {})
    ego_dynamic = 1 if _ego.get('dynamic') else 0
    ego_playable = [int(a) for a in _ego.get('playable', [1])]
    ego_first = ego_playable[0]
    if any(not 1 <= a <= 15 for a in ego_playable):
        sys.exit(f"gen_game_limits: ego.playable out of range 1..15: {ego_playable}")
    if ego_dynamic and ego_var is None:
        sys.exit("gen_game_limits: ego.dynamic needs VAR_EGO in boot_vars")
    ego_playable_mask = sum(1 << a for a in ego_playable)
    # getActorRoom/WalkBox with the actor on the eval stack (operand $FF,
    # vm/vm_getactor.s): every dynamic-ego game, plus any game whose
    # patches.json get_actor_room_pop lists a script (MI1 room 10's LS_203).
    _gar_pop = ((json.loads(gp.patches.read_text()).get('get_actor_room_pop') or {})
                if gp.patches.exists() else {})
    getactor_pop = 1 if (ego_dynamic or any(
        v for k, v in _gar_pop.items() if not k.startswith('_'))) else 0
    ego_bound_addr = (str_store_addr + 112 if string_store
                      else var_main_addr + var_main_bytes if var_main_bytes
                      else vmstate_end)
    # patches.json string_slots.choice: a slot only ever loaded with one of a
    # few fixed literals.  The selector lives in global_space.string_choice;
    # OP_STR_GETCHAR reads the letter from this table (vm_fetch.s), so it
    # also needs byte_array_slot null.
    _choice = _ss.get('choice') or {}
    _cvals = [v.encode('latin-1') for v in _choice.get('values', [])]
    choice_n = len(_cvals)
    choice_w = max((len(v) for v in _cvals), default=0)
    if choice_n:
        if _ss.get('byte_array_slot') is not None:
            sys.exit("gen_game_limits: string_slots.choice needs byte_array_slot "
                     "null (both are OP_STR_GETCHAR)")
        if manifest.get('global_space', {}).get('string_choice') is None:
            sys.exit("gen_game_limits: string_slots.choice needs "
                     "game.json global_space.string_choice")
        if choice_n * choice_w > 255:
            sys.exit(f"gen_game_limits: string_slots.choice table "
                     f"{choice_n}x{choice_w} exceeds 255 B")
    choice_bytes = b''.join(v.ljust(choice_w, b'\0') for v in _cvals)
    choice_rows = '\n'.join(
        '        .byte ' + ', '.join(f'${b:02X}' for b in choice_bytes[i:i + choice_w])
        for i in range(0, len(choice_bytes), choice_w)) if choice_bytes else ''
    game_lights = 1 if lights else 0
    # game.json "music_timer": "cd" -- VAR_MUSIC_TIMER is the CD audio timer
    # (ScummVM SoundCD: one tick per frame since the last track start, running
    # with or without audio; Zak FM-Towns).  game/main_loop.s then adds the
    # frames elapsed to Var[14] (startSound zeroes it) instead of copying the
    # SID driver's song position, which stays 0 on a silent cart.
    _mt = manifest.get('music_timer', 'sid')
    if _mt not in ('sid', 'cd'):
        sys.exit(f"gen_game_limits: music_timer must be 'sid' or 'cd', not {_mt!r}")
    music_timer_cd = 1 if _mt == 'cd' else 0
    # game.json limits.seed_pool_untouchable: pool objects start untouchable
    # from their pool rows of class_table.bin (game/obj_class.s).  0 keeps the
    # long-standing hold (MI1: 462 DOBJ class-24 objects stay clickable).
    seed_pool_untouch = 1 if manifest['limits'].get('seed_pool_untouchable') else 0
    flash_w, flash_h = (lights or {}).get('flashlight', [0, 0])
    flash_dx, flash_dy = (lights or {}).get('flash_offset', [0, 0])
    if lights and not (1 <= flash_w <= 40 and 1 <= flash_h <= 18):
        sys.exit(f"gen_game_limits: lights.flashlight out of range: {lights}")
    # Window placement in cells (ScummVM drawFlashlight, gfx.cpp:1837): the
    # left edge is (egoX & ~7) - w*8/2 + dx SCUMM px, i.e. the ego's cell
    # (SCUMM64 x >> 2: one cell = 8 SCUMM px = 4 SCUMM64 units) + flash_col_off;
    # the top edge is (egoY & ~1) - h*8/2 + dy px, rounded to the nearest
    # cell row: (egoY + flash_row_off) >> 3 (the &~1 cannot change it).
    flash_col_off = (flash_dx - flash_w * 4) // 8
    flash_row_off = flash_dy - flash_h * 4 + 4
    if lights and (flash_dx - flash_w * 4) % 8:
        print(f"gen_game_limits: WARNING: lights window x offset "
              f"{flash_dx - flash_w * 4} px is not cell-aligned; floored")

    # Spawn-fallback table: (room, x, y) rows for game_change_room.s's
    # "spawn coords are (0,0)" fallback scan. Emitted as a ca65 .macro so
    # the asm's table stays byte-identical to the old hand-written one.
    spawn = manifest['spawn_fallbacks']['rooms']  # REQUIRED
    srows = []
    for e in spawn:
        room, x, y = e['room'], e['x'], e['y']
        if not (0 <= room <= 255 and 0 <= x <= 255 and 0 <= y <= 255):
            sys.exit(f"gen_game_limits: spawn_fallback out of range: {e}")
        srows.append(f"    .byte {room:3d}, {x:3d}, {y:3d}    ; {e['name']}")
    spawn_table = '\n'.join(srows)

    # Sentence-preposition class overlay (scumm2mi64.prep_overlay): the engine
    # side is two facts — WHERE the per-object 4-bit deltas live, and WHICH
    # SCUMM64 object owns each slot.  eval_classofis scans the id table for the
    # queried object and XORs its nibble over the static class_table.bin bits
    # (SCUMM classes 1..4 and their SCUMM64 25..28 promotions).  Count 0 ⇒ the
    # whole feature assembles away.
    prep_path = gp.manifest_path.parent / 'prep_overlay.json'
    prep_globals, prep_slots = [], []
    if prep_path.exists():
        with open(prep_path) as f:
            prep = json.load(f)
        prep_globals = prep.get('globals', [])
        prep_slots = prep.get('slots', [])
    # Contiguity is load-bearing: the engine addresses the deltas as ONE flat
    # byte run (PREP_OVERLAY_ADDR + slot/2), which only matches the Var[] cells
    # when the globals are consecutive.
    if prep_globals and prep_globals != list(
            range(prep_globals[0], prep_globals[0] + len(prep_globals))):
        sys.exit(f"gen_game_limits: preposition_overlay globals {prep_globals} "
                 "must be CONTIGUOUS (the engine reads them as one byte run)")
    if len(prep_slots) > 4 * len(prep_globals):
        sys.exit(f"gen_game_limits: {len(prep_slots)} preposition-overlay "
                 f"slots exceed the {4 * len(prep_globals)} the claimed "
                 f"globals {prep_globals} hold; claim another global")
    prep_addr = GLOBALS_BASE + 2 * prep_globals[0] if prep_globals else 0
    # The engine applies the delta as a single byte-wide EOR over the class
    # data, once for the raw SCUMM tier (classes 1..4 = byte 0, nibble 0 —
    # fixed by the dialect) and once for the SCUMM64 promotions CLASS_REMAP
    # actually queries.  That only works while the four promoted classes are
    # CONTIGUOUS and NIBBLE-ALIGNED; if someone renumbers them, this must fail
    # the build rather than silently XOR the wrong four classes.
    from build_class_table import (SYN_USE_WITH, SYN_USE_ON,
                                   SYN_PICKUPABLE, SYN_GIVE_TO)
    syn = (SYN_USE_WITH, SYN_USE_ON, SYN_PICKUPABLE, SYN_GIVE_TO)
    if syn != tuple(range(SYN_USE_WITH, SYN_USE_WITH + 4)) or \
            (SYN_USE_WITH - 1) % 4 != 0:
        sys.exit(f"gen_game_limits: preposition-overlay promotions {syn} must "
                 "be four CONTIGUOUS, NIBBLE-ALIGNED SCUMM64 classes — the "
                 "engine XORs the delta over them as one nibble "
                 "(rom/romcall_asm.s @coi_prep_done). Renumbering them needs "
                 "that code changed too.")
    prep_syn_off = (SYN_USE_WITH - 1) // 8        # byte index within the row
    prep_syn_shift = ((SYN_USE_WITH - 1) % 8)     # 0 or 4 within that byte
    prep_rows = '\n'.join(
        f"    .byte {s['mi64']:3d}    ; slot {s['slot']}: scumm {s['scumm']} "
        f"({s['name']})" for s in prep_slots) or "    ; (no objects)"

    # Room-change hooks (game.json "room_hooks", plan M3.4): the engine runs
    # every game's VAR_ENTRY/EXIT hook scripts the way ScummVM's startScene
    # does.  The old opt-out (run_hook_scripts false + "ported" globals the
    # engine wrote instead) is gone; refuse a config that still asks for it.
    hooks = manifest['room_hooks']  # REQUIRED (no silent default)
    for gone in ('run_hook_scripts', 'ported'):
        if gone in hooks:
            sys.exit(f"gen_game_limits: room_hooks.{gone} was removed: the "
                     "engine always runs the hook scripts; drop the key")
    # The dialect's VAR_WALKTO_OBJ, which o5_loadRoomWithEgo sets around
    # startScene for the hooks to read (MI1 SC_006).
    walkto = hooks.get('walkto_obj_var', 0)
    if not isinstance(walkto, int) or not 0 <= walkto <= 255:
        sys.exit("gen_game_limits: room_hooks.walkto_obj_var must be a global "
                 f"1..255 (or absent), got {walkto!r}")
    walkto_addr = GLOBALS_BASE + 2 * walkto if walkto else 0

    # Script timers (game.json "script_timers", plan M3.3): ScummVM's
    # scummLoop adds the nominal tick `delta` to VAR_TMR_1..3 every pass for
    # v3+.  A contiguous run of globals; count 0 = the engine does not tick.
    timers = manifest['script_timers']  # REQUIRED (no silent default)
    tmr_first, tmr_count = timers['first_var'], timers['count']
    if not (0 <= tmr_count <= 3) or (tmr_count and not
                                      1 <= tmr_first <= 256 - tmr_count):
        sys.exit(f"gen_game_limits: script_timers {timers!r}: count 0..3 "
                 "contiguous globals")
    tmr_addr = GLOBALS_BASE + 2 * tmr_first if tmr_count else 0

    # Input-script fallback (game.json "input_script_fallback", plan M3.9):
    # the global script ui_send_scumm_input runs when VAR_VERB_SCRIPT is 0 or
    # names a room-local script this room lacks.  0 = none (ScummVM).
    input_fallback = manifest['input_script_fallback']  # REQUIRED
    if not isinstance(input_fallback, int) or not 0 <= input_fallback <= 199:
        sys.exit("gen_game_limits: input_script_fallback must be a global "
                 f"script number 1..199, or 0 for none; got {input_fallback!r}")

    # Verb id -> verb-table slot map (game.json "verb_slots", plan M3.2).
    # Ranges are inclusive [lo, hi]; slots go out in range order.  The table
    # itself is fixed RAM (romcall.h VERB_TABLE_*, 43 slots) — a game that
    # needs more must relocate it first (M5.1), so overflow is a hard error.
    vranges = manifest['verb_slots']['ranges']  # REQUIRED (no silent default)
    if not vranges:
        sys.exit("gen_game_limits: verb_slots.ranges is empty")
    seen = set()
    vr_rows, slot = [], 0
    for lo, hi in vranges:
        if not (1 <= lo <= hi <= 254):
            sys.exit(f"gen_game_limits: verb_slots range {[lo, hi]} must "
                     "satisfy 1 <= lo <= hi <= 254")
        ids = set(range(lo, hi + 1))
        if ids & seen:
            sys.exit(f"gen_game_limits: verb_slots range {[lo, hi]} overlaps "
                     "an earlier range")
        seen |= ids
        vr_rows.append((lo, hi + 1, (lo - slot) & 0xFF, slot))
        slot += hi - lo + 1
    # Layout v2 (M5.1): four N-byte arrays packed from $1460, below the
    # hi/dim colour bytes at $1537/$1538 (romcall.h) — 4*N <= 215.
    VERB_TABLE_BASE, VERB_TABLE_END = 0x1460, 0x1537
    if 4 * slot > VERB_TABLE_END - VERB_TABLE_BASE:
        sys.exit(f"gen_game_limits: verb_slots need {slot} slots; the verb "
                 f"table holds {(VERB_TABLE_END - VERB_TABLE_BASE) // 4} "
                 f"(4 arrays in ${VERB_TABLE_BASE:04X}-${VERB_TABLE_END - 1:04X})")
    image_verbs = 1 if manifest['verb_slots'].get('image_verbs') else 0
    mixed_verbs = 1 if manifest['verb_slots'].get('mixed_verbs') else 0
    room_msg_wide = 1 if lim.get('room_msg_wide') else 0
    obj_state_images = 1 if lim.get('objimg_state_images') else 0
    first_valid_box = 1 if manifest.get('scumm_version', 4) >= 5 else 0
    # A cross-room handler's message latch is ignored for a print from a
    # script running in the current room's own bank (vm_rom.c): an item
    # handler that only bounces (doSentence) leaves the latch armed, and the
    # room's own next line came out of the item's home room table (MI2 room
    # 20; MI1 room 51's "Ah, that will work as a helmet!" read as room 41's
    # "The plank's stuck.").  Sound only while no two rooms'
    # script bundles share a bank: build_crt keeps them apart and fails the
    # build if they do not.  dialect.xroom_by_slot_bank; default on for v5.
    xroom_by_slot_bank = 1 if manifest.get('dialect', {}).get(
        'xroom_by_slot_bank', manifest.get('scumm_version', 4) >= 5) else 0
    # Text-verb labels (game.json verb_slots.labels):
    # the verb ids [first, last] whose Name text the engine keeps, 16 B each
    # (15 chars + NUL).  The ids are SCUMM64 verb ids, so they must have slots;
    # count * 16 must fit one page (ui_sentence.s indexes it with one byte).
    # Verb id -> slot as a C constant expression (folds for a literal id), so
    # a personality can address a verb it knows by id (MI1: the inventory
    # verbs 101..108) without a runtime walk.  $FF = no slot.
    verb_slot_c = '0xFF'
    for lo, end, off, s0 in reversed(vr_rows):
        verb_slot_c = (f"((id) >= {lo} && (id) < {end} ? (id) - {lo} + {s0} : "
                       f"{verb_slot_c})")
    # The game's inventory script var (ScummVM VAR_INVENTORY_SCRIPT; v4/v5:
    # 34).  MAIN runs the script it names after an ownership change, as
    # runInventoryScript does.  0 = none.
    terms = [f"(((id) >= {lo} .and (id) < {end}) * ((id) - {lo} + {s0}))"
             for lo, end, off, s0 in vr_rows]
    anyr = ' .or '.join(f"((id) >= {lo} .and (id) < {end})" for lo, end, _o, _s in vr_rows)
    verb_slot_asm = ' + '.join(terms) + f" + ((.not ({anyr})) * $FF)"
    inv_script_var = manifest.get('inventory_script_var', 0)
    if not isinstance(inv_script_var, int) or not 0 <= inv_script_var <= 255:
        sys.exit("gen_game_limits: inventory_script_var must be a global "
                 f"1..255, or 0 for none; got {inv_script_var!r}")
    inv_script_addr = GLOBALS_BASE + 2 * inv_script_var if inv_script_var else 0
    # Text-verb labels (verb_slots.labels): a list
    # of inclusive verb-id ranges whose Name text the engine keeps, 16 B each,
    # indexed in range order.  The FIRST range is the clickable grid: verb_at
    # scans it, so it must sit in one verb_slots range (contiguous slots).
    # Later ranges are labels a template draws (MI1: the sentence verb 100 and
    # the prepositions 129..132 that getVerb names).  A bare [lo, hi] is one
    # range.
    vlabels = manifest['verb_slots'].get('labels') or []
    if vlabels and isinstance(vlabels[0], int):
        vlabels = [vlabels]
    vlabel_first, vlabel_count, vlabel_slot0, vlabel_grid = 0, 0, 0, 0
    vl_rows = []                          # (lo, end, first label index)
    for vl_lo, vl_hi in vlabels:
        if not ({*range(vl_lo, vl_hi + 1)} <= seen):
            sys.exit(f"gen_game_limits: verb_slots.labels {[vl_lo, vl_hi]} must "
                     "lie inside verb_slots.ranges")
        vl_rows.append((vl_lo, vl_hi + 1, vlabel_count))
        vlabel_count += vl_hi - vl_lo + 1
    if vl_rows:
        vl_lo, vl_end, _b = vl_rows[0]
        vlabel_first, vlabel_grid = vl_lo, vl_end - vl_lo
        if not any(lo <= vl_lo and vl_end <= end for lo, end, _o, _s in vr_rows):
            sys.exit(f"gen_game_limits: verb_slots.labels' first range "
                     f"{[vl_lo, vl_end - 1]} must lie inside ONE verb_slots "
                     "range (contiguous slots)")
        if vlabel_grid > 16:
            sys.exit("gen_game_limits: the first verb_slots.labels range holds "
                     f"{vlabel_grid} verbs; verb_at indexes at most 16")
        if vlabel_count > 32:
            sys.exit(f"gen_game_limits: {vlabel_count} verb labels; at most 32")
        vlabel_slot0 = next(vl_lo - lo + s0 for lo, end, _o, s0 in vr_rows
                            if lo <= vl_lo < end)
    # game.json "text_verb_ui": the verb ids of a text-verb interface (the
    # generic personality, src/game/pers/indy3/): sentence line, first
    # inventory row verb, rows, cells per inventory column, scroll arrows.
    # Absent = 0 (a personality that needs them #errors).
    tvu = manifest.get('text_verb_ui') or {}
    tv = {k: int(tvu.get(k, 0)) for k in ('sentence_verb', 'inv_first_verb',
                                          'inv_rows', 'inv_cols',
                                          'inv_up_verb', 'inv_down_verb')}
    # sentence_clickable: a click on the sentence line's row is the
    # sentence verb (Zak's SC_011 runs the sentence on verb 100).
    tv['sentence_click'] = 1 if tvu.get('sentence_clickable') else 0
    # saved_verbs_repaint: saveVerbs/restoreVerbs redraw the strip (a saved
    # grid verb counts as not shown in ui_verbs_changed's compare).
    tv['saved_repaint'] = 1 if tvu.get('saved_verbs_repaint') else 0
    if tvu:
        if tv['inv_rows'] != lim['visible_inv']:
            sys.exit(f"gen_game_limits: text_verb_ui.inv_rows {tv['inv_rows']} "
                     f"!= limits.visible_inv {lim['visible_inv']}")
        for k in ('sentence_verb', 'inv_up_verb', 'inv_down_verb'):
            if tv[k] not in seen:
                sys.exit(f"gen_game_limits: text_verb_ui.{k} {tv[k]} is not in "
                         "verb_slots.ranges")
        inv_ids = range(tv['inv_first_verb'], tv['inv_first_verb'] + tv['inv_rows'])
        if not set(inv_ids) <= seen or not any(lo <= inv_ids[0] and inv_ids[-1] < end
                                               for lo, end, _o, _s in vr_rows):
            sys.exit("gen_game_limits: text_verb_ui inventory verbs "
                     f"{list(inv_ids)} must lie inside ONE verb_slots range")
    tv_h = ''.join(f"#define GAME_TV_{k.upper():<15} {v}\n" for k, v in tv.items())
    tv_inc = ''.join(f"GAME_TV_{k.upper():<15} = {v}\n" for k, v in tv.items())
    # The label store sits at a FIXED address at the top of HIRAM, just below
    # DLG_DYN_TEXT ($FE00), because Bank 17 writes it (VerbOps text inline,
    # step 5): HIRAM (the cc65 BSS) is cut to end where it starts.
    VERB_LABELS_END = 0xFE00
    verb_labels_addr = VERB_LABELS_END - 16 * vlabel_count
    # HIRAM's start is read from the linker config, the one place it is set:
    # the fixed per-actor block below it ($F800-$F83F, romcall.h) moved it off
    # $F800 on 2026-10-21, and a second hardcoded copy here would have let the
    # cap and the start disagree silently.
    cfg_txt = (gp.root / 'src' / 'c64_4000.cfg').read_text()
    m_hiram = re.search(r'^\s*HIRAM:[^;]*start\s*=\s*\$([0-9A-Fa-f]+)', cfg_txt, re.M)
    if not m_hiram:
        sys.exit("gen_game_limits: no `HIRAM: ... start = $XXXX` in src/c64_4000.cfg")
    hiram_start = int(m_hiram.group(1), 16)
    # Whole-game object-state bitset (game/objbits.s, SAV_VERSION 10): one
    # "drawn" bit per object whose state lives in the per-room EXT2 side
    # table — identity ids [max_objects, OBJBITS_ID_END) and pool ids
    # CLASS_POOL_BASE + [OBJBITS_POOL_LO, max_objects).  SCUMM keeps every
    # object's state game-wide; EXT2 is cleared per room, so the room change
    # writes it back into these bits and the next entry re-seeds EXT2 from
    # them.  Laid out from the WHOLE-GAME defs so every cart (and a seam save)
    # agrees on it.  It sits at a fixed address just below the verb label
    # store, carved off the top of HIRAM (MAIN-only RAM under the KERNAL).
    _mo = lim['max_objects']
    ident_ids = [e['id'] for e in raw_defs if _mo <= e['id'] < CLASS_POOL_BASE]
    pool_sids = [e['id'] - CLASS_POOL_BASE for e in raw_defs
                 if CLASS_POOL_BASE <= e['id'] < CLASS_POOL_BASE + _mo]
    objbits_id_end = max(ident_ids) + 1 if ident_ids else _mo
    objbits_pool_lo = min(pool_sids) if pool_sids else _mo
    objbits_ident = objbits_id_end - _mo
    objbits_pool = _mo - objbits_pool_lo
    objbits_bytes = (objbits_ident + objbits_pool + 7) // 8
    # Opt-in per game (limits.object_state_bits): the bits come out of HIRAM,
    # so a game turns it on once its BSS is known to fit what is left.
    if not lim.get('object_state_bits', False):
        objbits_bytes = 0
    if objbits_bytes > 255:
        sys.exit(f"gen_game_limits: the object-state bitset needs "
                 f"{objbits_bytes} B; game/objbits.s indexes it with one byte")
    objbits_addr = verb_labels_addr - objbits_bytes
    # Objects the original starts in a nonzero state whose state lives in the
    # bitset (identity ids, pool ids) get their bit at boot too, as the compact
    # ones get obj_state[] above: the bits power up zero, so the Mars hostel's
    # outer door 449 and Mars door 463 (DOBJ state 1, open) started closed and
    # the girls could not get in to mend the fuse (Zak).  An id
    # in the identity range that no def names keeps its SCUMM id (the bit is
    # reserved for it either way).  Same (address, byte) table as above.
    # Opt-in (limits.object_state_bits_boot): MI1 has one such object (711)
    # and its carts stay as replay-verified until someone checks it.
    if objbits_bytes and lim.get('object_state_bits_boot', False):
        _bits = {}
        _rid_of = {e['scumm_id']: e['id'] for e in raw_defs if 'scumm_id' in e}
        try:
            import xml.etree.ElementTree as _ET
            for _e in _ET.parse(str(gp.dobj_xml)).getroot().findall('object-entry'):
                _sid = int(_e.find('id').text) - 1      # extractor off-by-one
                _st = _e.find('owner')                  # genuine state (swap)
                if _sid < 1 or _st is None or int(_st.text) & 0x0F == 0:
                    continue
                _rid = _rid_of.get(_sid, _sid if _sid >= _mo else None)
                if _rid is None:
                    continue
                if _mo <= _rid < objbits_id_end:
                    _b = _rid - _mo
                elif 0 <= _rid - CLASS_POOL_BASE - objbits_pool_lo < objbits_pool:
                    _b = objbits_ident + _rid - CLASS_POOL_BASE - objbits_pool_lo
                else:
                    continue
                _bits[_b >> 3] = _bits.get(_b >> 3, 0) | (1 << (_b & 7))
        except (FileNotFoundError, OSError):
            pass
        for _i, _v in sorted(_bits.items()):
            obj_boot_seeds += (f'        .word ${objbits_addr + _i:04X}\n'
                               f'        .byte ${_v:02X}\n')
        boot_states += [None] * len(_bits)      # counted in the seed total
        # The persistent overlay (gfx/conv_persist.s) answers getState for its
        # allowlisted ids from PERSIST_VAL, ahead of EXT2 and the bits, and
        # PERSIST_VAL powers up zero too: the Mars door 463 (read literally by
        # room 27's LS_205, so listed) stayed "closed" to its own Walk-to
        # while drawn and seeded open.  Seed its slot as well.
        # The slot order is build_crt's own scan; build_crt re-derives these
        # seeds and fails if they disagree (persist_boot_seeds).
        for _addr, _st in persist_boot_seeds(gp, _mo, args.cart):
            obj_boot_seeds += f'        .word ${_addr:04X}\n        .byte {_st}\n'
            boot_states.append(None)
    if len(boot_states) * 3 > 255:
        sys.exit(f"gen_game_limits: {len(boot_states)} boot object seeds; "
                 f"vm_fetch.s walks them with one index byte (max 85)")
    # Hub carts: the whole-game object store (game/objstore.s), one byte per
    # object whose id another cart reuses.
    objstore_bytes, objstore_base, objstore_ids = 0, 0, []
    if lim.get('object_cart_plan'):
        _plan = lim['object_cart_plan']
        _store = object_store_layout(raw_defs, _plan)
        objstore_bytes = sum(len(v) for v in _store.values())
        _me = _plan.get('aliases', {}).get(args.cart, args.cart)
        for _c, _ids in _store.items():
            if _c == _me:
                objstore_ids = _ids
                break
            objstore_base += len(_ids)
        else:
            objstore_base = 0
        if objstore_bytes > 255 or len(objstore_ids) > 128:
            sys.exit(f"gen_game_limits: object store {objstore_bytes} B, "
                     f"{len(objstore_ids)} ids here: game/objstore.s indexes both with one byte")
    objstore_addr = objbits_addr - objstore_bytes
    # setObjectName's table (game/name_override.s).  Opt-in per game
    # (limits.object_names): "bytes" sizes a packed table of {id, text, NUL}
    # entries that a room change prunes to the carried items, as ScummVM does,
    # and "saved" puts it in MAIN and in every save, so a carried item keeps
    # its new name across a cart swap.  Without it (0) a game keeps the old
    # four 31-char slots, unsaved.
    _names = lim.get('object_names', {})
    name_table_bytes = int(_names.get('bytes', 0))
    name_table_saved = 1 if _names.get('saved', False) else 0
    if name_table_bytes and not 34 <= name_table_bytes <= 255:
        sys.exit(f"gen_game_limits: object_names.bytes {name_table_bytes}: "
                 "must hold one 31-char name (34 B) and fit an 8-bit index (255)")
    if name_table_saved and not name_table_bytes:
        sys.exit("gen_game_limits: object_names.saved needs object_names.bytes")
    hiram_size = objstore_addr - hiram_start
    vlabel_c = '0xFF'
    for lo, end, base in reversed(vl_rows):
        vlabel_c = f"((id) >= {lo} && (id) < {end} ? (id) - {lo} + {base} : {vlabel_c})"
    vl_terms = [f"(((id) >= {lo} .and (id) < {end}) * ((id) - {lo} + {base}))"
                for lo, end, base in vl_rows]
    vl_any = ' .or '.join(f"((id) >= {lo} .and (id) < {end})" for lo, end, _b in vl_rows)
    vlabel_asm = (' + '.join(vl_terms) + f" + ((.not ({vl_any})) * $FF)"
                  if vl_rows else '$FF')
    vlabel_rows = '\n'.join(f"    .byte {lo:3d}, {end:3d}, {base:3d}    ; verbs {lo}..{end - 1} -> labels {base}.."
                            for lo, end, base in vl_rows) or '    ; none'
    # Per label index: its verb id and verb-table slot (a text-verb
    # personality that draws / hit-tests EVERY labelled verb, not just the
    # grid, walks these; the label store itself is indexed the same way).
    def _slot_of(v):
        return next(v - lo + s0 for lo, end, _o, s0 in vr_rows if lo <= v < end)
    vlabel_verbs = [v for lo, end, _b in vl_rows for v in range(lo, end)]
    vlabel_slots = [_slot_of(v) for v in vlabel_verbs]
    vlabel_verb_rows = ('    .byte ' + ', '.join(f"{v:3d}" for v in vlabel_verbs)
                        if vlabel_verbs else '    ; none')
    vlabel_slot_rows = ('    .byte ' + ', '.join(f"{v:3d}" for v in vlabel_slots)
                        if vlabel_slots else '    ; none')
    vlabel_verb_list = '{' + ', '.join(str(v) for v in vlabel_verbs) + '}' if vlabel_verbs else '{0}'
    verb_save_restore = 1 if manifest['verb_slots'].get('save_restore') else 0
    vlabel_slot_list = '{' + ', '.join(str(v) for v in vlabel_slots) + '}' if vlabel_slots else '{0}'
    # Who owns the UI strip (rows 18-24) across scenes and room changes
    # (plan M5.8): "engine" (MI1: hidden at a cutscene start, redrawn after)
    # or "script" (Loom: the cutscene/entry hook scripts hide and redraw it,
    # as in ScummVM, which never clears the verb screen itself).
    # "verbs" (MI1) is "engine" minus the cutscene wipe: the
    # engine still draws the strip from the verb table, but the scripts decide
    # what a cutscene hides (saveVerbs), so it needs save_restore.
    ui_strip = manifest.get('ui_strip', 'engine')
    if ui_strip not in ('engine', 'script', 'verbs'):
        sys.exit(f"gen_game_limits: ui_strip must be 'engine', 'script' or 'verbs', got {ui_strip!r}")
    ui_strip_script = 1 if ui_strip == 'script' else 0
    ui_strip_verbs = 1 if ui_strip == 'verbs' else 0
    if ui_strip_verbs and not verb_save_restore:
        sys.exit("gen_game_limits: ui_strip 'verbs' needs verb_slots.save_restore "
                 "(the scripts hide verbs with saveVerbs)")
    # Labels in the game's own charset (plan M5.4/M5.5): OP_PRINT_GLYPH /
    # OP_DRAW_BOX and their renderer share MAINCALL vector 7 with the image
    # verbs (game/ui_verbimg.s), so they need image verbs.
    label_font = 1 if manifest.get('label_font') else 0
    # Proportional UI-panel font: game.json
    # "ui_font" names a text font in the game's data dir (tools/graphics/gen_ui_font.py);
    # rom_bmptext_string then draws with gfx/proptext.s (Bank 4).
    # The FILE is a recipe asset (the hand-drawn font, plan M6): the topmost
    # recipe's copy, else the default drafted from the game's charset into
    # build/<game>/ (provenance step ui_font_default).  Emitted absolute.
    _uf = gp.ui_font_path()
    ui_font_txt = str(_uf) if _uf else ''
    ui_font = 1 if ui_font_txt else 0
    # game.json "ui_font_verbs": false keeps the verb panel (verbs and the
    # sentence line) in the fixed font while talk text, dialogue choices and
    # labels use the proportional one (MI2: the original's verbs are larger
    # than its dialogue).  The panel's colour carries bit 6, which
    # rom_bmptext_string reads as "fixed renderer" and clears.
    ui_font_fixed_verbs = 1 if (ui_font and manifest.get('ui_font_verbs') is False) else 0
    # Cursor sprite (plan M5.6): sprite 0, 24x21 hires, its hotspot in sprite
    # pixels (= SCUMM pixels horizontally).  game.json "cursor":
    # {"charset": N, "glyph": G, "hotspot": [x, y]} builds it from a charset
    # glyph, as Loom's cursorCommand SetCursorImg does (ScummVM
    # redefineBuiltinCursorFromChar); no key = SCUMM64's crosshair.
    cursor_bytes, cursor_hot = cursor_sprite(gp, manifest.get('cursor'))
    # Keyboard to the input script's area 4 (plan M5.7): the personality
    # provides ui_poll_keys (pers/<id>/ui_click.s for Loom).
    key_input = 1 if manifest.get('key_input') else 0
    # WaitForActor(ego) also holds for a QUEUED walkActorToObject(ego)
    # (ScummVM sets the actor moving inside the opcode).  Per game; both
    # MI1 and Loom set it (their sentence scripts walk, wait, then measure).
    wait_queued_walkobj = 1 if manifest.get('wait_for_queued_walkobj') else 0
    # Message text (plan M5.9), game.json "text":
    #   wrap_column  the runtime breaks a line at its first space at or past
    #                this column (MI1: 25, SCUMM64's stand-in for v4/v5
    #                addLinebreaks).  v3 has no auto wrap, so Loom sets 40
    #                and the converter pre-breaks only the lines that do not
    #                fit (scumm2mi64.util.wrap_message).
    #   charinc_var  SCUMM var holding VAR_CHARINC: the dismiss timer becomes
    #                ScummVM's 60 + len * VAR_CHARINC jiffies.  0 = SCUMM64's
    #                fixed timer.
    #   narrator_charinc  VAR_CHARINC for NARRATOR lines only (actor-255
    #                prints, Pos()-carrying captions): their dismiss timer is
    #                ScummVM's 60 + len * this, uncapped, so a cutscene
    #                caption stays up while the script's own delay runs (MI1's
    #                SC_117/118 "Meanwhile" cards).  Speech keeps SCUMM64's fixed
    #                timer.  0 = off.  MI1 never writes VAR_CHARINC, so the
    #                value is ScummVM's resetScummVars default, 4.
    #   position     which parts of SCUMM's slot-0 text position the engine
    #                honours: "none" (row 1,
    #                screen-centred; the default), "pos" (Pos/Center/Left),
    #                "overhead_x" (+ the speaker's X) or "overhead" (+ the
    #                speaker's Y).
    # SCUMM64's F5 menu loads without passing through the game's own save
    # screen (plan M9.3).  game.json "menu_load".zero_vars: the globals that
    # screen leaves at 0, zeroed after a menu load so the room re-entry runs
    # the game's own restore (Loom: Var[100] = 0 makes SC_14 redraw the
    # distaff, as ScummVM does after a GMM load, scumm.cpp ~3690).
    menu_load_zero = [int(v) for v in manifest.get('menu_load', {}).get('zero_vars', [])]
    menu_load_fixup = ''.join(
        f' POKE(0x{0xCC20 + 2 * v:04X}u, 0); POKE(0x{0xCC21 + 2 * v:04X}u, 0);'
        for v in menu_load_zero)
    # game.json "menu_resume": closing SCUMM64's F5 menu without a load.  The
    # menu draws over the UI strip; a game whose scripts own the strip
    # (ui_strip "script") gets it cleared, then this script re-run to paint
    # it back: {"script": N, "arg_var": V} starts global N with Var[V] as its
    # one argument when Var[V] != 0 (Loom: SC_18(Var[100]), the distaff,
    # which records in Var[100] what it drew and SC_19 zeroes on hiding it).
    menu_resume = manifest.get('menu_resume') or {}
    menu_resume_script = int(menu_resume.get('script', 0))
    menu_resume_fixup = ''
    if menu_resume_script:
        _rv = int(menu_resume['arg_var'])
        _a0, _a1 = manifest.get('global_space', {}).get('arg_staging', [20, 25])
        _va = 0xCC20 + 2 * _rv
        menu_resume_fixup = (
            f' if (PEEK(0x{_va:04X}u) | PEEK(0x{_va + 1:04X}u)) {{'
            f' POKE(0x{0xCC20 + 2 * _a0:04X}u, PEEK(0x{_va:04X}u));'
            f' POKE(0x{0xCC21 + 2 * _a0:04X}u, PEEK(0x{_va + 1:04X}u));'
            + ''.join(f' POKE(0x{0xCC20 + 2 * g:04X}u, 0); POKE(0x{0xCC21 + 2 * g:04X}u, 0);'
                      for g in range(_a0 + 1, _a1))
            + f' rom_vm_start_global_script_nested({menu_resume_script}); }}')
    text_cfg = manifest.get('text', {})
    text_wrap_col = int(text_cfg.get('wrap_column', 25))
    text_charinc_var = int(text_cfg.get('charinc_var', 0))
    text_narrator_charinc = int(text_cfg.get('narrator_charinc', 0))
    if not 0 <= text_narrator_charinc <= 15:
        sys.exit(f"gen_game_limits: text.narrator_charinc {text_narrator_charinc} not in 0..15")
    # VAR_CHARINC jiffies per char in 1/8 PAL frames (gfx/bmptext_timer.s).
    text_narrator_frac8 = (text_narrator_charinc * 50 * 8 + 30) // 60
    if not 1 <= text_wrap_col <= 40:
        sys.exit(f"gen_game_limits: text.wrap_column {text_wrap_col} not in 1..40")
    text_position_modes = ('none', 'pos', 'overhead_x', 'overhead')
    text_position_name = text_cfg.get('position', 'none')
    if text_position_name not in text_position_modes:
        sys.exit(f"gen_game_limits: text.position {text_position_name!r} not in "
                 f"{text_position_modes}")
    text_position = text_position_modes.index(text_position_name)
    # "overhead" (stage 4) places a line by SCUMM's VAR_V5_TALK_STRING_Y
    # rule; which global that is, is a dialect fact (v4/v5: 54).
    talk_y_var = text_cfg.get('talk_y_var')
    if text_position >= 3 and not (isinstance(talk_y_var, int)
                                   and 0 < talk_y_var <= 255):
        sys.exit("gen_game_limits: text.position \"overhead\" needs "
                 "text.talk_y_var (VAR_V5_TALK_STRING_Y's slot, v4/v5: 54)")
    talk_y_addr = GLOBALS_BASE + 2 * talk_y_var if text_position >= 3 else 0
    # actorOps Palette -> the NPC sprite's per-sprite colour (game.json
    # "actor_palette"; docs/known_limitations.md "Actor palette").  Off: the
    # converter drops every Palette op and the VM/renderer code compiles out.
    actor_palette = 1 if manifest.get('actor_palette') else 0
    # game.json "ego_silhouette" {"colours": [EGA indices]}: the ego's
    # significant costume colours.  When actorOps Palette maps ALL of them to
    # one colour (Loom SC_32), the ego is drawn as a silhouette in it
    # (vm/vm_fetch.s ao_ego_palette, game/sprite_rom.s _ego_silhouette).
    sil = manifest.get('ego_silhouette')
    ego_silhouette = 1 if sil else 0
    ego_sil_mask = 0
    for c in (sil or {}).get('colours', []):
        if not 0 <= int(c) < 16:
            sys.exit(f"gen_game_limits: ego_silhouette colour out of range: {c}")
        ego_sil_mask |= 1 << int(c)
    if sil and bin(ego_sil_mask).count('1') < 2:
        sys.exit("gen_game_limits: ego_silhouette needs 2+ colours (one would "
                 "turn the ego into a silhouette on an identity remap)")
    # Runtime limb compositor (docs/archive/design_runtime_limb_compositor.md): on
    # when the game declares composited costumes.  Off: game/lc_draw.s is not
    # linked and game.c's hook compiles out.
    limb_comp = 1 if gp.limb_compositor_decl.exists() else 0
    if xnpc and limb_comp:
        raise SystemExit('game.json limits.extra_npc_sprites: the limb compositor '
                         'owns sprite blocks 45/46 ($0B40-$0BBF)')
    # Full-size characters: sprites 1-3 the ego, 4-7
    # the NPC slots, blocks 45/46 its third cell.
    tall = 1 if manifest.get('tall_sprites') else 0
    if tall:
        for on, what in ((xnpc, 'limits.extra_npc_sprites'), (limb_comp, 'limb_compositor.json'),
                         (manifest.get('sprite_ink_pairs'), 'sprite_ink_pairs'),
                         (manifest.get('ego_silhouette'), 'ego_silhouette')):
            if on:
                raise SystemExit(f'game.json tall_sprites: not together with {what} '
                                 f'(the combination is not supported)')
    # Sprite NPCs play their talk chores (game.json "sprite_talk_anims").
    # Off: npc_chore_tick ignores
    # talk posts, so no pooled sprite gestures with frames nobody curated.
    sprite_talk = 1 if manifest.get('sprite_talk_anims') else 0
    # Input menus (game.json dialect "input_menu", MI2 room 32): dialogue
    # choices that are plain verbs of the room's input script.  0 compiles
    # the engine side out (game/dlg_cmd.s, game.c, vm_rom.c).
    input_menu = 1 if manifest.get('dialect', {}).get('input_menu') else 0
    # Dialogue choice menus (game.json dialect "dialogue_menu", default on).
    # False compiles the menu out (ui_core.c renderer + commits, their
    # handle_input.s / dbg_keys.s branches; dlg_try_draw_options becomes a
    # no-op) -- ~0.75 KB MAIN + ~0.7 KB HICODE for a game whose scripts never
    # open one (Loom).  Refused while any converted script still emits a
    # DIALOGUE_* opcode (tools/checks/check_dialogue_menu.py): that script would
    # wait forever for a choice nobody can make.
    dialogue_menu = 0 if manifest.get('dialect', {}).get('dialogue_menu') is False else 1
    if not dialogue_menu:
        from check_dialogue_menu import scan as _dlg_scan
        _hits, _n = _dlg_scan(str(gp.manifest_path.parent))
        if _hits:
            sys.exit(f"gen_game_limits: dialect dialogue_menu is false but "
                     f"{len(_hits)} converted script site(s) open a dialogue "
                     f"menu, e.g. {_hits[0]} (tools/checks/check_dialogue_menu.py)")
        if not _n:
            print("gen_game_limits: dialogue_menu false, no converted scripts "
                  "to check yet (make derived)", file=sys.stderr)
    # In-bitmap labels (print 254) placed by variables and/or holding a
    # message template (game.json dialect "label_var_pos", MI2 room 80's bone
    # song): OP_PRINT_AT col $FE pops x, y; msg $FE draws STRING_LOAD_BUF.
    label_var_pos = 1 if manifest.get('dialect', {}).get('label_var_pos') else 0
    # doSentence with variable operands (game.json dialect
    # "do_sentence_continues", v5 MI2): the converter stages the sentence
    # globals and emits the bare OP_DO_SENTENCE, which stopped the caller.
    # ScummVM's o5_doSentence queues and returns; with the flag the caller
    # continues (vm_rom.c).  MI1's v4 scripts keep the old stop.
    # dialect "verb_new_existing_noop" (ScummVM o5_verbOps, FM-Towns v3): New()
    # on a verb that exists and is not saved changes nothing.
    # dialect "sentence_stack" (ScummVM _sentence[]): doSentence pushes, the
    # last pushed runs first, and only while no unfrozen sentence script runs.
    # SENT_STACK = {count, 5 entries of verb + obj1 u16 + obj2 u16}, the last
    # VMSTATE block (vm/vm_main_state.s); the mailbox $19C3 is the sixth.
    sentence_stack = 1 if manifest.get('dialect', {}).get('sentence_stack') else 0
    if sentence_stack and not manifest.get('dialect', {}).get('do_sentence_continues'):
        sys.exit("gen_game_limits: dialect sentence_stack needs do_sentence_continues")
    sent_stack_addr = ego_bound_addr + (100 if ego_dynamic else 0)
    # dialect "wait_sentence_in_cutscene": waitForSentence does not also wait
    # for cutscenes to end (vm_rom.c WAIT_SENTENCE_SUBOP; ScummVM).
    wait_sentence_cs = 1 if manifest.get('dialect', {}).get('wait_sentence_in_cutscene') else 0
    verb_new_noop = 1 if manifest.get('dialect', {}).get('verb_new_existing_noop') else 0
    do_sentence_cont = 1 if manifest.get('dialect', {}).get('do_sentence_continues') else 0
    # dialect.chain_local_renames: a room-local chainScript(N) renames its
    # slot to N, as ScummVM's chainScript replaces the slot's script number
    # (vm_rom.c OP_CHAIN_LOCAL looks N up in the bundle's LS table).  Zak's
    # plane: LS_209 chains to the landing LS_201, which stopScript(209)s --
    # without the rename it stopped itself before endCutscene and the load.
    chain_local_rename = 1 if manifest.get('dialect', {}).get('chain_local_renames') else 0
    # dialect.state_read_nibble: getState answers state & $0F (ScummVM's 0..15)
    # instead of & $1F.  Bit 4 is conv_set_state.s's "redundant hide" tag (a
    # state-0 write to a hidden object), added after the $1F mask; with $1F a
    # tagged object reads 16 (Zak room 11: LS_200 zeroes the lavatory sign 248,
    # and the door's LS_217 then answered "It's occupied").  Other games keep
    # $1F until their replays gate the change.
    state_read_mask = 0x0F if manifest.get('dialect', {}).get('state_read_nibble') else 0x1F
    # Default talk chores (ScummVM Actor::initActor): start 4 / stop 5 for
    # v3-v5, swapped to 5/4 by Actor_v2 for v1-v2.  A dialect fact, not a game
    # fact — derived from the SCUMM version so the engine names neither.
    scumm_version = int(manifest['scumm_version'])  # REQUIRED
    talk_start_default, talk_stop_default = (5, 4) if scumm_version <= 2 else (4, 5)
    cursor_rows = '\n'.join(
        '        .byte ' + ', '.join(f'${b:02X}' for b in cursor_bytes[i:i + 8])
        for i in range(0, 64, 8))
    if label_font and not image_verbs:
        sys.exit("gen_game_limits: label_font needs verb_slots.image_verbs "
                 "(the renderer shares the image-verb service vector)")
    vt_addr = {f: VERB_TABLE_BASE + i * slot
               for i, f in enumerate(('FLAGS', 'X', 'Y', 'TEXT'))}
    # Text-verb games keep a per-verb hi colour, as ScummVM does
    # (VerbSlot::hicolor; MI1: grid 14, inventory 13, arrows 9): a fifth array
    # after TEXT, highlighting the verb under the cursor.
    # Image-verb games (Loom, 53 slots) keep the four.
    if vlabel_count:
        if 5 * slot > VERB_TABLE_END - VERB_TABLE_BASE:
            sys.exit(f"gen_game_limits: {slot} verb slots leave no room for the "
                     f"per-verb hi colour (5 arrays in ${VERB_TABLE_BASE:04X}-"
                     f"${VERB_TABLE_END - 1:04X})")
        vt_addr['HICOLOR'] = VERB_TABLE_BASE + 4 * slot
    vt_hicolor_h = (f"#define VERB_TABLE_HICOLOR 0x{vt_addr['HICOLOR']:04X}u\n"
                    if 'HICOLOR' in vt_addr else '')
    vt_hicolor_inc = (f"VERB_TABLE_HICOLOR = ${vt_addr['HICOLOR']:04X}\n"
                      if 'HICOLOR' in vt_addr else '')
    verb_rows = '\n'.join(
        f"    .byte {lo:3d}, {end:3d}, {off:3d}    ; ids {lo}..{end - 1} -> "
        f"slots {s}..{s + end - lo - 1}"
        for lo, end, off, s in vr_rows)

    # Rooms whose scripts call createBoxMatrix() — the only rooms where a
    # setBoxFlags lock also gates PATHFINDING (see the walkbox BFS note in
    # the .inc below and tools/unpack/extract_box_matrix_rooms.py).  Hard error on a
    # missing file: an empty list would silently un-gate the layout rooms.
    bmr_path = gp.manifest_path.parent / 'box_matrix_rooms.json'
    if not bmr_path.exists():
        sys.exit(f"gen_game_limits: {bmr_path} missing — run "
                 f"tools/unpack/extract_box_matrix_rooms.py (regenerate_scripts.sh "
                 f"does this).  Without it the walkbox BFS cannot tell which "
                 f"rooms rebuild their box matrix.")
    with open(bmr_path) as f:
        bmr = sorted(set(json.load(f).get('box_matrix_rooms', [])))
    if any(not (1 <= r <= 254) for r in bmr):
        sys.exit(f"gen_game_limits: box_matrix_rooms out of range: {bmr}")
    bmr_rows = '\n'.join(f"    .byte {r:3d}    ; room {r}" for r in bmr)
    bmr_rows = (bmr_rows + '\n' if bmr_rows else '') + "    .byte 0      ; end"

    # game.json "walk_snap_rooms": rooms where a walk to a point just off the
    # boxes goes to the nearest point on them (gfx/walkbox_asm.s @bfs_failed).
    wsr = sorted(set(gp.manifest().get('walk_snap_rooms', {}).get('rooms', [])))
    if any(not (1 <= r <= 254) for r in wsr):
        sys.exit(f"gen_game_limits: walk_snap_rooms out of range: {wsr}")
    wsr_rows = '\n'.join(f"    .byte {r:3d}    ; room {r}" for r in wsr)
    wsr_rows = (wsr_rows + '\n' if wsr_rows else '') + "    .byte 0      ; end"

    h = out_dir / 'game_limits.h'
    h.write_text(f"""/* {banner} */
#ifndef GAME_LIMITS_H
#define GAME_LIMITS_H

#define MAX_OBJECTS         {lim['max_objects']}
/* Object ids below this are the same on every cart; [STABLE, MAX) are the
 * writing cart's own (game.json limits.object_ids per_cart) and the seam's
 * state-only load clears them.  = MAX_OBJECTS for whole-game ids. */
#define GAME_STABLE_OBJECTS {stable_end}
#define COMPACT_ID_BASE     {lim.get('compact_id_base', 20)}
#define MAX_INVENTORY       {lim['max_inventory']}
#define VISIBLE_INV         {lim['visible_inv']}
#define PACKED_BIT_VAR_BASE {bit_var_base}
/* Text-verb interface ids (game.json "text_verb_ui"; 0 = not declared). */
{tv_h}
/* Reserved-global placement (game.json "global_space"; converter side:
 * tools/convert/scumm2mi64/global_space.py).  Slot numbers, and Var[] cell
 * addresses for the byte-poked ones. */
#define GS_VIRT_MOUSE_X_SLOT  {gs_mouse_x}
#define GS_VIRT_MOUSE_Y_SLOT  {gs_mouse_y}
#define GS_LDROOM_VAR_SCRATCH {gs_ldroom_scratch}
#define GS_DLG_SLOT_ADDR      0x{gs_dlg_addr:04X}u  /* Var[{gs_dlg_slot}] */
#define GS_VERB_MAILBOX_ADDR  0x{gs_verb_addr:04X}u  /* Var[{gs_verb_mailbox}] */
/* Engine cursor-visibility refcount (plan M3.1): the game's own
 * VAR_CURSORSTATE where the dialect has one (v4/v5), else an engine-owned slot. */
#define GS_CURSORSTATE_ADDR   0x{gs_cursor_addr:04X}u  /* Var[{gs_cursor_state}] */
/* Engine user-input refcount (ScummVM _userPut): the game's own VAR_USERPUT
 * where the dialect has one, else an engine-owned slot.  Cutscene clicks are
 * accepted only while it is > 0 (handle_input). */
#define GS_USERPUT_ADDR       0x{gs_userput_addr:04X}u  /* Var[{gs_userput}] */
/* Print-time snapshot of the last written global for %d text expansion
 * (vm_rom.c PRINT handlers -> bmptext_font.s var_to_digits); engine-private. */
#define PRINT_CAPTURE_ADDR    0x{gs_print_capture_addr:04X}u  /* Var[{gs_print_capture}] */
/* VAR_TALK_ACTOR: the current speaker (255 = narrator / none), set by every
 * slot-0 print and by the end of an actor's line (ScummVM setTalkingActor /
 * stopTalk).  0 = the game has no reader; the writes compile out. */
#define GS_TALK_ACTOR_ADDR    0x{gs_talk_actor_addr:04X}u  /* Var[{gs_talk_actor}] */

/* VAR_SOUNDRESULT: where OP_SOUND_KLUDGE answers iMUSE queries.  0 = the game
 * has no soundKludge; the opcode and its body compile out. */
#define GS_SOUND_RESULT_ADDR  0x{gs_sound_result_addr:04X}u  /* Var[{gs_sound_result}] */

/* The game's OWN live sentence globals (game.json "sentence_vars"; 0 = none).
 * The engine mirrors doSentence args into verb/obj1/obj2 and re-dispatches
 * them for bare OP_DO_SENTENCE; after a sentence dispatch it resets verb =
 * default_verb and clears obj1/obj2/awaiting/remembered_verb (what MI1's
 * SC_011 does on the paths SCUMM64's dispatch short-circuits); hover_obj is
 * cleared at room change.  Each write is compiled out when its slot is 0. */
#define GS_SENT_VERB_ADDR            0x{sent_addr['verb']:04X}u
#define GS_SENT_OBJ1_ADDR            0x{sent_addr['obj1']:04X}u
#define GS_SENT_OBJ2_ADDR            0x{sent_addr['obj2']:04X}u
#define GS_SENT_AWAITING_ADDR        0x{sent_addr['awaiting']:04X}u
#define GS_SENT_DEFAULT_VERB_ADDR    0x{sent_addr['default_verb']:04X}u
#define GS_SENT_HOVER_ADDR           0x{sent_addr['hover_obj']:04X}u
#define GS_SENT_REMEMBERED_VERB_ADDR 0x{sent_addr['remembered_verb']:04X}u

/* Verb table layout v2 (plan M5.1; romcall.h VERB_TABLE_BASE): four arrays of
 * GAME_VERB_SLOT_COUNT bytes from $1460. */
#define GAME_VERB_SLOT_COUNT {slot}
/* Image verbs (verb_slots.image_verbs, plan M5.1): 1 links game/ui_verbimg.s
 * as MAINCALL vector 7 and makes OP_VERB_OPS call it after every sub-op. */
#define GAME_HAS_IMAGE_VERBS {image_verbs}
/* Text and image verbs in one panel (verb_slots.mixed_verbs; v5, MI2). */
#define GAME_VERB_MIXED {mixed_verbs}
/* Rooms over 255 messages, table maybe in the next bank (limits.room_msg_wide). */
#define GAME_ROOM_MSG_WIDE {room_msg_wide}
/* A room script's print ignores the cross-room latch (v5; vm_rom.c). */
#define GAME_XROOM_BY_SLOT_BANK {xroom_by_slot_bank}
/* Text-verb labels (verb_slots.labels): verb ids
 * FIRST .. FIRST+COUNT-1 keep their VerbOps Name text in verb_labels[]
 * (game/ui_core.c), 16 B each.  COUNT 0 = no labels. */
#define GAME_VERB_LABEL_FIRST {vlabel_first}
#define GAME_VERB_LABEL_COUNT {vlabel_count}
/* Labels in the first (clickable grid) range; verb id -> label index. */
#define GAME_VERB_LABEL_GRID {vlabel_grid}
/* The ego sprite's third ink (game.json ego.spr; the bake uses the same one). */
#define GAME_EGO_SPR {ego_spr}
/* The ego's LOWER sprite ink ($D029); = GAME_EGO_SPR unless ego.spr is a pair. */
#define GAME_EGO_SPR_LO {ego_spr_lo}
/* Per-half sprite inks (game.json "sprite_ink_pairs"): the pool's ink byte
 * carries the lower ink in its high nibble (0 = same); docs/
 * plan_sprite_budget_fourth_colour.md.  0 = one ink per actor, code out. */
#define GAME_SPR_PAIRS {spr_pairs}
/* The shared sprite inks $D025/$D026 (game.json "sprite_shared_inks"). */
#define GAME_SPR_MC0 {spr_mc0}
#define GAME_SPR_MC1 {spr_mc1}
/* The label store (game/verb_labels.s): GAME_VERB_LABEL_COUNT x 16 B at a
 * fixed address at the top of HIRAM, written by Bank 17 (VERB_TEXT_INLINE). */
#define VERB_LABELS_ADDR 0x{verb_labels_addr:04X}u
/* Whole-game object-state bitset (game/objbits.s; see game_limits.inc). */
#define OBJBITS_ADDR  0x{objbits_addr:04X}u
#define OBJBITS_BYTES {objbits_bytes}
#define NAME_TABLE_BYTES {name_table_bytes}   /* 0 = the old 4-slot setObjectName table */
#define GAME_VERB_LABEL(id) {vlabel_c}
/* Verb-table slot of verb GAME_VERB_LABEL_FIRST; the grid's labelled verbs
 * occupy GAME_VERB_LABEL_GRID contiguous slots from here. */
#define GAME_VERB_LABEL_SLOT0 {vlabel_slot0}
/* Per label index (0..COUNT-1): the verb id and its verb-table slot, for a
 * personality that draws / hit-tests every labelled verb (initializers). */
#define GAME_VERB_LABEL_VERB_LIST {vlabel_verb_list}
/* saveVerbs/restoreVerbs (game.json verb_slots.save_restore): OP_SAVE_VERBS
 * is compiled into Bank 17 and each verb's save id lives in the high nibble
 * of VERB_TABLE_HICOLOR; the personality hides a saved verb. */
#define GAME_VERB_SAVE_RESTORE {verb_save_restore}
#define GAME_VERB_LABEL_SLOT_LIST {vlabel_slot_list}
/* Verb id -> verb-table slot (verb_slots.ranges), $FF = none. */
#define GAME_VERB_SLOT(id) {verb_slot_c}
/* VAR_INVENTORY_SCRIPT's address (game.json "inventory_script_var"); 0 = the
 * game has none; MAIN runs it after an ownership change. */
#define GAME_INVENTORY_SCRIPT_ADDR 0x{inv_script_addr:04X}u
/* UI strip owned by the scripts (game.json "ui_strip": "script", plan M5.8):
 * the engine never clears rows 18-24 at a scene start or room change. */
#define GAME_UI_STRIP_SCRIPT {ui_strip_script}
/* UI strip visibility owned by the verb table (game.json "ui_strip": "verbs"):
 * a cutscene does not wipe rows 18-24; saveVerbs hides what the scripts hide. */
#define GAME_UI_STRIP_VERBS {ui_strip_verbs}
/* Labels/drawBox in the game's charset (game.json "label_font", M5.4/5.5):
 * OP_PRINT_GLYPH / OP_DRAW_BOX + svc_glyph in game/ui_verbimg.s. */
#define GAME_HAS_LABEL_FONT {label_font}
/* Proportional panel font (game.json "ui_font"):
 * bmptext_string draws through gfx/proptext.s in Bank 4. */
#define GAME_UI_FONT {ui_font}
/* The verb panel keeps the fixed font (game.json "ui_font_verbs": false). */
#define GAME_UI_FONT_FIXED_VERBS {ui_font_fixed_verbs}
/* Keys -> input script area 4 via the personality's ui_poll_keys
 * (game.json "key_input", plan M5.7). */
#define GAME_KEY_INPUT {key_input}
/* WaitForActor(ego) holds for a queued walkActorToObject(ego)
 * (game.json "wait_for_queued_walkobj", plan M5). */
#define GAME_WAIT_QUEUED_WALKOBJ {wait_queued_walkobj}
/* Message text (game.json "text", plan M5.9): runtime wrap column, and the
 * VAR_CHARINC var the dismiss timer reads (0 = SCUMM64's fixed timer). */
#define GAME_TEXT_WRAP_COL {text_wrap_col}
#define GAME_TALK_CHARINC_VAR {text_charinc_var}
/* VAR_CHARINC for narrator lines' dismiss timer (game.json
 * "text".narrator_charinc; 0 = narrators use the fixed timer too). */
#define GAME_NARRATOR_CHARINC {text_narrator_charinc}
/* Slot-0 text position (game.json "text".position):
 * 0 none, 1 pos, 2 overhead_x, 3 overhead. */
#define GAME_TEXT_POSITION {text_position}
/* actorOps Palette recolours an NPC's per-sprite colour (game.json
 * "actor_palette"): 0 = Palette ops dropped by the converter. */
#define GAME_ACTOR_PALETTE {actor_palette}
/* Ego silhouette (game.json "ego_silhouette"): mask of the ego costume
 * colours a Palette op must map to one colour. */
#define GAME_EGO_SILHOUETTE {ego_silhouette}
#define GAME_EGO_SIL_MASK   0x{ego_sil_mask:04X}u
/* Runtime limb compositor (data/<game>/limb_compositor.json exists). */
#define GAME_LIMB_COMP {limb_comp}
/* Painted extra NPCs (game.json limits.extra_npc_sprites):
 * VM_XN_ACTOR[2] = the actors drawn, 0 = none. */
#define GAME_XNPC {xnpc}
/* Effect costume with costume 0's NPC-slot rules (game.json
 * limits.yield_costume, up to two; game/actor_pos.s apos_hid), 0 = none. */
#define GAME_YIELD_COSTUME {yield_costume}
#define GAME_YIELD_COSTUME2 {yield_costume2}
/* Full-size characters (game.json tall_sprites; game/tall.inc). */
#define GAME_TALL {tall}
#define VM_XN_ACTOR 0x{xn_actor_addr:04X}u
#define VM_XN_WALK 0x{xn_walk_addr:04X}u
/* Sprite NPCs play talk chores (game.json "sprite_talk_anims"). */
#define GAME_SPRITE_TALK {sprite_talk}
/* Input menus (game.json dialect "input_menu"; game/dlg_cmd.s). */
#define GAME_INPUT_MENU {input_menu}
/* Dialogue choice menus (game.json dialect "dialogue_menu", default 1). */
#define GAME_DIALOGUE_MENU {dialogue_menu}
/* print-254 labels at variable positions / from templates (game.json
 * dialect "label_var_pos"; vm_rom.c OP_PRINT_AT, vm_fetch.s). */
#define GAME_LABEL_VAR_POS {label_var_pos}
/* Bare doSentence continues the caller (game.json dialect
 * "do_sentence_continues"; vm_rom.c OP_DO_SENTENCE). */
#define GAME_DO_SENTENCE_CONTINUES {do_sentence_cont}
#define GAME_CHAIN_LOCAL_RENAMES {chain_local_rename}
/* New() on an existing, unsaved verb is a no-op (game.json dialect
 * "verb_new_existing_noop"; vm/vm_rom.c OP_VERB_OPS). */
#define GAME_VERB_NEW_NOOP {verb_new_noop}
/* waitForSentence ignores an active cutscene (dialect
 * "wait_sentence_in_cutscene"; vm/vm_rom.c). */
#define GAME_WAIT_SENTENCE_IN_CUTSCENE {wait_sentence_cs}
/* Sentence stack (dialect "sentence_stack"; vm/vm_slot_helpers.s,
 * game/verb_dispatch.s). */
#define GAME_SENTENCE_STACK {sentence_stack}
#define SENT_STACK_N 0x{sent_stack_addr:04X}u
/* Default talk start/stop chores for actorOps Init/AnimDefault and at boot
 * (game.json "scumm_version": v3-v5 4/5, v1-v2 5/4; romcall.h ACTOR_TALK_*). */
#define GAME_TALK_START_DEFAULT {talk_start_default}
#define GAME_TALK_STOP_DEFAULT {talk_stop_default}
/* Hub carts (game.json limits.save_cart_id / boot_menu; saveload.s,
 * pause_menu.c; docs/plans/plan_mi2_hub_carts.md 9).  GAME_CART_ID 0 = saves carry
 * no cart.  SAVE_BOOT_MENU: the $10 request opens the menu in boot mode and
 * the menu answers in the res var (SAVELOAD_RES_ADDR). */
#define GAME_CART_ID {save_cart_id}
#define SAVE_BOOT_MENU {boot_menu}
#define SAVELOAD_RES_ADDR 0x{sl_res_addr:04X}u
/* After a load from SCUMM64's F5 menu (game.json "menu_load", plan M9.3). */
#define GAME_MENU_LOAD_FIXUP() do {{{menu_load_fixup} }} while (0)
/* After the F5 menu closes without a load (game.json "menu_resume"). */
#define GAME_MENU_RESUME_SCRIPT {menu_resume_script}
#define GAME_MENU_RESUME_FIXUP() do {{{menu_resume_fixup} }} while (0)
/* Cursor sprite hotspot in sprite pixels (game.json "cursor", plan M5.6). */
#define GAME_CURSOR_HOTSPOT_X {cursor_hot[0]}
#define GAME_CURSOR_HOTSPOT_Y {cursor_hot[1]}
#define VERB_TABLE_FLAGS 0x{vt_addr['FLAGS']:04X}u
#define VERB_TABLE_X     0x{vt_addr['X']:04X}u
#define VERB_TABLE_Y     0x{vt_addr['Y']:04X}u
#define VERB_TABLE_TEXT  0x{vt_addr['TEXT']:04X}u
{vt_hicolor_h}
/* Input script run when VAR_VERB_SCRIPT is 0 or names a room-local script
 * the current room lacks (game.json "input_script_fallback"; 0 = none). */
#define GAME_INPUT_SCRIPT_FALLBACK {input_fallback}

/* Save-map fingerprint: obj_state id-space hash, written into the v4 save
 * header and checked on load (mismatch → ERR_FORMAT).  See
 * tools/build/gen_game_limits.py compute_save_map_hash. */
#define SAVE_MAP_HASH       0x{save_map_hash:02X}

/* Boot-var seeds from game.json "boot_vars" — the SCUMM globals the real
 * boot script / original interpreter would set before the first script
 * runs. MUST run immediately after vm_init clears the globals range:
 * values < 256 rely on the just-cleared hi byte. */
#define GAME_BOOT_VAR_SEED \\
{boot_var_seed}

/* Storage address of VAR_EGO (ScummVM VAR(VAR_EGO)) = "which actor is the
 * player character".  0 = this game's boot_vars don't declare one. */
#define VAR_EGO_ADDR        0x{var_ego_addr:04X}u

/* Dynamic ego (game.json "ego".dynamic/.playable; game/ego_bound.inc): the
 * actor the ego object represents, and the actors it may be handed to. */
#define GAME_EGO_DYNAMIC    {ego_dynamic}
#define GAME_EGO_FIRST      {ego_first}
#define VM_EGO_BOUND        0x{ego_bound_addr:04X}u
#if GAME_EGO_DYNAMIC
#define EGO_ACTOR_ID        (*(volatile unsigned char*)VM_EGO_BOUND)
#else
#define EGO_ACTOR_ID        1
#endif

/* Storage address of VAR_CURRENT_LIGHTS (Var[9] in v3-v5, from
 * scumm_version).  Dark rooms / flashlight (game.json "lights",
 * docs/archive/plan_lights.md): GAME_LIGHTS 0 compiles the watcher out.  The window
 * is GAME_FLASH_W x GAME_FLASH_H cells (one cell = one 8-px SCUMM strip),
 * offset GAME_FLASH_DX/DY SCUMM px from the ego (Loom v3: +4, -12). */
#define VAR_CURRENT_LIGHTS_ADDR 0x{var_current_lights_addr:04X}u
#define GAME_LIGHTS         {game_lights}
/* VAR_MUSIC_TIMER counts frames like a CD timer (game.json "music_timer"). */
#define GAME_MUSIC_TIMER_CD {music_timer_cd}
#define GAME_FLASH_W        {flash_w}
#define GAME_FLASH_H        {flash_h}
#define GAME_FLASH_DX       ({flash_dx})
#define GAME_FLASH_DY       ({flash_dy})
#define GAME_FLASH_COL_OFF  ({flash_col_off})
#define GAME_FLASH_ROW_OFF  ({flash_row_off})
/* classOfIs class 24 from the runtime class-24 store (game.json
 * "cl24_classofis"; rom/romcall_asm.s eval_classofis). */
#define GAME_CL24_CLASSOFIS {cl24_classofis}
/* String store for SCUMM string slots (patches.json string_slots.store):
 * LOADSTR_LIT also keeps the slot, the
 * $05 template escape reads it back, OP_STR_COPY copies one.  In str29_buf. */
#define GAME_STRING_STORE {string_store}

#endif /* GAME_LIMITS_H */
""")

    class_rows_compact = CLASS_ROWS_COMPACT
    class_pool_base = CLASS_POOL_BASE
    class_pool_rows = CLASS_POOL_ROWS
    try:
        _og_cart = gp.cart(args.cart)
    except (KeyError, IndexError):
        _og_cart = None
    og_bank, og_off, _og_size, _og_moved = og_index_region(_og_cart)
    og_addr = 0x8000 + og_off
    ra_addr = 0xA000 + planted_tables_layout(_og_cart)[0]
    inc = out_dir / 'game_limits.inc'
    inc.write_text(f""";; {banner}
.ifndef GAME_LIMITS_INC
GAME_LIMITS_INC = 1
MAX_OBJECTS         = {lim['max_objects']}
GAME_STABLE_OBJECTS = {stable_end}    ; ids below: stable on every cart; above: the writing cart's own (cleared at the seam)
COMPACT_ID_BASE     = {lim.get('compact_id_base', 20)}
MAX_INVENTORY       = {lim['max_inventory']}
VISIBLE_INV         = {lim['visible_inv']}
;; Text-verb interface ids (game.json "text_verb_ui"; 0 = not declared)
{tv_inc};; SCUMM Local[7..MAX_LOCAL] frame pool (vm/vm_local_frames.inc)
MAX_LOCAL           = {max_local}
LOCAL_FRAMES        = {local_frames}
LOCAL_FRAME_BYTES   = {local_frame_bytes}
;; class_table.bin geometry (tools/build/build_class_table.py).  The table is a
;; compact block of CLASS_ROWS_COMPACT rows indexed by (id - 1), followed by a
;; pool block for the POOL_BASE+scumm_id ids gen_object_defs_wholegame assigns
;; to non-stateful objects: row = CLASS_ROWS_COMPACT + (id - CLASS_POOL_BASE).
;; CLASS_POOL_ROWS is a power of two so the runtime bound check is one
;; hi-byte test (eval_classofis, rom/romcall_asm.s).
CLASS_ROWS_COMPACT  = {class_rows_compact}
CLASS_POOL_BASE     = {class_pool_base}
CLASS_POOL_ROWS     = {class_pool_rows}
;; OG object-image index location (game.json cart "og_index"; game_paths.
;; og_index_region).  gfx/objimg_draw.s maps GAME_OG_BANK in 16K mode and
;; scans from GAME_OG_ADDR; build_crt writes the index there.
GAME_OG_BANK        = {og_bank}
GAME_OG_ADDR        = ${og_addr:04X}
;; RA planted-animation table (bank 8 ROMH; game_paths.planted_tables_layout):
;; $AA00, or $B000 on a cart whose OG index moved out of bank 8.
GAME_RA_ADDR        = ${ra_addr:04X}
;; obj_state id-space fingerprint (v4 save header byte; see game_limits.h)
SAVE_MAP_HASH       = ${save_map_hash:02X}
;; Packed-globals bit array: Var[{bit_var_base}+] window
PACKED_BIT_BASE     = ${packed_bit_base:04X}
;; 1 = runtime bit offsets may exceed 255 (bits-identity games): page-select
PACKED_BIT_WIDE     = {packed_bit_wide}
;; Globals living in RAM, not the table (global_map.json): saved regions, and
;; the part of them vm_main_state.s reserves after VMSTATE.
GAME_VAR_REGIONS    = {len(var_regions)}
{var_region_lines}GAME_VAR_RAM_MAIN_ADDR  = ${var_main_addr:04X}
GAME_VAR_RAM_MAIN_BYTES = {var_main_bytes}
;; Reserved-global cells (game.json "global_space"; see game_limits.h)
GS_DLG_SLOT_ADDR     = ${gs_dlg_addr:04X}    ; Var[{gs_dlg_slot}]
GS_CONV_SCRATCH1_ADDR = ${gs_conv_scratch_addr[0]:04X}    ; Var[{gs_conv_scratch[0]}] converter scratch (drawObject var x)
GS_CONV_SCRATCH2_ADDR = ${gs_conv_scratch_addr[1]:04X}    ; Var[{gs_conv_scratch[1]}] converter scratch (drawObject var y)
GS_VERB_MAILBOX_ADDR = ${gs_verb_addr:04X}    ; Var[{gs_verb_mailbox}]
GS_CURSORSTATE_ADDR  = ${gs_cursor_addr:04X}    ; Var[{gs_cursor_state}] cursor refcount (M3.1)
GS_USERPUT_ADDR      = ${gs_userput_addr:04X}    ; Var[{gs_userput}] user-input refcount
GS_VIRT_MOUSE_X_SLOT = {gs_mouse_x}    ; VAR_VIRT_MOUSE_X mirror slot (game/handle_input.s)
GS_VIRT_MOUSE_Y_SLOT = {gs_mouse_y}    ; VAR_VIRT_MOUSE_Y mirror slot
PRINT_CAPTURE_ADDR   = ${gs_print_capture_addr:04X}    ; Var[{gs_print_capture}] print-time %d snapshot (engine-private)
GS_TALK_ACTOR_ADDR   = ${gs_talk_actor_addr:04X}    ; Var[{gs_talk_actor}] VAR_TALK_ACTOR (0 = none)
GS_SOUND_RESULT_ADDR = ${gs_sound_result_addr:04X}    ; Var[{gs_sound_result}] VAR_SOUNDRESULT (0 = none)
GAME_AUDIO_IMUSE = {audio_imuse}    ; this cart plays compiled iMUSE songs (src/snd/fmtc_core.s)
GS_ROOM_RESOURCE_ADDR = ${gs_room_resource_addr:04X}    ; VAR_ROOM_RESOURCE (game.json dialect.room_resource; 0 = none)

;; The game's OWN live sentence globals (game.json "sentence_vars"; 0 = none,
;; and every write guarded by .if on its cell compiles out).  See game_limits.h.
GS_SENT_VERB_ADDR            = ${sent_addr['verb']:04X}
GS_SENT_OBJ1_ADDR            = ${sent_addr['obj1']:04X}
GS_SENT_OBJ2_ADDR            = ${sent_addr['obj2']:04X}
GS_SENT_AWAITING_ADDR        = ${sent_addr['awaiting']:04X}
GS_SENT_DEFAULT_VERB_ADDR    = ${sent_addr['default_verb']:04X}
GS_SENT_HOVER_ADDR           = ${sent_addr['hover_obj']:04X}
GS_SENT_REMEMBERED_VERB_ADDR = ${sent_addr['remembered_verb']:04X}
GAME_VERB_SAVE_RESTORE = {verb_save_restore}   ; saveVerbs/restoreVerbs: save ids in VERB_TABLE_HICOLOR's high nibble

;; Script-facing save/load var-mailbox (game.json limits.saveload_req_var /
;; saveload_res_var; here as Var[] cell addresses).  0 = feature disabled —
;; saveload.s compiles the mailbox check out.  Protocol: script writes
;; $80|slot save / $40|slot load / $60|slot state-only load / $C0|slot probe
;; (and $20|slot delete, when SAVE_DELETE) to the req var;
;; save_poll consumes it and stores the SAVE_* result in the res var.
SAVELOAD_REQ_ADDR   = ${sl_req_addr:04X}
SAVELOAD_RES_ADDR   = ${sl_res_addr:04X}
SAVE_DELETE         = {save_delete}   ; 1 = $20|slot deletes the slot's file
GAME_CART_ID        = {save_cart_id}   ; saves record this cart; full loads refuse another's (0 = off)
SAVE_BOOT_MENU      = {boot_menu}   ; 1 = $10/$11 opens the load menu in boot mode
SAVE_TRIP_IN_CUTSCENE = {trip_save_cut}   ; 1 = $90|slot trip saves + probes skip ERR_BUSY

;; Storage address of VAR_EGO (ScummVM VAR(VAR_EGO)) = "which actor is the
;; player character".  0 = this game's boot_vars don't declare one.
VAR_EGO_ADDR        = ${var_ego_addr:04X}
;; Dynamic ego (game.json "ego".dynamic/.playable; game/ego_bound.inc): the
;; actor the ego object represents, the actors it may be handed to (bit mask)
GAME_EGO_DYNAMIC    = {ego_dynamic}
GAME_EGO_FIRST      = {ego_first}
GAME_EGO_PLAYABLE   = ${ego_playable_mask:04X}
;; getActorRoom/WalkBox may pop their actor (dynamic ego, or patches.json
;; get_actor_room_pop): vm/vm_getactor.s
GAME_GETACTOR_POP   = {getactor_pop}
;; Sentence stack (dialect "sentence_stack"): count, then SENT_STACK_MAX x 5 B
GAME_SENTENCE_STACK = {sentence_stack}
SENT_STACK_N        = ${sent_stack_addr:04X}
SENT_STACK          = SENT_STACK_N + 1
SENT_STACK_MAX      = 5
VM_EGO_BOUND        = ${ego_bound_addr:04X}
;; VAR_CURRENT_LIGHTS cell and dark rooms / flashlight (game.json "lights",
;; docs/archive/plan_lights.md); GAME_LIGHTS 0 = compiled out
VAR_CURRENT_LIGHTS_ADDR = ${var_current_lights_addr:04X}
GAME_LIGHTS         = {game_lights}
;; VAR_MUSIC_TIMER counts frames like a CD timer (game.json "music_timer")
GAME_MUSIC_TIMER_CD = {music_timer_cd}
;; pool objects seed untouchable from their class rows (limits.seed_pool_untouchable)
GAME_SEED_POOL_UNTOUCH = {seed_pool_untouch}
GAME_FLASH_W        = {flash_w}
GAME_FLASH_H        = {flash_h}
GAME_FLASH_DX       = {flash_dx}
GAME_FLASH_DY       = {flash_dy}
GAME_FLASH_COL_OFF  = {flash_col_off}   ; window col = (ego x >> 2) + this - camera col
GAME_FLASH_ROW_OFF  = {flash_row_off}   ; window row = (ego y + this) >> 3
;; classOfIs class 24 from the runtime class-24 store (game.json "cl24_classofis")
GAME_CL24_CLASSOFIS = {cl24_classofis}
;; string store for SCUMM string slots (patches.json string_slots.store)
GAME_STRING_STORE = {string_store}
GAME_STR_STORE_ADDR = ${str_store_addr:04X}   ; its 112 B (vm_main_state.s vm_str_store)
;; fixed-choice string slot (patches.json string_slots.choice): N values of
;; W bytes; OP_STR_GETCHAR pops offset and selector (1..N) and reads the table
GAME_STR_CHOICE_N   = {choice_n}
GAME_STR_CHOICE_W   = {choice_w}
.macro GAME_STR_CHOICE_TABLE
{choice_rows}
.endmacro
;; Runtime message wrap column (game.json "text", plan M5.9)
GAME_TEXT_WRAP_COL  = {text_wrap_col}
;; Narrator dismiss timer (game.json "text".narrator_charinc; 0 = off) and
;; its per-char cost in 1/8 PAL frames (gfx/bmptext_timer.s)
GAME_NARRATOR_CHARINC = {text_narrator_charinc}
GAME_NARRATOR_FRAC8 = {text_narrator_frac8}
;; Slot-0 text position (game.json "text".position): 0 none .. 3 overhead
GAME_TEXT_POSITION  = {text_position}
;; WaitForActor(ego) holds while a walkActorToObject(ego) is queued
GAME_WAIT_QUEUED_WALKOBJ = {wait_queued_walkobj}
;; actorOps Palette -> NPC per-sprite colour (game.json "actor_palette")
GAME_ACTOR_PALETTE  = {actor_palette}
;; ego silhouette (game.json "ego_silhouette"): costume-colour mask
GAME_EGO_SILHOUETTE = {ego_silhouette}
GAME_EGO_SIL_MASK   = ${ego_sil_mask:04X}
;; Costumes drawn lower by their raised cell origin (actor_config
;; cell_anchor_drop_engine + cell_anchor_drop; npc_dy.s): how many, 0 = none,
;; and the table (costume id, rows) npc_dy.s scans
GAME_ANCHOR_DROP    = {anchor_n}
.define GAME_ANCHOR_COSTUMES {anchor_costumes}
.define GAME_ANCHOR_ROWS {anchor_rows}
;; Per-half sprite inks (game.json "sprite_ink_pairs"); the ego's two inks
GAME_SPR_PAIRS      = {spr_pairs}
GAME_EGO_SPR        = {ego_spr}
GAME_EGO_SPR_LO     = {ego_spr_lo}
;; Runtime limb compositor (data/<game>/limb_compositor.json exists)
GAME_LIMB_COMP      = {limb_comp}
;; Painted extra NPCs (game.json limits.extra_npc_sprites)
GAME_XNPC           = {xnpc}
;; Effect costume with costume 0's NPC-slot rules (limits.yield_costume), 0 = none
GAME_YIELD_COSTUME  = {yield_costume}
GAME_YIELD_COSTUME2 = {yield_costume2}
GAME_DBG_HIRAM      = {dbg_hiram}
GAME_DBG_CPATH_N    = {dbg_cpath_n}
GAME_DBG_GATE_MAIN  = {dbg_gate_main}
GAME_SPAWN_EDGE_CLAMP = {spawn_clamp}
;; Full-size characters (game.json tall_sprites; game/tall.inc)
GAME_TALL           = {tall}
VM_XN_ACTOR         = ${xn_actor_addr:04X}
VM_XN_WALK          = ${xn_walk_addr:04X}
VM_XN_WS            = ${xn_ws_addr:04X}
VM_XN_WSPATH        = ${xn_wspath_addr:04X}
;; Sprite NPCs play talk chores (game.json "sprite_talk_anims")
GAME_SPRITE_TALK    = {sprite_talk}
;; Input menus (game.json dialect "input_menu"; game/dlg_cmd.s)
GAME_INPUT_MENU     = {input_menu}
;; Dialogue choice menus (game.json dialect "dialogue_menu", default 1)
GAME_DIALOGUE_MENU  = {dialogue_menu}
;; Keys -> input script area 4 (game.json "key_input"; game/handle_input.s)
GAME_KEY_INPUT      = {key_input}
GAME_DO_SENTENCE_CONTINUES = {do_sentence_cont}   ; doSentence continues + sentences run in cutscenes (dialect)
STATE_READ_MASK     = ${state_read_mask:02X}   ; getState's mask (dialect state_read_nibble: $0F)
;; print-254 labels at variable positions / from templates (dialect "label_var_pos")
GAME_LABEL_VAR_POS  = {label_var_pos}
;; Default talk start/stop chores (from game.json "scumm_version")
GAME_TALK_START_DEFAULT = {talk_start_default}
GAME_TALK_STOP_DEFAULT  = {talk_stop_default}
;; Var[] cell of VAR_V5_TALK_STRING_Y (text.talk_y_var; "overhead" only)
TALK_Y_ADDR         = ${talk_y_addr:04X}

;; Sentence-preposition class overlay (scumm2mi64.prep_overlay).  SCUMM
;; classes 1..4 are the tier SC_008 walks to decide whether "Use <obj>" needs
;; a second object; class_table.bin holds the STATIC answer (and its SCUMM64
;; 25..28 promotions), this overlay holds the runtime DELTA.  One nibble per
;; slot, two slots per byte, starting at PREP_OVERLAY_ADDR (= the first
;; claimed global's Var[] cell, which is why the claimed globals must be
;; contiguous).  Delta is XORed over the static bits by eval_classofis, so
;; all-zero storage = exactly the static tier — no boot seed, and a savegame
;; predating the overlay loads with the old behaviour instead of a scrambled
;; tier.  COUNT 0 assembles the whole feature away.
;; PREP_OVERLAY_SYN_OFF/SHIFT locate the SCUMM64 promotions of classes 1..4
;; (build_class_table SYN_USE_WITH..SYN_GIVE_TO) inside the 4-byte class row
;; eval_classofis reads: byte OFF, nibble at SHIFT.  Generated, and checked
;; contiguous+nibble-aligned at generation time, so renumbering CLASS_REMAP
;; fails the build instead of XORing the delta over the wrong four classes.
PREP_OVERLAY_COUNT  = {len(prep_slots)}
PREP_OVERLAY_ADDR   = ${prep_addr:04X}
PREP_OVERLAY_SYN_OFF   = {prep_syn_off}
PREP_OVERLAY_SYN_SHIFT = {prep_syn_shift}
.macro GAME_PREP_OVERLAY_IDS
{prep_rows}
.endmacro


;; Rooms whose scripts call createBoxMatrix(), 0-terminated.
;;
;; In SCUMM v4/v5 a setBoxFlags lock (kBoxInvisible) does NOT make a box
;; impassable: Actor::walkActor paths through getNextBox(), which reads the
;; BOXM matrix straight out of the room resource, and the flag is consulted
;; only by Actor::adjustXYToBeInBox — i.e. when picking a DESTINATION box.
;; createBoxMatrix() is the one call that rebuilds BOXM through
;; areBoxesNeighbors(), which drops any pair where either box is invisible;
;; only after that does a lock also gate the path.
;;
;; gfx/walkbox_asm.s's box_locked_path masks the BFS by the live flags for
;; the rooms listed here, and ignores them everywhere else.  Destination
;; selection (walk_snap/walk_snap_aabb/snap_to_reachable) keeps honouring the
;; flags in EVERY room — that half is adjustXYToBeInBox and is always right.
;; Derived from the IR by tools/unpack/extract_box_matrix_rooms.py.
.macro GAME_BOXMATRIX_ROOMS
{bmr_rows}
.endmacro
;; Rooms where a walk to a point just off the walkboxes goes to the nearest
;; point on them instead of straight there (game.json walk_snap_rooms),
;; 0-terminated.  GAME_WALK_SNAP = 0 compiles the test out.
GAME_WALK_SNAP = {len(wsr)}
.macro GAME_WALK_SNAP_ROOMS
{wsr_rows}
.endmacro

;; Script timers (game.json "script_timers"; plan M3.3): frame_clock_tick adds
;; the nominal script tick (SCRIPT_DELAY_STEP) to GAME_SCRIPT_TIMER_COUNT
;; consecutive Var[] cells from GAME_SCRIPT_TIMER_ADDR every main-loop pass, as
;; ScummVM's scummLoop does for VAR_TMR_1..3.  COUNT 0 assembles it out.
GAME_SCRIPT_TIMER_COUNT = {tmr_count}
GAME_SCRIPT_TIMER_ADDR  = ${tmr_addr:04X}

;; Room-change hooks (game.json "room_hooks"; plan M3.4): game_change_room.s
;; runs VAR_EXIT_SCRIPT (Var[30]) before the room's EX and VAR_EXIT_SCRIPT2
;; (31) after it, VAR_ENTRY_SCRIPT (28) before the EN and VAR_ENTRY_SCRIPT2
;; (29) after it (ScummVM runExitScript/runEntryScript).
;; VAR_WALKTO_OBJ (0 = not written): the loadRoomWithEgo object while the
;; room's hooks and EN first pass run, 0 after (ScummVM o5_loadRoomWithEgo).
GAME_WALKTO_OBJ_ADDR        = ${walkto_addr:04X}

;; Verb id -> verb-table slot map (game.json "verb_slots"; plan M3.2), walked
;; by vm_verb_slot_index (vm/vm_slot_helpers.s).  Per range: lo, end (= hi+1),
;; off (= lo - first slot, mod 256): slot = id - off for lo <= id < end.
GAME_VERB_RANGE_COUNT = {len(vr_rows)}
GAME_VERB_SLOT_COUNT  = {slot}
GAME_VERB_MIXED       = {mixed_verbs}
GAME_ROOM_MSG_WIDE    = {room_msg_wide}   ; rooms over 255 messages (room_msg.s)
GAME_OBJ_STATE_IMAGES = {obj_state_images}   ; a state above 1 shows its own image (objimg_draw.s)
GAME_FIRST_VALID_BOX  = {first_valid_box}   ; ScummVM firstValidBox: v5 box 0 is a sentinel
GAME_HAS_IMAGE_VERBS  = {image_verbs}   ; game/ui_verbimg.s + MAINCALL vector 7 (M5.1)
GAME_VERB_LABEL_FIRST = {vlabel_first}   ; verb_labels[] (game/ui_core.c), 16 B per verb
GAME_VERB_LABEL_COUNT = {vlabel_count}   ; 0 = no text-verb labels
GAME_VERB_LABEL_GRID  = {vlabel_grid}   ; labels in the first range (verb_at)
VERB_LABELS_ADDR      = ${verb_labels_addr:04X}   ; label store, top of HIRAM (Bank 17 writes)
;; Whole-game object-state bitset (game/objbits.s; 0 bytes = feature off).
;; bit = id - MAX_OBJECTS for identity ids below OBJBITS_ID_END, else
;; OBJBITS_IDENT + (id - CLASS_POOL_BASE - OBJBITS_POOL_LO) for pool ids.
OBJBITS_ADDR          = ${objbits_addr:04X}   ; just below the label store (HIRAM)
OBJBITS_BYTES         = {objbits_bytes}
OBJSTORE_ADDR         = ${objstore_addr:04X}   ; below the bitset (HIRAM); game/objstore.s
OBJSTORE_BYTES        = {objstore_bytes}
OBJSTORE_BASE         = {objstore_base}
OBJSTORE_N            = {len(objstore_ids)}
.define OBJSTORE_IDS {', '.join(str(i) for i in objstore_ids)}
NAME_TABLE_BYTES      = {name_table_bytes}   ; setObjectName table (game/name_override.s)
NAME_TABLE_SAVED      = {name_table_saved}   ; 1 = in MAIN and in every save
OBJBITS_ID_END        = {objbits_id_end}
OBJBITS_IDENT         = {objbits_ident}
OBJBITS_POOL_LO       = {objbits_pool_lo}
OBJBITS_POOL          = {objbits_pool}
GAME_VERB_LABEL_RANGE_COUNT = {len(vl_rows)}
;; verb id -> label index (constant ids), $FF = none.
.define GAME_VERB_LABEL(id) ({vlabel_asm})
;; verb id -> label index: per range lo, end (= hi+1), first label index.
.macro GAME_VERB_LABEL_RANGES
{vlabel_rows}
.endmacro
;; Per label index: verb id / verb-table slot (text-verb personalities).
.macro GAME_VERB_LABEL_VERBS
{vlabel_verb_rows}
.endmacro
.macro GAME_VERB_LABEL_SLOTS
{vlabel_slot_rows}
.endmacro
GAME_VERB_LABEL_SLOT0 = {vlabel_slot0}   ; slot of verb FIRST; the grid's labels are contiguous slots
;; Verb id -> verb-table slot (constant ids only), $FF = none.
.define GAME_VERB_SLOT(id) ({verb_slot_asm})
GAME_INVENTORY_SCRIPT_ADDR = ${inv_script_addr:04X}   ; VAR_INVENTORY_SCRIPT's address, 0 = none
GAME_UI_STRIP_SCRIPT  = {ui_strip_script}   ; scripts own rows 18-24 (M5.8)
GAME_UI_STRIP_VERBS   = {ui_strip_verbs}   ; a cutscene keeps rows 18-24; saveVerbs hides
GAME_HAS_LABEL_FONT   = {label_font}   ; OP_PRINT_GLYPH/OP_DRAW_BOX renderer (M5.4/5.5)
GAME_UI_FONT          = {ui_font}   ; proportional panel font (gfx/proptext.s, Bank 4)
GAME_UI_FONT_FIXED_VERBS = {ui_font_fixed_verbs}   ; verb panel keeps the fixed font (colour bit 6)
;; Cursor sprite 0 (game.json "cursor", plan M5.6): 64 bytes + hotspot.
GAME_CURSOR_HOTSPOT_X = {cursor_hot[0]}
GAME_CURSOR_HOTSPOT_Y = {cursor_hot[1]}
.macro GAME_CURSOR_SPRITE
{cursor_rows}
.endmacro
;; Verb table layout v2 (M5.1): four GAME_VERB_SLOT_COUNT-byte arrays from $1460.
VERB_TABLE_FLAGS = ${vt_addr['FLAGS']:04X}
VERB_TABLE_X     = ${vt_addr['X']:04X}
VERB_TABLE_Y     = ${vt_addr['Y']:04X}
VERB_TABLE_TEXT  = ${vt_addr['TEXT']:04X}
{vt_hicolor_inc}.macro GAME_VERB_RANGES
{verb_rows}
.endmacro

;; Compact objects the original starts in a nonzero state (DOBJ): one
;; {{.word &obj_state[id].state, .byte state}} per object (obj_state pinned at
;; $1DF4, stride 2), walked by vm_fetch.s after obj_init() zeroes the table.
;; MI2 room 60: the plank in hole 668 read as an empty "hole".
GAME_OBJ_BOOT_SEED_COUNT = {len(boot_states)}
.macro GAME_OBJ_BOOT_SEEDS
{obj_boot_seeds}.endmacro

;; Spawn-fallback positions (room, x, y) from game.json "spawn_fallbacks" —
;; game_change_room.s applies these only when a room load arrives with
;; spawn coords (0,0) and VM_LDROOM_PRESERVE_ACTORS is clear.
GAME_SPAWN_COUNT = {len(spawn)}    ; 0 -> game_change_room.s assembles the scan out
.macro GAME_SPAWN_TABLE
{spawn_table}
.endmacro
.endif
""")
    # Make fragment: link-time UI personality selection. The Makefile -includes this and
    # errors out if UI_PERSONALITY is unset — no silent fallback.
    mk = out_dir / 'game_limits.mk'
    mk.write_text(f"""# {banner}
UI_PERSONALITY = {ui_pers}
# cc65 BSS (c64_4000.cfg HIRAM) ends where the object-state bitset begins
# (just below the verb label store).
GAME_HIRAM_SIZE = 0x{hiram_size:04X}
# Runtime limb compositor: 1 links game/lc_draw.s
GAME_LIMB_COMP = {limb_comp}
# Painted extra NPCs: 1 links game/npc_extra.s
GAME_XNPC = {xnpc}
# Proportional panel font source (game data dir), empty = none
GAME_UI_FONT_TXT = {ui_font_txt}
""")
    print(f"game_limits: wrote {h} + {inc} + {mk} "
          f"(PACKED_BIT_BASE=${packed_bit_base:04X}, "
          f"ui_personality={ui_pers})")


if __name__ == '__main__':
    main()
