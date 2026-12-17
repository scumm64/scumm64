#!/usr/bin/env python3
"""
SCUMM v4 walkbox decoder.

Decodes BX.dmp files extracted by ScummPacker and visualizes walkboxes
overlaid on the corresponding room bitmap.

BX.dmp format:
- Bytes 0-3: size (4 bytes, LE)
- Bytes 4-5: "BX" magic
- Byte 6: num_boxes (1 byte)
- Then num_boxes * 20 bytes of box data
- Rest: box matrix (routing info, not used for visualization)

Box structure (20 bytes each):
- ulx, uly: upper-left corner (2 bytes each, LE signed int16)
- urx, ury: upper-right corner
- lrx, lry: lower-right corner
- llx, lly: lower-left corner
- mask: 1 byte
- flags: 1 byte
- scale: 2 bytes (LE uint16)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
from pathlib import Path
from dataclasses import dataclass
from typing import List, Tuple, Optional


@dataclass
class WalkBox:
    """A quadrilateral walkbox."""
    index: int
    ul: Tuple[int, int]  # upper-left
    ur: Tuple[int, int]  # upper-right
    lr: Tuple[int, int]  # lower-right
    ll: Tuple[int, int]  # lower-left
    mask: int
    flags: int
    scale: int

    def vertices(self) -> List[Tuple[int, int]]:
        """Return vertices in order for polygon drawing."""
        return [self.ul, self.ur, self.lr, self.ll]

    def __str__(self):
        return (f"Box {self.index}: UL{self.ul} UR{self.ur} LR{self.lr} LL{self.ll} "
                f"mask={self.mask:02x} flags={self.flags:02x} scale={self.scale}")


def decode_walkboxes(data: bytes) -> List[WalkBox]:
    """Decode walkbox data from BX.dmp file."""
    if len(data) < 7:
        raise ValueError(f"BX data too short: {len(data)} bytes")

    # Check magic
    magic = data[4:6]
    if magic != b'BX':
        raise ValueError(f"Invalid BX magic: {magic}")

    num_boxes = data[6]
    boxes = []

    offset = 7  # Start of box data
    for i in range(num_boxes):
        if offset + 20 > len(data):
            print(f"Warning: truncated box data at box {i}", file=sys.stderr)
            break

        # Read 8 coordinates (signed 16-bit LE)
        coords = struct.unpack('<8h', data[offset:offset+16])
        ulx, uly, urx, ury, lrx, lry, llx, lly = coords

        # Read mask, flags, scale
        mask = data[offset + 16]
        flags = data[offset + 17]
        scale = struct.unpack('<H', data[offset+18:offset+20])[0]

        box = WalkBox(
            index=i,
            ul=(ulx, uly),
            ur=(urx, ury),
            lr=(lrx, lry),
            ll=(llx, lly),
            mask=mask,
            flags=flags,
            scale=scale
        )
        boxes.append(box)
        offset += 20

    return boxes


def load_ppm(path: Path) -> Tuple[int, int, List[List[Tuple[int, int, int]]]]:
    """Load a PPM P6 image. Returns (width, height, pixels)."""
    with open(path, 'rb') as f:
        # Read header
        magic = f.readline().strip()
        if magic != b'P6':
            raise ValueError(f"Not a P6 PPM file: {magic}")

        # Skip comments
        line = f.readline()
        while line.startswith(b'#'):
            line = f.readline()

        # Read dimensions
        width, height = map(int, line.split())

        # Read max value
        maxval = int(f.readline().strip())
        if maxval != 255:
            raise ValueError(f"Unsupported max value: {maxval}")

        # Read pixel data
        pixel_data = f.read()

    # Convert to 2D array
    pixels = []
    idx = 0
    for y in range(height):
        row = []
        for x in range(width):
            r, g, b = pixel_data[idx], pixel_data[idx+1], pixel_data[idx+2]
            row.append((r, g, b))
            idx += 3
        pixels.append(row)

    return width, height, pixels


def save_ppm(path: Path, width: int, height: int, pixels: List[List[Tuple[int, int, int]]]):
    """Save a PPM P6 image."""
    with open(path, 'wb') as f:
        f.write(f'P6\n{width} {height}\n255\n'.encode())
        for row in pixels:
            for r, g, b in row:
                f.write(bytes([r, g, b]))


def draw_line(pixels: List[List[Tuple[int, int, int]]],
              x0: int, y0: int, x1: int, y1: int,
              color: Tuple[int, int, int], width: int, height: int):
    """Draw a line using Bresenham's algorithm."""
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy

    while True:
        if 0 <= x0 < width and 0 <= y0 < height:
            pixels[y0][x0] = color

        if x0 == x1 and y0 == y1:
            break

        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x0 += sx
        if e2 < dx:
            err += dx
            y0 += sy


