#!/usr/bin/env python3
"""
SCUMM64 Room Conversion Pipeline

Converts a SCUMM room from ScummPacker output to MI64 format.

Pipeline:
1. Parse ScummPacker output (BM.ppm, BX.dmp, objects/, zplane.png, HD.xml)
2. Create intermediate format (room.json, walkboxes.json, objects.json, view.png, zplane.png)
3. Run build_room.py to create final .room and .wide files

Usage:
    python3 convert_room.py 33                    # Convert room 33
    python3 convert_room.py 33 --name "Archway"   # With custom name
    python3 convert_room.py 33 --x-scale 0.5      # Custom X scale (default: 0.5)
    python3 convert_room.py 33 --skip-build       # Only create intermediate files
    python3 convert_room.py 33 --force            # Overwrite existing files

Requirements:
    - retropixels (npm install -g retropixels)
    - ImageMagick (convert command)
    - PIL/Pillow
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import itertools
import json
import os
import shutil
import struct
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

# Tool paths
# ImageMagick stamps PNGs with the write time (a tIME chunk and date:create /
# date:modify text), so every regeneration changed every view.png's bytes
# with identical pixels.  Leave them out: outputs depend on inputs only
# (docs/archive/plan_vanilla_and_recipes.md M0).
PNG_NO_STAMP = ['-define', 'png:exclude-chunks=date,time']

SCRIPT_DIR = TOOLS
PROJECT_ROOT = SCRIPT_DIR.parent
BUILD_ROOM = SCRIPT_DIR / "build/build_room.py"

# ScummPacker output locations (search order): every DISK*/LE under the
# active game's unpacked/ dir (game selection via $SCUMM64_GAME / game_paths).
from game_paths import GamePaths
_GP = GamePaths()
SCUMM_SEARCH_PATHS = sorted(_GP.unpacked.glob("DISK*/LE"))

# Output paths
ROOMS_DIR = _GP.rooms


def find_scumm_room(room_id: int) -> Path:
    """Find the ScummPacker output directory for a room."""
    room_dir_name = f"LF_{room_id:03d}"

    for search_path in SCUMM_SEARCH_PATHS:
        room_path = search_path / room_dir_name
        if room_path.exists():
            return room_path

    raise FileNotFoundError(f"Room {room_id} not found in ScummPacker output. "
                           f"Searched: {[str(p) for p in SCUMM_SEARCH_PATHS]}")


def parse_room_header(room_path: Path) -> dict:
    """Parse HD.xml to get room dimensions."""
    hd_path = room_path / "RO" / "HD.xml"
    if not hd_path.exists():
        raise FileNotFoundError(f"HD.xml not found at {hd_path}")

    tree = ET.parse(hd_path)
    root = tree.getroot()

    return {
        'width': int(root.find('width').text),
        'height': int(root.find('height').text),
        'num_objects': int(root.find('num_objects').text),
    }


def parse_box_matrix(data: bytes, num_boxes: int) -> list:
    """Parse the BOXM connectivity matrix appended after the 20-byte BOXD
    records in BX.dmp. Standard SCUMM v4/v5 run-length form: one row per
    box, each row a list of [start, end, itinerary] byte triples terminated
    by 0xFF (no offset table). getNextBox(from, to) = the itinerary of the
    triple in row `from` whose [start, end] covers `to`.
    Returns matrix rows: rows[i] = [(start, end, itinerary), ...].
    Reference: ScummVM engines/scumm/boxes.cpp getNextBox().

    A matrix may stop before its last boxes' rows (Zak FM-Towns room 2:
    6 boxes, 5 rows; Indy3 room 46: 2 boxes, 1 row).  getNextBox walks the
    rows in order and no other row routes to those boxes, so they simply
    have no exits: they get empty rows.  Treating the short matrix as
    unparseable fell back to geometric adjacency, which drops boxes that
    sit a few pixels off their neighbour (room 2's couch box 0<->2)."""
    p = 7 + num_boxes * 20
    rows = []
    for i in range(num_boxes):
        if p >= len(data):
            rows.append([])  # matrix ended early: no row for this box
            continue
        triples = []
        while p < len(data) and data[p] != 0xFF:
            if p + 3 > len(data):
                raise ValueError(f'BOXM truncated mid-triple in row {i}')
            triples.append((data[p], data[p + 1], data[p + 2]))
            p += 3
        if p >= len(data):
            raise ValueError(f'BOXM truncated (missing 0xFF after row {i})')
        p += 1  # skip 0xFF row terminator
        rows.append(triples)
    return rows


def matrix_adjacency(rows: list) -> list:
    """Ground-truth direct adjacency from the BOXM matrix:
    box j is a direct neighbour of i iff getNextBox(i, j) == j."""
    n = len(rows)

    def next_box(frm, to):
        for (s, e, itin) in rows[frm]:
            if s <= to <= e:
                return itin
        return None  # unreachable

    return [[j for j in range(n) if j != i and next_box(i, j) == j]
            for i in range(n)]


# The C64 game area is 144 rows tall because the verb/inventory UI owns the
# rest of the screen, so walkbox vertices and object walk points are clamped
# to y=143.  A room the manifest marks fullscreen has no UI: its bitmap is 25
# rows and the whole 200-row screen is walkable.  Clamping those to 143 cut
# the bottom 56 rows off the walkable area -- on the island map screens that
# is where the room-to-room exits live, so the ego could never walk down to
# them (rooms 2-6 lose 4-11 boxes each; room 5's box 0 collapses from the
# quad (0,165)-(34,197) to a bare line at y=143).
GAME_AREA_Y_MAX = 143
FULLSCREEN_Y_MAX = 199


def walkable_y_max(room_id: int, gp: GamePaths) -> int:
    """Deepest walkable y for a room: 199 when fullscreen, else 143."""
    try:
        manifest = gp.manifest()
    except (OSError, ValueError):
        return GAME_AREA_Y_MAX
    for cart in manifest.get("carts", []):
        for room in cart.get("rooms", []):
            if room.get("scumm_id") != room_id:
                continue
            if room.get("fullscreen_layout") or room.get("fullscreen_ui"):
                return FULLSCREEN_Y_MAX
    return GAME_AREA_Y_MAX


_WALKBOX_LAYOUTS = None


def _walkbox_layouts():
    global _WALKBOX_LAYOUTS
    if _WALKBOX_LAYOUTS is None:
        from game_paths import GamePaths
        path = Path(GamePaths().base) / "walkbox_layouts.json"
        _WALKBOX_LAYOUTS = (json.load(open(path)).get("rooms", {})
                            if path.exists() else {})
    return _WALKBOX_LAYOUTS


def prune_adjacency_by_layout(adj_lists, num_boxes, room_id):
    """Keep only adjacency pairs that are ever unlocked AT THE SAME TIME.

    Rooms whose scripts re-lock their boxes (MI1's hell maze, room 39) do not
    walk on the raw BOXM matrix.  They call `createBoxMatrix()` after every
    re-lock, and ScummVM rebuilds it through `areBoxesNeighbors()`, which
    returns false as soon as EITHER box carries `kBoxInvisible`.  So the graph
    the original engine paths over is the induced subgraph on the boxes that
    happen to be unlocked — never the full matrix.

    Room 39 re-rolls that subgraph constantly: LS_200 picks 1 of 10 layouts for
    the left half, LS_201 1 of 8 for the right, and the two are independent, so
    the reachable lock states are the 10x8 combinations (plus the boxes no lock
    loop ever covers, which are always available).  Taking the union of the
    induced edges over all of them drops room 39's maximum degree from 10 to
    exactly 8 — the engine's `BOX_NUM_ADJ` — and its edge count from 147 to 76.

    SCUMM64's BFS then masks by the live flags at runtime, so reachability matches
    what SCUMM computes from its rebuilt matrix.  The one divergence is the
    handful of frames between room load and the layout scripts running, when
    SCUMM still holds the raw BOXM matrix; nothing walks there.

    Rooms with no entry in walkbox_layouts.json are returned untouched.
    """
    spec = _walkbox_layouts().get(str(int(room_id)))
    if not spec:
        return adj_lists

    locked = set(spec.get("locked") or [])
    always = [b for b in range(num_boxes) if b not in locked]
    # one layout choice per dispatcher script; the scripts are independent
    choices = [list(per.values()) for per in spec.get("layouts", {}).values()]
    if not choices:
        return adj_lists

    live = set()
    for combo in itertools.product(*choices):
        unlocked = set(always)
        for layout in combo:
            unlocked.update(layout)
        for i in unlocked:
            if i >= num_boxes:
                continue
            for j in adj_lists[i]:
                if j in unlocked:
                    live.add((i, j))

    pruned = [sorted(j for j in adj_lists[i] if (i, j) in live)
              for i in range(num_boxes)]
    before = sum(len(a) for a in adj_lists) // 2
    after = sum(len(a) for a in pruned) // 2
    print(f"  Walkbox co-occurrence prune (room {room_id}): "
          f"edges {before} -> {after}, max degree "
          f"{max((len(a) for a in adj_lists), default=0)} -> "
          f"{max((len(a) for a in pruned), default=0)}")
    return pruned


def rewind_boxes(boxes, room_id):
    """Reverse the corner order of the boxes game.json rewind_boxes lists.

    SCUMM's containment test (compareSlope) is one-sided, so a box wound the
    wrong way contains no point: an actor in it has no walkbox and walks
    straight to any click.  ScummVM hides that by remembering the actor's box.
    """
    from game_paths import GamePaths
    listed = GamePaths().manifest().get("rewind_boxes", {}).get(str(int(room_id)), [])
    for i in listed:
        if i >= len(boxes):
            raise ValueError(f"rewind_boxes: room {room_id} has no box {i}")
        b = boxes[i]
        c = [b[k] for k in ("ul", "ur", "lr", "ll")]
        area = sum(c[j][0] * c[(j + 1) % 4][1] - c[(j + 1) % 4][0] * c[j][1]
                   for j in range(4))
        if area >= 0:
            raise ValueError(f"rewind_boxes: room {room_id} box {i} is not "
                             f"wound backwards")
        b["ur"], b["ll"] = b["ll"], b["ur"]


def convert_walkboxes(bx_path: Path, x_scale: float, y_max: int = GAME_AREA_Y_MAX,
                      room_id: int = 0) -> list:
    """Convert BX.dmp to walkboxes.json format."""
    with open(bx_path, 'rb') as f:
        data = f.read()

    if len(data) < 7:
        raise ValueError(f"BX data too short: {len(data)} bytes")

    # Check magic
    magic = data[4:6]
    if magic != b'BX':
        raise ValueError(f"Invalid BX magic: {magic}")

    num_boxes = data[6]
    boxes = []
    offset = 7

    for i in range(num_boxes):
        if offset + 20 > len(data):
            print(f"Warning: truncated box data at box {i}", file=sys.stderr)
            break

        coords = struct.unpack('<8h', data[offset:offset+16])
        ulx, uly, urx, ury, lrx, lry, llx, lly = coords
        mask = data[offset + 16]
        flags = data[offset + 17]
        scale = struct.unpack('<H', data[offset+18:offset+20])[0]

        boxes.append({
            'index': i,
            'ul': (ulx, uly), 'ur': (urx, ury),
            'lr': (lrx, lry), 'll': (llx, lly),
            'mask': mask, 'flags': flags, 'scale': scale,
            'adjacent': []
        })
        offset += 20

    # Adjacency: ground truth comes from the BOXM connectivity matrix
    # (parse_box_matrix / matrix_adjacency above). Geometric AABB-overlap
    # remains only as a fallback for rooms whose matrix is empty or
    # unparseable (single-box rooms, closeups).
    def boxes_overlap(a, b, margin=2):
        a_min_x = min(a['ul'][0], a['ur'][0], a['lr'][0], a['ll'][0])
        a_max_x = max(a['ul'][0], a['ur'][0], a['lr'][0], a['ll'][0])
        a_min_y = min(a['ul'][1], a['ur'][1], a['lr'][1], a['ll'][1])
        a_max_y = max(a['ul'][1], a['ur'][1], a['lr'][1], a['ll'][1])

        b_min_x = min(b['ul'][0], b['ur'][0], b['lr'][0], b['ll'][0])
        b_max_x = max(b['ul'][0], b['ur'][0], b['lr'][0], b['ll'][0])
        b_min_y = min(b['ul'][1], b['ur'][1], b['lr'][1], b['ll'][1])
        b_max_y = max(b['ul'][1], b['ur'][1], b['lr'][1], b['ll'][1])

        if a_max_x + margin < b_min_x or b_max_x + margin < a_min_x:
            return False
        if a_max_y + margin < b_min_y or b_max_y + margin < a_min_y:
            return False
        return True

    matrix_rows = None
    try:
        rows = parse_box_matrix(data, num_boxes)
        if any(rows):  # empty matrix (all rows bare 0xFF) -> fall back
            matrix_rows = rows
    except ValueError as e:
        print(f"Warning: BOXM parse failed ({e}); "
              f"falling back to geometric adjacency", file=sys.stderr)

    if matrix_rows is not None:
        adj_lists = matrix_adjacency(matrix_rows)
        adj_lists = prune_adjacency_by_layout(adj_lists, num_boxes, room_id)
        for i, box in enumerate(boxes):
            adj = sorted(adj_lists[i])
            if len(adj) > 8:
                # Engine stores 8 adjacency slots (BOX_NUM_ADJ); max
                # matrix-truth degree game-wide is 8 (forest box 4) once the
                # co-occurrence prune above has run.
                raise ValueError(f"box {i} has {len(adj)} direct "
                                 f"neighbours; engine cap is 8")
            box['adjacent'] = adj
    else:
        for i, box in enumerate(boxes):
            adjacent = set()
            for j in range(num_boxes):
                if i != j and boxes_overlap(box, boxes[j]):
                    adjacent.add(j)
            box['adjacent'] = sorted(adjacent)[:8]

    rewind_boxes(boxes, room_id)

    # Convert to JSON format with scaling
    # X is scaled by x_scale (SCUMM 0-319 → C64 game 0-159)
    # Y is clamped to y_max: 143 for a normal room (the verb UI owns the rest
    # of the screen), 199 for a fullscreen one.  See walkable_y_max().
    walkboxes_json = []
    for box in boxes:
        ul = [int(box['ul'][0] * x_scale), min(box['ul'][1], y_max)]
        ur = [int(box['ur'][0] * x_scale), min(box['ur'][1], y_max)]
        lr = [int(box['lr'][0] * x_scale), min(box['lr'][1], y_max)]
        ll = [int(box['ll'][0] * x_scale), min(box['ll'][1], y_max)]
        # Preserve the SCUMM flags byte. bit 7 = INVISIBLE (locked for BFS).
        # Room 85's boxes 43/44/45 start 0x80 and LS_203 clears them after
        # the troll-fish riddle. Other bits (kBoxPlayerOnly, etc.) aren't
        # consulted by SCUMM64 yet but ship them through for forward compat.
        flags = int(box.get('flags', 0)) & 0xFF

        walkboxes_json.append({
            "vertices": {"ul": ul, "ur": ur, "lr": lr, "ll": ll},
            "adjacent": box['adjacent'],
            "flags": flags,
            # The z-plane an actor standing here is clipped by (ScummVM
            # getMaskFromBox; 0 = never).  build_room.py packs it into the
            # flags byte's low two bits.
            "mask": int(box.get('mask', 0)) & 0xFF
        })

    return walkboxes_json


def convert_objects(objects_dir: Path, x_scale: float,
                    y_max: int = GAME_AREA_Y_MAX) -> list:
    """Convert OBHD.xml files to objects.json format.

    NOTE: Object coordinates are output in SCUMM scale (0-319 for X).
    build_room.py does //2 to convert to C64 game coordinates.
    x_scale is NOT applied to objects to avoid double-scaling.

    walk_y values are clamped to y_max (143 normally, 199 fullscreen).

    parent / parent_state (SCUMM's object containment gate) are carried
    through when set.  ScummVM's findObject and drawRoomObject both walk the
    parent chain and only touch/draw an object `while ((_objs[b].state & 0xF)
    == a)` — that is how "the cereal only exists once the cupboard is open" is
    expressed, with no script involved.  The OBHD stores parent as a 1-based
    LOCAL index into the room's OC order list, which is meaningless outside
    this file, so resolve it to the parent's SCUMM object id here.
    parent_state follows ScummVM's v5 header rule: flags == 0x80 -> 1, else
    flags & 0xF.
    """
    objects_json = []

    # OC order list: local index (1-based) -> SCUMM object id.
    oc_order = []
    order_path = objects_dir / 'order.xml'
    if order_path.exists():
        order_root = ET.parse(order_path).getroot()
        for lst in order_root.findall('order-list'):
            if lst.get('block-type') == 'OC':
                oc_order = [int(e.text) for e in lst.findall('order-entry')]
                break

    for obj_dir in sorted(objects_dir.iterdir()):
        if not obj_dir.is_dir():
            continue

        obhd_path = obj_dir / 'OBHD.xml'
        if not obhd_path.exists():
            continue

        tree = ET.parse(obhd_path)
        root = tree.getroot()

        code = root.find('code')
        if code is None:
            continue

        obj_id = int(root.find('id').text)
        # The unpacker spells a control byte in a name as '\\NNN' (octal: XML
        # cannot carry it).  They are charset glyphs with no C64 counterpart
        # (MI2's 0x0F is the TM sign: 'Ash-2-Life\\017' showed '...017' in
        # the inventory); message text drops them, so names do too.
        obj_name = re.sub(r'\\[0-7]{3}', '', root.find('name').text or '')

        x_8 = int(code.find('x').text)
        y_8 = int(code.find('y').text)
        w_8 = int(code.find('width').text)
        h = int(code.find('height').text)
        walk_x = int(code.find('walk_x').text)
        walk_y = int(code.find('walk_y').text)

        # Convert to pixels - keep SCUMM scale (build_room.py halves X)
        x = x_8 * 8
        y = y_8 * 8
        width = w_8 * 8
        # Clamp walk_y to the walkable area (0-143, or 0-199 fullscreen)
        if walk_y > y_max:
            walk_y = y_max

        entry = {
            "id": obj_id,
            "name": obj_name,
            "x": x,
            "y": y,
            "width": width,
            "height": h,
            "walk_x": walk_x,
            "walk_y": walk_y
        }

        def _hexint(node):
            if node is None or not node.text:
                return 0
            t = node.text.strip()
            return int(t, 16) if t.lower().startswith('0x') else int(t)

        parent_idx = _hexint(code.find('parent'))
        if parent_idx:
            if not (1 <= parent_idx <= len(oc_order)):
                raise ValueError(
                    f"object {obj_id}: parent local index {parent_idx} is "
                    f"outside the room's OC order list ({len(oc_order)} entries)")
            flags = _hexint(code.find('parent_state'))
            entry["parent"] = oc_order[parent_idx - 1]
            entry["parent_state"] = 1 if flags == 0x80 else (flags & 0x0F)

        objects_json.append(entry)

    # Emit in the room's AUTHORED OC order, not the id-sorted directory order.
    #
    # SCUMM's hit test (ScummVM findObject, object.cpp) walks _objs[] and
    # returns the FIRST object whose hotspot contains the point, so the room
    # resource's object order IS the click priority — authors put the small
    # foreground things before the big background catch-all.  Room 40's OC
    # order is 582 (rope), 583, 297 (note), 575 (jungle), 584 (man), ...: the
    # rope and the note are checked before the jungle rectangle that covers
    # them both.  Sorting by id put jungle and the man ahead of the rope, so
    # the rope and the note were unclickable — "jungle" answered for both.
    #
    # Objects absent from the OC list (there should be none) keep their
    # previous relative position, after everything the list names.
    if oc_order:
        rank = {oid: i for i, oid in enumerate(oc_order)}
        objects_json.sort(key=lambda e: rank.get(e["id"], len(rank)))

    return objects_json


def fl_object_entries(room_id: int) -> list:
    """objects.json rows for the FL objects this room borrows
    (tools/unpack/extract_fl_objects.py): size from the library room's OBHD, position
    where the room's scripts draw it (drawObject setXY, 8-px cells).  They go
    after the room's own objects, the last in click order, as ScummVM appends
    them to _objs.  No name and no walk point: MI2's are pure images."""
    sys.path.insert(0, str(TOOLS))
    import extract_fl_objects
    rows = []
    for obj, lib, xc, yc in extract_fl_objects.for_host(room_id):
        lib_room = find_scumm_room(lib)
        dirs = sorted((lib_room / "RO" / "objects").glob(f"{obj:04d}_*")) if lib_room else []
        if not dirs:
            raise FileNotFoundError(f"FL object {obj}: not in library room {lib}")
        code = ET.parse(dirs[0] / "OBHD.xml").getroot().find('code')
        rows.append({"id": obj, "name": "", "x": xc * 8, "y": yc * 8,
                     "width": int(code.find('width').text) * 8,
                     "height": int(code.find('height').text),
                     "walk_x": 0, "walk_y": 0, "fl_from": lib})
    return rows


def convert_view_image(input_path: Path, output_path: Path, target_width: int, verbose: bool = False,
                       colorspace: str = None, palette: str = None,
                       extra: dict = None):
    """
    Convert EGA image to C64-compatible format using retropixels.

    For wide images, splits into 320px chunks, converts each, and stitches back.

    colorspace picks retropixels' colour-matching space (-c).  None keeps its
    default, xyz, which every room converted with until now — pass it only for
    rooms xyz gets wrong, so no other room's art shifts.

    Why this exists: xyz is perceptual, and EGA's light cyan (85,255,255) is so
    much brighter than the C64's cyan that xyz matches it to WHITE.  Rooms 017
    (crow's nest) and 087 (Sea Monkey at sea) are almost entirely sky, so both
    came out with a blank white backdrop instead of a light blue one — and the
    background register was innocent: they are single-screen rooms, whose
    per-room bgcolor the engine already honours (it was faithfully programming
    the white the asset asked for).  'yuv' and 'rgb' both match that sky to C64
    cyan.

    palette picks the C64 palette retropixels matches against (-p).  None
    keeps 'pepto', which every room converted with until now.  The choice only
    decides WHICH C64 colour each pixel gets (png2prg maps the output back to
    colour numbers, and the machine shows its own colours), but pepto's blue
    and light blue are so dull that EGA's saturated blues match a light
    blue / cyan / purple dither instead: the night sky and sea of room 083
    (the dock close-up) came out a pastel mush.  'PALette' (retropixels' own
    default) keeps them blue.

    extra carries the rest of the room's bg_curation.json knobs (dither mode /
    radius, brightness / contrast / saturation, EGA colour pins — see
    tools/graphics/bg_curation.py).  None, or neutral values, leave the command line and
    the output exactly as they were before those knobs existed.
    """
    palette = palette or 'pepto'
    import bg_curation
    extra = extra or {}
    dither_args = bg_curation.retropixels_extra_args(dict(extra, colorspace=None))
    with tempfile.TemporaryDirectory() as tmpdir:
        tmpdir = Path(tmpdir)

        # Convert PPM to PNG if needed
        if input_path.suffix.lower() == '.ppm':
            png_input = tmpdir / "input.png"
            subprocess.run(['convert', str(input_path), str(png_input)], check=True)
        else:
            png_input = input_path

        # bg_curation adjustments + pins, on the source art before matching
        if bg_curation.needs_preprocess(extra):
            pre = tmpdir / "preprocessed.png"
            bg_curation.preprocess(png_input, pre, dict(extra, palette=palette))
            png_input = pre

        # Get image dimensions
        result = subprocess.run(['identify', '-format', '%wx%h', str(png_input)],
                               capture_output=True, text=True, check=True)
        width, height = map(int, result.stdout.strip().split('x'))

        if verbose:
            print(f"  Input image: {width}x{height}")

        # Pad to 200 height for retropixels
        if height < 200:
            padded = tmpdir / "padded.png"
            subprocess.run([
                'convert', str(png_input),
                '-gravity', 'north',
                '-background', 'black',
                '-extent', f'{width}x200',
                str(padded)
            ], check=True)
            png_input = padded

        # Split into 320px chunks if wider than 320
        if width > 320:
            num_chunks = (width + 319) // 320
            chunk_paths = []
            c64_chunks = []

            for i in range(num_chunks):
                x_start = i * 320
                x_end = min(x_start + 320, width)
                chunk_width = x_end - x_start

                chunk_path = tmpdir / f"chunk_{i}.png"

                # Crop chunk
                subprocess.run([
                    'convert', str(png_input),
                    '-crop', f'{chunk_width}x200+{x_start}+0',
                    '+repage',
                    str(chunk_path)
                ], check=True)

                # Pad to 320 if needed
                if chunk_width < 320:
                    padded_chunk = tmpdir / f"chunk_{i}_padded.png"
                    subprocess.run([
                        'convert', str(chunk_path),
                        '-gravity', 'west',
                        '-background', 'black',
                        '-extent', '320x200',
                        str(padded_chunk)
                    ], check=True)
                    chunk_path = padded_chunk

                chunk_paths.append(chunk_path)

                # Convert with retropixels
                c64_chunk = tmpdir / f"chunk_{i}_c64.png"
                rp_cmd = [
                    'retropixels',
                    '-o', str(c64_chunk),
                    '-m', 'bitmap',
                    '-f', 'png',
                    '-p', palette,
                    '--scale', 'none',
                    '--overwrite',
                ]
                if colorspace:
                    rp_cmd[1:1] = ['-c', colorspace]
                rp_cmd[1:1] = dither_args
                subprocess.run(rp_cmd + [str(chunk_path)], check=True)
                c64_chunks.append(c64_chunk)

                if verbose:
                    print(f"    Converted chunk {i}")

            # Stitch chunks together and crop to original dimensions
            subprocess.run([
                'convert'] + [str(c) for c in c64_chunks] + [
                '+append',
                '-crop', f'{width}x{height}+0+0',
                '+repage',
                *PNG_NO_STAMP,
                str(output_path)
            ], check=True)
        else:
            # Single chunk conversion
            c64_output = tmpdir / "c64.png"
            rp_cmd = [
                'retropixels',
                '-o', str(c64_output),
                '-m', 'bitmap',
                '-f', 'png',
                '-p', palette,
                '--scale', 'none',
                '--overwrite',
            ]
            if colorspace:
                rp_cmd[1:1] = ['-c', colorspace]
            rp_cmd[1:1] = dither_args
            subprocess.run(rp_cmd + [str(png_input)], check=True)

            # Crop to original height
            subprocess.run([
                'convert', str(c64_output),
                '-crop', f'320x{height}+0+0',
                '+repage',
                *PNG_NO_STAMP,
                str(output_path)
            ], check=True)

        if verbose:
            result = subprocess.run(['identify', '-format', '%wx%h', str(output_path)],
                                   capture_output=True, text=True, check=True)
            print(f"  Output image: {result.stdout.strip()}")


def get_room_name(room_id: int) -> str:
    """Get room name from roomnames.xml if available."""
    roomnames_path = _GP.roomnames_xml
    if roomnames_path.exists():
        tree = ET.parse(roomnames_path)
        root = tree.getroot()
        for room in root.findall('.//room'):
            if room.find('id') is not None and int(room.find('id').text) == room_id:
                name_elem = room.find('name')
                if name_elem is not None and name_elem.text:
                    return name_elem.text
    return f"Room {room_id}"


def v3_object_zplane(oi: bytes, strips: int, height: int):
    """Rows of per-strip mask bytes (bit 7 leftmost) of a v3 16-colour
    object image's z-plane 1, or None when it has none.  OI.dmp layout (small
    header): size u32, 'OI', obj id u16, then the SMAP (u16 length first) and
    straight after it the z-plane: u16 length, then one u16 offset per strip
    (relative to the z-plane start, 0 = strip clear), each strip RLE coded
    like the room's (ScummVM Gdi::decodeMask, GF_SMALL_HEADER: +2)."""
    smap = 8
    z = smap + struct.unpack_from('<H', oi, smap)[0]
    if z + 2 + 2 * strips > len(oi):
        return None
    zlen = struct.unpack_from('<H', oi, z)[0]
    if z + zlen != len(oi):
        raise SystemExit(f"v3_object_zplane: z-plane length {zlen} at {z} does "
                         f"not end the {len(oi)}-byte OI (not a v3 16-colour image?)")
    rows = [[0] * strips for _ in range(height)]
    for s in range(strips):
        off = struct.unpack_from('<H', oi, z + 2 + 2 * s)[0]
        if not off:
            continue
        p, col = z + off, []
        while len(col) < height:
            c = oi[p]; p += 1
            if c & 0x80:
                col += [oi[p]] * (c & 0x7F); p += 1
            else:
                col += list(oi[p:p + c]); p += c
        for y in range(height):
            rows[y][s] = col[y]
    return rows


def bake_object_zplanes(scumm_room: Path, zplane_path: Path, obj_ids) -> None:
    """OR-free composite, as SCUMM's decodeMask does for an opaque object:
    inside each object's strips its z-plane REPLACES the room's.  Black = masked
    (the zplane.png convention build_room.py reads)."""
    from PIL import Image
    W, H = Image.open(scumm_room / "RO" / "BM.ppm").size
    if zplane_path.exists():
        im = Image.open(zplane_path).convert("L")
    else:
        im = Image.new("L", (W, H), 255)
    px = im.load()
    for oid in obj_ids:
        dirs = sorted((scumm_room / "RO" / "objects").glob(f"{int(oid):04d}_*"))
        if not dirs:
            raise SystemExit(f"zplane_objects: object {oid} not in {scumm_room}")
        hd = (dirs[0] / "OBHD.xml").read_text()
        g = lambda tag: int(re.search(rf"<{tag}>(-?\d+)</{tag}>", hd).group(1))
        ox, oy, strips, h = g("x") * 8, g("y") * 8, g("width"), g("height")
        rows = v3_object_zplane((dirs[0] / "OI.dmp").read_bytes(), strips, h)
        if rows is None:
            raise SystemExit(f"zplane_objects: object {oid} has no z-plane")
        n = 0
        for y in range(h):
            for s in range(strips):
                b = rows[y][s]
                for bit in range(8):
                    x, yy = ox + s * 8 + bit, oy + y
                    if 0 <= x < im.size[0] and 0 <= yy < im.size[1]:
                        on = (b >> (7 - bit)) & 1
                        px[x, yy] = 0 if on else 255
                        n += on
        print(f"  zplane_objects: object {oid} z-plane baked at ({ox},{oy}) "
              f"{strips * 8}x{h}, {n} masked px")
    im.convert("1").save(zplane_path)


def main():
    parser = argparse.ArgumentParser(
        description='Convert SCUMM room to MI64 format',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__
    )
    parser.add_argument('room_id', type=int, help='Room ID to convert')
    parser.add_argument('--name', help='Room name (default: from roomnames.xml); also names the dir')
    parser.add_argument('--display-name', default=None,
                        help="room.json \"name\" only (default: --name); cosmetic, the dir keeps --name")
    parser.add_argument('--x-scale', type=float, default=0.5,
                       help='X coordinate scale factor (default: 0.5)')
    parser.add_argument('--skip-build', action='store_true',
                       help='Only create intermediate files, skip build_room.py')
    parser.add_argument('--force', action='store_true',
                       help='Overwrite existing files')
    parser.add_argument('--obj-defs', type=str, default=None,
                       help='Path to object_defs.json for SCUMM->SCUMM64 ID remapping')
    parser.add_argument('--bgcolor', default=None,
                        help="Room background ($D021) written into room.json: "
                             "'auto' keeps png2prg's pick, or a C64 colour "
                             "number. Omit to leave the key out, which "
                             "build_room.py reads as 0 (black) — what every "
                             "room did before this existed.")
    parser.add_argument('--colorspace', choices=['xyz', 'yuv', 'rgb', 'rainbow',
                                                 'ycbcr', 'lab', 'oklab'],
                        default=None,
                        help="retropixels colour-matching space (-c). Omit for "
                             "its default (xyz), which is what every room used "
                             "before this flag existed. 'yuv' keeps EGA light "
                             "cyan as C64 cyan instead of collapsing it to "
                             "white — see convert_view_image().")
    parser.add_argument('--palette', choices=['pepto', 'PALette', 'colodore', 'deekay'],
                        default=None,
                        help="C64 palette retropixels matches against (-p). "
                             "Omit for pepto, which is what every room used "
                             "before this flag existed — see "
                             "convert_view_image().")
    parser.add_argument('--no-zplane', action='store_true',
                       help='Do not emit zplane.png / a z-mask for this room. Use for '
                            'rooms that are intentionally maskless even though the original '
                            'game has a z-plane (the committed build drops it; emitting it '
                            'rebuilds an unwanted mask that consumes cart bank space).')
    parser.add_argument('-v', '--verbose', action='store_true',
                       help='Verbose output')
    args = parser.parse_args()

    room_id = args.room_id
    x_scale = args.x_scale

    # The room's background-conversion knobs live in data/<game>/bg_curation.json
    # (tools/graphics/bg_curation.py; edited by the curate.py "Backgrounds" tab).  A
    # knob the room's JSON entry sets wins over the command line, so a recipe
    # that still passes an old per-room flag cannot undo a curated choice.
    import bg_curation
    quant = bg_curation.room_settings(room_id)
    curated = bg_curation.room_entry(room_id)
    for knob, flag in (("colorspace", args.colorspace), ("palette", args.palette),
                       ("bgcolor", args.bgcolor)):
        if flag is None:
            continue
        if knob == "bgcolor":
            flag = flag if flag == "auto" else int(flag)
        if knob in curated:
            if curated[knob] != flag:
                print(f"  NOTE --{knob} {flag} ignored: bg_curation.json says "
                      f"{curated[knob]!r}")
        else:
            quant[knob] = flag

    print(f"Converting room {room_id}...")

    y_max = walkable_y_max(room_id, _GP)
    if y_max != GAME_AREA_Y_MAX:
        print(f"  Fullscreen room: walkable y extends to {y_max}")

    # Find ScummPacker output
    try:
        scumm_room = find_scumm_room(room_id)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    print(f"  Found: {scumm_room}")

    # Parse room header
    header = parse_room_header(scumm_room)
    original_width = header['width']
    original_height = header['height']
    scaled_width = int(original_width * x_scale)

    print(f"  Original size: {original_width}x{original_height}")
    print(f"  Scaled size: {scaled_width}x{original_height}")

    # Get room name
    room_name = args.name or get_room_name(room_id)
    print(f"  Name: {room_name}")

    # Create the per-room source directory. build_room.py's default output is
    # <room_dir>/<room_dir_name>.bundle, which is exactly where build_crt.py
    # looks — so no separate output directory is needed.
    room_dir_name = f"room_{room_id:03d}_{room_name.lower().replace(' ', '_').replace('-', '_')}"
    intermediate_dir = ROOMS_DIR / room_dir_name

    if intermediate_dir.exists() and not args.force:
        print(f"Error: {intermediate_dir} already exists. Use --force to overwrite.", file=sys.stderr)
        sys.exit(1)

    intermediate_dir.mkdir(parents=True, exist_ok=True)

    # Create room.json
    room_json = {
        "room_id": room_id,
        "name": args.display_name or room_name,
        "width": scaled_width,
        "height": original_height
    }
    # "auto" opts this room out of build_room.py's blanket $D021 = black and
    # keeps png2prg's own background pick.  Needed by art whose backdrop is
    # encoded as bitpair 00 — rooms 017/087 are almost all sky, so the blanket
    # black made their sky black whatever colour the art asked for.
    # A colour number is stored as an int: gen_object_patches.room_quant_settings
    # only pins the baked images' background for an int, so a string "0" left
    # the objects encoded against png2prg's own pick while the view used black.
    if quant["bgcolor"] is not None:
        room_json["bgcolor"] = quant["bgcolor"]
    # Note: metaroom aliases (e.g. forest pseudo-rooms 201..220 -> room 58) are
    # NOT written here. They are derived from the original game's pseudoRoom
    # opcodes by tools/unpack/extract_pseudorooms.py into data/pseudorooms.json, which
    # build_crt.py and the script converter consume directly. See that tool.
    room_json_path = intermediate_dir / "room.json"
    with open(room_json_path, 'w') as f:
        json.dump(room_json, f, indent=2)
    print(f"  Created: room.json")

    # Convert walkboxes
    bx_path = scumm_room / "RO" / "BX.dmp"
    if bx_path.exists():
        walkboxes = convert_walkboxes(bx_path, x_scale, y_max, room_id=room_id)
        walkboxes_path = intermediate_dir / "walkboxes.json"
        with open(walkboxes_path, 'w') as f:
            json.dump(walkboxes, f, indent=2)
        print(f"  Created: walkboxes.json ({len(walkboxes)} boxes)")
    else:
        print(f"  Warning: BX.dmp not found, skipping walkboxes")

    # Build SCUMM->SCUMM64 ID remap from --obj-defs
    id_map = {}
    if args.obj_defs:
        with open(args.obj_defs) as f:
            obj_defs = json.load(f)
        for entry in obj_defs:
            scumm_id = entry.get('scumm_id')
            if scumm_id is not None:
                id_map[scumm_id] = entry['id']
        if id_map:
            print(f"  ID remap: {id_map}")

    # Convert objects
    objects_dir = scumm_room / "RO" / "objects"
    if objects_dir.exists():
        objects = convert_objects(objects_dir, x_scale, y_max)
        objects += fl_object_entries(room_id)
        # Apply ID remapping
        for obj in objects:
            old_id = obj['id']
            if old_id in id_map:
                obj['id'] = id_map[old_id]
                print(f"  Remap obj {old_id} -> {obj['id']} ({obj['name']})")
        objects_path = intermediate_dir / "objects.json"
        with open(objects_path, 'w') as f:
            json.dump(objects, f, indent=2)
        print(f"  Created: objects.json ({len(objects)} objects)")
    else:
        print(f"  Warning: objects/ not found, skipping objects")

    # Copy/convert z-plane
    zplane_png = scumm_room / "RO" / "zplane.png"
    zplane_pbm = scumm_room / "RO" / "zplane.pbm"
    bm_dmp_zp = scumm_room / "RO" / "BM.dmp"
    if args.no_zplane:
        # Intentionally maskless room: the original game's z-plane is real (not
        # empty) but the committed build deliberately ships without it. Emitting
        # it here would rebuild a mask that the build then packs into a cart
        # bank, which can exhaust the 16KB-bundle bank pool. Skip entirely.
        stale = intermediate_dir / "zplane.png"
        if stale.exists():
            stale.unlink()
        print(f"  Skipped z-plane (--no-zplane: room is intentionally maskless)")
    elif zplane_png.exists():
        shutil.copy(zplane_png, intermediate_dir / "zplane.png")
        print(f"  Copied: zplane.png")
    elif zplane_pbm.exists():
        subprocess.run([
            'convert', str(zplane_pbm), *PNG_NO_STAMP, str(intermediate_dir / "zplane.png")
        ], check=True)
        print(f"  Converted: zplane.pbm -> zplane.png")
    elif bm_dmp_zp.exists():
        # Extract z-plane from BM.dmp using decode_zplane.py
        decode_tool = SCRIPT_DIR / "graphics/decode_zplane.py"
        result = subprocess.run(
            ['python3', str(decode_tool), str(bm_dmp_zp)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        # decode_zplane saves zplane.png next to BM.dmp
        extracted = scumm_room / "RO" / "zplane.png"
        if extracted.exists():
            shutil.copy(extracted, intermediate_dir / "zplane.png")
            print(f"  Extracted and copied: zplane.png (from BM.dmp)")
        else:
            print(f"  Warning: No z-plane found in BM.dmp")
    else:
        print(f"  Warning: No z-plane found")

    # bg_curation "zplane_objects": bake objects' own z-planes into the room's
    # (SCUMM writes them into the mask when it draws the object; SCUMM64 does not).
    zplane_objects = curated.get("zplane_objects") or []
    if zplane_objects and not args.no_zplane:
        bake_object_zplanes(scumm_room, intermediate_dir / "zplane.png",
                            zplane_objects)

    # Convert background image
    bm_ppm = scumm_room / "RO" / "BM.ppm"
    bm_dmp = scumm_room / "RO" / "BM.dmp"
    view_path = intermediate_dir / "view.png"

    if bm_ppm.exists():
        print(f"  Converting view image...")
        # game.json room_color_bake: the entry script's RoomColor palette (and
        # the objects its branch draws) baked into the art — room_color_bake.py
        from room_color_bake import baked_bm_ppm
        with tempfile.TemporaryDirectory() as bake_tmp:
            src = baked_bm_ppm(args.room_id, bm_ppm, bake_tmp)
            if src != bm_ppm:
                print(f"  RoomColor bake: {src.name}")
            convert_view_image(src, view_path, original_width, args.verbose,
                               colorspace=None if quant["colorspace"] == "xyz"
                               else quant["colorspace"],
                               palette=quant["palette"], extra=quant)
        print(f"  Created: view.png")
    elif bm_dmp.exists():
        print(f"  Warning: BM.dmp found but conversion not implemented. Need BM.ppm.")
    else:
        print(f"  Warning: No background image found")

    # Run build_room.py; default output is
    # <intermediate_dir>/<room_dir_name>.bundle — the path build_crt.py reads.
    if not args.skip_build:
        print(f"\nBuilding room bundle...")
        cmd = [
            sys.executable, str(BUILD_ROOM),
            str(intermediate_dir),
            '-v'
        ]
        result = subprocess.run(cmd)
        if result.returncode != 0:
            print(f"Error: build_room.py failed", file=sys.stderr)
            sys.exit(1)

    print(f"\nConversion complete!")
    print(f"  Room dir: {intermediate_dir}")


if __name__ == '__main__':
    main()
