#!/usr/bin/env python3
"""
SCUMM64 Object Name & Message Bank Builder

Builds a ROM bank containing inventory item alias names AND dialogue messages
for all rooms. Room object names are stored in room bundles, not here.
Both sections are stored in compact formats optimized for bank-switch lookup.

Output format:
  Section 1 - Inventory Item Aliases (starts at $8000):
    - Global header (8 bytes): "NM64" magic, version, room count
    - Room index table (6 bytes per room)
    - Per-room data: object index + string pool
    - Only contains entries for objects with SCUMM->SCUMM64 ID remaps (inventory items)

  Section 2 - Messages (starts after names):
    - Global header (8 bytes): "MS64" magic, version, room count
    - Room index table (6 bytes per room)
    - Per-room data: message index + string pool

Usage:
    python3 build_name_bank.py data/rooms/ -o banks/name_bank.bin
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import List, Dict, Tuple

sys.path.insert(0, str(TOOLS))
from scumm2mi64 import game_config  # noqa: E402

# Constants
NAME_MAGIC = b'NM64'
MSG_MAGIC = b'MS64'
VERSION = 1
BANK_SIZE = 16384  # 16KB: Bank 25 ROML+ROMH only.
# Was 64KB across banks 25/1/44/45 to leave room for MS64 stripped-message
# fallback. Now that single-screen rooms with messages get 16KB bundles
# (build_crt.py allocates a dedicated bank), the name bank only needs to hold
# inventory aliases + room table + class table — easily under 16KB. Banks
# 1/44/45 are returned to the room packer.
MAX_NAME_LEN = 31  # Max name length (32 byte buffer - 1 for null)
MAX_MSG_LEN = 163  # Max message length (164 byte MSG_BUFFER - 1 for null)

@dataclass
class ObjectName:
    """Single object name entry"""
    obj_id: int
    name: str

@dataclass
class RoomNames:
    """All object names for a room"""
    room_id: int
    objects: List[ObjectName]

@dataclass
class RoomMessage:
    """Single message entry"""
    msg_id: int
    text: str

@dataclass
class RoomMessages:
    """All messages for a room"""
    room_id: int
    messages: List[RoomMessage]

def ascii_to_petscii(text: str) -> bytes:
    """Convert ASCII text to PETSCII bytes for bmptext renderer.

    bmptext font uses PETSCII conventions:
      65-90  (bit 7 clear) → font_lower[] → lowercase glyphs
      193-218 (bit 7 set)  → font_upper[] → uppercase glyphs

    cc65 compiled strings get this automatically, but data from
    JSON/Python needs explicit conversion.

    Escape sequences (0x01 + var_idx) are passed through unchanged.
    """
    from scumm2mi64.game_config import fold_text
    text = fold_text(text)          # accents the UI font lacks (plan M8)
    result = bytearray()
    i = 0
    while i < len(text):
        code = ord(text[i])
        if code == 0x01:
            # Variable substitution escape: pass marker + var_idx unchanged
            result.append(code)
            i += 1
            if i < len(text):
                result.append(ord(text[i]))
            i += 1
            continue
        if 65 <= code <= 90:       # ASCII uppercase A-Z
            code = code + 128      # → PETSCII uppercase 193-218
        elif 97 <= code <= 122:    # ASCII lowercase a-z
            code = code - 32       # → PETSCII lowercase 65-90
        elif code >= 256:
            code = ord('?')
        result.append(code)
        i += 1
    return bytes(result)


def load_room_objects(room_dir: Path) -> RoomNames:
    """Load objects from a room directory"""
    room_json = room_dir / "room.json"
    objects_json = room_dir / "objects.json"

    if not room_json.exists() or not objects_json.exists():
        return None

    with open(room_json) as f:
        room_data = json.load(f)

    with open(objects_json) as f:
        objects_data = json.load(f)

    room_id = room_data.get("room_id", 0)

    objects = []
    for obj in objects_data:
        obj_id = obj.get("id", 0)
        name = obj.get("name", "")

        # Skip objects without names or with empty names
        if not name or name.strip() == "":
            continue

        # Truncate long names
        if len(name) > MAX_NAME_LEN:
            name = name[:MAX_NAME_LEN]

        # Clean up name (remove trailing @@@@ padding from SCUMM)
        name = name.rstrip('@').strip()
        if not name:
            continue

        objects.append(ObjectName(obj_id=obj_id, name=name))

    return RoomNames(room_id=room_id, objects=objects)

def build_room_data(room: RoomNames) -> bytes:
    """Build binary data for a single room's names

    Format:
      Object Index: [obj_id (2), string_offset (2)] × count
      String Pool: null-terminated strings
    """
    if not room.objects:
        return bytes()

    # Calculate string pool
    strings = []
    string_offsets = []
    current_offset = len(room.objects) * 4  # Index table size

    for obj in room.objects:
        string_offsets.append(current_offset)
        name_bytes = ascii_to_petscii(obj.name) + b'\x00'
        strings.append(name_bytes)
        current_offset += len(name_bytes)

    # Build index table
    index_data = bytearray()
    for i, obj in enumerate(room.objects):
        index_data.extend(struct.pack('<HH', obj.obj_id, string_offsets[i]))

    # Combine index + strings
    result = bytes(index_data)
    for s in strings:
        result += s

    return result

def load_room_messages(room_dir: Path) -> RoomMessages:
    """Load messages from a room's scripts.json"""
    room_json = room_dir / "room.json"
    scripts_json = room_dir / "scripts.json"

    if not room_json.exists() or not scripts_json.exists():
        return None

    with open(room_json) as f:
        room_data = json.load(f)

    with open(scripts_json) as f:
        scripts_data = json.load(f)

    room_id = room_data.get("room_id", 0)
    messages_list = scripts_data.get("messages", [])

    if not messages_list:
        return None

    messages = []
    for i, msg in enumerate(messages_list):
        if not msg:
            continue

        # Keep blank messages (single space) — they're used as "clear text" markers.
        # The VM emits PRINT_BASE with these msg_ids, so they must be findable.

        # Truncate long messages
        if len(msg) > MAX_MSG_LEN:
            msg = msg[:MAX_MSG_LEN]

        messages.append(RoomMessage(msg_id=i, text=msg))

    if not messages:
        return None

    return RoomMessages(room_id=room_id, messages=messages)