def point_in_polygon(x: int, y: int, vertices: List[Tuple[int, int]]) -> bool:
    """Check if point is inside polygon using ray casting."""
    n = len(vertices)
    inside = False

    j = n - 1
    for i in range(n):
        xi, yi = vertices[i]
        xj, yj = vertices[j]

        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i

    return inside


def blend_color(bg: Tuple[int, int, int], fg: Tuple[int, int, int],
                alpha: float) -> Tuple[int, int, int]:
    """Blend foreground color over background with alpha."""
    r = int(bg[0] * (1 - alpha) + fg[0] * alpha)
    g = int(bg[1] * (1 - alpha) + fg[1] * alpha)
    b = int(bg[2] * (1 - alpha) + fg[2] * alpha)
    return (min(255, r), min(255, g), min(255, b))


# Color palette for walkboxes (distinct colors)
BOX_COLORS = [
    (255, 0, 0),      # Red
    (0, 255, 0),      # Green
    (0, 0, 255),      # Blue
    (255, 255, 0),    # Yellow
    (255, 0, 255),    # Magenta
    (0, 255, 255),    # Cyan
    (255, 128, 0),    # Orange
    (128, 0, 255),    # Purple
    (0, 255, 128),    # Spring green
    (255, 0, 128),    # Rose
    (128, 255, 0),    # Lime
    (0, 128, 255),    # Sky blue
]


def visualize_walkboxes(pixels: List[List[Tuple[int, int, int]]],
                        width: int, height: int,
                        boxes: List[WalkBox],
                        fill_alpha: float = 0.3) -> List[List[Tuple[int, int, int]]]:
    """Draw walkboxes on the image."""
    # Create copy
    result = [row[:] for row in pixels]

    # Fill boxes with semi-transparent color
    for box in boxes:
        verts = box.vertices()
        color = BOX_COLORS[box.index % len(BOX_COLORS)]

        # Find bounding box
        min_x = max(0, min(v[0] for v in verts))
        max_x = min(width - 1, max(v[0] for v in verts))
        min_y = max(0, min(v[1] for v in verts))
        max_y = min(height - 1, max(v[1] for v in verts))

        # Fill polygon
        for y in range(min_y, max_y + 1):
            for x in range(min_x, max_x + 1):
                if point_in_polygon(x, y, verts):
                    result[y][x] = blend_color(result[y][x], color, fill_alpha)

    # Draw box outlines
    for box in boxes:
        verts = box.vertices()
        color = BOX_COLORS[box.index % len(BOX_COLORS)]

        # Draw edges
        for i in range(4):
            x0, y0 = verts[i]
            x1, y1 = verts[(i + 1) % 4]
            draw_line(result, x0, y0, x1, y1, color, width, height)

    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Decode SCUMM v4 walkboxes')
    parser.add_argument('bx_file', help='BX.dmp file to decode')
    parser.add_argument('-b', '--bitmap', help='BM.ppm bitmap to overlay on')
    parser.add_argument('-o', '--output', help='Output PPM file')
    parser.add_argument('-l', '--list', action='store_true', help='List boxes only')
    parser.add_argument('-a', '--alpha', type=float, default=0.3,
                        help='Fill alpha (0-1, default 0.3)')
    args = parser.parse_args()

    # Read BX data
    bx_path = Path(args.bx_file)
    with open(bx_path, 'rb') as f:
        bx_data = f.read()

    # Decode walkboxes
    boxes = decode_walkboxes(bx_data)
    print(f"Decoded {len(boxes)} walkboxes from {bx_path.name}")

    if args.list:
        for box in boxes:
            print(f"  {box}")
        return

    # Find bitmap if not specified
    bitmap_path = None
    if args.bitmap:
        bitmap_path = Path(args.bitmap)
    else:
        # Try to find BM.ppm in same directory
        bm_ppm = bx_path.parent / 'BM.ppm'
        if bm_ppm.exists():
            bitmap_path = bm_ppm
        else:
            print("No bitmap specified and BM.ppm not found in same directory")
            print("Use -l to list boxes or -b to specify bitmap")
            return

    # Load bitmap
    width, height, pixels = load_ppm(bitmap_path)
    print(f"Loaded bitmap: {width}x{height}")

    # Visualize
    result = visualize_walkboxes(pixels, width, height, boxes, args.alpha)

    # Determine output path
    if args.output:
        out_path = Path(args.output)
    else:
        out_path = bx_path.parent / 'walkbox.ppm'

    # Save result
    save_ppm(out_path, width, height, result)
    print(f"Saved visualization to {out_path}")


if __name__ == '__main__':
    main()
