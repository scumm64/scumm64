#!/usr/bin/env python3
"""
SCUMM64 Room Asset Builder

Builds room assets as separate files:
- .bundle: SCUMM64 v3 runtime bundle (35-byte header + objects + walkboxes + name_table + scripts)
- .wide: Raw column-major view data (wide/scrolling rooms)
- .view.zx2: ZX0-compressed C64 bitmap (single-screen rooms)
- .mask.bin: Z-plane mask data (bitpacked rows)

Input directory structure:
    room_XXX/
    ├── room.json        # Room metadata (required)
    ├── view.png         # Artwork - can be wide (640px, 960px, etc.)
    ├── mask.png         # Z-plane mask - should match view width
    ├── objects.json     # Object hotspots
    └── walkboxes.json   # Walk areas

Wide room support:
    For scrolling rooms wider than 320px, provide:
    - Single wide view.png (e.g., 500x200, 640x200, 960x200)
    - Single wide mask.png (matching width)
    Or pre-split files:
    - view_0.png, view_1.png, ... (each 320x200)
    - mask_0.png, mask_1.png, ... (each matching scale)

    Wide room processing pipeline:
    1. Split into 320px chunks (pad last chunk if needed for png2prg)
    2. Convert each chunk to C64 format
    3. Merge into column-major format (180 bytes per 8-pixel column)
    4. Chop to actual room width (removes padding from right edge)

Usage:
    python3 build_room.py data/rooms/room_001_dock/ -o banks/room_001.bundle
    python3 build_room.py data/rooms/room_001_dock/ --validate-only
    python3 build_room.py data/rooms/room_001_dock/ -v --dump-bundle
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple, Optional

# Shared bytecode walker (the OPCODE_SIZES invariant, CONTRIBUTING.md) — used to
# find positioned-drawObject targets that must keep RoomObject records.
sys.path.insert(0, str(TOOLS))
from scumm2mi64.util import iter_ops, wait_markers  # noqa: E402
from game_paths import GamePaths  # noqa: E402

# Try to import PIL for mask processing
try:
    from PIL import Image
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# C64 bitmap constants
CHARS_PER_VIEW = 40          # 40 character columns per 320px view
CHAR_ROWS = 18               # 18 character rows for 144px height
BYTES_PER_CHAR_BITMAP = 8    # 8 bytes per character cell in bitmap
BYTES_PER_COLUMN = 180       # 144 bitmap + 18 screen + 18 color per column

NO_BOX = 255
# Objects at or above this id are room-only: the 2026-07-26 object-model
# migration gives them no obj_state slot, so they cannot serve as a gate
# parent (there is nowhere to keep the state the child is gated on).
# game.json limits.max_objects (MI1/Loom 236, Indy3 229).
MAX_OBJECTS_FOR_STATE = int(GamePaths().manifest()['limits']['max_objects'])


def _room_on_active_cart(room_id: int) -> bool:
    """Is `room_id` in the cart `make CART=` is building (game.json carts)?
    True when no cart is active or the manifest lists none.  A room that is
    not on the active cart is still bundled by `make` (every room dir is),
    but it is never packed, so its objects need no runtime state slots on
    this cart -- with per-cart object ids (limits.object_ids per_cart) such a
    room's stateful objects are pool ids until its room joins a cart."""
    cart = os.environ.get("SCUMM64_CART", os.environ.get("MI64_CART"))
    carts = GamePaths().manifest().get("carts") or []
    if not cart or not carts:
        return True
    # Hub carts: one id per object, so a room's bundle is the same on every cart
    # and is built only once, under whichever cart ran make first.
    if GamePaths().manifest()["limits"].get("object_cart_plan"):
        return True
    for c in carts:
        if c.get("id") == cart:
            return any(r.get("scumm_id") == room_id for r in c.get("rooms", []))
    return True

# Tool paths
SCRIPT_DIR = TOOLS
PNG2PRG_TOOL = SCRIPT_DIR / "third_party/png2prg"
ZX0_TOOL = SCRIPT_DIR / "third_party/zx02"


@dataclass
class RoomMetadata:
    """Room metadata from room.json"""
    room_id: int
    name: str
    width: int
    height: int
    flags: int = 0
    # $D021 for this room's view, from room.json.  See process_single_view.
    #   None (key absent) = legacy: encode unforced, then store 0 regardless.
    #   "auto"            = store png2prg's own pick.  That colour then fills
    #                       the WHOLE screen, verb UI and border included —
    #                       almost never what you want.
    #   int N             = encode AGAINST N and store N, repairing cells that
    #                       cannot take it.  The backdrop rides in the colour
    #                       attributes instead, so it covers only its own cells.
    bgcolor: object = None


@dataclass
class ObjectHotspot:
    """Object hotspot data"""
    obj_id: int
    name: str
    x: int
    y: int
    width: int
    height: int
    walk_x: int
    walk_y: int
    # SCUMM containment gate (OBHD parent / parent_state, resolved to the
    # parent's SCUMM64 object id by convert_room.py + the id map).  Not part of
    # the 11-byte record — it rides in the bundle's separate gate table, which
    # is empty for all but nine rooms.  0 = ungated.
    parent: int = 0
    parent_state: int = 0

    def to_bytes(self) -> bytes:
        """Serialize to 11-byte binary format"""
        obj_id = max(0, min(65535, self.obj_id))
        x = max(0, min(65535, self.x))
        y = max(0, min(255, self.y))
        w = max(1, min(65535, self.width))
        h = max(1, min(255, self.height))
        walk_x = max(0, min(65535, self.walk_x))
        walk_y = max(0, min(255, self.walk_y))

        return struct.pack('<HHBHBHB', obj_id, x, y, w, h, walk_x, walk_y)


@dataclass
class WalkBox:
    """Walkbox data with quadrilateral vertices"""
    ul: Tuple[int, int]  # Upper-left (x, y)
    ur: Tuple[int, int]  # Upper-right
    lr: Tuple[int, int]  # Lower-right
    ll: Tuple[int, int]  # Lower-left
    adjacent: List[int] = field(default_factory=list)
    flags: int = 0        # SCUMM flags byte; bit 7 = INVISIBLE (locked)
    mask: int = 0         # SCUMM box mask: the z-plane an actor here is clipped by
    src: Optional[Tuple[Tuple[int, int], ...]] = None   # walkboxes.json corners
                          # (ul, ur, lr, ll) before the X halving; not
                          # serialized -- the shared-edge table matches on them

    def to_bytes(self) -> bytes:
        """Serialize to 17-byte binary format (half-scale coordinates).
        Layout: ul.x, ul.y, ur.x, ur.y, lr.x, lr.y, ll.x, ll.y, flags,
                adj[0..7].  Engine side defines BOX_SIZE=17 and
                BOX_FLAGS_OFF=8.

        The runtime flags byte is RE-PACKED from SCUMM's (the engine never
        sees the original):
          bits 0-1  the box MASK (BOX_ZMASK_BITS): ScummVM clips an actor
                    against z-plane getMaskFromBox (its walkbox), 0 = never
                    clipped; the mask has no runtime opcode, so the engine
                    reads it from this static copy, never from the live lock
                    table that setBoxFlags rewrites.
          bits 2-4  SCUMM's walk DIRECTION code (flags & 7, ScummVM
                    Actor::remapDirection): 0 free, 1 face E/W by the x
                    movement, 2 face N/S by the y movement, 3 W, 4 E, 5 N,
                    6 S.  Room 18 (the crack) locks every box to N/S, which
                    is why its top-down figure only has walk cycles there;
                    the village/hell/church stairs lock theirs too.  Read by
                    game/facing_delta.s.
          bit 5     flip: SCUMM's XFlip (bit 3) on a code-1 box, or YFlip
                    (bit 4) on a code-2 box, inverts the movement test.  A
                    flip on a free box (room 7 box 4, YFlip alone, which
                    mirrors the facing) is NOT carried.
          bits 6-7  SCUMM's bits 6-7 as they are; bit 7 = INVISIBLE (locked),
                    the seed of the live lock table."""
        if not 0 <= self.mask <= 3:
            raise ValueError(f"walkbox mask {self.mask} does not fit 2 bits")
        if len(self.adjacent) > 8:
            raise ValueError(f"walkbox has {len(self.adjacent)} neighbours; "
                             f"max 8 (engine BOX_SIZE=17 format)")
        adj = self.adjacent + [NO_BOX] * (8 - len(self.adjacent))
        dircode = self.flags & 7
        flip = int((dircode == 1 and bool(self.flags & 0x08)) or
                   (dircode == 2 and bool(self.flags & 0x10)))

        return struct.pack('<17B',
            max(0, min(255, self.ul[0])), max(0, min(255, self.ul[1])),
            max(0, min(255, self.ur[0])), max(0, min(255, self.ur[1])),
            max(0, min(255, self.lr[0])), max(0, min(255, self.lr[1])),
            max(0, min(255, self.ll[0])), max(0, min(255, self.ll[1])),
            (self.flags & 0xC0) | (flip << 5) | (dircode << 2) | self.mask,
            *adj
        )


def load_room_json(room_dir: Path) -> RoomMetadata:
    """Load and validate room.json"""
    room_json_path = room_dir / "room.json"
    if not room_json_path.exists():
        raise FileNotFoundError(f"room.json not found in {room_dir}")

    with open(room_json_path) as f:
        data = json.load(f)

    required = ["room_id", "width", "height"]
    for key in required:
        if key not in data:
            raise ValueError(f"Missing required field '{key}' in room.json")

    return RoomMetadata(
        room_id=int(data["room_id"]),
        name=data.get("name", ""),
        width=int(data["width"]),
        height=int(data["height"]),
        flags=int(data.get("flags", 0)),
        bgcolor=(data["bgcolor"] if data.get("bgcolor") == "auto"
                 else (int(data["bgcolor"]) if "bgcolor" in data else None))
    )


def load_id_map() -> dict:
    """Load SCUMM→SCUMM64 ID remapping from object_defs.json.
    Returns dict mapping SCUMM ID → SCUMM64 ID for objects with scumm_id field.

    Resolves the ACTIVE CART's id-space (3c): build_room runs at `make` time
    (no CLI of its own here), so the cart comes from $SCUMM64_CART, which the
    Makefile exports from CART=.  apply_cart_ids adds an explicit scumm_id to
    every cart-overridden entry, so the room-bundle hotspot ids match the
    cart-reconverted scripts.  No-op when SCUMM64_CART is unset / no overrides."""
    import os
    from game_paths import GamePaths, apply_cart_ids
    defs_path = GamePaths().object_defs
    if not defs_path.exists():
        return {}
    with open(defs_path) as f:
        defs = json.load(f)
    # Hub carts: cart-free (see _room_on_active_cart).  Under part1 a Phatt object
    # kept its raw id in the shared bundle, while its scripts use the compact one.
    cart = os.environ.get("SCUMM64_CART", os.environ.get("MI64_CART")) or None
    if GamePaths().manifest()["limits"].get("object_cart_plan"):
        cart = None
    defs = apply_cart_ids(defs, cart)
    return {d["scumm_id"]: d["id"] for d in defs if "scumm_id" in d}


def load_objimg_bboxes(room_dir: Path, id_map: dict = None) -> dict:
    """runtime obj_id -> (cols, rows) bbox extents from the room's .objimg
    sidecar blob headers (col0,row0,cols,rows | changed_count | cells).
    Used by reorder_entry_park_block() for placed-rect overlap checks."""
    paths = sorted(room_dir.glob("*.objimg"))
    if not paths:
        return {}
    d = paths[0].read_bytes()
    if len(d) < 4 or d[:2] != b'OB':
        return {}
    count = d[3]
    idx = 4
    entries = []
    for _ in range(count):
        oid, boff = struct.unpack_from('<HH', d, idx)
        idx += 4
        entries.append((oid, boff))
    base = idx
    out = {}
    for i, (oid, boff) in enumerate(entries):
        end = entries[i + 1][1] if i + 1 < len(entries) else len(d) - base
        b = d[base + boff:base + end]
        if len(b) >= 4:
            rid = id_map.get(oid, oid) if id_map else oid
            out[rid] = (b[2], b[3])
    return out


def _reorder_one_park_block(bc, coll, en_start, en_end, room_w, bboxes):
    """Reorder ONE script range's hide-park block so ext-state REGISTRATION
    order matches that script's later DRAW order.  See reorder_park_blocks().

    A metaroom entry script (MI1 forest, hell maze) parks every scenery
    piece off-room (DRAW_OBJECT obj,x>=room_w + SETSTATE obj,0 pairs), then
    a per-screen cluster stamps ~10 of them at literal positions.  The
    original engine paints in SCRIPT order, so pieces drawn first (edge
    strips) end up UNDER pieces drawn later (tiles, then decorations).
    SCUMM64's dirty-bit drain instead paints in ext-table REGISTRATION order =
    the park order — which put the black edge strips LAST, over the tiles.
    Order among the parks themselves is semantically free (each pair only
    touches its own object), so sorting them by each object's first draw
    ordinal reproduces the original compositing with zero engine cost.

    Key = min ordinal of the object across the entry script's draw runs
    (a run = consecutive DRAW ops; a short run of <=2 draws starting within
    96 bytes of the previous one continues it — the pattern of a screen
    cluster's conditional tail draw, e.g. the forest bridge).  A build-time
    check verifies every overlapping same-run draw pair ends up parked in
    draw order, and any branch into the block aborts the transform.

    Returns the reordered bytecode list, or None (unchanged / unsafe)."""
    ops = [(i, op) for i, op in iter_ops(bc, coll)]

    def draw_fields(i):
        return (bc[i + 1] | (bc[i + 2] << 8),        # obj
                bc[i + 3] | (bc[i + 4] << 8),        # x (game px)
                bc[i + 5])                           # y

    # --- 1. find the contiguous park-pair block inside the entry script ---
    pairs = []                       # (offset, obj) — each pair is 10 bytes
    block_start = block_end = None
    k = 0
    while k + 1 < len(ops):
        i, op = ops[k]
        if (en_start <= i < en_end and op == 0x05
                and ops[k + 1][1] == 0x07 and ops[k + 1][0] == i + 6):
            obj, x, _y = draw_fields(i)
            s_obj = bc[i + 7] | (bc[i + 8] << 8)
            s_val = bc[i + 9]
            if x >= room_w and s_obj == obj and s_val == 0:
                if block_start is None:
                    block_start = i
                elif i != block_end:
                    break            # second, non-contiguous block: keep first
                pairs.append((i, obj))
                block_end = i + 10
                k += 2
                continue
        if block_start is not None:
            break
        k += 1
    if len(pairs) < 2:
        return None

    # --- 2. branch-target safety: nothing may jump inside the block ---
    for i, op in ops:
        if op in (0x03, 0x04, 0x18, 0x63):           # JZ/JNZ/JMP/CALL_BG
            tgt = bc[i + 1] | (bc[i + 2] << 8)
            if block_start < tgt < block_end:
                print(f"  park-reorder: branch into block (${tgt:04X}) — skipped")
                return None

    # --- 3. entry-script draw runs (non-park draws) and per-object ordinal ---
    runs = []                        # list of [(ordinal_base, [(off,obj,x,y)..])]
    cur = []
    for i, op in ops:
        if op == 0x05 and en_start <= i < en_end:
            obj, x, y = draw_fields(i)
            if x < room_w:
                cur.append((i, obj, x, y))
                continue
        if cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    groups = []                      # merged runs = one screen cluster each
    for r in runs:
        if (groups and len(r) <= 2
                and r[0][0] - (groups[-1][-1][0] + 6) <= 96):
            groups[-1].extend(r)     # conditional tail draw (bridge pattern)
        else:
            groups.append(list(r))
    key = {}
    for g in groups:
        for ordinal, (_off, obj, _x, _y) in enumerate(g):
            key[obj] = min(key.get(obj, 1 << 30), ordinal)
    if not key:
        return None

    # --- 4. sort the pairs (stable: unstamped objects keep park order) ---
    order = sorted(range(len(pairs)),
                   key=lambda n: (key.get(pairs[n][1], 1 << 30), n))
    if order == list(range(len(pairs))):
        return None                  # already in draw order
    new_pos = {}                     # obj -> final park index (for the check)
    for pos, n in enumerate(order):
        new_pos[pairs[n][1]] = pos

    # --- 5. verify: overlapping same-group draws must park in draw order ---
    inf = 1 << 30
    for g in groups:
        for a in range(len(g)):
            for b in range(a + 1, len(g)):
                _oa, obja, xa, ya = g[a]
                _ob, objb, xb, yb = g[b]
                if obja == objb or obja not in bboxes or objb not in bboxes:
                    continue
                ca, ra = xa // 4, ya // 8
                cb, rb = xb // 4, yb // 8
                wa, ha = bboxes[obja]
                wb, hb = bboxes[objb]
                if ca < cb + wb and cb < ca + wa and ra < rb + hb and rb < ra + ha:
                    # Unparked objects register at stamp time — after every
                    # parked piece (inf); two unparked stamps self-order.
                    pa = new_pos.get(obja, inf)
                    pb = new_pos.get(objb, inf)
                    if pa > pb:
                        raise ValueError(
                            f"park-reorder: draw order {obja}<{objb} not "
                            f"satisfiable by park order (overlap at "
                            f"({ca},{ra})/({cb},{rb})) — needs a real "
                            f"paint-order mechanism")

    # --- 6. splice the reordered block back ---
    out = list(bc)
    at = block_start
    for n in order:
        off = pairs[n][0]
        out[at:at + 10] = bc[off:off + 10]
        at += 10
    assert at == block_end
    print(f"  park-reorder: {len(pairs)} pairs re-sorted to script draw order")
    return out