def build_room_messages_data(room: RoomMessages) -> bytes:
    """Build binary data for a single room's messages

    Format:
      Message Index: [msg_id (1), string_offset (2)] × count
      String Pool: null-terminated strings (PETSCII encoded)
    """
    if not room.messages:
        return bytes()

    # Calculate string pool.
    # Deduplicate identical message text within the same room so multiple msg_id
    # entries can point to the same string offset.
    strings = []
    string_offsets = []
    current_offset = len(room.messages) * 3  # Index table size (3 bytes per entry)
    text_to_offset = {}

    for msg in room.messages:
        existing_off = text_to_offset.get(msg.text)
        if existing_off is not None:
            string_offsets.append(existing_off)
            continue

        string_offsets.append(current_offset)
        text_to_offset[msg.text] = current_offset

        # Encode to PETSCII bytes (ASCII→PETSCII conversion)
        msg_bytes = bytearray(ascii_to_petscii(msg.text))
        msg_bytes.append(0)  # Null terminator
        strings.append(bytes(msg_bytes))
        current_offset += len(msg_bytes)

    # Build index table
    index_data = bytearray()
    for i, msg in enumerate(room.messages):
        # msg_id (1 byte) + string_offset (2 bytes little-endian)
        index_data.append(msg.msg_id & 0xFF)
        index_data.extend(struct.pack('<H', string_offsets[i]))

    # Combine index + strings
    result = bytes(index_data)
    for s in strings:
        result += s

    return result

