#!/usr/bin/env python3
"""Story-progress snapshot & restore via the VICE remote monitor.

Captures the persistent SCUMM story state of a running SCUMM64 cart into a
JSON file, and pokes it back into a (possibly different) running cart.
This is a stand-in for savegames while they are not implemented: play to
a milestone once, `dump`, then `restore` onto any later build to test
from that point.

What is captured (all engine-pinned fixed addresses, no .lbl needed to
restore — same philosophy as replay_play.py):

  region          addr    size  contents
  --------------- ------- ----- ------------------------------------------
  vars            $CC20    512  SCUMM globals Var[0..255], 16-bit lo/hi.
                                Includes literal Bit[N] vars (bit-packed
                                into Var[140..175] + class bits in 176),
                                and the converter's high-var/high-local
                                remaps — everything var-shaped lives here.
  bitvars         $1D20    128  Variable-indexed Bit[] array written by
                                OP_LDBITVAR_V/OP_STBITVAR_V (Bit[base +
                                Var[x]] refs; format v2, 2026-07-04).
  obj_state       $1DF4    472  obj_state[MAX_OBJECTS=236], stride 2
                                {u8 state, u8 owner}; owner==1 → inventory

This region list must stay in lockstep with SAVE_VECTOR in
tools/checks/check_mem_collisions.py and the on-cart serializer — the guard in
the checker enforces the engine side; bump FORMAT_VERSION when it grows.

NOT captured (re-derived by the engine on room load): untouchable mask,
inventory UI cache, verb registration, actor sprites/walk state.

Restore pokes the three regions back, then queues a clean room change
through the engine's own pending-room mailbox ($CF60) with explicit
spawn coordinates ($CF61-$CF64), so the scene, inventory UI, and room
scripts are rebuilt from the restored state.

Usage:
  python3 tools/emulator/progress_snapshot.py dump  [-o FILE] [--note "..."]
  python3 tools/emulator/progress_snapshot.py restore FILE [--room N] [--x N --y N]
                                          [--no-load]
  python3 tools/emulator/progress_snapshot.py show  FILE
  python3 tools/emulator/progress_snapshot.py export FILE [-o slot.sav] [--d64 IMG --slot N]
  python3 tools/emulator/progress_snapshot.py import FILE.sav [-o snap.json]

export/import convert between the JSON snapshot schema and the binary
on-cart savegame format (docs/archive/plan_save_load_and_cart_handoff.md,
"On-disk savegame format"). --d64 writes the .sav straight into a disk
image as MI64.SAV<N> via c1541, creating the image if missing.

Restore should be fired when the game is idle and controllable (after
the boot intro, no dialogue open, no cutscene running) — transient
engine state (dialogue tables, cutscene pointers, running script slots)
is intentionally not part of the snapshot.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import datetime
import json
import re
import os
import subprocess
import sys

sys.path.insert(0, str(TOOLS))
from vice_drive import ViceMonitor, Symbols  # noqa: E402

ROOT = str(ROOT)

# Engine-pinned regions (see src/rom/romcall.h, src/game/objects.h).
REGIONS = [
    # (name, addr, size) — keep in lockstep with SAVE_VECTOR in
    # tools/checks/check_mem_collisions.py and the on-cart serializer.
    ("vars", 0xCC20, 512),
    ("bitvars", 0x1D20, 128),   # format v2 (2026-07-04)
    ("obj_state", 0x1DF4, 472),   # v4: unified 2 B/slot {state,owner} x
                                  # MAX_OBJECTS(236).  Was 120 B @ 3 B/slot
                                  # plus a second 54 B block at $CB44 — the
                                  # PRE-migration layout (before 2026-07-26).  $CB44 is
                                  # now OBJ_DIRTY_FLAG_ADDR, so restoring that
                                  # block poked stale bytes over live engine
                                  # state.  Keep in lockstep with
                                  # PERSISTENT_REGIONS in check_mem_collisions.py.
    ("persist_val", 0x1970, 48),  # format v3 (2026-07-14): persistent
                                  # ext-state overlay (gfx/conv_persist.s)
    ("actor_room", 0xCEE6, 16),   # format v4 (2026-09-16): ScummVM
                                  # Actor::_room.  Never saved before, so a
                                  # load lost every NPC's room — and the
                                  # monkey, which gates the giant monkey head.
    ("text_slot", 0x1BF9, 5),     # engine SAV_VERSION 7 (2026-10-15): the
                                  # slot-0 text position default.
    ("talk_color", 0x02C4, 16),   # engine SAV_VERSION 8 (2026-10-20):
                                  # ScummVM Actor::_talkColor, C64 colours.
    ("actor_class", 0x414D, 16),  # engine SAV_VERSION 9 (2026-10-22):
                                  # per-actor class state (VM_ACTOR_CLASS).
]


def _objbits_layout():
    """(addr, bytes) of the whole-game object-state bitset (game/objbits.s)
    from the generated src/game/game_limits.inc; (0, 0) when the game has
    none (game.json limits.object_state_bits) or the file is not generated."""
    path = os.path.join(ROOT, "src", "game", "game_limits.inc")
    try:
        text = open(path).read()
    except OSError:
        return 0, 0
    a = re.search(r"^OBJBITS_ADDR\s*=\s*\$([0-9A-Fa-f]+)", text, re.M)
    n = re.search(r"^OBJBITS_BYTES\s*=\s*(\d+)", text, re.M)
    return (int(a.group(1), 16), int(n.group(1))) if a and n else (0, 0)


OBJBITS_ADDR, OBJBITS_BYTES = _objbits_layout()
if OBJBITS_BYTES:
    # engine SAV_VERSION 10 (2026-11-03): the whole-game object-state bitset
    # (one "drawn" bit per object kept in the per-room EXT2 table).  It lives
    # in HIRAM; vice_drive reads $E000+ through the RAM bank.
    REGIONS.append(("obj_bits", OBJBITS_ADDR, OBJBITS_BYTES))
EXT2_CNT = 0x0BEF   # EXT2 count: zeroed on restore (see cmd_restore)
# Fill for a region an older .sav lacks (default 0).  Talk colours boot as
# C64 white (vm_fetch.s boot seed); zero would turn every line black.
REGION_FILL = {"talk_color": 0x01}
# Regions a restore writes even when the anchor predates them (with their
# REGION_FILL): the engine's own load zeroes actor_class for a pre-v9 file
# (saveload.s do_read), and keeping the live table would carry over whatever
# the boot session left there (room 10's logo borrows the ego as a sparkle).
REGION_RESET = {"actor_class", "obj_bits"}
# Regions the engine added together in one version (sav_to_snap trims them
# off a file older than that version).
ENGINE_VER_REGIONS = [   # (first engine version carrying it, region names)
    (5, ("persist_val",)), (6, ("actor_room",)), (7, ("text_slot",)),
    (8, ("talk_color",)), (9, ("actor_class",)),
    (10, ("obj_bits",)),
]

VM_PENDING_ROOM = 0xCF60
VM_SPAWN_X_LO = 0xCF61  # ..$CF64: x lo/hi, y lo/hi
VM_LDROOM_PRESERVE_ACTORS = 0xCEFA

OWNER_PLAYER = 0x01
OBJ_STATE_CORE = 40

# v1: vars + obj_state + obj_state_ext.  v2 (2026-07-04): + bitvars.
# v3 (2026-07-14): + persist_val (persistent ext-state overlay,
# gfx/conv_persist.s; engine zero-fills it when loading a v2 file).
# v4 (2026-09-16): + actor_room (ScummVM Actor::_room; engine SAV_VERSION 6).
# NOTE: FORMAT_VERSION versions THIS TOOL'S JSON schema only.  It used to
# double as the byte stamped into the on-cart .sav header, which silently
# rotted when the engine's SAV_VERSION moved on without it — exported saves
# were rejected ERR_FORMAT.  The header now carries ENGINE_VER_WRITE.
# Snapshot layout is detected from the captured obj_state SIZE, not from
# this field (472 = unified, 120 = pre-migration).
FORMAT_VERSION = 5   # v5 (2026-11-03): + obj_bits
# Engine on-disk save versions (src/game/saveload.s SAV_VERSION) this tool can
# read.  Distinct from FORMAT_VERSION above, which versions the JSON snapshot.
ENGINE_VER_MIN        = 2
ENGINE_VER_MAX        = 10 if OBJBITS_BYTES else 9
ENGINE_VER_MAPHASH    = 4   # v4+ carry the 13th SAVE_MAP_HASH header byte
ENGINE_VER_PERSIST_VAL = 5  # v5+ carry persist_val
ENGINE_VER_ACTOR_ROOM  = 6  # v6+ carry actor_room
ENGINE_VER_TEXT_SLOT   = 7  # v7+ carry the text-slot default
ENGINE_VER_TALK_COLOR  = 8  # v8+ carry the actor talk colours
ENGINE_VER_ACTOR_CLASS = 9  # v9+ carry the per-actor class state
ENGINE_VER_WRITE       = ENGINE_VER_MAX   # version `export` stamps
MIN_FORMAT_VERSION = 1  # restore still accepts v1 (bitvars left as-is, warned)


def _git_head():
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, timeout=5,
        ).stdout.strip()
    except Exception:
        return "unknown"


def _load_obj_names():
    """compact id -> name, from the active game's object_defs.json.

    Goes through game_paths so it follows the per-game data layout; the old
    hardcoded data/object_defs.json has not existed since the multi-game
    refactor moved everything under data/<game-id>/, and the bare `except`
    turned that into every object printing as "?" rather than an error."""
    try:
        from game_paths import load_object_defs
        return {d["id"]: d.get("name", "?")
                for d in load_object_defs() if "id" in d}
    except Exception as e:
        print(f"warning: object names unavailable ({e})")
        return {}


def _obj_records(snap):
    """Yield (compact_id, state, owner, room) from a snapshot dict.

    Layout is inferred from the captured size, not a version field:
      472 B -> one unified array, stride 2 {state, owner} (objects.h).  The
               engine keeps no per-object room byte, so `room` is None.
      120 B -> pre-migration 3 B/slot core + a separate $CB44 ext block."""
    core = bytes.fromhex(snap["regions"]["obj_state"])
    if len(core) >= 2 * 100:
        for i in range(0, len(core) - 1, 2):
            yield (i // 2, core[i], core[i + 1], None)
        return
    ext = bytes.fromhex(snap["regions"].get("obj_state_ext", ""))
    for i in range(0, len(core), 3):
        yield (i // 3, core[i], core[i + 1], core[i + 2])
    for i in range(0, len(ext), 3):
        yield (OBJ_STATE_CORE + i // 3, ext[i], ext[i + 1], ext[i + 2])


def cmd_dump(args):
    mon = ViceMonitor(port=args.port)
    try:
        regions = {}
        for name, addr, size in REGIONS:
            regions[name] = mon.read_range(addr, size).hex()

        # Metadata: room + ego position, via game.lbl symbols (only needed
        # at dump time; restore is .lbl-free).
        room = x = y = None
        lbl = os.path.join(ROOT, "src", "game.lbl")
        if os.path.exists(lbl):
            syms = Symbols(lbl)
            try:
                room = mon.read_byte(syms.addr("_current_room"))
                x = mon.read_word(syms.addr("_actor_x"))
                y = mon.read_byte(syms.addr("_actor_y"))
            except Exception as e:
                print(f"warning: could not read room/pos metadata: {e}")
    finally:
        mon.close()

    snap = {
        "format": FORMAT_VERSION,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "git_head": _git_head(),
        "note": args.note or "",
        "room": room,
        "ego_x": x,
        "ego_y": y,
        "regions": regions,
    }
    out = args.output
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w") as f:
        json.dump(snap, f, indent=2)
        f.write("\n")
    print(f"saved {out}  (room {room}, ego at {x},{y}, head {snap['git_head']})")
    _print_summary(snap)


def cmd_restore(args):
    snap = json.load(open(args.file))
    fmt = snap.get("format")
    if not isinstance(fmt, int) or not (MIN_FORMAT_VERSION <= fmt <= FORMAT_VERSION):
        sys.exit(f"unsupported snapshot format {fmt!r}")

    room = args.room if args.room is not None else snap.get("room")
    x = args.x if args.x is not None else snap.get("ego_x")
    y = args.y if args.y is not None else snap.get("ego_y")

    # PRE-FLIGHT: validate every region BEFORE poking any of them.  This
    # loop used to size-check inside the poke loop, so a snapshot whose
    # layout no longer matched (any pre-object-model-migration file: 120 B
    # obj_state vs the engine's 472) got `vars` written and THEN aborted —
    # leaving the running game with one save's globals and another's object
    # state.  That is worse than either doing it or not: it reliably wedges
    # the VM.  A mismatched file must be rejected with nothing written.
    sizes = {name: len(bytes.fromhex(snap["regions"][name]))
             for name, _, _ in REGIONS if name in snap["regions"]}
    bad = [(name, size, sizes[name]) for name, _, size in REGIONS
           if name in sizes and sizes[name] != size]
    if bad:
        for name, want, got in bad:
            print(f"region {name}: expected {want} bytes, snapshot has {got}")
        sys.exit(
            f"refusing to restore {args.file} — nothing was written.\n"
            "This snapshot predates the object-model migration (obj_state\n"
            "went 120 B @ 3 B/slot + a $CB44 ext block -> a unified 472 B @\n"
            "2 B/slot table).  `show` still reads it; restore does not, and\n"
            "cannot be made to without knowing the compact ids match.")

    mon = ViceMonitor(port=args.port)
    try:
        # 1. Poke the persistent regions back (CPU is halted while the
        #    monitor connection is open, so this is atomic wrt the game).
        for name, addr, size in REGIONS:
            if name not in snap["regions"]:
                if name not in REGION_RESET:
                    print(f"  {name:<14} ${addr:04X} {size:>3}B  MISSING in "
                          f"v{fmt} snapshot — left as-is")
                    continue
                data = bytes([REGION_FILL.get(name, 0)] * size)
            else:
                data = bytes.fromhex(snap["regions"][name])
            for ofs in range(0, size, 16):
                chunk = data[ofs:ofs + 16]
                mon.write_bytes(addr + ofs, *chunk)
            back = mon.read_range(addr, size)
            if back != data:
                bad = next(i for i in range(size) if back[i] != data[i])
                sys.exit(f"verify FAILED in {name} at ${addr + bad:04X}: "
                         f"wrote {data[bad]:02X}, read {back[bad]:02X}")
            print(f"  {name:<14} ${addr:04X} {size:>3}B  ok")

        # 1b. Signal the derived-state rebuild.  obj_state was replaced
        #     wholesale, so the engine's inventory[] cache still describes
        #     the PREVIOUS state; game.c rebuilds it from obj_state when it
        #     sees this flag (`if (inv_reload_pending) inv_rebuild();`).
        #     The on-cart loader raises it too — saveload.s do_read, the
        #     step right before it hands the scene rebuild over — and this
        #     restore is documented there as following the same contract.
        #     Without it the UI walks a stale cache against foreign object
        #     state and draws the PRE-restore inventory.  (It does not cause
        #     the room-83 wedge that was chased alongside this — that was
        #     game_change_room calling _ego_adjust_pos inside the $0340
        #     copier-blob window, since fixed.)
        #
        #     This is the one symbol restore cannot take from a fixed
        #     address (it is linker-placed in the $E000 image), so it needs
        #     a game.lbl matching the RUNNING cart.  Warn rather than fail —
        #     the state poke above is still worth having.
        lbl = os.path.join(ROOT, "src", "game.lbl")
        try:
            addr = Symbols(lbl).addr("_inv_reload_pending")
            mon.write_byte(addr, 1)
            print(f"  inv_reload_pending ${addr:04X}  set (rebuild inventory[])")
        except Exception as e:
            print(f"  WARNING: could not set inv_reload_pending ({e}).\n"
                  f"           Inventory UI will show the PRE-restore items "
                  f"and may crash.\n"
                  f"           Needs src/game.lbl from the running build.")

        # EXT2 holds the PRE-restore room's object states, and the room
        # change below writes EXT2 into the object-state bits before it
        # clears it (game/objbits.s) — over the bits just restored.  Empty
        # it, as the engine's own load does (saveload.s @poke).
        mon.write_byte(EXT2_CNT, 0)

        # 2. Queue a clean room change through the engine's own mailbox so
        #    the scene/UI rebuild from the restored state.
        if args.no_load:
            print("  (room change skipped — state is live but the scene "
                  "won't refresh until the next room load)")
        else:
            if room is None:
                sys.exit("snapshot has no room metadata; pass --room")
            mon.write_byte(VM_LDROOM_PRESERVE_ACTORS, 0)
            if x is not None and y is not None and (x or y):
                mon.write_bytes(VM_SPAWN_X_LO,
                                x & 0xFF, (x >> 8) & 0xFF,
                                y & 0xFF, (y >> 8) & 0xFF)
            else:
                # zeros = engine spawn-table fallback for the room
                mon.write_bytes(VM_SPAWN_X_LO, 0, 0, 0, 0)
            mon.write_byte(VM_PENDING_ROOM, room)
            print(f"  room change queued: room {room}, spawn "
                  f"{'(' + str(x) + ',' + str(y) + ')' if x or y else 'default'}")
    finally:
        mon.close()
    print("restore done — game resumes on monitor disconnect")


# ---------------------------------------------------------------------------
# Binary on-cart savegame format (v2) — keep in lockstep with the engine
# serializer and docs/archive/plan_save_load_and_cart_handoff.md.
# ---------------------------------------------------------------------------
SAV_MAGIC = b"MI64"
SAV_HEADER_SIZE = 12
SAV_FLAG_EGO_POS = 0x01


def _sav_checksum(payload):
    return sum(payload) & 0xFFFF


def _save_map_hash():
    """SAVE_MAP_HASH for the CURRENT build (src/game/game_limits.h, generated
    by tools/build/gen_game_limits.py).  The engine rejects a save whose hash byte
    differs from its own — that guard is what stops a cart-1 save loading on
    cart-2 — so an exported file must carry the hash of the build it is meant
    for.  Regenerate game_limits.h (any `make`) if this is missing."""
    from game_paths import game_limits_h
    path = game_limits_h()       # the active game's, not the last build's
    try:
        text = open(path).read()
    except OSError:
        sys.exit(f"{path} not found — run `make` once so gen_game_limits.py "
                 f"writes it; the .sav header needs its SAVE_MAP_HASH byte")
    m = re.search(r"#define\s+SAVE_MAP_HASH\s+(0[xX][0-9a-fA-F]+|\d+)", text)
    if not m:
        sys.exit(f"no SAVE_MAP_HASH in {path}")
    return int(m.group(1), 0) & 0xFF


def snap_to_sav(snap):
    """JSON snapshot dict -> binary .sav bytes."""
    regions = dict(snap["regions"])
    # Pre-v7 snapshots have no text slot: export the engine's boot default
    # (src/gfx/bmptext.c bmptext_init: x 160, y 8, center|overhead).
    regions.setdefault("text_slot", bytes([160, 0, 8, 0, 3]).hex())
    # Pre-v5 snapshots have no object-state bits: export them clear.
    if OBJBITS_BYTES:
        regions.setdefault("obj_bits", bytes(OBJBITS_BYTES).hex())
    payload = b"".join(bytes.fromhex(regions[name])
                       for name, _, _ in REGIONS)
    expected = sum(size for _, _, size in REGIONS)
    if len(payload) != expected:
        sys.exit(f"snapshot regions incomplete for export: have "
                 f"{len(payload)} payload bytes, format needs {expected} "
                 f"(v1 snapshot without bitvars? re-dump, or import a .sav)")
    room = snap.get("room")
    if room is None:
        sys.exit("snapshot has no room metadata; cannot export")
    x, y = snap.get("ego_x"), snap.get("ego_y")
    flags = SAV_FLAG_EGO_POS if (x is not None and y is not None) else 0
    x, y = x or 0, y or 0
    csum = _sav_checksum(payload)
    # Stamp the ENGINE's current on-disk version, not this tool's
    # FORMAT_VERSION.  Those two drifted apart long ago and the header byte is
    # the engine's: begin_read accepts SAV_VERSION / SAV_VERSION_MIN only, so
    # writing FORMAT_VERSION here produced a file the cart rejected with
    # ERR_FORMAT — export has been unusable since the engine reached v5.
    # v4+ also carry a 13th SAVE_MAP_HASH byte, which is a build constant:
    # read it out of the generated header rather than claiming we can't.
    hdr = (SAV_MAGIC + bytes([ENGINE_VER_WRITE, room & 0xFF,
                              x & 0xFF, (x >> 8) & 0xFF, y & 0xFF, flags,
                              csum & 0xFF, (csum >> 8) & 0xFF]))
    assert len(hdr) == SAV_HEADER_SIZE
    if ENGINE_VER_WRITE >= ENGINE_VER_MAPHASH:
        hdr += bytes([_save_map_hash()])
    return hdr + payload


def sav_to_snap(blob, source_name=""):
    """Binary .sav bytes -> JSON snapshot dict (validates like the engine)."""
    if blob[:4] != SAV_MAGIC:
        sys.exit(f"{source_name}: bad magic {blob[:4]!r}")
    fmt = blob[4]
    # `fmt` is the ENGINE's on-disk version (saveload.s SAV_VERSION), which is
    # NOT this tool's FORMAT_VERSION — they drifted apart long ago.  How many
    # bulk regions the payload carries is a property of the engine version:
    #   <= 3  vars, bitvars, obj_state
    #      4  + nothing (map-hash header byte added)
    #      5  + persist_val
    #      6  + actor_room
    #      7  + text_slot
    #      8  + talk_color
    #      9  + actor_class
    #  >= 10  + obj_bits (games with limits.object_state_bits)
    # Missing trailing regions are filled (REGION_FILL, else zero), mirroring the engine's own
    # NREGEFF upgrade path.  The map-hash byte (v4+) is skipped, not checked:
    # it is a build constant this tool has no access to.
    if not (ENGINE_VER_MIN <= fmt <= ENGINE_VER_MAX):
        sys.exit(f"{source_name}: engine save version {fmt}, this tool reads "
                 f"v{ENGINE_VER_MIN}..v{ENGINE_VER_MAX}")
    hdr_size = SAV_HEADER_SIZE + 1 if fmt >= ENGINE_VER_MAPHASH else SAV_HEADER_SIZE
    n_regions = len(REGIONS) - sum(len(names) for ver, names
                                   in ENGINE_VER_REGIONS if fmt < ver)
    file_regions = REGIONS[:n_regions]
    payload = blob[hdr_size:]
    expected = sum(size for _, _, size in file_regions)
    if len(payload) != expected:
        sys.exit(f"{source_name}: payload {len(payload)} bytes, "
                 f"expected {expected}")
    csum = blob[10] | (blob[11] << 8)
    if csum != _sav_checksum(payload):
        sys.exit(f"{source_name}: checksum mismatch "
                 f"(file ${csum:04X}, computed ${_sav_checksum(payload):04X})")
    for name, _, size in REGIONS[n_regions:]:
        payload = bytes(payload) + bytes([REGION_FILL.get(name, 0)] * size)
    regions, ofs = {}, 0
    for name, _, size in REGIONS:
        regions[name] = payload[ofs:ofs + size].hex()
        ofs += size
    flags = blob[9]
    return {
        "format": FORMAT_VERSION,
        "date": datetime.datetime.now().isoformat(timespec="seconds"),
        "git_head": _git_head(),
        "note": f"imported from {source_name}",
        "room": blob[5],
        "ego_x": (blob[6] | (blob[7] << 8)) if flags & SAV_FLAG_EGO_POS else None,
        "ego_y": blob[8] if flags & SAV_FLAG_EGO_POS else None,
        "regions": regions,
    }


def cmd_export(args):
    snap = json.load(open(args.file))
    blob = snap_to_sav(snap)
    out = args.output or (os.path.splitext(args.file)[0] + ".sav")
    with open(out, "wb") as f:
        f.write(blob)
    print(f"exported {out} ({len(blob)} bytes, room {snap.get('room')})")
    if args.d64:
        _sav_into_d64(out, args.d64, args.slot)


def _sav_into_d64(sav_path, d64_path, slot):
    c1541 = os.environ.get("C1541", "c1541")
    if not os.path.exists(d64_path):
        r = subprocess.run([c1541, "-format", "mi64 saves,01", "d64", d64_path],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"c1541 format failed: {r.stderr or r.stdout}")
        print(f"created {d64_path}")
    fname = f"mi64.sav{slot}"
    subprocess.run([c1541, d64_path, "-delete", fname],
                   capture_output=True, text=True)  # ignore not-found
    r = subprocess.run([c1541, d64_path, "-write", sav_path, f"{fname},s"],
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"c1541 write failed: {r.stderr or r.stdout}")
    print(f"wrote {fname} (SEQ) into {d64_path}")


def cmd_import(args):
    blob = open(args.file, "rb").read()
    snap = sav_to_snap(blob, source_name=os.path.basename(args.file))
    out = args.output or (os.path.splitext(args.file)[0] + ".json")
    with open(out, "w") as f:
        json.dump(snap, f, indent=2)
        f.write("\n")
    print(f"imported {out} (room {snap['room']}, ego "
          f"({snap['ego_x']},{snap['ego_y']}))")
    _print_summary(snap)


def _print_summary(snap):
    names = _load_obj_names()
    inv = [(cid, names.get(cid, "?")) for cid, st, owner, rm in _obj_records(snap)
           if owner == OWNER_PLAYER]
    print(f"  inventory ({len(inv)}): " +
          (", ".join(f"{n} [{c}]" for c, n in inv) or "(empty)"))


def cmd_show(args):
    snap = json.load(open(args.file))
    print(f"snapshot: {args.file}")
    print(f"  date {snap.get('date')}  head {snap.get('git_head')}  "
          f"note: {snap.get('note') or '-'}")
    print(f"  room {snap.get('room')}  ego ({snap.get('ego_x')},{snap.get('ego_y')})")
    _print_summary(snap)

    names = _load_obj_names()
    moved = [(cid, st, owner, rm) for cid, st, owner, rm in _obj_records(snap)
             if st or owner or rm]
    print(f"  object records with any state ({len(moved)}):")
    for cid, st, owner, rm in moved:
        room_col = "" if rm is None else f" room={rm}"
        print(f"    [{cid:3}] {names.get(cid, '?'):<24} "
              f"state={st} owner={owner}{room_col}")

    vars_raw = bytes.fromhex(snap["regions"]["vars"])
    nz = [(i, vars_raw[2 * i] | (vars_raw[2 * i + 1] << 8))
          for i in range(256) if vars_raw[2 * i] or vars_raw[2 * i + 1]]
    print(f"  nonzero globals ({len(nz)}):")
    for i, v in nz:
        tag = "  (bit-packed Bit[%d..%d])" % ((i - 140) * 16, (i - 140) * 16 + 15) \
            if 140 <= i <= 175 else ""
        print(f"    Var[{i:3}] = {v:5}  ${v:04X}{tag}")

    bv_hex = snap["regions"].get("bitvars")
    if bv_hex is None:
        print("  bitvars: (not captured — v1 snapshot)")
    else:
        bv = bytes.fromhex(bv_hex)
        set_bits = [i * 8 + b for i, byte in enumerate(bv)
                    for b in range(8) if byte & (1 << b)]
        print(f"  set bitvars ({len(set_bits)}): " +
              (", ".join(str(n) for n in set_bits) or "(none)"))


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=6510)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dump", help="capture story state from the running game")
    d.add_argument("-o", "--output",
                   default=os.path.join(ROOT, "scenarios", "progress_snapshot.json"))
    d.add_argument("--note", help="free-text note stored in the snapshot")
    d.set_defaults(func=cmd_dump)

    r = sub.add_parser("restore", help="poke a snapshot into the running game")
    r.add_argument("file")
    r.add_argument("--room", type=int, help="override room to load")
    r.add_argument("--x", type=int, help="override ego spawn x")
    r.add_argument("--y", type=int, help="override ego spawn y")
    r.add_argument("--no-load", action="store_true",
                   help="poke state only; skip the room reload")
    r.set_defaults(func=cmd_restore)

    s = sub.add_parser("show", help="pretty-print a snapshot file")
    s.add_argument("file")
    s.set_defaults(func=cmd_show)

    e = sub.add_parser("export", help="JSON snapshot -> binary .sav savegame")
    e.add_argument("file")
    e.add_argument("-o", "--output", help="output .sav (default: FILE.sav)")
    e.add_argument("--d64", help="also write into this .d64 as MI64.SAV<slot>")
    e.add_argument("--slot", type=int, default=1, help="slot number (default 1)")
    e.set_defaults(func=cmd_export)

    i = sub.add_parser("import", help="binary .sav savegame -> JSON snapshot")
    i.add_argument("file")
    i.add_argument("-o", "--output", help="output .json (default: FILE.json)")
    i.set_defaults(func=cmd_import)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