def reorder_park_blocks(bc, coll, ranges, room_w, bboxes):
    """Apply the park-block reorder to EVERY script that has a park block.

    Originally this only looked at the entry script, because the forest (room
    58) composes its screens there.  MI1's hell maze (room 39) parks in its
    LOCAL scripts instead — LS_200 parks 18 pieces for the left half, LS_201
    parks 21 for the right — so an EN-only scan left it painting in park order
    rather than draw order.  That is the same defect the forest had: on screen
    after screen a full-height tile is parked BEFORE a decoration that is drawn
    ON TOP of it (e.g. tile 561 vs decoration 523 at (25,1)), so the drain
    repaints the tile last and swallows the decoration.  8 such pairs in
    LS_200, 12 in LS_201.

    Each park block is reordered against the draw runs of its OWN script range,
    and the splice is length-preserving, so the ranges stay valid as we go.
    A range with no park block is left alone.
    """
    out, changed = bc, False
    for start, end in ranges:
        got = _reorder_one_park_block(out, coll, start, end, room_w, bboxes)
        if got is not None:
            out, changed = got, True
    return out if changed else None


def load_objects_json(room_dir: Path, id_map: dict = None) -> List[ObjectHotspot]:
    """Load objects from objects.json

    Coordinate system:
    - objects.json X coordinates are in SCUMM scale (0-319 for standard rooms)
    - This function halves X to get C64 game coordinates (0-159)
    - Y coordinates are 0-143 (game area height, same as SCUMM)
    """
    objects_path = room_dir / "objects.json"
    if not objects_path.exists():
        return []

    with open(objects_path) as f:
        data = json.load(f)

    if id_map is None:
        id_map = {}

    objects = []
    for obj in data:
        # Apply SCUMM→SCUMM64 ID remapping (e.g., sword 402→33)
        raw_id = int(obj.get("id", 0))
        obj_id = id_map.get(raw_id, raw_id)
        # Convert X coordinates from SCUMM (320px) to C64 (160px) by dividing by 2
        # This matches walkbox coordinate handling (half-scale for X)
        # Y coordinates stay the same (144px height is same as SCUMM)
        objects.append(ObjectHotspot(
            obj_id=obj_id,
            name=obj.get("name", ""),
            x=int(obj.get("x", 0)) // 2,
            y=int(obj.get("y", 0)),
            width=max(1, int(obj.get("width", 1)) // 2),
            height=max(1, int(obj.get("height", 1))),
            # EXACT — do not floor to the walkbox grid here.  This tool used
            # to emit `& ~1` so an odd walk point would sit inside its own box
            # (box corner x is stored at half the view resolution, so a box
            # edge authored at view x=49 reads as 48).  That fixed membership
            # by corrupting the measurement: a walk point is also the object's
            # POSITION — ScummVM's getObjectOrActorXY returns walk_x/walk_y,
            # and getDist and SC_002's reach gate measure against it.  Flooring
            # moved 218 objects a game pixel (two SCUMM units) and cost the
            # fort its margin, trapping the player in room 80.  The grid
            # mismatch is now handled where it belongs, by quantising the
            # QUERY in point_in_box (gfx/walkbox_asm.s), which also brings it
            # in line with _walk_snap_impl.
            # MI2 exits walk off-screen (x -10..-25); walk positions are unsigned
            walk_x=max(0, int(obj.get("walk_x", 0)) // 2),
            walk_y=int(obj.get("walk_y", 0)),
            parent=id_map.get(int(obj.get("parent", 0)), int(obj.get("parent", 0))),
            parent_state=int(obj.get("parent_state", 0))
        ))

    return objects


def load_walkboxes_json(room_dir: Path) -> List[WalkBox]:
    """Load walkboxes from walkboxes.json and convert to half-scale"""
    walkboxes_path = room_dir / "walkboxes.json"
    if not walkboxes_path.exists():
        return []

    with open(walkboxes_path) as f:
        data = json.load(f)

    walkboxes = []
    for wb in data:
        vertices = wb.get("vertices", {})

        # Parse vertices (game coords from walkboxes.json, already SCUMM/2)
        ul = tuple(vertices.get("ul", [0, 0]))
        ur = tuple(vertices.get("ur", [0, 0]))
        lr = tuple(vertices.get("lr", [0, 0]))
        ll = tuple(vertices.get("ll", [0, 0]))

        # Convert X to half-scale for walkbox system (point_in_box halves
        # actor coords before comparing, so stored coords must be half-scale)
        walkboxes.append(WalkBox(
            ul=(ul[0] // 2, ul[1]),
            ur=(ur[0] // 2, ur[1]),
            lr=(lr[0] // 2, lr[1]),
            ll=(ll[0] // 2, ll[1]),
            adjacent=wb.get("adjacent", []),
            flags=int(wb.get("flags", 0)) & 0xFF,
            mask=int(wb.get("mask", 0)),
            src=(tuple(ul), tuple(ur), tuple(lr), tuple(ll)),
        ))

    return walkboxes


MSG_BUFFER_SIZE = 164  # Max message length (must match C side)


def _game_config_room_msg_wide():
    from scumm2mi64 import game_config
    return game_config.room_msg_wide()


def build_inline_messages(messages):
    """Build inline message table bytes to append after bytecode.

    Format (identical to global scripts):
      [num_msgs: 1 byte]
      [str_off_0: 2 bytes LE] ... [str_off_{N-1}: 2 bytes LE]
      [string_0\\0] [string_1\\0] ...

    Strings are ASCII (latin-1), converted to PETSCII at display time.
    Returns bytes with at least the count byte (0 if no messages).
    """
    if not messages:
        # count=0; 3 bytes where the reader may take a wide header (room_msg.s)
        return b'\x00\x00\x00' if _game_config_room_msg_wide() else b'\x00'

    num_msgs = len(messages)
    # > 255: the wide form global scripts already use, 0x00 + count (LE16)
    # (build_global_scripts.build_inline_messages).  MI2's chattiest rooms need
    # it: the streaming path reads it (conv_fetch_global.s), the cross-room one
    # behind GAME_ROOM_MSG_WIDE (room_msg.s).
    wide_count = num_msgs > 255

    # Encode strings: ASCII, null-terminated, ^ → 0xFF (page break)
    encoded = []
    for msg in messages:
        msg = wait_markers(msg)   # scumm2mi64/util.py: not in a $01 operand
        if len(msg) >= MSG_BUFFER_SIZE:
            print(f"  WARNING: message truncated from {len(msg)} to {MSG_BUFFER_SIZE - 1} chars")
            msg = msg[:MSG_BUFFER_SIZE - 1]
        encoded.append(msg.encode('latin-1') + b'\x00')

    # Compute string offsets relative to strings_base
    offsets = []
    current_off = 0
    for enc in encoded:
        offsets.append(current_off)
        current_off += len(enc)

    # Build: [count] [off0_lo off0_hi ...] [str0\0 str1\0 ...]
    result = bytearray()
    if wide_count:
        result += b'\x00' + struct.pack('<H', num_msgs)
    else:
        result.append(num_msgs)
    for off in offsets:
        result.append(off & 0xFF)
        result.append((off >> 8) & 0xFF)
    for enc in encoded:
        result.extend(enc)

    return bytes(result)


def load_scripts_json(room_dir: Path) -> bytes:
    """
    Load scripts from scripts.json and serialize to SCRIPTS section format.

    scripts.json format:
    {
        "entry_script": 0,         // offset into bytecode, or null for none
        "exit_script": null,       // offset into bytecode, or null for none
        "object_scripts": [        // verb handlers for objects
            { "obj_id": 40, "verb": 1, "offset": 10 },
            { "obj_id": 40, "verb": 2, "offset": 20 }
        ],
        "bytecode": [48, 34, 124, 1, 120, 0, ...],  // byte array
        "messages": [              // dialogue strings (inline in bundle)
            "Hello!",
            "Goodbye!"
        ]
    }

    Output format (for build_crt.py):
    - Bytes 0-1: entry_script offset (0xFFFF = none)
    - Bytes 2-3: exit_script offset (0xFFFF = none)
    - Byte 4: object_scripts_count (0-255)
    - Bytes 5+: object_scripts table (5 bytes each: obj_id_lo, obj_id_hi, verb_id, offset_lo, offset_hi)
    - Then: raw bytecode
    - Then: inline message table (same format as global scripts)

    Returns 5-byte placeholder if scripts.json doesn't exist.
    """
    scripts_path = room_dir / "scripts.json"
    if not scripts_path.exists():
        # Return placeholder: no entry script, no exit script, no object scripts
        return struct.pack('<HHB', 0xFFFF, 0xFFFF, 0)

    with open(scripts_path) as f:
        data = json.load(f)

    # Parse entry/exit script offsets
    entry = data.get("entry_script")
    exit_script = data.get("exit_script")

    entry_offset = 0xFFFF if entry is None else int(entry)
    exit_offset = 0xFFFF if exit_script is None else int(exit_script)

    # Parse object scripts table
    object_scripts = data.get("object_scripts", [])
    obj_scripts_count = len(object_scripts)

    # Build object scripts table (5 bytes per entry)
    obj_scripts_table = bytearray()
    for obj_script in object_scripts:
        obj_id = int(obj_script.get("obj_id", 0))
        verb_id = int(obj_script.get("verb", 0))
        offset = int(obj_script.get("offset", 0))
        # Pack as: obj_id (2, little-endian), verb_id (1), offset (2, little-endian)
        obj_scripts_table.extend(struct.pack('<HBH', obj_id, verb_id, offset))

    # Parse bytecode
    bytecode_data = data.get("bytecode", [])
    bytecode = bytes(bytecode_data)

    # Build inline message table (same format as global scripts).
    # Appended after bytecode: [num_msgs(1)] [offsets(2*N)] [strings\0...]
    # ASCII encoding (latin-1) — converted to PETSCII at display time.
    messages = data.get("messages", [])
    messages_section = build_inline_messages(messages)

    # Build section: header (7 bytes) + object_scripts_table + bytecode + messages
    # Header: entry(2) + exit(2) + obj_count(1) + bytecode_length(2)
    header = struct.pack('<HHBH', entry_offset, exit_offset, obj_scripts_count, len(bytecode))
    return header + bytes(obj_scripts_table) + bytecode + messages_section


def find_scumm_sa_file(room_id: int, unpacked_base: Path = None) -> Optional[Path]:
    """
    Find the SA.dmp scale file for a room in the unpacked SCUMM data.

    Searches in standard locations:
    - data/unpacked/DISK*/LE/LF_XXX/RO/SA.dmp
    """
    if unpacked_base is None:
        # Default to the active game's unpacked/ dir
        from game_paths import GamePaths
        unpacked_base = GamePaths().unpacked

    if not unpacked_base.exists():
        return None

    # Format room_id with leading zeros
    room_str = f"LF_{room_id:03d}"

    # Search for SA.dmp
    for sa_path in unpacked_base.rglob(f"{room_str}/RO/SA.dmp"):
        return sa_path

    return None


def parse_scale_slots(data: bytes) -> list:
    """Parse SA.dmp scale slot format."""
    if len(data) < 6 or data[4:6] != b'SA':
        return []

    payload = data[6:]
    slots = []
    pos = 0

    while pos + 8 <= len(payload):
        scale1 = struct.unpack('<H', payload[pos:pos+2])[0]
        y1 = struct.unpack('<H', payload[pos+2:pos+4])[0]
        scale2 = struct.unpack('<H', payload[pos+4:pos+6])[0]
        y2 = struct.unpack('<H', payload[pos+6:pos+8])[0]

        if scale1 != 0 or y1 != 0 or scale2 != 0 or y2 != 0:
            slots.append({
                'y1': y1, 'scale1': scale1,
                'y2': y2, 'scale2': scale2
            })
        pos += 8

    return slots


def interpolate_scale(slots: list, y: int) -> int:
    """Interpolate scale value at Y coordinate using scale slots."""
    if not slots:
        return 255

    slot = slots[0]
    y1, scale1 = slot['y1'], slot['scale1']
    y2, scale2 = slot['y2'], slot['scale2']

    # Ensure y1 < y2
    if y1 > y2:
        y1, y2 = y2, y1
        scale1, scale2 = scale2, scale1

    if y <= y1:
        return scale1
    if y >= y2:
        return scale2

    # Linear interpolation
    t = (y - y1) / (y2 - y1)
    return int(scale1 + t * (scale2 - scale1))


def convert_to_mi64_scale(slots: list, c64_height: int = 144) -> Tuple[List[int], List[int]]:
    """
    Convert SCUMM scale slots to SCUMM64 4-level format.

    Returns (scale_y[4], scale_val[4]) tuple.
    """
    if not slots:
        # No scaling - return 100% everywhere
        return ([36, 72, 108, 143], [255, 255, 255, 255])

    slot = slots[0]
    y1, y2 = slot['y1'], slot['y2']

    # Ensure y1 < y2
    if y1 > y2:
        y1, y2 = y2, y1

    # Divide the scale range into 4 zones
    y_range = y2 - y1
    if y_range < 4:
        scale_y = [y1, y1 + 1, y1 + 2, y2]
    else:
        scale_y = [
            y1 + y_range // 4,
            y1 + y_range // 2,
            y1 + 3 * y_range // 4,
            min(y2, c64_height - 1)
        ]

    # Sample scale at each threshold
    scale_val = [interpolate_scale(slots, y) for y in scale_y]

    # Clamp to valid range
    scale_y = [max(0, min(143, y)) for y in scale_y]
    scale_val = [max(1, min(255, s)) for s in scale_val]

    return (scale_y, scale_val)


def load_scale_data(room_id: int, room_dir: Path, verbose: bool = False) -> Optional[bytes]:
    """
    Load scale data for a room.

    First checks for scale.json in room_dir, then looks for SA.dmp in unpacked SCUMM data.
    Returns 8 bytes (scale_y[4] + scale_val[4]) or None if not found.
    """
    # Check for pre-extracted scale.json
    scale_json_path = room_dir / "scale.json"
    if scale_json_path.exists():
        with open(scale_json_path) as f:
            data = json.load(f)
        scale_y = data.get('scale_y', [36, 72, 108, 143])
        scale_val = data.get('scale_val', [255, 255, 255, 255])
        if verbose:
            print(f"  Loaded scale from {scale_json_path.name}")
        return bytes(scale_y[:4]) + bytes(scale_val[:4])

    # Look for SA.dmp in unpacked SCUMM data
    sa_path = find_scumm_sa_file(room_id)
    if sa_path:
        with open(sa_path, 'rb') as f:
            sa_data = f.read()
        slots = parse_scale_slots(sa_data)

        if slots:
            scale_y, scale_val = convert_to_mi64_scale(slots)
            if verbose:
                print(f"  Extracted scale from {sa_path}")
                print(f"    SCUMM: Y {slots[0]['y1']}-{slots[0]['y2']}, scale {slots[0]['scale1']}-{slots[0]['scale2']}")
                print(f"    SCUMM64:  Y thresholds {scale_y}, values {scale_val}")
            return bytes(scale_y) + bytes(scale_val)
        elif verbose:
            print(f"  SA.dmp found but empty: {sa_path}")
    elif verbose:
        print(f"  No SA.dmp found for room {room_id}")

    # Return default scale (100% everywhere)
    if verbose:
        print(f"  Using default scale (100% everywhere)")
    return bytes([36, 72, 108, 143, 255, 255, 255, 255])


def detect_view_files(room_dir: Path) -> List[Path]:
    """Detect view PNG files in the room directory.  A recipe's external view
    (recipes/<r>/assets/rooms/<room dir>/view.png, written by
    tools/graphics/import_view.py; plan_vanilla_and_recipes.md M7) replaces the
    converter's."""
    from game_paths import GamePaths as _GPv
    asset = _GPv().recipe_file(f"assets/rooms/{room_dir.name}/view.png")
    if asset.exists():
        print(f"  view: recipe asset {asset}")
        return [asset]
    # Check for numbered views first
    views = []
    for i in range(8):  # Support up to 8 views
        view_path = room_dir / f"view_{i}.png"
        if view_path.exists():
            views.append(view_path)
        else:
            break

    # Fall back to single view.png (may be wide)
    if not views:
        single_view = room_dir / "view.png"
        if single_view.exists():
            views.append(single_view)

    return views


def detect_mask_files(room_dir: Path) -> List[Path]:
    """Detect mask PNG files in the room directory"""
    masks = []
    for i in range(8):  # Support up to 8 masks
        mask_path = room_dir / f"mask_{i}.png"
        if mask_path.exists():
            masks.append(mask_path)
        else:
            break

    # Fall back to single mask.png (may be wide)
    if not masks:
        single_mask = room_dir / "mask.png"
        if single_mask.exists():
            masks.append(single_mask)

    # Also check for zplane.png (z-plane mask from SCUMM extraction)
    if not masks:
        zplane_mask = room_dir / "zplane.png"
        if zplane_mask.exists():
            masks.append(zplane_mask)

    return masks


def get_image_dimensions(image_path: Path) -> Tuple[int, int]:
    """Get image dimensions without loading full image"""
    if not HAS_PIL:
        raise ImportError("PIL/Pillow required for image processing")
    with Image.open(image_path) as img:
        return img.size


def split_wide_image(image_path: Path, chunk_width: int, target_height: int,
                     tmpdir: Path, verbose: bool = False) -> List[Path]:
    """
    Split a wide image into chunks of chunk_width pixels.
    Returns list of paths to chunk images.

    For views: chunk_width=320, target_height=200
    For masks: processes at native resolution
    """
    if not HAS_PIL:
        raise ImportError("PIL/Pillow required for image processing")

    img = Image.open(image_path)
    width, height = img.size

    # Save palette if present (for indexed color images)
    original_palette = img.getpalette() if img.mode == 'P' else None

    # Find black color index for padding (for palette mode)
    # Look for RGB(0,0,0) in palette, or use index 0 as fallback
    black_index = 0
    if original_palette:
        for i in range(256):
            if i * 3 + 2 < len(original_palette):
                r, g, b = original_palette[i*3], original_palette[i*3+1], original_palette[i*3+2]
                if r == 0 and g == 0 and b == 0:
                    black_index = i
                    break

    # Calculate number of chunks needed
    num_chunks = (width + chunk_width - 1) // chunk_width

    if verbose:
        print(f"  Image {width}x{height} -> {num_chunks} chunks of {chunk_width}px")
        if original_palette:
            print(f"    Palette mode, black index={black_index}")

    chunk_paths = []
    for i in range(num_chunks):
        x_start = i * chunk_width
        x_end = min(x_start + chunk_width, width)

        # Crop the chunk
        chunk = img.crop((x_start, 0, x_end, height))

        # If chunk is narrower than chunk_width, pad with black
        if chunk.width < chunk_width:
            if img.mode == 'P':
                padded = Image.new('P', (chunk_width, height), black_index)
                padded.putpalette(original_palette)
            else:
                padded = Image.new(img.mode, (chunk_width, height), (0, 0, 0, 255) if img.mode == 'RGBA' else (0, 0, 0))
            padded.paste(chunk, (0, 0))
            chunk = padded

        # If height doesn't match target, pad with black (for png2prg needing 200px height)
        if target_height and chunk.height != target_height:
            if chunk.mode == 'P':
                padded = Image.new('P', (chunk_width, target_height), black_index)
                padded.putpalette(original_palette)
            else:
                padded = Image.new(chunk.mode, (chunk_width, target_height), (0, 0, 0, 255) if chunk.mode == 'RGBA' else (0, 0, 0))
            padded.paste(chunk, (0, 0))  # Paste at top-left
            chunk = padded

        chunk_path = tmpdir / f"chunk_{i}.png"
        chunk.save(chunk_path)
        chunk_paths.append(chunk_path)

        if verbose:
            print(f"    Chunk {i}: x={x_start}-{x_end} -> {chunk_path.name}")

    img.close()
    return chunk_paths


def process_single_view(view_path: Path, tmpdir: Path, verbose: bool = False,
                        fullscreen: bool = False, bgcolor: object = None) -> bytes:
    """
    Convert a single 320x200 PNG to C64 multicolor bitmap and compress with ZX0.

    When fullscreen=False (default):
        Returns compressed 7201-byte format (18 rows):
        - Bitmap: 5760 bytes, Screen: 720 bytes, Color: 720 bytes, Bgcolor: 1 byte

    When fullscreen=True:
        Returns two back-to-back ZX0 streams (for direct-from-ROM decompression):
        - Stream 1: bitmap (8000 bytes compressed)
        - Stream 2: screen(1000) + color(1000) + bgcolor(1) compressed
    """
    # Output from png2prg will be .prg
    prg_output = tmpdir / "view.prg"

    # An INT bgcolor means "encode against this background", not just "store
    # this byte".  That distinction is the whole point: png2prg is free to put
    # the room's dominant colour in bitpair 00, and storing a different byte
    # afterwards silently repaints every one of those pixels.  Room 087's sky
    # is 100% bitpair 00, so it came out black under the blanket 0 — and cyan
    # over the ENTIRE screen, UI and border included, once the byte matched.
    # Forcing the encode instead pushes the sky into the colour attributes,
    # where it colours only the cells it covers.
    src_png = view_path
    forced = isinstance(bgcolor, int)
    if forced:
        probe = subprocess.run(
            [str(PNG2PRG_TOOL), "-bitpair-colors", f"{bgcolor},-1,-1,-1",
             "-m", "koala", "-o", str(prg_output), str(view_path)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if probe.returncode != 0:
            # Some cell wants four colours none of which is the background.
            # Same repair the wide path uses: drop each offender's least-used
            # colour and remap it to the nearest survivor.
            fixed, _, n_cells = repair_global_background(
                view_path, tmpdir, verbose=verbose, target_c64_bg=bgcolor)
            if fixed is None:
                raise RuntimeError(
                    f"{view_path.name}: cannot encode against background "
                    f"{bgcolor} and no repair candidate was found")
            print(f"  Background {bgcolor}: repaired {n_cells} cell(s) so the "
                  f"art can be encoded against it")
            src_png = fixed

    cmd = [str(PNG2PRG_TOOL), "-m", "koala", "-o", str(prg_output), str(src_png)]
    if forced:
        cmd[1:1] = ["-bitpair-colors", f"{bgcolor},-1,-1,-1"]
    if verbose:
        print(f"  Running: {' '.join(cmd)}")

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(f"png2prg failed: {result.stderr.decode()}")

    if not prg_output.exists():
        raise RuntimeError(f"png2prg did not produce output file")

    # Read PRG file (skip 2-byte load address)
    with open(prg_output, "rb") as f:
        prg_data = f.read()[2:]

    if verbose:
        print(f"  PRG (Koala) size: {len(prg_data)} bytes")

    parsed = parse_c64_view(prg_data, fullscreen=fullscreen)

    # Build view data based on mode
    if fullscreen:
        # Two-stream format: bitmap and screen/color compressed separately,
        # concatenated back-to-back. The C64 decompresses each stream in
        # sequence directly from ROM (no RAM buffer needed).
        bitmap_data = bytearray(parsed['bitmap'])      # 8000 bytes
        scrcolor_data = bytearray()
        scrcolor_data.extend(parsed['screen'])          # 1000 bytes
        scrcolor_data.extend(parsed['color'])           # 1000 bytes
        # Force bgcolor=0 for fullscreen (png2prg sometimes picks wrong color)
        scrcolor_data.append(0)                         # 1 byte
        if verbose:
            print(f"  Fullscreen: bitmap={len(bitmap_data)}, scrcolor={len(scrcolor_data)}")

        # Compress each stream separately
        bitmap_bin = tmpdir / "bitmap.bin"
        bitmap_zx2 = tmpdir / "bitmap.zx2"
        scrcolor_bin = tmpdir / "scrcolor.bin"
        scrcolor_zx2 = tmpdir / "scrcolor.zx2"

        with open(bitmap_bin, "wb") as f:
            f.write(bitmap_data)
        cmd = [str(ZX0_TOOL), str(bitmap_bin), str(bitmap_zx2)]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            raise RuntimeError(f"zx02 (bitmap) failed: {result.stderr.decode()}")

        with open(scrcolor_bin, "wb") as f:
            f.write(scrcolor_data)
        cmd = [str(ZX0_TOOL), str(scrcolor_bin), str(scrcolor_zx2)]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            raise RuntimeError(f"zx02 (scrcolor) failed: {result.stderr.decode()}")

        with open(bitmap_zx2, "rb") as f:
            bitmap_compressed = f.read()
        with open(scrcolor_zx2, "rb") as f:
            scrcolor_compressed = f.read()

        # Concatenate: stream1 + stream2 (ZX0 end markers allow sequential decompression)
        compressed_data = bitmap_compressed + scrcolor_compressed

        if verbose:
            print(f"  Bitmap compressed: {len(bitmap_compressed)} bytes "
                  f"({len(bitmap_compressed)/len(bitmap_data)*100:.1f}%)")
            print(f"  Screen/color compressed: {len(scrcolor_compressed)} bytes "
                  f"({len(scrcolor_compressed)/len(scrcolor_data)*100:.1f}%)")
            print(f"  Total fullscreen: {len(compressed_data)} bytes")

        return compressed_data
    else:
        view_data = bytearray()
        view_data.extend(parsed['bitmap'])   # 5760 bytes
        view_data.extend(parsed['screen'])   # 720 bytes
        view_data.extend(parsed['color'])    # 720 bytes
        # bgcolor defaults to 0 (black) for every room: png2prg picks the bg
        # slot heuristically and can land on a non-black colour for sparse
        # views (room 058's forest had 10 green pixels in the upper-right and
        # got colour 5, which then bleeds across the whole screen because SCUMM64
        # does not render object bitmaps on top).  Mirrors the fullscreen-path
        # workaround above.
        #
        # room.json "bgcolor": "auto" opts a room into png2prg's choice.  That
        # is not cosmetic: rooms 017 and 087 are almost all sky and png2prg
        # encodes it as bitpair 00, so with the blanket 0 their sky rendered
        # BLACK no matter what colour the art asked for.  The engine end has
        # always worked — roomload_rom.c reads this very byte back out of the
        # decompressed stream and switch_to_bitmap() writes it to $D021 — the
        # value simply never survived the build.
        if bgcolor == "auto":
            view_data.append(parsed['bgcolor'])
        elif forced:
            if parsed['bgcolor'] != bgcolor:
                raise RuntimeError(
                    f"{view_path.name}: asked png2prg for background {bgcolor} "
                    f"but it encoded {parsed['bgcolor']}")
            view_data.append(bgcolor)
        else:
            view_data.append(0)          # legacy blanket black
        if verbose:
            print(f"  View data (18 rows): {len(view_data)} bytes")

        # Compress with ZX0
        uncompressed = tmpdir / "view.bin"
        compressed = tmpdir / "view.zx2"

        with open(uncompressed, "wb") as f:
            f.write(view_data)

        cmd = [str(ZX0_TOOL), str(uncompressed), str(compressed)]
        if verbose:
            print(f"  Running: {' '.join(cmd)}")

        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode != 0:
            raise RuntimeError(f"zx02 failed: {result.stderr.decode()}")

        with open(compressed, "rb") as f:
            compressed_data = f.read()

        if verbose:
            ratio = len(compressed_data) / len(view_data) * 100
            print(f"  Compressed: {len(compressed_data)} bytes ({ratio:.1f}%)")

        return compressed_data


def process_single_view_uncompressed(view_path: Path, tmpdir: Path, verbose: bool = False,
                                     bitpair_bg: Optional[int] = None) -> bytes:
    """
    Convert a single 320x200 PNG to C64 multicolor bitmap (uncompressed).
    Returns raw bitmap+screen+color data (no compression).

    bitpair_bg pins bitpair 00 (the $D021 background) to a C64 colour and
    leaves the other three free — needed so every chunk of a wide room agrees
    on the single global background.  See repair_global_background().
    """
    prg_output = tmpdir / "view.prg"

    # Let png2prg auto-detect mode (koala/multicolor) - don't force -m mc
    cmd = [str(PNG2PRG_TOOL), "-m", "koala", "-o", str(prg_output), str(view_path)]
    if bitpair_bg is not None:
        cmd[1:1] = ["-bitpair-colors", f"{bitpair_bg},-1,-1,-1"]
    if verbose:
        print(f"    Running: {' '.join(cmd)}")

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(f"png2prg failed: {result.stderr.decode()}")

    if not prg_output.exists():
        raise RuntimeError(f"png2prg did not produce output file")

    # Read PRG file (skip 2-byte load address)
    with open(prg_output, "rb") as f:
        prg_data = f.read()[2:]

    if verbose:
        print(f"    PRG size: {len(prg_data)} bytes")

    return prg_data


def parse_c64_view(data: bytes, fullscreen: bool = False) -> dict:
    """
    Parse C64 multicolor bitmap data into components.
    png2prg outputs: bitmap (8000) + screen (1000) + color (1000) + bgcolor (1)

    When fullscreen=False (default):
        Returns 18 rows: bitmap (5760) + screen (720) + color (720) + bgcolor (1)

    When fullscreen=True:
        Returns all 25 rows: bitmap (8000) + screen (1000) + color (1000) + bgcolor (1).
        Full per-cell screen/color data (no uniformity requirement).
    """
    full_bitmap_size = 8000
    full_screen_size = 1000
    full_color_size = 1000

    if len(data) < full_bitmap_size + full_screen_size + full_color_size:
        raise ValueError(f"View data too small: {len(data)} bytes")

    full_bitmap = data[0:full_bitmap_size]
    full_screen = data[full_bitmap_size:full_bitmap_size + full_screen_size]
    full_color = data[full_bitmap_size + full_screen_size:full_bitmap_size + full_screen_size + full_color_size]
    bgcolor = data[full_bitmap_size + full_screen_size + full_color_size] if len(data) > full_bitmap_size + full_screen_size + full_color_size else 0

    if fullscreen:
        # Fullscreen: keep all 25 rows of bitmap with full per-cell screen/color
        return {
            'bitmap': bytes(full_bitmap),    # 8000 bytes (25 rows)
            'screen': bytes(full_screen),    # 1000 bytes (25 rows * 40 cols)
            'color': bytes(full_color),      # 1000 bytes (25 rows * 40 cols)
            'bgcolor': bgcolor
        }

    # Normal: extract top 18 rows (144 pixels)
    bitmap = bytearray()
    screen = bytearray()
    color = bytearray()

    for row in range(CHAR_ROWS):  # 18 rows
        row_start = row * 320
        bitmap.extend(full_bitmap[row_start:row_start + 320])
        scr_start = row * 40
        screen.extend(full_screen[scr_start:scr_start + 40])
        color.extend(full_color[scr_start:scr_start + 40])

    return {
        'bitmap': bytes(bitmap),   # 5760 bytes (18 rows * 40 cols * 8)
        'screen': bytes(screen),   # 720 bytes (18 rows * 40 cols)
        'color': bytes(color),     # 720 bytes
        'bgcolor': bgcolor
    }


def extract_column(view: dict, col: int, fullscreen: bool = False) -> bytes:
    """
    Extract a single column (8 pixels wide) from parsed view.

    Normal (fullscreen=False): 18 rows → 180 bytes (144 bitmap + 18 screen + 18 color).
    Fullscreen (fullscreen=True): 25 rows → 250 bytes (200 bitmap + 25 screen + 25 color).

    The wide-scroll RAM helper consumes a column as a linear stream of
    rows*8 bitmap bytes, then rows screen bytes, then rows color bytes
    (see src/gfx/scroll_rom.s helper_code), so the interleaving here must
    match the row count the helper is told to copy (HELPER_ROWS).
    """
    rows = 25 if fullscreen else CHAR_ROWS
    result = bytearray()

    # Bitmap: rows x 8 bytes
    for row in range(rows):
        row_offset = row * 320  # 40 cols * 8 bytes
        col_offset = col * 8
        offset = row_offset + col_offset
        result.extend(view['bitmap'][offset:offset + 8])

    # Screen RAM: one byte per row
    for row in range(rows):
        offset = row * 40 + col
        result.append(view['screen'][offset])

    # Color RAM: one byte per row
    for row in range(rows):
        offset = row * 40 + col
        result.append(view['color'][offset])

    return bytes(result)


def merge_views_to_columns(views: List[dict], total_columns: int, verbose: bool = False,
                           fullscreen: bool = False) -> bytes:
    """
    Merge multiple views into column-major format, chopped to actual width.

    Args:
        views: List of parsed view dicts
        total_columns: Actual room width in character columns (room_width / 8)
        fullscreen: If True, emit 25-row (250-byte) columns instead of 18-row (180-byte).

    Returns:
        Column-major data: bgcolor (1 byte) + columns * bytes_per_column
    """
    bytes_per_column = 250 if fullscreen else BYTES_PER_COLUMN
    if verbose:
        print(f"  Merging {len(views)} views into {total_columns} columns"
              f" ({'fullscreen 25-row' if fullscreen else 'normal 18-row'})")

    result = bytearray()

    # Header: background color from first view.
    # ASSERT rather than silently drop the others: $D021 is a single register
    # for the whole screen, so chunks that disagree mean every bitpair-00 pixel
    # in the later chunks renders as the wrong colour.  That went unnoticed for
    # rooms 020 and 034 until the beach's white sky and sand came out black
    # from the chunk seam rightwards.  process_wide_view() repairs the art
    # before it gets here; if one ever reaches this point unrepaired, stop.
    bgs = {v['bgcolor'] for v in views}
    if len(bgs) > 1:
        raise RuntimeError(
            f"view chunks disagree on background colour {sorted(bgs)} — a C64 "
            f"multicolor screen has only one ($D021). Repair the view art to a "
            f"single global background (see repair_global_background).")
    if bgs and bgs != {WIDE_ROOM_C64_BG}:
        raise RuntimeError(
            f"view background is {sorted(bgs)[0]} but the wide-room loader pins "
            f"$D021 to {WIDE_ROOM_C64_BG} and build_crt.py strips this byte — "
            f"every bitpair-00 pixel would render as colour {WIDE_ROOM_C64_BG}. "
            f"See WIDE_ROOM_C64_BG.")
    result.append(views[0]['bgcolor'] if views else 0)

    # Extract columns
    for col in range(total_columns):
        view_idx = col // CHARS_PER_VIEW
        view_col = col % CHARS_PER_VIEW

        if view_idx >= len(views):
            # Beyond available views - shouldn't happen if total_columns is correct
            if verbose:
                print(f"  Warning: column {col} beyond available views")
            result.extend(bytes(bytes_per_column))
        else:
            col_data = extract_column(views[view_idx], view_col, fullscreen=fullscreen)
            result.extend(col_data)

    if verbose:
        print(f"  Column-major data: {len(result)} bytes (1 + {total_columns} * {bytes_per_column})")

    return bytes(result)


def compress_data(data: bytes, tmpdir: Path, verbose: bool = False) -> bytes:
    """Compress data using ZX0."""
    uncompressed = tmpdir / "data.bin"
    compressed = tmpdir / "data.zx2"

    with open(uncompressed, "wb") as f:
        f.write(data)

    cmd = [str(ZX0_TOOL), str(uncompressed), str(compressed)]
    if verbose:
        print(f"  Running: {' '.join(cmd)}")

    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode != 0:
        raise RuntimeError(f"zx02 failed: {result.stderr.decode()}")

    with open(compressed, "rb") as f:
        compressed_data = f.read()

    if verbose:
        ratio = len(compressed_data) / len(data) * 100
        print(f"  Compressed: {len(data)} -> {len(compressed_data)} bytes ({ratio:.1f}%)")

    return compressed_data



# --- global-background repair for wide views ---------------------------------
# C64 VIC-II palette, for mapping a view PNG's palette entry to the colour
# number png2prg's -bitpair-colors expects.
_C64_PALETTE = [
    (0x00, 0x00, 0x00), (0xff, 0xff, 0xff), (0x88, 0x00, 0x00), (0xaa, 0xff, 0xee),
    (0xcc, 0x44, 0xcc), (0x00, 0xcc, 0x55), (0x00, 0x00, 0xaa), (0xee, 0xee, 0x77),
    (0xdd, 0x88, 0x55), (0x66, 0x44, 0x00), (0xff, 0x77, 0x77), (0x33, 0x33, 0x33),
    (0x77, 0x77, 0x77), (0xaa, 0xff, 0x66), (0x00, 0x88, 0xff), (0xbb, 0xbb, 0xbb),
]


def _nearest_c64(rgb):
    """The C64 colour number of a quantized pixel.  retropixels writes the
    EXACT RGB of whichever palette the room was converted with (pepto,
    PALette, colodore, deekay: bg_curation.C64_PALETTES), so an exact match
    there decides first.  Only then the nearest entry of _C64_PALETTE: that
    table alone misread PALette's red (0x8c,0x32,0x3d) as brown (9), so a
    room pinned to bgcolor 2 (Loom's room 52 close-up) was refused as having
    no colour-2 background."""
    rgb = tuple(rgb)
    for table in _known_c64_palettes():
        for c, entry in enumerate(table):
            if tuple(entry) == rgb:
                return c
    return min(range(16), key=lambda c: sum((a - b) ** 2
                                            for a, b in zip(rgb, _C64_PALETTE[c])))


_KNOWN_PALETTES = None


def _known_c64_palettes():
    """bg_curation's retropixels palette tables (imported lazily: build_room
    runs from src/ with tools/ on the path), or none if unavailable."""
    global _KNOWN_PALETTES
    if _KNOWN_PALETTES is None:
        try:
            from bg_curation import C64_PALETTES
            _KNOWN_PALETTES = list(C64_PALETTES.values())
        except Exception:
            _KNOWN_PALETTES = []
    return _KNOWN_PALETTES


def _cell_colour_sets(px, W, H):
    """Colour-index set for every 8x8 cell, row-major."""
    out = []
    for cy in range(H // 8):
        for cx in range(W // 8):
            s = set()
            for y in range(8):
                for x in range(8):
                    s.add(px[cx * 8 + x, cy * 8 + y])
            out.append(s)
    return out


# The wide-room loader PINS $D021 to black (src/game/game.c, "All rooms use
# black bgcolor for now") and build_crt.py strips the .wide header's bgcolor
# byte before packing, so a wide room's background is not carried to the cart
# at all.  The repair below must therefore target this exact colour: choosing
# any other one makes every bitpair-00 pixel in the room render black at
# runtime.  If the engine ever learns to read a per-room background, this
# constant and that hardcode come out together.
WIDE_ROOM_C64_BG = 0        # black


def repair_global_background(view_path: Path, tmpdir: Path,
                             verbose: bool = False,
                             target_c64_bg: int = WIDE_ROOM_C64_BG):
    """Re-quantize a wide view so ONE background colour serves the whole room.

    A C64 multicolor bitmap has a single global background register ($D021),
    but process_wide_view() converts the room in independent 320px chunks and
    png2prg picks a background per chunk.  merge_views_to_columns() then keeps
    only the FIRST chunk's and silently drops the rest, so every bitpair-00
    pixel in the later chunks renders as the wrong colour.  Room 020's beach
    (chunks chose black, then white) lost its whole white sky and sand to black
    from the seam rightwards; room 034's village has the same split.

    Forcing png2prg to one background is not enough on its own: these two
    rooms' view.png has NO feasible global background — cells that use a full
    four colours disagree on which one to give up (rooms that convert cleanly
    have exactly one feasible background and zero such cells).  So pick the
    background that the fewest cells reject, then repair those cells by
    dropping their least-used colour and remapping its pixels to the nearest
    survivor.  Typically a handful of dither speckles per cell.

    Returns (repaired_png_path, c64_bg_number, repaired_cell_count), or
    (None, None, 0) when a global background already exists (the common case —
    every other wide room is left byte-for-byte untouched).
    """
    img = Image.open(view_path)
    if img.mode != 'P':
        return None, None, 0
    pal = img.getpalette()
    W, H = img.size
    px = img.load()

    cells = _cell_colour_sets(px, W, H)
    used = sorted(set().union(*cells)) if cells else []
    if not cells or not used:
        return None, None, 0

    # The background is NOT a free choice — it must be the colour the engine
    # pins $D021 to.  Find the palette entry that png2prg will resolve to it.
    cand = [i for i in used
            if _nearest_c64(tuple(pal[i * 3:i * 3 + 3])) == target_c64_bg]
    if not cand:
        raise RuntimeError(
            f"{view_path.name}: no palette entry maps to C64 colour "
            f"{target_c64_bg}, which is the background the wide-room loader "
            f"pins $D021 to — this room's art cannot be shown correctly.")
    bg_idx = min(cand, key=lambda i: sum(1 for c in cells if len(c - {i}) > 3))
    violations = sum(1 for c in cells if len(c - {bg_idx}) > 3)
    if violations == 0:
        return None, None, 0          # already works with the engine's background

    rgb = tuple(pal[bg_idx * 3:bg_idx * 3 + 3])
    c64_bg = target_c64_bg
    if verbose:
        print(f"  Global-background repair: bg palette idx {bg_idx} {rgb} "
              f"-> C64 colour {c64_bg}; {violations} of {len(cells)} cells "
              f"need repair")

    def _pal_rgb(i):
        return tuple(pal[i * 3:i * 3 + 3])

    repaired = 0
    cols = W // 8
    for ci, colours in enumerate(cells):
        if len(colours - {bg_idx}) <= 3:
            continue
        cx, cy = (ci % cols) * 8, (ci // cols) * 8
        counts = {}
        for y in range(8):
            for x in range(8):
                v = px[cx + x, cy + y]
                counts[v] = counts.get(v, 0) + 1
        # Keep the background (it is free) plus the three most-used others,
        # most-used first so ties fall to the colour that covers more pixels.
        others = sorted((c for c in counts if c != bg_idx),
                        key=lambda c: (-counts[c], c))
        keep = set(others[:3]) | {bg_idx}
        drop = [c for c in others[3:]]
        remap = {}
        for d in drop:
            drgb = _pal_rgb(d)
            remap[d] = min(keep, key=lambda k: sum((a - b) ** 2
                                                   for a, b in zip(drgb, _pal_rgb(k))))
        for y in range(8):
            for x in range(8):
                v = px[cx + x, cy + y]
                if v in remap:
                    px[cx + x, cy + y] = remap[v]
        repaired += 1

    out = tmpdir / "view_global_bg.png"
    img.save(out)
    img.close()
    return out, c64_bg, repaired


def process_wide_view(view_paths: List[Path], room_width: int, verbose: bool = False,
                      fullscreen: bool = False) -> Tuple[bytes, bytes]:
    """
    Process view image(s) into column-major format for scrolling rooms.

    Pipeline:
    1. Split wide image into 320px chunks (pad if needed for png2prg)
    2. Convert each chunk with png2prg
    3. Merge into column-major format
    4. Chop to actual room width (remove padding)
    5. Compress

    Args:
        view_paths: List of view image paths (single wide image or pre-split)
        room_width: Actual room width in pixels (from room.json)

    Returns:
        Tuple of (compressed_data, uncompressed_data)
        - compressed_data: ZX0-compressed column-major view data (for .room file)
        - uncompressed_data: Raw column-major view data (for .wide file / CRT build)
    """
    if not PNG2PRG_TOOL.exists():
        raise FileNotFoundError(f"png2prg not found at {PNG2PRG_TOOL}")
    if not ZX0_TOOL.exists():
        raise FileNotFoundError(f"zx0-6502 not found at {ZX0_TOOL}")
    if not HAS_PIL:
        raise ImportError("PIL/Pillow required for view processing")

    # For wide views, calculate columns from actual IMAGE width, not room_width
    # (room_width is in game coordinates which may be half resolution)
    # We'll determine this after checking image dimensions
    total_columns = None  # Will be set based on image dimensions

    if verbose:
        print(f"  Room width (game coords): {room_width}px")

    parsed_views = []

    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        # Check if we have a single wide image or multiple images
        if len(view_paths) == 1:
            width, height = get_image_dimensions(view_paths[0])

            if width > 320:
                # Single wide image - use IMAGE width for column count
                total_columns = (width + 7) // 8
                if verbose:
                    print(f"  Wide image: {width}x{height} -> {total_columns} columns")

                chunk_paths = split_wide_image(view_paths[0], 320, 200, tmpdir, verbose)

                for i, chunk_path in enumerate(chunk_paths):
                    if verbose:
                        print(f"  Converting chunk {i}...")
                    chunk_tmpdir = tmpdir / f"chunk_{i}"
                    chunk_tmpdir.mkdir(exist_ok=True)
                    raw_data = process_single_view_uncompressed(chunk_path, chunk_tmpdir, verbose)
                    parsed = parse_c64_view(raw_data, fullscreen=fullscreen)
                    parsed_views.append(parsed)

                # $D021 is ONE register for the whole screen, but each chunk
                # above picked its own background and the merge keeps only the
                # first.  When they disagree, repair the art to a single
                # feasible background and convert again, forcing it.  A room
                # whose chunks already agree takes this branch never and is
                # left byte-for-byte identical.
                # Two conditions, not one: the chunks must AGREE, and they
                # must agree on the colour the loader actually programs into
                # $D021.  Repairing to the wrong colour is worse than the
                # original split — it turns half a broken sky into a whole one.
                bgs_now = [v['bgcolor'] for v in parsed_views]
                if set(bgs_now) != {WIDE_ROOM_C64_BG}:
                    disagree = bgs_now
                    print(f"  Chunk backgrounds {disagree} != engine background "
                          f"{WIDE_ROOM_C64_BG} — repairing")
                    repair_dir = tmpdir / "bgrepair"
                    repair_dir.mkdir(exist_ok=True)
                    fixed_png, c64_bg, n_cells = repair_global_background(
                        view_paths[0], repair_dir, verbose=True,
                        target_c64_bg=WIDE_ROOM_C64_BG)
                    if fixed_png is None:
                        raise RuntimeError(
                            f"{view_paths[0].name}: chunk backgrounds disagree "
                            f"{disagree} but no repair candidate was found")
                    chunk_paths = split_wide_image(fixed_png, 320, 200,
                                                   repair_dir, verbose)
                    parsed_views = []
                    for i, chunk_path in enumerate(chunk_paths):
                        chunk_tmpdir = repair_dir / f"chunk_{i}"
                        chunk_tmpdir.mkdir(exist_ok=True)
                        raw_data = process_single_view_uncompressed(
                            chunk_path, chunk_tmpdir, verbose, bitpair_bg=c64_bg)
                        parsed_views.append(parse_c64_view(raw_data,
                                                           fullscreen=fullscreen))
                    got = {v['bgcolor'] for v in parsed_views}
                    if got != {c64_bg}:
                        raise RuntimeError(
                            f"{view_paths[0].name}: global-background repair "
                            f"failed — asked for C64 colour {c64_bg}, chunks "
                            f"report {sorted(got)}")
                    print(f"  Repaired {n_cells} cell(s); all "
                          f"{len(parsed_views)} chunks now on background "
                          f"{c64_bg}")
            else:
                # Single standard view - use image width for columns
                total_columns = (width + 7) // 8
                if verbose:
                    print(f"  Single view: {width}x{height} -> {total_columns} columns")

                # Pad to 320x200 if needed (png2prg requires 320x200)
                actual_view = view_paths[0]
                if height != 200:
                    img = Image.open(view_paths[0])
                    original_palette = img.getpalette() if img.mode == 'P' else None
                    black_index = 0
                    if original_palette:
                        for ci in range(256):
                            if ci * 3 + 2 < len(original_palette):
                                r, g, b = original_palette[ci*3], original_palette[ci*3+1], original_palette[ci*3+2]
                                if r == 0 and g == 0 and b == 0:
                                    black_index = ci
                                    break
                    if img.mode == 'P':
                        padded = Image.new('P', (320, 200), black_index)
                        padded.putpalette(original_palette)
                    else:
                        padded = Image.new(img.mode, (320, 200), (0, 0, 0, 255) if img.mode == 'RGBA' else (0, 0, 0))
                    padded.paste(img, (0, 0))
                    actual_view = tmpdir / "padded_view.png"
                    padded.save(actual_view)
                    img.close()
                    if verbose:
                        print(f"  Padded {width}x{height} -> 320x200")

                work_tmpdir = tmpdir / "work"
                work_tmpdir.mkdir(exist_ok=True)
                raw_data = process_single_view_uncompressed(actual_view, work_tmpdir, verbose)
                parsed = parse_c64_view(raw_data, fullscreen=fullscreen)
                parsed_views.append(parsed)
        else:
            # Multiple pre-split views - use room_width for columns (legacy behavior)
            total_columns = (room_width + 7) // 8
            if verbose:
                print(f"  Processing {len(view_paths)} pre-split views -> {total_columns} columns")

            for i, view_path in enumerate(view_paths):
                if verbose:
                    print(f"  Converting view {i}...")
                work_tmpdir = tmpdir / f"view_{i}"
                work_tmpdir.mkdir(exist_ok=True)
                raw_data = process_single_view_uncompressed(view_path, work_tmpdir, verbose)
                parsed = parse_c64_view(raw_data, fullscreen=fullscreen)
                parsed_views.append(parsed)

        # Merge into column-major format, chopped to actual width
        column_data = merge_views_to_columns(parsed_views, total_columns, verbose,
                                             fullscreen=fullscreen)

        # Compress
        compress_tmpdir = tmpdir / "compress"
        compress_tmpdir.mkdir(exist_ok=True)
        compressed = compress_data(column_data, compress_tmpdir, verbose)

        return compressed, column_data


def process_views(view_paths: List[Path], room_width: int, verbose: bool = False,
                  fullscreen: bool = False,
                  bgcolor: object = None) -> Tuple[Optional[bytes], Optional[bytes], List[bytes]]:
    """
    Process view images. For wide rooms (>320px), returns column-major format.
    For single-screen rooms, returns individual compressed views.

    Args:
        fullscreen: If True, extract all 25 rows with uniform screen/color metadata.

    Returns:
        (wide_view_compressed, wide_view_uncompressed, individual_views)
        - wide_view_compressed: ZX0-compressed column-major data (for .room file)
        - wide_view_uncompressed: Raw column-major data (for .wide file / CRT)
        - individual_views: List of compressed single-screen views
        One of (wide_view_*) or (individual_views) will be populated, other empty/None
    """
    if not view_paths:
        return None, None, []

    # Check total width
    if len(view_paths) == 1:
        width, _ = get_image_dimensions(view_paths[0])
    else:
        width = len(view_paths) * 320  # Assume pre-split views

    if width > 320 or room_width > 320:
        # Wide room - use column-major format
        wide_compressed, wide_uncompressed = process_wide_view(view_paths, room_width, verbose,
                                                               fullscreen=fullscreen)
        return wide_compressed, wide_uncompressed, []
    else:
        # Single screen room - use individual compressed view
        if not PNG2PRG_TOOL.exists():
            raise FileNotFoundError(f"png2prg not found at {PNG2PRG_TOOL}")
        if not ZX0_TOOL.exists():
            raise FileNotFoundError(f"zx0-6502 not found at {ZX0_TOOL}")

        results = []
        with tempfile.TemporaryDirectory() as tmpdir:
            tmpdir = Path(tmpdir)
            for i, view_path in enumerate(view_paths):
                work_tmpdir = tmpdir / f"view_{i}"
                work_tmpdir.mkdir(exist_ok=True)

                # Pad to 320x200 if needed (png2prg requires 320x200)
                actual_path = view_path
                vw, vh = get_image_dimensions(view_path)
                if vh != 200:
                    img = Image.open(view_path)
                    # A single-colour view (Loom's all-black rooms 61/65/69/70)
                    # comes out of retropixels as a 1-bit PNG.
                    if img.mode not in ('P', 'RGB', 'RGBA'):
                        img = img.convert('RGB')
                    original_palette = img.getpalette() if img.mode == 'P' else None
                    black_index = 0
                    if original_palette:
                        for ci in range(256):
                            if ci * 3 + 2 < len(original_palette):
                                r, g, b = original_palette[ci*3], original_palette[ci*3+1], original_palette[ci*3+2]
                                if r == 0 and g == 0 and b == 0:
                                    black_index = ci
                                    break
                    if img.mode == 'P':
                        padded = Image.new('P', (320, 200), black_index)
                        padded.putpalette(original_palette)
                    else:
                        padded = Image.new(img.mode, (320, 200), (0, 0, 0, 255) if img.mode == 'RGBA' else (0, 0, 0))
                    padded.paste(img, (0, 0))
                    actual_path = work_tmpdir / "padded_view.png"
                    padded.save(actual_path)
                    img.close()
                    if verbose:
                        print(f"  Padded view {i}: {vw}x{vh} -> 320x200")

                data = process_single_view(actual_path, work_tmpdir, verbose,
                                           fullscreen=fullscreen,
                                           bgcolor=bgcolor)
                results.append(data)

        return None, None, results


def is_mask_pixel(r: int, g: int, b: int, a: int) -> bool:
    """Check if a pixel represents foreground mask (red = mask, or black from z-plane)"""
    # Red pixels (legacy mask format)
    if r > 100 and g < 100 and b < 100 and a > 100:
        return True
    # Black pixels (z-plane format: black = foreground/occlude)
    if r < 50 and g < 50 and b < 50 and a > 100:
        return True
    return False


def process_single_mask(img: Image.Image, verbose: bool = False) -> bytes:
    """
    Convert a 160-pixel-wide mask image to binary format.
    Output: y_start, y_end, then 20 bytes per row (160 pixels bitpacked).
    """
    # Handle scaled images (downscale to 160px wide, keep height)
    # Z-planes are at screen resolution (320px) but height stays at 144
    target_width = 160
    if img.size[0] != target_width:
        # Only scale X, keep Y at original height
        target_height = img.size[1]
        img = img.resize((target_width, target_height), Image.NEAREST)

    if verbose:
        print(f"  Mask chunk: {img.size[0]}x{img.size[1]}")

    pixels = img.load()

    # Find rows with mask data
    first_row = -1
    last_row = -1

    for y in range(img.size[1]):
        for x in range(img.size[0]):
            r, g, b, a = pixels[x, y]
            if is_mask_pixel(r, g, b, a):
                if first_row == -1:
                    first_row = y
                last_row = y
                break

    if first_row == -1:
        if verbose:
            print("  No mask data found in chunk!")
        return bytes([0, 0])  # Empty mask: y_start=0, y_end=0

    if verbose:
        print(f"  Mask Y range: {first_row} to {last_row} ({last_row - first_row + 1} rows)")

    # Build mask data
    output = bytearray([first_row, last_row])

    for y in range(first_row, last_row + 1):
        for byte_x in range(20):  # 20 bytes = 160 pixels
            byte_val = 0
            for bit in range(8):
                x = byte_x * 8 + bit
                if x < img.size[0]:
                    r, g, b, a = pixels[x, y]
                    if is_mask_pixel(r, g, b, a):
                        byte_val |= (0x80 >> bit)
            output.append(byte_val)

    if verbose:
        print(f"  Mask chunk size: {len(output)} bytes")

    return bytes(output)


def process_masks(mask_paths: List[Path], verbose: bool = False) -> List[bytes]:
    """
    Process mask images, handling wide images by splitting into 160px chunks (at C64 res).
    Wide masks should match the view width ratio (e.g., 640px mask for 640px view).
    Returns list of mask data blobs.
    """
    if not HAS_PIL:
        raise ImportError("PIL/Pillow required for mask processing")

    results = []

    for mask_path in mask_paths:
        img = Image.open(mask_path).convert('RGBA')
        width, height = img.size

        # Determine the "native" width at C64 resolution
        # If image is 2x or 4x scaled, account for that
        # Standard C64 mask is 160px wide per screen
        # We detect scale by checking if width is a multiple of 160 or 320 or 640

        # Heuristic: if width > 320, assume it's a wide room
        # Scale factor: width / 160 gives us how many screens (at C64 res)
        # But image might be at 2x (320px per screen) or 4x (640px per screen)

        if width <= 160:
            # Single screen, already at C64 res
            chunk_width = width
            num_chunks = 1
        elif width <= 320:
            # Single screen, 2x scale - will be downscaled
            chunk_width = width
            num_chunks = 1
        else:
            # Wide image - figure out scale and split
            # Assume 320px per screen (2x scale) or 640px (4x scale)
            if width % 640 == 0:
                chunk_width = 640
            elif width % 320 == 0:
                chunk_width = 320
            elif width % 160 == 0:
                chunk_width = 160
            else:
                # Default to 320px chunks
                chunk_width = 320
            num_chunks = (width + chunk_width - 1) // chunk_width

        if verbose and num_chunks > 1:
            print(f"  Wide mask detected ({width}x{height}), splitting into {num_chunks} chunks of {chunk_width}px")

        for i in range(num_chunks):
            x_start = i * chunk_width
            x_end = min(x_start + chunk_width, width)

            if num_chunks > 1:
                # Crop the chunk
                chunk = img.crop((x_start, 0, x_end, height))
                if verbose:
                    print(f"  Processing mask chunk {i} (x={x_start}-{x_end})...")
            else:
                chunk = img

            data = process_single_mask(chunk, verbose)
            results.append(data)

        img.close()

    return results


def process_wide_mask(mask_path: Path, room_width: int, verbose: bool = False) -> bytes:
    """
    Process a wide mask image into binary format for scrolling rooms.

    Wide mask format:
        Byte 0: y_start (first row with mask data)
        Byte 1: y_end (last row with mask data)
        Bytes 2+: (room_width / 8) bytes per row, 1 bit per multicolor pixel
                  Black pixels = mask/occlude sprites

    Args:
        mask_path: Path to mask/z-plane image (at screen resolution, 2x multicolor)
        room_width: Room width in multicolor pixels
        verbose: Print progress

    Returns:
        Binary mask data
    """
    if not HAS_PIL:
        raise ImportError("PIL/Pillow required for mask processing")

    img = Image.open(mask_path).convert('L')  # Grayscale
    img_width, img_height = img.size

    if verbose:
        print(f"  Wide mask image: {img_width}x{img_height}")

    bytes_per_row = (room_width + 7) // 8

    if verbose:
        print(f"  Room width: {room_width} mc-pixels -> {bytes_per_row} bytes/row")

    # Scale image to match room width if needed (z-plane should be at screen res)
    target_width = room_width * 2  # Screen pixels
    if img_width != target_width:
        scale = target_width / img_width
        target_height = int(img_height * scale)
        if verbose:
            print(f"  Scaling from {img_width}x{img_height} to {target_width}x{target_height}")
        img = img.resize((target_width, target_height), Image.NEAREST)
        img_width, img_height = img.size

    pixels = img.load()
    threshold = 128  # Black (< threshold) = mask

    # Find rows with mask data
    first_row = -1
    last_row = -1

    for y in range(img_height):
        for x in range(img_width):
            if pixels[x, y] < threshold:
                if first_row == -1:
                    first_row = y
                last_row = y
                break

    if first_row == -1:
        if verbose:
            print("  No mask data found in wide mask!")
        return bytes([0, 0])

    if verbose:
        print(f"  Mask Y range: {first_row} to {last_row} ({last_row - first_row + 1} rows)")

    # Build mask data
    output = bytearray([first_row, last_row])

    for y in range(first_row, last_row + 1):
        for byte_x in range(bytes_per_row):
            byte_val = 0
            for bit in range(8):
                mc_x = byte_x * 8 + bit
                screen_x = mc_x * 2

                if screen_x < img_width:
                    # Sample z-plane - if either pixel of mc pair is black, mask it
                    if pixels[screen_x, y] < threshold or \
                       (screen_x + 1 < img_width and pixels[screen_x + 1, y] < threshold):
                        byte_val |= (0x80 >> bit)

            output.append(byte_val)

    if verbose:
        total_rows = last_row - first_row + 1
        mask_pixels = sum(bin(b).count('1') for b in output[2:])
        total_pixels = total_rows * bytes_per_row * 8
        print(f"  Wide mask: {len(output)} bytes ({total_rows} rows × {bytes_per_row} bytes/row)")
        print(f"  Coverage: {mask_pixels}/{total_pixels} pixels ({100*mask_pixels/total_pixels:.1f}%)")

    return bytes(output)


def serialize_objects(objects: List[ObjectHotspot]) -> bytes:
    """Serialize object list to binary format

    Format:
    - [object 0 (11 bytes)] [object 1] ... [object N] [terminator (11 zero bytes)]

    Note: Object names are NOT included in the bundle to save RAM space.
    Names for SCUMM objects (id >= 80) would need to be stored elsewhere.
    """
    data = bytearray()
    # Write object records
    for obj in objects:
        data.extend(obj.to_bytes())
    # Add 11-byte terminator (all zeros)
    data.extend(bytes(11))
    return bytes(data)


# ---------------------------------------------------------------------------
# v8 "scenery" short rows
#
# A RoomObject row is 11 bytes and lives in the bundle's RAM-resident prefix,
# which the ROMH copier caps at 8 pages ($0C20-$141F, 2048 B).  Metaroom
# scenery (the forest, the hell maze, the closeup animation rooms) is in that
# table for ONE reason: drawObject(obj,x,y) repositions it and the positioned
# objimg blit reads the position back.  Those two consumers touch only
# obj_id/x/y — the first 5 bytes — so such an object can ship a SHORT row.
#
# A short row is byte-identical to the first 5 bytes of a long one, so the
# engine's scanners keep the same compare (offsets 0/1) and x/y access
# (offsets 2/3/4); only the stride changes.
#
# THE RULE FOR SHORTENING (get this wrong and a puzzle dies silently):
# ScummVM's v4 o5_drawObject also shifts walk_x/walk_y by the draw delta, and
# getObjectXYPos() returns that shifted point UNCLAMPED.  MI1's forest depends
# on it — obj 668's walk point lands at (169,111), off the right edge of the
# 160-wide room, and SC_002's `getDist(ego,668) <= 16` gate is the only way to
# the Sword Master.  So an
# object may be shortened only if NOTHING ever reads its position — see
# tools/unpack/extract_position_targets.py, whose output is consulted below.
#
# Enablement: the writer stamps bundle version 8 when a room has any scenery
# row, so this may only be on while ROOM_BUNDLE_VERSION_MAX in
# src/gfx/bmpactor_rom.c is >= 8 AND both engine scanners (gfx/conv_drawobj.s
# _conv_draw_scenery, game/objimg_dirty.s blit_positioned) know the second
# table — a bundle newer than the cap is SILENTLY rejected
# (current_room_objects = 0, no hotspots).  SCUMM64_SCENERY_ROWS=0 turns it back
# off, which makes every bundle byte-identical to v7 again.
SCENERY_ROWS_ENABLED = os.environ.get("SCUMM64_SCENERY_ROWS", os.environ.get("MI64_SCENERY_ROWS", "1")) not in ("0", "", "no")

_POSITION_TARGETS = None


def _position_target_ids() -> set:
    """Object ids whose runtime position some script reads, in BOTH id spaces
    (SCUMM ids as scanned, plus their SCUMM64 compact ids)."""
    global _POSITION_TARGETS
    if _POSITION_TARGETS is None:
        from game_paths import GamePaths
        path = Path(GamePaths().base) / "position_targets.json"
        if not path.exists():
            raise FileNotFoundError(
                f"{path} missing — run tools/unpack/extract_position_targets.py "
                f"(regenerate_scripts.sh does this).  Without it the scenery "
                f"split cannot tell which rows are safe to shorten.")
        doc = json.load(open(path))
        ids = set(doc["position_target_scumm_ids"])
        id_map = load_id_map() or {}
        _POSITION_TARGETS = ids | {id_map.get(i, i) for i in ids}
        global _HIT_TEST_ROOMS, _HIT_TEST_IDS
        _HIT_TEST_ROOMS = set(doc.get("hit_test_rooms", ()))
        hit = set(doc.get("hit_test_scumm_ids", ()))
        _HIT_TEST_IDS = hit | {id_map.get(i, i) for i in hit}
    return _POSITION_TARGETS


# What the rooms' own scripts hit-test with findObject (position_targets.json,
# tools/unpack/extract_position_targets.py HIT_TEST_ROOMS): rooms that index a run of
# objects off the result keep every row; ids the result is compared with keep
# theirs.  Both need the full row's hotspot.  None until loaded.
_HIT_TEST_ROOMS = None
_HIT_TEST_IDS = None


def _is_hit_test_target(room_id, obj_id) -> bool:
    _position_target_ids()
    return room_id in _HIT_TEST_ROOMS or obj_id in _HIT_TEST_IDS


def split_scenery_objects(objects: List[ObjectHotspot], objects_with_scripts: set,
                          room_id: Optional[int] = None):
    """Partition the room's objects into (long_rows, short_rows).

    An object qualifies for a short row only when every consumer of the six
    bytes a short row drops (width/height -> obj_get_at hit test;
    walk_x/walk_y -> getObjectXYPos/getDist) provably never looks at it:
      * no script hit test can return it (findObject finds nameless
        objects too: MI2's card catalog, rooms 31 and 32),
      * no name (nothing to show on the sentence line / hover),
      * no object verb script,
      * no walk-to point authored in the room data,
      * no flags in object_defs.json (pickupable, person, ...),
      * never named by a position-consuming op anywhere in the game.
    Everything else keeps its full 11-byte row.
    """
    if not SCENERY_ROWS_ENABLED:
        return list(objects), []
    pos_targets = _position_target_ids()
    flags_by_id = _object_def_flags()
    long_rows, short_rows = [], []
    for obj in objects:
        if (not obj.name.strip()
                and obj.obj_id not in objects_with_scripts
                and not obj.walk_x and not obj.walk_y
                and not flags_by_id.get(obj.obj_id)
                and obj.obj_id not in pos_targets
                and not _is_hit_test_target(room_id, obj.obj_id)):
            short_rows.append(obj)
        else:
            long_rows.append(obj)
    return long_rows, short_rows


_OBJ_DEF_FLAGS = None


def _object_def_flags() -> dict:
    global _OBJ_DEF_FLAGS
    if _OBJ_DEF_FLAGS is None:
        from game_paths import GamePaths
        path = GamePaths().object_defs
        _OBJ_DEF_FLAGS = {}
        if path.exists():
            for entry in json.load(open(path)):
                if entry.get("flags"):
                    _OBJ_DEF_FLAGS[entry["id"]] = set(entry["flags"])
    return _OBJ_DEF_FLAGS


def serialize_scenery(objects: List[ObjectHotspot]) -> bytes:
    """Short rows: obj_id u16 | x u16 | y u8, then a 2-byte zero terminator.

    The terminator lets the engine reuse the long table's scan loop verbatim
    (it stops on obj_id == 0, reading only offsets 0/1) with the stride
    changed from 11 to 5."""
    if not objects:
        return b""
    data = bytearray()
    for obj in objects:
        data.extend(struct.pack("<HHB",
                                max(0, min(65535, obj.obj_id)),
                                max(0, min(65535, obj.x)),
                                max(0, min(255, obj.y))))
    data.extend(bytes(2))
    return bytes(data)


# Engine capacity: gfx/walkbox_asm.s MAX_WALKBOXES.  Four 64-byte arrays
# (BFS_VISITED/PARENT/QUEUE + BOX_FLAGS) live at $1B20-$1C1F and are indexed by
# box number, so a room with more boxes than this would run BFS off the end of
# them and, worse, have its lock flags spill into EXT2 at $1C40.  Raised 48->64
# on 2026-09-16 for room 39 (hellmaze, 61 boxes).
MAX_WALKBOXES = 64


def serialize_walkboxes(walkboxes: List[WalkBox], edges: bool = True) -> bytes:
    """Serialize walkbox list to binary format: the 17-byte boxes, then the
    shared-edge table (serialize_shared_edges) right behind them.  edges=False
    writes an empty table (rectangle overlaps), see bundle_ram_size."""
    if len(walkboxes) > MAX_WALKBOXES:
        raise ValueError(
            f"room has {len(walkboxes)} walkboxes; engine MAX_WALKBOXES is "
            f"{MAX_WALKBOXES} (gfx/walkbox_asm.s, and the four per-box arrays "
            f"at $1B20-$1C1F are sized to match)")
    data = bytearray()
    for wb in walkboxes:
        data.extend(wb.to_bytes())
    if walkboxes:
        data.extend(serialize_shared_edges(walkboxes) if edges else bytes([0]))
    return bytes(data)


# ROMH copier limit: 8 pages, $0C20-$141F.  $1420 up is the resident name
# helper and the VM's verb table, so bytes past it are not the bundle's.
BUNDLE_MAX_SIZE = 2048


def bundle_ram_size(bundle: bytes) -> int:
    """Bytes of `bundle` the engine reads from RAM: the prefix before the
    scripts of a streaming (v2+) bundle, else all of it."""
    if len(bundle) >= 30 and bundle[4] >= 2 and (bundle[28] | bundle[29] << 8):
        return bundle[26] | bundle[27] << 8
    return len(bundle)


def scummvm_shared_edge(box1, box2):
    """The edge two boxes share, as ScummVM's Actor::findPathTowards finds it
    (engines/scumm/boxes.cpp; v4+ walker).  box = (ul, ur, lr, ll) corners.

    Every rotation of box2 (outer) and of box1 (inner) is tried; a match is
    the box1 edge ul->ur and the box2 edge ul->ur lying on ONE vertical line
    (all four x equal) or ONE horizontal line, with their spans overlapping.
    Two real segments that only touch end to end do not count; a degenerate
    edge (a point, as every corner of a line box is) touching a segment does.
    The first match wins, as in ScummVM.  findPathTowards clamps the actor's
    coordinate into both spans, i.e. into their intersection, which is
    returned as ('v', x, y_lo, y_hi) or ('h', y, x_lo, x_hi); None when the
    boxes share no such edge (ScummVM then leaves foundPath unset)."""
    b1 = [tuple(p) for p in box1]
    b2 = [tuple(p) for p in box2]

    def spans_meet(a, c):
        return not (a[0] > c[1] or c[0] > a[1] or
                    ((a[1] == c[0] or c[1] == a[0]) and
                     a[0] != a[1] and c[0] != c[1]))

    for _ in range(4):
        for _ in range(4):
            (ul1, ur1), (ul2, ur2) = b1[:2], b2[:2]
            if ul1[0] == ur1[0] == ul2[0] == ur2[0]:
                a = sorted((ul1[1], ur1[1]))
                c = sorted((ul2[1], ur2[1]))
                if spans_meet(a, c):
                    return ('v', ul1[0], max(a[0], c[0]), min(a[1], c[1]))
            if ul1[1] == ur1[1] == ul2[1] == ur2[1]:
                a = sorted((ul1[0], ur1[0]))
                c = sorted((ul2[0], ur2[0]))
                if spans_meet(a, c):
                    return ('h', ul1[1], max(a[0], c[0]), min(a[1], c[1]))
            b1 = b1[1:] + b1[:1]
        b2 = b2[1:] + b2[:1]
    return None


# Engine walk table: gfx/walkbox_asm.s get_crossing_point indexes the entries
# with Y from 1, so the table (count byte + 6 per entry) must fit 256 bytes.
MAX_SHARED_EDGES = 42


def serialize_shared_edges(walkboxes: List[WalkBox]) -> bytes:
    """Where the walker crosses from one box into the next.

    gfx/walkbox_asm.s get_crossing_point aims at the overlap of the two
    boxes' bounding rectangles.  That IS the shared edge for two rectangles
    side by side, but not for a line box (stairs, ramps, map paths: the
    store's staircase, room 30 box 5, overlapped the upper floor across
    x 45..55 where the stairs only meet it at x=55, so the ego climbed
    beside them) nor for a trapezoid whose bounding rectangle is wider than
    the edge it shares.  ScummVM (v4+) aims at the shared edge itself
    (scummvm_shared_edge).  For every directed adjacent pair whose shared
    edge differs from the rectangle overlap the engine computes, this
    table gives the edge as the overlap to clamp into instead.

    Layout: count, then count x (box_a, box_b, x1, x2, y1, y2) -- the
    overlap bytes in the engine's cross_overlap_x1/x2/y1/y2 order, X at the
    stored half scale.  v3 games walk with findPathTowardsOld (gates and
    closest points, not edges), so they get an empty table and keep the
    rectangle overlap."""
    try:
        version = int(GamePaths().manifest().get("scumm_version", 5))
    except Exception:
        version = 5
    if version < 4 or any(wb.src is None for wb in walkboxes):
        return bytes([0])

    def rect(wb):
        xs = (wb.ul[0], wb.ur[0], wb.lr[0], wb.ll[0])
        ys = (wb.ul[1], wb.ur[1], wb.lr[1], wb.ll[1])
        return min(xs), max(xs), min(ys), max(ys)

    entries = []
    for a, wa in enumerate(walkboxes):
        for b in wa.adjacent:
            if not 0 <= b < len(walkboxes):
                continue
            edge = scummvm_shared_edge(wa.src, walkboxes[b].src)
            if edge is None:
                continue
            if edge[0] == 'v':
                ov = (edge[1] // 2, edge[1] // 2, edge[2], edge[3])
            else:
                ov = (edge[2] // 2, edge[3] // 2, edge[1], edge[1])
            ra, rb = rect(wa), rect(walkboxes[b])
            aabb = (max(ra[0], rb[0]), min(ra[1], rb[1]),
                    max(ra[2], rb[2]), min(ra[3], rb[3]))
            if ov != aabb:
                entries.append((a, b) + ov)
    if len(entries) > MAX_SHARED_EDGES:
        raise ValueError(
            f"room has {len(entries)} shared-edge overrides; the engine's "
            f"table holds {MAX_SHARED_EDGES} (Y-indexed, 256 bytes)")
    out = bytearray([len(entries)])
    for e in entries:
        out.extend(max(0, min(255, v)) for v in e)
    return bytes(out)


def ascii_to_petscii_bytes(text):
    """Convert ASCII text to PETSCII bytes for C64 display"""
    from scumm2mi64.game_config import fold_text
    text = fold_text(text)          # accents the UI font lacks (plan M8)
    result = bytearray()
    for char in text:
        code = ord(char)
        if 65 <= code <= 90:       # ASCII uppercase A-Z
            code = code + 128      # -> PETSCII uppercase 193-218
        elif 97 <= code <= 122:    # ASCII lowercase a-z
            code = code - 32       # -> PETSCII lowercase 65-90
        result.append(code)
    return bytes(result)


_NAME_ID_WINDOW = None


def _rom_name_bank_id_window() -> tuple:
    """[compact_id_base, max_objects) — the id range obj_get_name() serves
    from the ROM name bank, NOT from the bundle name table."""
    global _NAME_ID_WINDOW
    if _NAME_ID_WINDOW is None:
        from game_paths import GamePaths
        lim = GamePaths().manifest()["limits"]
        _NAME_ID_WINDOW = (int(lim.get("compact_id_base", 20)),
                           int(lim["max_objects"]))
    return _NAME_ID_WINDOW


def serialize_name_table(objects: List[ObjectHotspot],
                        extra: Optional[List[tuple]] = None) -> bytes:
    """
    Serialize object names into a name table for the bundle.

    Format: [count: u8] [obj_id_lo, obj_id_hi, PETSCII_name\\0] x count
    Only includes objects with non-empty names.

    `extra` is a list of (obj_id, name) pairs that are not room objects —
    today, ACTOR names from actor_obj_map.json.  SCUMM shares one id space
    between objects and actors (ids below NUM_ACTORS are actors, which is why
    the converter's compact map starts at 20) and `actorOps <a> Name "..."`
    makes getObjectName(a) return it.  SCUMM64's VM discards that sub-op, so a
    room that needs a named actor carries the name here; obj_get_name() scans
    this table for every id outside the compact window below, actor ids
    included.

    Ids in [compact_id_base, max_objects) are DELIBERATELY EXCLUDED.  This
    table lives in the bundle's RAM-resident prefix, which the ROMH copier
    caps at 8 pages ($0C20-$141F, 2048 B), and entries in that window are
    dead weight: obj_get_name() (game/objects.c) routes compact ids to the
    ROM name bank instead, because only that copy carries the \\x01 count/name
    escapes name_expand_escapes() resolves ("### pieces of eight").
    bundle_get_name() (game/verb_dispatch.s) has exactly one caller and it is
    the else-branch of that test, so these entries could never be read.  They
    were a third of all name-table bytes game-wide (1746 of 5252).
    """
    lo, hi = _rom_name_bank_id_window()
    # SCUMM pads a name that a later setObjectName lengthens with '@'
    # ("tremendous yak@@@@@@..."); ScummVM never draws '@' (string.cpp), so
    # strip it here as build_name_bank.py does for the ROM copy.
    named = [(obj.obj_id, obj.name.rstrip('@').strip()) for obj in objects
             if obj.name and not (lo <= obj.obj_id < hi)]
    named += [(oid, nm.rstrip('@').strip()) for oid, nm in (extra or []) if nm
              and not (lo <= oid < hi)]
    named = [(oid, nm) for oid, nm in named if nm]
    if not named:
        return b''
    data = bytearray()
    data.append(len(named) & 0xFF)
    for obj_id, name in named:
        data.append(obj_id & 0xFF)
        data.append((obj_id >> 8) & 0xFF)
        data.extend(ascii_to_petscii_bytes(name))
        data.append(0)  # null terminator
    return bytes(data)


def build_mi64_bundle(
    metadata: RoomMetadata,
    objects_data: bytes,
    walkboxes_data: bytes,
    scripts_data: bytes,
    scale_data: Optional[bytes],
    objects: Optional[List[ObjectHotspot]] = None,
    verb_script: int = 0xFFFF,
    actor_obj_map: Optional[List[dict]] = None,
    local_scripts: Optional[List[dict]] = None,
    scenery: Optional[List[ObjectHotspot]] = None,
    walkbox_count: Optional[int] = None,
) -> bytes:
    """
    Build SCUMM64 v6 runtime bundle directly from raw components.

    This produces the exact same binary format that the C runtime reads from RAM
    at $0C20. No intermediate MR64 format involved.

    SCUMM64 v6 bundle layout (45-byte header):
        0-3:   magic "MI64"
        4:     version (6)
        5:     room_id
        6-7:   width (u16 LE)
        8:     height
        9:     num_views
        10:    num_objects
        11:    num_walkboxes
        12-13: flags (u16 LE)
        14-21: scale data (scale_y[4] + scale_val[4])
        22-23: entry_script offset in bytecode (0xFFFF = none)
        24-25: exit_script offset
        26-27: scripts_offset from bundle start
        28-29: scripts_size (bytecode length)
        30:    obj_scripts_count
        31-32: obj_scripts_offset from bundle start
        33-34: name_table_offset from bundle start (0 = no name table)
        35-36: verb_script offset in bytecode (0xFFFF = none)
        37:    actor_obj_count (0 = no actor→object mapping)
        38-39: actor_obj_table_offset from bundle start
        40:    ls_count (number of local scripts, 0 = no LS table)
        41-42: ls_table_offset from bundle start (0 = no LS table)
        43-44: reserved (0)

    Actor→object table entries (6 bytes each):
        actor_id(u8), obj_id_lo(u8), obj_id_hi(u8),
        walk_x_lo(u8), walk_x_hi(u8), walk_y(u8)
        — actor_id bit 7 = PRESENCE flag ("presence": true in
          actor_obj_map.json): the mapped obj is a presence-gated synthetic
          bitmap actor whose room-presence the engine routes through the
          object-state pipeline on putActorInRoom (drain_putact.s /
          obj_class.s actor_obj_lookup mask)
        — actor_id bit 6 = HIDDEN flag ("hidden": true): the actor never takes
          an NPC sprite slot in this room, so it draws nothing (no placeholder);
          scripts still place and walk it.  obj_id 0 = no object.

    LS table entries (3 bytes each):
        script_num(u8), offset_lo(u8), offset_hi(u8)
        — offset is into the bundle's bytecode region.

    Followed by: objects + walkboxes + name_table + actor_obj_table + ls_table + gate_table + obj_scripts_table + bytecode + messages
    """
    # Parse scripts section header (7 bytes minimum)
    entry_script = 0xFFFF
    exit_script = 0xFFFF
    obj_scripts_count = 0
    obj_scripts_table = b''
    scripts_bytecode = b''
    bytecode_length = 0
    messages_section = b''

    if len(scripts_data) >= 7:
        entry_script = struct.unpack('<H', scripts_data[0:2])[0]
        exit_script = struct.unpack('<H', scripts_data[2:4])[0]
        obj_scripts_count = scripts_data[4]
        bytecode_length = struct.unpack('<H', scripts_data[5:7])[0]
        obj_table_size = obj_scripts_count * 5
        obj_scripts_table = scripts_data[7:7 + obj_table_size]
        bytecode_start = 7 + obj_table_size
        scripts_bytecode = scripts_data[bytecode_start:bytecode_start + bytecode_length]
        messages_start = bytecode_start + bytecode_length
        if messages_start < len(scripts_data):
            messages_section = scripts_data[messages_start:]

    # Calculate counts
    objects_size = len(objects_data)
    num_objects = (objects_size - 11) // 11 if objects_size >= 11 else 0
    # The box count, not len // 17: serialize_walkboxes appends the
    # shared-edge table behind the boxes.
    num_walkboxes = (walkbox_count if walkbox_count is not None
                     else len(walkboxes_data) // 17)
    num_views = (metadata.width + 159) // 160

    # Serialize name table from raw objects list, plus any actor names the
    # room's actor_obj_map declares (see serialize_name_table).
    actor_names = [(e['obj_id'], e['name'])
                   for e in (actor_obj_map or []) if e.get('name')]
    name_table = (serialize_name_table(objects or [], actor_names)
                  if (objects or actor_names) else b'')

    # Build actor→object table (6 bytes per entry)
    actor_obj_table = b''
    actor_obj_count = 0
    if actor_obj_map:
        obj_by_id = {}
        if objects:
            for o in objects:
                obj_by_id[o.obj_id] = o
        for entry in actor_obj_map:
            aid = entry['actor_id']
            oid = entry['obj_id']
            # Bits 7/6 of the actor byte carry the presence/hidden flags; the
            # runtime (obj_class.s actor_obj_lookup) masks them off the id.
            assert 0 < aid < 0x40, (
                f"actor_obj_map actor_id {aid} out of range 1..63 "
                f"(bits 7/6 are the presence/hidden flags)")
            assert not (entry.get('presence') and entry.get('hidden')), (
                f"actor_obj_map actor {aid}: presence and hidden exclude "
                f"each other")
            if entry.get('presence'):
                aid |= 0x80
            if entry.get('hidden'):
                aid |= 0x40
            obj = obj_by_id.get(oid)
            wx = obj.walk_x if obj else 0
            wy = obj.walk_y if obj else 0
            actor_obj_table += struct.pack('<BHHB', aid, oid, wx, wy)
            actor_obj_count += 1
        # Runtime cap: game_change_room.s MAX_ACTOR_OBJ_MAP / obj_class.s
        # _actor_obj_map_data (24 B).  The loader SKIPS oversized tables
        # wholesale, so fail the build loudly instead of shipping one.
        assert actor_obj_count <= 4, (
            f"actor_obj_map has {actor_obj_count} entries; runtime buffer "
            f"holds 4 (MAX_ACTOR_OBJ_MAP — grow it in game_change_room.s + "
            f"obj_class.s + here in lockstep)")

    # Build LS table (3 bytes per entry: script_num, offset_lo, offset_hi).
    # Used by OP_START_SCRIPT_V to dispatch startScript(var) where the variable
    # resolves to a SCUMM v5 room-local script ID (>= 200).
    ls_table = bytearray()
    ls_count = 0
    if local_scripts:
        for entry in local_scripts:
            script_num = int(entry.get('script_num', 0)) & 0xFF
            offset = int(entry.get('offset', 0)) & 0xFFFF
            ls_table += struct.pack('<BH', script_num, offset)
            ls_count += 1

    # Parent-gate table (SCUMM object containment).  4 bytes per gated child:
    #   room-object index, parent obj id lo, hi, required parent state.
    # ScummVM's findObject / drawRoomObject walk the parent chain and only
    # touch or draw a child `while ((_objs[b].state & 0xF) == a)`; SCUMM64
    # evaluates the same gate at runtime, so the RoomObject index is the one
    # the untouchable mask and obj_get_at already use.  Only nine rooms in the
    # whole game have any (max 8 entries), so the table is emitted only when
    # non-empty and costs nothing everywhere else.  It sits immediately before
    # obj_scripts so its start is derivable as obj_scripts_offset - 4*count —
    # no second header offset field needed, only the count in byte 43.
    gate_table = bytearray()
    _by_id = {o.obj_id: o for o in objects}
    for gi, gobj in enumerate(objects):
        # Walk the whole ancestor chain and emit ONE ENTRY PER ANCESTOR.
        # ScummVM loops up the chain and requires every link to match; the
        # engine requires every entry sharing this child index to pass, which
        # is the same thing and needs no id->index lookup at runtime.  Room 7's
        # chest is the only two-level case (87 -> 86 -> 85).
        node, guard = gobj, 0
        while node is not None and node.parent and guard < 8:
            if node.parent >= MAX_OBJECTS_FOR_STATE and \
                    not _room_on_active_cart(metadata.room_id):
                print(f"  Warning: object {gobj.obj_id}: gate parent "
                      f"{node.parent} has no state slot on this cart (room "
                      f"{metadata.room_id} is not on cart "
                      f"{os.environ.get('SCUMM64_CART', os.environ.get('MI64_CART'))}); gate omitted")
                break
            if node.parent >= MAX_OBJECTS_FOR_STATE:
                raise ValueError(
                    f"object {gobj.obj_id}: gate parent {node.parent} has no "
                    f"runtime state slot (id >= {MAX_OBJECTS_FOR_STATE}); "
                    f"gen_object_defs_wholegame.py must make it stateful")
            gate_table += struct.pack('<BHB', gi, node.parent & 0xFFFF,
                                      node.parent_state & 0xFF)
            node = _by_id.get(node.parent)
            guard += 1
    gate_count = len(gate_table) // 4
    if gate_count:
        print(f"  Parent gates: {gate_count} object(s) gated on a parent's state")

    # Calculate offsets from bundle start.
    #
    # v8 scenery short rows sit IMMEDIATELY AFTER the object table's 11-byte
    # terminator, which is what makes them nearly free on the engine side: a
    # scanner that walks the long table is, at the moment it hits the
    # terminator, already pointing 11 bytes short of the scenery base — so it
    # continues into the short table with no pointer, no header read and no
    # arithmetic (gfx/conv_drawobj.s, game/objimg_dirty.s).  Only ONE section
    # base is computed at runtime rather than read from the header (the walkbox
    # table, bmpactor_rom.c), and it simply gains the scenery length.
    header_size = 45
    scenery_table = serialize_scenery(scenery or [])
    scenery_count = len(scenery or [])
    scenery_offset = header_size + len(objects_data)
    walkbox_offset = scenery_offset + len(scenery_table)
    name_table_offset = walkbox_offset + len(walkboxes_data)
    actor_obj_table_offset = name_table_offset + len(name_table)
    ls_table_offset = actor_obj_table_offset + len(actor_obj_table)
    gate_table_offset = ls_table_offset + len(ls_table)
    obj_scripts_offset = gate_table_offset + len(gate_table)
    scripts_offset = obj_scripts_offset + len(obj_scripts_table)
    scripts_size = len(scripts_bytecode)

    # Over 16 KB: the message table moves to the start of the next bank, so the
    # bundle spans two.  scripts_size stays true to the header's formula
    # (table = scripts_offset + scripts_size): it runs to the end of the bank,
    # giving a table address of $4000, which the readers take as "next bank"
    # (room_msg.s rrc, vm_rom.c).  Bytecode and strings are never split.
    _so_far = (scripts_offset + scripts_size)
    if _so_far + len(messages_section) > 16384:
        from scumm2mi64 import game_config
        if not game_config.room_msg_wide(metadata.room_id):
            raise ValueError(f"Bundle {_so_far + len(messages_section)}B exceeds 16KB; "
                             "add the room to limits.room_msg_wide")
        if _so_far > 16384 or len(messages_section) > 16384:
            raise ValueError(f"Scripts {_so_far}B / messages {len(messages_section)}B: "
                             "each must fit one 16 KB bank")
        print(f"  ** Messages ({len(messages_section)}B) in the next bank; "
              f"bytecode ends at {_so_far}B")
        scripts_bytecode = scripts_bytecode + b'\xFF' * (16384 - _so_far)
        scripts_size = len(scripts_bytecode)

    # Build 45-byte SCUMM64 header
    mi64_header = bytearray(45)
    mi64_header[0:4] = b'MI64'
    # v7 = v6 + parent-gate table (count at 43).  v8 adds the scenery short-row
    # table (count at 44); a room with no scenery rows stays byte-identical to
    # v7, so only rooms that actually use the feature demand the newer runtime.
    mi64_header[4] = 8 if scenery_count else 7
    mi64_header[5] = metadata.room_id & 0xFF
    struct.pack_into('<H', mi64_header, 6, metadata.width)
    mi64_header[8] = min(255, metadata.height)
    mi64_header[9] = num_views
    mi64_header[10] = num_objects
    mi64_header[11] = num_walkboxes
    struct.pack_into('<H', mi64_header, 12, metadata.flags)

    # Scale data (8 bytes at offsets 14-21)
    if scale_data and len(scale_data) >= 8:
        mi64_header[14:22] = scale_data[0:8]
    else:
        # Default: typical perspective scaling
        mi64_header[14] = 50   # scale_y[0]
        mi64_header[15] = 80   # scale_y[1]
        mi64_header[16] = 110  # scale_y[2]
        mi64_header[17] = 143  # scale_y[3]
        mi64_header[18] = 153  # scale_val[0] = 60%
        mi64_header[19] = 179  # scale_val[1] = 70%
        mi64_header[20] = 217  # scale_val[2] = 85%
        mi64_header[21] = 255  # scale_val[3] = 100%

    # Script fields (offsets 22-32)
    struct.pack_into('<H', mi64_header, 22, entry_script)
    struct.pack_into('<H', mi64_header, 24, exit_script)
    struct.pack_into('<H', mi64_header, 26, scripts_offset)
    struct.pack_into('<H', mi64_header, 28, scripts_size)
    mi64_header[30] = obj_scripts_count
    struct.pack_into('<H', mi64_header, 31, obj_scripts_offset)
    struct.pack_into('<H', mi64_header, 33, name_table_offset if name_table else 0)
    struct.pack_into('<H', mi64_header, 35, verb_script)
    mi64_header[37] = actor_obj_count
    struct.pack_into('<H', mi64_header, 38, actor_obj_table_offset if actor_obj_count else 0)
    mi64_header[40] = ls_count
    struct.pack_into('<H', mi64_header, 41, ls_table_offset if ls_count else 0)
    mi64_header[43] = gate_count   # parent-gate entries, table ends at obj_scripts
    if scenery_count > 255:
        raise ValueError(f"{scenery_count} scenery rows exceeds the u8 count in header byte 44")
    mi64_header[44] = scenery_count  # short rows, between the object and walkbox tables

    # Validate non-script portion fits in RAM ($0C20 to $2000 = 5088 bytes)
    # When streaming, only the non-script portion is copied to RAM
    if scripts_offset > 5088:
        raise ValueError(f"Non-script portion ({scripts_offset} bytes) exceeds RAM limit of 5088")

    total = len(mi64_header) + len(objects_data) + len(walkboxes_data) + len(name_table) + len(actor_obj_table) + len(ls_table) + len(gate_table) + len(obj_scripts_table) + len(scenery_table) + len(scripts_bytecode) + len(messages_section)
    if total > 8192:
        # 16KB bundle: build_crt.py allocates a dedicated bank (ROML+ROMH) and
        # sets ROOM_FLAG_ROML_BUNDLE. Works for both wide rooms (view in shared
        # column banks) and single-screen rooms (view+mask in a separate bank).
        print(f"  ** Bundle {total}B > 8KB — 16KB bank (msgs={len(messages_section)}B)")

    return (bytes(mi64_header) + objects_data + scenery_table + walkboxes_data
            + name_table + actor_obj_table + ls_table + gate_table
            + obj_scripts_table + scripts_bytecode + messages_section)


def dump_bundle(data: bytes):
    """Parse and display SCUMM64 bundle header for debugging."""
    if len(data) < 35:
        print(f"Error: Bundle too short ({len(data)} bytes, need 35)")
        return

    magic = data[0:4]
    version = data[4]
    room_id = data[5]
    width = struct.unpack('<H', data[6:8])[0]
    height = data[8]
    num_views = data[9]
    num_objects = data[10]
    num_walkboxes = data[11]
    flags = struct.unpack('<H', data[12:14])[0]
    scale_y = list(data[14:18])
    scale_val = list(data[18:22])
    entry_script = struct.unpack('<H', data[22:24])[0]
    exit_script = struct.unpack('<H', data[24:26])[0]
    scripts_offset = struct.unpack('<H', data[26:28])[0]
    scripts_size = struct.unpack('<H', data[28:30])[0]
    obj_scripts_count = data[30]
    obj_scripts_offset = struct.unpack('<H', data[31:33])[0]
    name_table_offset = struct.unpack('<H', data[33:35])[0]

    print(f"Magic: {magic.decode('ascii', errors='replace')}")
    print(f"Version: {version}")
    print(f"Room ID: {room_id}")
    print(f"Size: {width}x{height}")
    print(f"Views: {num_views}")
    print(f"Objects: {num_objects}")
    print(f"Walkboxes: {num_walkboxes}")
    print(f"Flags: 0x{flags:04X}")
    print(f"Scale Y: {scale_y}")
    print(f"Scale val: {scale_val}")
    print(f"Entry script: {'none' if entry_script == 0xFFFF else entry_script}")
    print(f"Exit script: {'none' if exit_script == 0xFFFF else exit_script}")
    print(f"Scripts offset: 0x{scripts_offset:04X} ({scripts_size} bytes)")
    print(f"Object scripts: {obj_scripts_count} at 0x{obj_scripts_offset:04X}")
    print(f"Name table: {'none' if name_table_offset == 0 else f'0x{name_table_offset:04X}'}")
    if version >= 5 and len(data) >= 40:
        actor_obj_count = data[37]
        actor_obj_offset = struct.unpack('<H', data[38:40])[0]
        print(f"Actor→obj: {actor_obj_count} entries at {'none' if actor_obj_count == 0 else f'0x{actor_obj_offset:04X}'}")
    if version >= 6 and len(data) >= 45:
        ls_count = data[40]
        ls_offset = struct.unpack('<H', data[41:43])[0]
        print(f"LS table: {ls_count} entries at {'none' if ls_count == 0 else f'0x{ls_offset:04X}'}")
    print(f"Total bundle: {len(data)} bytes")
    print()

    # Hexdump of header
    if version >= 6:
        hdr_size = 45
    elif version >= 5:
        hdr_size = 40
    else:
        hdr_size = 37
    print("Header hexdump:")
    for i in range(0, hdr_size, 16):
        end = min(i+16, hdr_size)
        hex_str = ' '.join(f'{b:02X}' for b in data[i:end])
        ascii_str = ''.join(chr(b) if 32 <= b < 127 else '.' for b in data[i:end])
        print(f"  {i:04X}: {hex_str:<48}  |{ascii_str}|")


def main():
    parser = argparse.ArgumentParser(
        description='Build SCUMM64 room assets from source data',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # Build room assets
    python3 build_room.py data/rooms/room_001_dock/

    # Build to a specific output path
    python3 build_room.py data/rooms/room_001_dock/ -o banks/room_001.bundle

    # Validate without building views (faster)
    python3 build_room.py data/rooms/room_001_dock/ --validate-only

    # Verbose output with bundle dump
    python3 build_room.py data/rooms/room_001_dock/ -v --dump-bundle
""")

    parser.add_argument('room_dir', help='Path to room directory')
    parser.add_argument('-o', '--output', help='Output .bundle file (default: <room_dir>/<room_name>.bundle)')
    parser.add_argument('--stdout', action='store_true',
                        help='Write bundle binary to stdout')
    parser.add_argument('--validate-only', action='store_true',
                        help='Only validate inputs, skip view processing')
    parser.add_argument('--dump-bundle', action='store_true',
                        help='Dump bundle header info after building')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Verbose output')

    args = parser.parse_args()

    room_dir = Path(args.room_dir)
    if not room_dir.is_dir():
        print(f"Error: {room_dir} is not a directory", file=sys.stderr)
        return 1

    try:
        # Load room metadata
        print(f"Loading room: {room_dir.name}")
        metadata = load_room_json(room_dir)
        print(f"  Room ID: {metadata.room_id}")
        print(f"  Name: {metadata.name}")
        print(f"  Size: {metadata.width}x{metadata.height}")

        num_views = (metadata.width + 159) // 160
        print(f"  Views: {num_views}")

        # Check for fullscreen: scripts.json flag OR room height >= 200
        is_fullscreen = False
        scripts_path = room_dir / "scripts.json"
        if scripts_path.exists():
            with open(scripts_path) as f:
                scripts_meta = json.load(f)
            if scripts_meta.get("fullscreen", False):
                is_fullscreen = True
        if metadata.height >= 200:
            is_fullscreen = True
        if is_fullscreen:
            metadata.flags |= 0x08  # ROOM_FLAG_FULLSCREEN
            print(f"  Fullscreen room (height={metadata.height})")

        # Track view/mask data for separate file output
        wide_view_uncompressed = None
        single_view_compressed = None  # First compressed view for single-screen rooms
        mask_data_output = None  # Mask data (wide or single-screen)
        mask_empty = False       # z-plane present but nothing masked

        # Process views
        view_files = detect_view_files(room_dir)
        if view_files:
            print(f"\nView files found: {len(view_files)}")
            for i, view_path in enumerate(view_files):
                print(f"  [{i}] {view_path.name}")
            if not args.validate_only:
                wide_view_data, wide_view_uncompressed, individual_views = process_views(
                    view_files, metadata.width, args.verbose, fullscreen=is_fullscreen,
                    bgcolor=metadata.bgcolor)
                if metadata.bgcolor is not None:
                    print(f"  Room bgcolor: {metadata.bgcolor!r} "
                          f"(room.json override; default is 0 = black)")

                if wide_view_data:
                    print(f"  Wide room: {metadata.width}px -> column-major format")
                    print(f"    Compressed: {len(wide_view_data)} bytes")
                    print(f"    Uncompressed: {len(wide_view_uncompressed)} bytes")
                elif individual_views:
                    print(f"  Single screen: {len(individual_views)} view(s)")
                    single_view_compressed = individual_views[0] if individual_views else None
            else:
                print("  (skipping processing)")
        else:
            print("\nWarning: No view files found")

        # Process masks
        mask_files = detect_mask_files(room_dir)
        if mask_files:
            print(f"\nMask files found: {len(mask_files)}")
            for i, mask_path in enumerate(mask_files):
                print(f"  [{i}] {mask_path.name}")

            if not args.validate_only:
                if not HAS_PIL:
                    print("  Warning: PIL not available, skipping masks")
                else:
                    is_wide_room = metadata.width > 160
                    if is_wide_room:
                        mask_path = mask_files[0]
                        print(f"  Processing wide mask from {mask_path.name}...")
                        mask_data_output = process_wide_mask(mask_path, metadata.width, args.verbose)
                        print(f"  Wide mask: {len(mask_data_output)} bytes")
                    else:
                        mask_data_list = process_masks(mask_files, args.verbose)
                        print(f"  Processed {len(mask_data_list)} mask section(s)")
                        mask_data_output = mask_data_list[0] if mask_data_list else None
                        # A z-plane with no masked pixel ([y_start=0, y_end=0],
                        # every room of a game whose converter always writes a
                        # zplane.png) is no mask at all: emit none, so the cart
                        # packer treats the room as maskless and can put its
                        # view in a ROMH hole instead of a ROML slot.
                        if mask_data_output == bytes([0, 0]):
                            print("  Mask is empty: room is maskless")
                            mask_data_output = None
                            mask_empty = True
            else:
                print("  (skipping processing)")
        else:
            print("\nNo mask files found (optional)")

        # Process scripts first (needed to know which objects have verb handlers)
        print(f"\nScripts:")
        scripts_data = load_scripts_json(room_dir)
        # Read verb_script offset from scripts.json (LS_200 bytecode offset)
        verb_script_offset = 0xFFFF
        _sj = None
        scripts_json_path = room_dir / "scripts.json"
        if scripts_json_path.exists():
            with open(scripts_json_path) as _sjf:
                _sj = json.load(_sjf)
                vs = _sj.get("verb_script")
                if vs is not None:
                    verb_script_offset = int(vs)
        if len(scripts_data) > 4:
            entry = struct.unpack('<H', scripts_data[0:2])[0]
            exit_s = struct.unpack('<H', scripts_data[2:4])[0]
            bytecode_size = len(scripts_data) - 4
            print(f"  Entry script: {'none' if entry == 0xFFFF else f'offset {entry}'}")
            print(f"  Exit script: {'none' if exit_s == 0xFFFF else f'offset {exit_s}'}")
            if verb_script_offset != 0xFFFF:
                print(f"  Verb script: offset {verb_script_offset}")
            print(f"  Bytecode: {bytecode_size} bytes")
        else:
            print(f"  No scripts.json found (placeholder only)")

        # Build set of object IDs that have verb scripts
        objects_with_scripts = set()
        if len(scripts_data) >= 7:
            osc = scripts_data[4]
            for i in range(osc):
                base = 7 + i * 5
                if base + 1 < len(scripts_data):
                    oid = scripts_data[base] | (scripts_data[base + 1] << 8)
                    objects_with_scripts.add(oid)

        # Process objects, filtering out non-interactive ones
        # Keep all objects if room has no named objects (closeup/utility rooms
        # where unnamed objects serve as verb hotspots via global scripts)
        obj_id_map = load_id_map()
        objects = load_objects_json(room_dir, obj_id_map)
        total_before = len(objects)
        # Objects targeted by a positioned drawObject (OP_DRAW_OBJECT 0x05)
        # need a RoomObject record even when non-interactive: the runtime
        # stores their script-stamped position in this table, and the
        # reposition+draw handler (src/gfx/conv_drawobj.s) treats a scan miss
        # as "not in this room" — the object is then never positioned NOR
        # drawn.  Dropping the forest metaroom's unnamed scenery tiles here
        # blanked 21 of its 33 pieces.
        draw_targets = set()
        # Objects a room script measures with getDist (OP_GETDIST 0x5C pops
        # two operands; a literal one is the LDI (0x10 lo hi) right before
        # it).  resolve_getdist_pos reads the object's walk point from this
        # table and, on a scan miss, silently measures against the last
        # lower-id row instead.  Room 41's plank (902) is unnamed and
        # script-less, so it was filtered out here: LS_203's
        # `getDist(ego,902) < 3` then measured to the stew pot (140) and the
        # seagull puzzle never triggered.  position_targets.json cannot catch
        # this: the IR it scans has lost every getDist's operands.
        getdist_targets = set()
        if _sj is not None:
            _bc = _sj.get("bytecode", [])
            _coll = {int(k): v
                     for k, v in _sj.get("_collision_sizes", {}).items()}
            _prev = None
            for _i, _op in iter_ops(_bc, _coll):
                if _op == 0x05 and _i + 2 < len(_bc):
                    draw_targets.add(_bc[_i + 1] | (_bc[_i + 2] << 8))
                if _op == 0x5C and _prev is not None and _bc[_prev] == 0x10:
                    getdist_targets.add(_bc[_prev + 1] | (_bc[_prev + 2] << 8))
                _prev = _i

        # Metaroom paint order: reorder each script's hide-park block so the
        # runtime draws stamped pieces in SCRIPT order (strips under tiles
        # under decorations) — see reorder_park_blocks().  Every script range
        # is offered, not just the entry script: the forest (58) composes in
        # its EN, but the hell maze (39) composes in LS_200/LS_201.
        if _sj is not None and draw_targets:
            _bounds = sorted({o for o in (
                _sj.get("entry_script"), _sj.get("exit_script"))
                if o not in (None, 0xFFFF)}
                | {ls["offset"] for ls in _sj.get("local_scripts", [])}
                | {o["offset"] for o in _sj.get("object_scripts", [])})
            if _bounds:
                _edges = _bounds + [len(_bc)]
                _ranges = [(a, b) for a, b in zip(_edges, _edges[1:]) if b > a]
                _bboxes = load_objimg_bboxes(room_dir, obj_id_map)
                # room.json width is in game px (160 for a standard room) —
                # the same space as DRAW_OBJECT x operands (park x=400).
                _new_bc = reorder_park_blocks(
                    _bc, _coll, _ranges, metadata.width, _bboxes)
                if _new_bc is not None:
                    # Splice the reordered bytecode back into scripts_data
                    # (layout: entry u16|exit u16|osc u8|blen u16|table|bc|msgs)
                    _osc = scripts_data[4]
                    _blen = struct.unpack('<H', scripts_data[5:7])[0]
                    _b0 = 7 + _osc * 5
                    assert _blen == len(_bc) == len(_new_bc)
                    scripts_data = (scripts_data[:_b0] + bytes(_new_bc)
                                    + scripts_data[_b0 + _blen:])
        # Cook-wander waypoint preservation: scripts can send an actor to a
        # RUNTIME-computed object id spanning a range of unnamed position-
        # duplicate objects that sit on top of a named/interactive one (the
        # SCUMM-bar cook's LS_216 does walkActorToObject(6, 341+random(28)),
        # where 341..369 are duplicate waypoints at the pirates' spots).  The
        # named/scripted/draw filter below would drop those duplicates, so most
        # of the cook's random picks resolve to a deleted object and
        # walkActorToObject silently no-ops — he steps out the door and turns
        # straight back.  Keep any unnamed object whose walk-to point coincides
        # with a KEPT interactive object's (same rationale as draw_targets).
        # Their hit-box is collapsed below so they can't steal clicks from the
        # real object underneath; walk_x/walk_y (all resolve_getdist_pos /
        # WALKOBJ need) stay intact.
        def _is_kept_obj(o):
            return bool(o.name) or o.obj_id in objects_with_scripts \
                or o.obj_id in draw_targets
        _kept_walk_pts = {(o.walk_x, o.walk_y) for o in objects
                          if _is_kept_obj(o) and (o.walk_x or o.walk_y)}
        walk_dup_targets = {o.obj_id for o in objects
                            if (not _is_kept_obj(o)) and (o.walk_x or o.walk_y)
                            and (o.walk_x, o.walk_y) in _kept_walk_pts}
        # Fill the id-span: a waypoint cluster can include a sub-group that sits
        # at its OWN (fully-unnamed) walk point — e.g. the SCUMM bar's 359-361 at
        # (203,126) with no named pirate there.  A runtime `base+random(N)` walk
        # target reaches every id in the range, so preserve unnamed walk objects
        # whose id lands inside the span of the position-matched duplicates too.
        if walk_dup_targets:
            _lo, _hi = min(walk_dup_targets), max(walk_dup_targets)
            walk_dup_targets |= {o.obj_id for o in objects
                                 if (not _is_kept_obj(o)) and (o.walk_x or o.walk_y)
                                 and _lo <= o.obj_id <= _hi}
        # Any unnamed object a script walks to or puts an actor at, whether
        # or not its walk point coincides with a kept object's: room 18's
        # climb anchors 258/259 (walkActorToObject) were dropped outright, so
        # the walk silently did nothing.  Same treatment: the row stays, the
        # hit-box collapses below.
        walk_dup_targets |= {o.obj_id for o in objects
                             if (not _is_kept_obj(o)) and (o.walk_x or o.walk_y)
                             and o.obj_id in _position_target_ids()}

        has_named = any(obj.name for obj in objects)
        # A script hit test (findObject) finds an object named or not
        # (HIT_TEST_ROOMS in extract_position_targets.py): MI2's card drawer,
        # room 32, picks its nameless, script-less drawer tabs 345..349 that
        # way.  Those rows stay.
        if has_named:
            objects = [obj for obj in objects
                       if obj.name or obj.obj_id in objects_with_scripts
                       or _is_hit_test_target(metadata.room_id, obj.obj_id)
                       or obj.obj_id in draw_targets
                       or obj.obj_id in getdist_targets
                       or obj.obj_id in walk_dup_targets]
        else:
            objects = [obj for obj in objects if obj.width > 0 and obj.height > 0]
        removed = total_before - len(objects)

        # Collapse the preserved wander-waypoint duplicates to a 1px hit-box at
        # the origin so obj_get_at never selects one over the real object (ids
        # >= MAX_OBJECTS are always click-selectable, so a live hit-box here
        # WOULD steal the click).  walk_x/walk_y stay for the cook's resolve.
        if walk_dup_targets:
            for obj in objects:
                if obj.obj_id in walk_dup_targets:
                    obj.x = 0
                    obj.y = 0
                    obj.width = 1
                    obj.height = 1
            print(f"  Preserved {len(walk_dup_targets)} wander-waypoint object(s) "
                  f"(hit-box collapsed): {sorted(walk_dup_targets)}")

        # Filter overlay/trigger objects: zero walk coords for unnamed objects
        # whose verb handlers are all STOP-only stubs, so obj_get_at skips them
        # instead of letting them steal clicks from real objects underneath.
        if _sj is not None:
            raw_bytecode = _sj.get("bytecode", [])
            raw_obj_scripts = _sj.get("object_scripts", [])
            trigger_count = 0
            for obj in objects:
                if obj.name.strip():
                    continue  # Named — interactive
                if obj.walk_x == 0 and obj.walk_y == 0:
                    continue  # Already non-clickable
                if obj.obj_id in getdist_targets:
                    continue  # getDist reads its walk point
                if obj.obj_id in walk_dup_targets:
                    # walkActorToObject/putActorAtObject read it, and its
                    # hit-box is already collapsed, so it cannot steal a click.
                    # An object with NO handlers passes the stub test below
                    # vacuously: this zeroed room 18's anchors 254/255 (the
                    # climb walked to (0,0), south-west) and the Scumm Bar
                    # cook's 21 waypoints.
                    continue
                # Check if all verb handlers start with STOP (0xA0)
                handlers = [os for os in raw_obj_scripts if os['obj_id'] == obj.obj_id]
                is_trigger = True
                for h in handlers:
                    off = h['offset']
                    if off < len(raw_bytecode) and raw_bytecode[off] != 0xA0:
                        is_trigger = False
                        break
                if is_trigger:
                    print(f"  Trigger object [{obj.obj_id}]: zeroing walk coords (was {obj.walk_x},{obj.walk_y})")
                    obj.walk_x = 0
                    obj.walk_y = 0
                    trigger_count += 1
            if trigger_count:
                print(f"  Filtered {trigger_count} overlay trigger(s)")

        print(f"\nObjects: {len(objects)} (removed {removed} non-interactive)")
        for obj in objects:
            if args.verbose:
                print(f"  [{obj.obj_id}] {obj.name} at ({obj.x},{obj.y}) {obj.width}x{obj.height}")

        # v8: move provably non-interactive draw targets to 5-byte short rows.
        # `objects` stays the LONG list from here on, so the name table, the
        # parent-gate table's room-object INDICES and the runtime untouchable
        # mask (also index-keyed) all agree with what ships.
        objects, scenery = split_scenery_objects(objects, objects_with_scripts,
                                                 metadata.room_id)
        if scenery:
            print(f"  Scenery short rows: {len(scenery)} of "
                  f"{len(objects) + len(scenery)} objects "
                  f"(saves {len(scenery) * 6 - 2} B of RAM prefix)")
            if args.verbose:
                print(f"    {sorted(o.obj_id for o in scenery)}")
        objects_data = serialize_objects(objects)

        # Process walkboxes
        walkboxes = load_walkboxes_json(room_dir)
        print(f"Walkboxes: {len(walkboxes)}")
        if args.verbose:
            for i, wb in enumerate(walkboxes):
                print(f"  [{i}] UL{wb.ul} UR{wb.ur} LR{wb.lr} LL{wb.ll} adj={wb.adjacent}")
        walkboxes_data = serialize_walkboxes(walkboxes)

        # Process scale data
        print(f"\nScale data:")
        scale_data = load_scale_data(metadata.room_id, room_dir, args.verbose)
        if scale_data:
            scale_y = list(scale_data[0:4])
            scale_val = list(scale_data[4:8])
            pcts = [round(v/255*100) for v in scale_val]
            print(f"  Y thresholds: {scale_y}")
            print(f"  Scale values: {scale_val} ({pcts}%)")

        if args.validate_only:
            print("\nValidation complete (no output generated)")
            return 0

        # Load actor→object mapping if available
        # The port rows plus the active recipe's (GamePaths.actor_obj_map;
        # a vanilla build gets the port rows only).
        actor_obj_entries = None
        from game_paths import GamePaths as _GPm
        all_mappings = _GPm().actor_obj_map()
        if all_mappings:
            room_key = str(metadata.room_id)
            if room_key in all_mappings:
                actor_obj_entries = all_mappings[room_key]
                print(f"\nActor→object mappings: {len(actor_obj_entries)}")
                for e in actor_obj_entries:
                    print(f"  actor {e['actor_id']} → obj {e['obj_id']}")

        # Pull room-local script offsets out of scripts.json (used to populate
        # the LS table in the bundle for OP_START_SCRIPT_V dynamic dispatch).
        local_scripts_entries = None
        if _sj is not None:
            local_scripts_entries = _sj.get("local_scripts") or None

        # Build SCUMM64 bundle directly
        print(f"\nBuilding SCUMM64 bundle...")
        def _bundle(wb_data):
            return build_mi64_bundle(metadata, objects_data, wb_data, scripts_data, scale_data, objects, verb_script=verb_script_offset, actor_obj_map=actor_obj_entries, local_scripts=local_scripts_entries, scenery=scenery, walkbox_count=len(walkboxes))
        bundle_data = _bundle(walkboxes_data)
        if bundle_ram_size(bundle_data) > BUNDLE_MAX_SIZE and walkboxes:
            # The shared-edge table is a refinement (without it the walker
            # aims at the rectangle overlap); the verb table and names behind
            # it are not.  MI1's hell maze (room 39) overran by 178 B with it
            # and lost the verb entries of objects 168/169/538/539/541: the
            # entry cave did nothing when clicked.
            over = bundle_ram_size(bundle_data) - BUNDLE_MAX_SIZE
            bundle_data = _bundle(serialize_walkboxes(walkboxes, edges=False))
            print(f"  shared-edge table dropped: the bundle was {over} B over "
                  f"its {BUNDLE_MAX_SIZE} B of RAM, now {bundle_ram_size(bundle_data)} B")
        print(f"Bundle size: {len(bundle_data)} bytes")

        # Safety check: the in-RAM portion must fit the ROMH copier's 8 pages
        # ($0C20-$141F).  Warn but don't fail.
        in_ram_size = bundle_ram_size(bundle_data)
        if in_ram_size > BUNDLE_MAX_SIZE:
            print(f"\n*** WARNING: Bundle in-RAM portion is {in_ram_size} bytes, exceeds {BUNDLE_MAX_SIZE}-byte RAM limit.")
            print(f"    (Full bundle: {len(bundle_data)} bytes.)")
            print(f"    Reduce non-script content (objects, walkboxes, name table) or raise the cap in c64_4000.cfg + bundle_copier.s.")

        # Dump bundle if requested
        if args.dump_bundle:
            print("\n" + "=" * 50)
            dump_bundle(bundle_data)

        # Determine output path
        if args.output:
            output_path = Path(args.output)
        else:
            output_path = room_dir / f"{room_dir.name}.bundle"
        output_path.parent.mkdir(parents=True, exist_ok=True)

        # Write bundle
        if args.stdout:
            sys.stdout.buffer.write(bundle_data)
        else:
            with open(output_path, 'wb') as f:
                f.write(bundle_data)
            print(f"\nWrote {len(bundle_data)} bytes to {output_path}")

        # Write sibling files (based on output_path)
        if not args.stdout:
            # Wide view (.wide)
            if wide_view_uncompressed:
                wide_path = output_path.with_suffix('.wide')
                with open(wide_path, 'wb') as f:
                    f.write(wide_view_uncompressed)
                print(f"Wrote {len(wide_view_uncompressed)} bytes to {wide_path}")

            # Single-screen compressed view (.view.zx2)
            if single_view_compressed:
                # .with_suffix replaces the last suffix, so use stem manually
                view_path = output_path.parent / (output_path.stem + '.view.zx2')
                with open(view_path, 'wb') as f:
                    f.write(single_view_compressed)
                print(f"Wrote {len(single_view_compressed)} bytes to {view_path}")

            # Mask data (.mask.bin).  A maskless room must not leave an
            # earlier build's file behind: the packer keys on its presence.
            mask_path = output_path.parent / (output_path.stem + '.mask.bin')
            if mask_data_output:
                with open(mask_path, 'wb') as f:
                    f.write(mask_data_output)
                print(f"Wrote {len(mask_data_output)} bytes to {mask_path}")
            elif mask_empty and mask_path.exists():
                mask_path.unlink()

            # A fullscreen single-screen room that some cart enters WINDOWED
            # (game.json room entry "windowed": the verb panel on top of the
            # bottom rows, as SCUMM's setScreen(0,144) shows a 200-tall room)
            # also gets <stem>.view.win.zx2: its top 18 rows in the windowed
            # single-view format, which build_crt.py loads for that entry.
            # The fullscreen two-stream view read by the windowed loader came
            # out garbled with a pink background (MI2 room 87).
            win = output_path.parent / f"{output_path.stem}.view.win.zx2"
            if win.exists():
                win.unlink()
            _win_wanted = any(
                r.get('windowed') and r.get('scumm_id') == metadata.room_id
                for c in (GamePaths().manifest().get('carts') or [])
                for r in c.get('rooms', []))
            if _win_wanted and is_fullscreen and metadata.width <= 160 and view_files:
                _, _, wv = process_views([view_files[0]], metadata.width, args.verbose,
                                         fullscreen=False, bgcolor=metadata.bgcolor)
                win.write_bytes(wv[0])
                print(f"Windowed variant: {win.name} {len(wv[0])} B")

            # Pseudo-room views (tools/graphics/fl_alias_views.py): view.alias<N>.png
            # and zplane.alias<N>.png -> <stem>.view.alias<N>.zx2 and
            # <stem>.mask.alias<N>.bin, which build_crt.py packs as the
            # pseudo-room's own view and mask over the host's bundle.
            for old in list(output_path.parent.glob(output_path.stem + '.view.alias*.zx2')) + \
                    list(output_path.parent.glob(output_path.stem + '.mask.alias*.bin')):
                old.unlink()
            for vpng in sorted(room_dir.glob('view.alias*.png')):
                alias = vpng.name[len('view.alias'):-len('.png')]
                if metadata.width > 160 or is_fullscreen:
                    raise ValueError(f"{vpng}: pseudo-room views need a "
                                     f"single-screen host")
                _, _, views = process_views([vpng], metadata.width, args.verbose,
                                            fullscreen=False, bgcolor=metadata.bgcolor)
                vp = output_path.parent / f"{output_path.stem}.view.alias{alias}.zx2"
                vp.write_bytes(views[0])
                zpng = room_dir / f"zplane.alias{alias}.png"
                m = process_masks([zpng], args.verbose)[0] if zpng.exists() else None
                if m and m != bytes([0, 0]):
                    (output_path.parent / f"{output_path.stem}.mask.alias{alias}.bin").write_bytes(m)
                print(f"Pseudo-room {alias}: view {len(views[0])} B, "
                      f"mask {len(m) if m and m != bytes([0, 0]) else 0} B")

        return 0

    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