def build_messages_section(rooms: List[RoomMessages], verbose: bool = False, base_offset: int = 0) -> bytes:
    """Build complete messages section binary.

    base_offset: absolute offset in name bank where this section starts.
    Used to align room data so no room straddles the 0x4000 bank boundary
    (Bank 25 ROML+ROMH vs Bank 1 ROML extension).
    """

    # Filter out rooms without messages and sort by room_id
    rooms = [r for r in rooms if r and r.messages]
    rooms.sort(key=lambda r: r.room_id)

    if not rooms:
        return bytes()

    if verbose:
        print(f"Building messages section with {len(rooms)} rooms")
        for r in rooms:
            print(f"  Room {r.room_id}: {len(r.messages)} messages")

    # Build per-room data first to calculate offsets
    room_data_list = []
    for room in rooms:
        data = build_room_messages_data(room)
        room_data_list.append(data)

    # Calculate offsets
    # Header: 8 bytes
    # Room index: 6 bytes per room
    header_size = 8
    room_index_size = len(rooms) * 6
    data_start = header_size + room_index_size

    # Reorder rooms to avoid bank boundary straddles.
    # The name bank spans multiple 8KB banks. A single name_copy call cannot
    # span a bank boundary, so no room's data may straddle one.
    # Boundaries are at $2000, $4000, $6000, ... (every 8KB from abs offset 0).
    # Strategy: greedily pack rooms before each boundary to minimize padding.
    BANK_CHUNK = 0x2000  # 8KB per ROM half
    data_abs_start = base_offset + data_start

    # Build ordered room list and padding schedule
    remaining_indices = list(range(len(rooms)))
    ordered_indices = []
    boundary_pads = {}  # index_in_ordered → pad_bytes

    cumulative = data_abs_start
    while remaining_indices:
        # Find next boundary
        next_boundary = ((cumulative // BANK_CHUNK) + 1) * BANK_CHUNK
        capacity = next_boundary - cumulative

        # Greedy-fit rooms before boundary (largest first)
        candidates = [(i, len(room_data_list[i])) for i in remaining_indices]
        candidates.sort(key=lambda x: -x[1])

        fit = []
        used = 0
        for idx, size in candidates:
            if used + size <= capacity:
                fit.append(idx)
                used += size

        ordered_indices.extend(fit)
        for idx in fit:
            remaining_indices.remove(idx)
        cumulative += used

        # If there are remaining rooms, add padding to reach boundary
        if remaining_indices:
            pad = capacity - used
            if pad > 0:
                boundary_pads[len(ordered_indices)] = pad
                cumulative += pad

    rooms = [rooms[i] for i in ordered_indices]
    room_data_list = [room_data_list[i] for i in ordered_indices]

    # Build room index (with padding at boundaries)
    room_index = bytearray()
    current_offset = data_start
    for i, room in enumerate(rooms):
        if i in boundary_pads:
            current_offset += boundary_pads[i]
        room_index.extend(struct.pack('<BBHH',
            room.room_id,
            len(room.messages),
            current_offset,
            0  # Reserved
        ))
        current_offset += len(room_data_list[i])

    total_pad = sum(boundary_pads.values())
    if verbose and total_pad > 0:
        print(f"  Bank boundary padding: {total_pad} bytes across {len(boundary_pads)} boundaries")

    # Build header
    header = bytearray(8)
    header[0:4] = MSG_MAGIC
    header[4] = VERSION
    header[5] = len(rooms)
    header[6] = 0  # Reserved
    header[7] = 0  # Reserved

    # Combine all parts with padding at boundaries
    result = bytes(header) + bytes(room_index)
    for i, data in enumerate(room_data_list):
        if i in boundary_pads:
            result += bytes(boundary_pads[i])
        result += data

    return result

def build_name_bank(rooms: List[RoomNames], msg_rooms: List[RoomMessages] = None, verbose: bool = False, room_table_data: bytes = None, class_table_data: bytes = None) -> Tuple[bytes, int, int]:
    """Build complete name bank binary with object names and room table.

    Returns:
        Tuple of (bank_data, names_size, room_table_size)
    """

    # Filter out empty rooms and sort by room_id
    rooms = [r for r in rooms if r and r.objects]
    rooms.sort(key=lambda r: r.room_id)

    if verbose:
        print(f"Building name bank with {len(rooms)} rooms")
        for r in rooms:
            print(f"  Room {r.room_id}: {len(r.objects)} objects")

    # Build per-room data first to calculate offsets
    room_data_list = []
    for room in rooms:
        data = build_room_data(room)
        room_data_list.append(data)

    # Calculate offsets
    # Header: 8 bytes
    # Room index: 6 bytes per room
    header_size = 8
    room_index_size = len(rooms) * 6
    data_start = header_size + room_index_size

    # Build room index
    room_index = bytearray()
    current_offset = data_start
    for i, room in enumerate(rooms):
        room_index.extend(struct.pack('<BBHH',
            room.room_id,
            len(room.objects),
            current_offset,
            0  # Reserved
        ))
        current_offset += len(room_data_list[i])

    # Build header
    # Bytes 6-7: room table offset (little-endian u16), 0 if none
    header = bytearray(8)
    header[0:4] = NAME_MAGIC
    header[4] = VERSION
    header[5] = len(rooms)

    # Combine names section (without header yet, we need to know final size)
    names_body = bytes(room_index)
    for data in room_data_list:
        names_body += data

    # Calculate names section size (header + body)
    names_size = 8 + len(names_body)

    names_section = bytes(header) + names_body

    # Append room table binary if provided
    room_table_section = bytes()
    if room_table_data:
        # Pre-encode the room table ADDRESS (not just offset) in header[6-7]:
        #   header[6] = names_size & 0xFF        (offset lo)
        #   header[7] = (names_size >> 8) | 0x80 (ROM base $8000 OR'd with hi)
        # Lets the engine readers (lookup_room_bank in obj_class.s and
        # get_room_info in game.c) drop the `ora #$80` step that used to
        # blow MAIN by 4 bytes when the names section grew past one page.
        # Bank is 16 KB so offset hi never sets bit 7 — bitwise-OR is
        # equivalent to adding $80 and avoids a carry chain.
        struct.pack_into('<BB', header, 6,
                         names_size & 0xFF,
                         ((names_size >> 8) & 0x7F) | 0x80)
        names_section = bytes(header) + names_body
        room_table_section = room_table_data
        if verbose:
            print(f"  Room table: {len(room_table_data)} bytes at offset 0x{names_size:04X}")
    else:
        struct.pack_into('<H', header, 6, 0)
        names_section = bytes(header) + names_body

    # Build messages section if provided
    messages_section = bytes()
    msg_offset = 0
    if msg_rooms:
        msg_rooms = [r for r in msg_rooms if r and r.messages]
        if msg_rooms:
            msg_offset = len(names_section) + len(room_table_section)
            messages_section = build_messages_section(msg_rooms, verbose, base_offset=msg_offset)
            if verbose:
                print(f"  Messages section: {len(messages_section)} bytes at offset 0x{msg_offset:04X}")

    # Build class table section if provided
    class_table_section = bytes()
    class_table_offset = 0
    if class_table_data:
        class_table_offset = len(names_section) + len(room_table_section) + len(messages_section)
        class_table_section = class_table_data
        if verbose:
            print(f"  Class table: {len(class_table_data)} bytes at offset 0x{class_table_offset:04X}")

    # Combine sections
    result = names_section + room_table_section + messages_section + class_table_section

    # Tail (last 6 bytes of bank):
    #   0x3FFA-0x3FFB: payload end (build-time only: build_crt.py offers
    #                  [end, 0x3FFA) to the gap pool; the engine never reads it)
    #   0x3FFC-0x3FFD: CL64 class table offset (0 = none)   -> $BFFC
    #   0x3FFE-0x3FFF: MS64 messages offset (0 = none)      -> $BFFE
    # Padding is $FF (erased flash), so the pool's $FF safety net accepts it.
    TAIL_SIZE = 6
    if len(result) > BANK_SIZE - TAIL_SIZE:
        raise ValueError(f"Name bank overflow: {len(result)} > {BANK_SIZE - TAIL_SIZE} bytes (need {TAIL_SIZE} for tail pointers)")

    payload_end = len(result)
    result += b'\xFF' * (BANK_SIZE - TAIL_SIZE - len(result))
    result += struct.pack('<H', payload_end)
    result += struct.pack('<H', class_table_offset)
    result += struct.pack('<H', msg_offset)

    return result, names_size, len(room_table_section), len(messages_section)

def main():
    parser = argparse.ArgumentParser(description='Build SCUMM64 object name and message bank')
    parser.add_argument('rooms_dir', help='Directory containing room_XXX subdirectories')
    parser.add_argument('-o', '--output', default='name_bank.bin', help='Output file')
    parser.add_argument('-v', '--verbose', action='store_true', help='Verbose output')
    parser.add_argument('--obj-defs', type=Path, default=None,
                        help='Object definitions JSON (adds remapped ID aliases to name bank)')
    parser.add_argument('--room-table', type=Path, default=None,
                        help='Room table binary (from build_crt.py) to embed in name bank')
    parser.add_argument('--class-table', type=Path, default=None,
                        help='Class data table binary (from build_class_table.py) to embed')
    parser.add_argument('--cart', default=None,
                        help='cart id — resolve per-cart object ids AND filter '
                             'room dirs to this cart only (3c)')
    args = parser.parse_args()

    # Build SCUMM→SCUMM64 remap from obj-defs (only for objects where scumm_id != id)
    id_remap = {}  # scumm_id → mi64_id
    remap_room = {}  # scumm_id → initial_room
    if args.obj_defs and args.obj_defs.exists():
        with open(args.obj_defs) as f:
            obj_defs = json.load(f)
        from game_paths import apply_cart_ids  # 3c per-cart id resolution
        obj_defs = apply_cart_ids(obj_defs, args.cart)
        for entry in obj_defs:
            mi64_id = entry['id']
            scumm_id = entry.get('scumm_id', mi64_id)
            if scumm_id != mi64_id:
                id_remap[scumm_id] = mi64_id
                remap_room[scumm_id] = entry.get('initial_room', 0)
        if id_remap:
            print(f"Object ID remap: {id_remap}")

    # '#'-placeholder → 0x01 <var> escape rules (REQUIRED section; keyed by
    # SCUMM obj id). See patches.json "name_var_escapes".
    name_escapes = game_config.int_keyed('name_var_escapes')
    for var in name_escapes.values():
        if not (0 <= var <= 255):
            raise SystemExit(f"name_var_escapes: var id out of range: {var}")

    rooms_dir = Path(args.rooms_dir)
    if not rooms_dir.exists():
        print(f"Error: {rooms_dir} not found")
        return 1

    # Include room dirs that belong to an enabled cart (game.json carts[]).
    # The rooms/ tree can hold extra converted dirs (e.g. the cart2 trial set)
    # that must not leak names/messages into this cart's bank 25.
    #
    # 3c NOTE: this UNIONS all carts' rooms on purpose today — a cart-2 build's
    # name bank must resolve the names of CARRIED-SURVIVOR part-1 items (fish,
    # pieces of eight, …) whose rooms live only on cart 1, so the union feeds
    # those names in.  That is safe ONLY while the 20..57 compact ids are NOT
    # yet reused across carts.  When 3c gives cart-2 objects id_by_cart
    # overrides that reuse cart-1's ids, this MUST become "active cart's rooms
    # + the carried-survivor pin set" (by initial_room bypass), or cart1's
    # room-28 mug and cart2's room-7 feather pen would both emit a name for id
    # 24.  See docs/archive/plan_save_load_and_cart_handoff.md §3c.
    from game_paths import GamePaths
    # Only COMPACT objects (mi64 id < MAX_OBJECTS) get ROM name-bank entries;
    # room-only objects (>= MAX_OBJECTS, incl. the whole-game migration's
    # pool-remapped >= 40000 ids) resolve their names from the room bundle.
    _max_obj = int(GamePaths().manifest()['limits']['max_objects'])
    cart_dirs = {r['dir'] for c in GamePaths().manifest()['carts']
                 for r in c['rooms']}

    # Find all room directories
    rooms = []
    msg_rooms = []
    skipped_off_cart = 0
    for subdir in sorted(rooms_dir.iterdir()):
        if subdir.is_dir() and subdir.name.startswith('room_'):
            if subdir.name not in cart_dirs:
                skipped_off_cart += 1
                continue
            # Object names: include inventory items (obj_id < 80) in name bank.
            # Room object names (obj_id >= 80) are stored in room bundles.
            if id_remap:
                room_data = load_room_objects(subdir)
                if room_data:
                    aliases = []
                    for obj in room_data.objects:
                        if obj.obj_id in id_remap:
                            # SCUMM ID → SCUMM64 ID remap
                            mi64_id = id_remap[obj.obj_id]
                            if mi64_id >= _max_obj:
                                continue  # room-only (pool/identity): bundle names it
                            name = obj.name
                            if obj.obj_id in name_escapes:
                                # '#' placeholder run → 0x01 <var> escape
                                # (engine text pipeline substitutes the
                                # var's decimal value at render time)
                                name = re.sub(
                                    r'#+',
                                    chr(1) + chr(name_escapes[obj.obj_id]),
                                    name, count=1)
                            aliases.append(ObjectName(obj_id=mi64_id, name=name))
                            if args.verbose:
                                print(f"  Alias: obj {obj.obj_id} -> {mi64_id} ({obj.name}) in room {room_data.room_id}")
                        elif obj.obj_id < 80 and obj.name:
                            # Already SCUMM64 inventory ID
                            aliases.append(ObjectName(obj_id=obj.obj_id, name=obj.name))
                            if args.verbose:
                                print(f"  Inventory: obj {obj.obj_id} ({obj.name}) in room {room_data.room_id}")
                    if aliases:
                        room = RoomNames(room_id=room_data.room_id, objects=aliases)
                        rooms.append(room)
                        if args.verbose:
                            total_chars = sum(len(o.name) for o in room.objects)
                            print(f"Loaded {subdir.name}: {len(room.objects)} alias objects, {total_chars} chars")

            # Include messages for rooms whose bundles had messages stripped
            # (single-screen rooms > 8KB). Check the .bundle file: if its message
            # count byte is 0 but scripts.json has messages, they were stripped.
            bundles = list(subdir.glob('*.bundle'))
            if bundles:
                with open(bundles[0], 'rb') as bf:
                    bdata = bf.read()
                if len(bdata) >= 35:
                    scr_off = bdata[26] | (bdata[27] << 8)
                    scr_sz = bdata[28] | (bdata[29] << 8)
                    msg_start = scr_off + scr_sz
                    bundle_msg_count = bdata[msg_start] if msg_start < len(bdata) else 0
                    # 0x00 + nonzero LE16 is a wide table (> 255 messages), not stripped
                    if bundle_msg_count == 0 and not any(bdata[msg_start + 1:msg_start + 3]):
                        room_msgs = load_room_messages(subdir)
                        if room_msgs:
                            msg_rooms.append(room_msgs)
                            if args.verbose:
                                print(f"  Messages (stripped): room {room_msgs.room_id}, {len(room_msgs.messages)} messages")

    if skipped_off_cart:
        print(f"Skipped {skipped_off_cart} room dir(s) not on any enabled cart")

    # Seed name-bank aliases directly from object_defs for COMPACT objects
    # (id < MAX_OBJECTS), keyed by initial_room.  Inventory items with no room
    # placement (no OBHD <code>) never appear in any objects.json, so the
    # room-object pass above can't name them (they relied on a coincidental id
    # collision in the pre-migration id space).  Skip an id already aliased in
    # its room — room-object aliases win (they carry the '#####' money escape,
    # dynamic setObjectName, etc.).  Object-model migration 2026-07-26.
    if args.obj_defs and args.obj_defs.exists():
        active_room_ids = set()
        for dn in cart_dirs:
            m = re.match(r'room_(\d+)_', dn)
            if m:
                active_room_ids.add(int(m.group(1)))
        rooms_by_id = {}
        for r in rooms:
            rooms_by_id.setdefault(r.room_id, r)
        seeded = 0
        for entry in obj_defs:
            mi = entry['id']
            if mi >= _max_obj:
                continue
            name = (entry.get('name') or '').rstrip('@').strip()
            room_id = entry.get('initial_room', 0)
            if not name or not room_id or room_id not in active_room_ids:
                continue
            if len(name) > MAX_NAME_LEN:
                name = name[:MAX_NAME_LEN]
            r = rooms_by_id.get(room_id)
            if r is None:
                r = RoomNames(room_id=room_id, objects=[])
                rooms.append(r)
                rooms_by_id[room_id] = r
            if any(o.obj_id == mi for o in r.objects):
                continue  # room-object alias already names it
            r.objects.append(ObjectName(obj_id=mi, name=name))
            seeded += 1
        if seeded:
            print(f"Seeded {seeded} object_defs aliases (placement-less inventory items)")

    if not rooms:
        # Legitimate for a small cart whose rooms hold no COMPACT objects
        # (room-only names live in the bundles) — Loom's room-viewer cart.
        print("No compact-object names on this cart (empty name bank)")

    # Load room table binary if provided
    room_table_data = None
    if args.room_table and args.room_table.exists():
        room_table_data = args.room_table.read_bytes()
        print(f"Room table: {len(room_table_data)} bytes from {args.room_table}")

    # Load class table binary if provided
    class_table_data = None
    if args.class_table and args.class_table.exists():
        class_table_data = args.class_table.read_bytes()
        print(f"Class table: {len(class_table_data)} bytes from {args.class_table}")

    # Build name bank
    try:
        bank_data, names_size, rt_size, msg_size = build_name_bank(rooms, msg_rooms, args.verbose,
                                                          room_table_data=room_table_data,
                                                          class_table_data=class_table_data)
    except ValueError as e:
        print(f"Error: {e}")
        return 1

    # Calculate stats
    total_objects = sum(len(r.objects) for r in rooms) if rooms else 0
    total_obj_chars = sum(sum(len(o.name) for o in r.objects) for r in rooms) if rooms else 0
    total_messages = sum(len(r.messages) for r in msg_rooms) if msg_rooms else 0
    used = names_size + rt_size + msg_size

    # Write output
    with open(args.output, 'wb') as f:
        f.write(bank_data)

    print(f"Created {args.output}")
    print(f"  Inventory Aliases:")
    print(f"    Rooms: {len(rooms)}")
    print(f"    Aliases: {total_objects}")
    print(f"    Total chars: {total_obj_chars}")
    print(f"    Size: {names_size} bytes")
    if rt_size:
        print(f"  Room Table: {rt_size} bytes at offset 0x{names_size:04X}")
    if msg_size:
        print(f"  Messages: {len(msg_rooms)} rooms, {total_messages} messages, {msg_size} bytes at offset 0x{names_size + rt_size:04X}")
    print(f"  MS64 pointer at 0xFFFE: 0x{names_size + rt_size if msg_size else 0:04X}")
    print(f"  Total Used: {used} / {BANK_SIZE} bytes ({100*used/BANK_SIZE:.1f}%)")

    return 0

if __name__ == '__main__':
    exit(main())
