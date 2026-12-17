#!/usr/bin/env python3
"""
SCUMM v4 object image decoder.

Decodes OI.dmp files extracted by ScummPacker.

OI.dmp format:
- Bytes 0-3: chunk size (LE)
- Bytes 4-5: "OI" magic
- Bytes 6+: image data with strip offsets

The image data uses the same EGA RLE format as room backgrounds (BM.dmp).
Strip offsets are relative to byte 6 (smap_ptr).

Object dimensions are read from OBHD.xml:
- width: in 8-pixel strip units
- height: in pixels
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Tuple, Optional

# EGA palette
EGA_PALETTE = [
    (0x00, 0x00, 0x00),  # 0 Black
    (0x00, 0x00, 0xAA),  # 1 Blue
    (0x00, 0xAA, 0x00),  # 2 Green
    (0x00, 0xAA, 0xAA),  # 3 Cyan
    (0xAA, 0x00, 0x00),  # 4 Red
    (0xAA, 0x00, 0xAA),  # 5 Magenta
    (0xAA, 0x55, 0x00),  # 6 Brown
    (0xAA, 0xAA, 0xAA),  # 7 Light Gray
    (0x55, 0x55, 0x55),  # 8 Dark Gray
    (0x55, 0x55, 0xFF),  # 9 Light Blue
    (0x55, 0xFF, 0x55),  # 10 Light Green
    (0x55, 0xFF, 0xFF),  # 11 Light Cyan
    (0xFF, 0x55, 0x55),  # 12 Light Red
    (0xFF, 0x55, 0xFF),  # 13 Light Magenta
    (0xFF, 0xFF, 0x55),  # 14 Yellow
    (0xFF, 0xFF, 0xFF),  # 15 White
]


def decode_strip_ega(data: bytes, start: int, end: int, height: int) -> List[List[int]]:
    """Decode a single 8-pixel-wide strip using EGA RLE algorithm."""
    strip = [[0] * 8 for _ in range(height)]
    pos = start
    x = 0
    y = 0

    while x < 8 and pos < end:
        color = data[pos]
        pos += 1

        if color & 0x80:
            run = color & 0x3F
            if color & 0x40:  # Dithering/alternating mode
                if pos >= end:
                    break
                color = data[pos]
                pos += 1
                if run == 0:
                    if pos >= end:
                        break
                    run = data[pos]
                    pos += 1
                for z in range(run):
                    c = (color & 0x0F) if (z & 1) else (color >> 4)
                    if y < height and x < 8:
                        strip[y][x] = c
                    y += 1
                    if y >= height:
                        y = 0
                        x += 1
            else:  # Bleed mode - copy from previous column
                if run == 0:
                    if pos >= end:
                        break
                    run = data[pos]
                    pos += 1
                for z in range(run):
                    if x > 0 and y < height:
                        strip[y][x] = strip[y][x - 1]
                    y += 1
                    if y >= height:
                        y = 0
                        x += 1
        else:  # Normal mode
            run = color >> 4
            if run == 0:
                if pos >= end:
                    break
                run = data[pos]
                pos += 1
            c = color & 0x0F
            for z in range(run):
                if y < height and x < 8:
                    strip[y][x] = c
                y += 1
                if y >= height:
                    y = 0
                    x += 1

    return strip


def read_object_header(obhd_path: Path) -> Tuple[int, int, int, int, str]:
    """Read object dimensions from OBHD.xml.

    Returns: (x, y, width_strips, height, name)
    """
    tree = ET.parse(obhd_path)
    root = tree.getroot()

    name_elem = root.find('name')
    name = name_elem.text.strip() if name_elem is not None and name_elem.text else ''
    code = root.find('code')

    x = int(code.find('x').text)
    y = int(code.find('y').text)
    width = int(code.find('width').text)  # In 8-pixel units
    height = int(code.find('height').text)

    return x, y, width, height, name


def decode_object_image(data: bytes, width_strips: int, height: int) -> Optional[List[List[int]]]:
    """Decode an object image from OI.dmp data.

    Returns 2D array of color indices, or None if invalid.
    """
    if data[8:12] == b'IMHD':
        raise SystemExit('decode_object_image: this OI.dmp holds raw v5 blocks '
                         '(tools/unpack/unpack_v5.py), not EGA RLE: read OI*.ppm')
    if len(data) < 8:
        return None

    # Verify magic
    if data[4:6] != b'OI':
        return None

    if width_strips <= 0 or height <= 0:
        return None

    # OI format: 4 bytes size + 2 bytes "OI" + 2 bytes object ID + smap data
    # smap_ptr is at byte 8 (after chunk header AND object ID)
    smap_ptr = 8

    # Minimum size: header (8) + 2 bytes for smap header + strip offsets + some data
    min_size = smap_ptr + 2 + width_strips * 2 + 1
    if len(data) < min_size:
        # OI.dmp too small to contain actual image data (stub/reference only)
        return None

    # Read strip offsets (starting at smap_ptr + 2)
    offset_table_start = smap_ptr + 2
    offsets = []
    for i in range(width_strips):
        pos = offset_table_start + i * 2
        if pos + 2 > len(data):
            return None
        off = struct.unpack('<H', data[pos:pos+2])[0]
        offsets.append(off)

    # Calculate strip end positions
    width = width_strips * 8
    pixels = [[0] * width for _ in range(height)]

    # Decode strips in order (0, 1, 2, ...)
    # This ensures bleed mode can reference previous strips
    for strip_idx in range(width_strips):
        strip_start = smap_ptr + offsets[strip_idx]

        # Find end by looking at other offsets
        other_offsets = [offsets[i] for i in range(width_strips) if offsets[i] > offsets[strip_idx]]
        if other_offsets:
            strip_end = smap_ptr + min(other_offsets)
        else:
            strip_end = len(data)

        if strip_start >= len(data) or strip_start <= smap_ptr:
            continue

        # Decode strip, passing pixels for bleed mode cross-strip reference
        strip = decode_strip_ega_with_context(data, strip_start, strip_end, height,
                                               pixels, strip_idx * 8)

        # Copy to output
        x_base = strip_idx * 8
        for y in range(height):
            for x in range(8):
                if x_base + x < width:
                    pixels[y][x_base + x] = strip[y][x]

    return pixels


def decode_strip_ega_with_context(data: bytes, start: int, end: int, height: int,
                                   full_image: List[List[int]], x_base: int) -> List[List[int]]:
    """Decode a strip with access to full image for cross-strip bleed mode."""
    strip = [[0] * 8 for _ in range(height)]
    pos = start
    x = 0
    y = 0

    while x < 8 and pos < end:
        color = data[pos]
        pos += 1

        if color & 0x80:
            run = color & 0x3F
            if color & 0x40:  # Dithering/alternating mode
                if pos >= end:
                    break
                color = data[pos]
                pos += 1
                if run == 0:
                    if pos >= end:
                        break
                    run = data[pos]
                    pos += 1
                for z in range(run):
                    c = (color & 0x0F) if (z & 1) else (color >> 4)
                    if y < height and x < 8:
                        strip[y][x] = c
                    y += 1
                    if y >= height:
                        y = 0
                        x += 1
            else:  # Bleed mode - copy from previous column
                if run == 0:
                    if pos >= end:
                        break
                    run = data[pos]
                    pos += 1
                for z in range(run):
                    if y < height and x < 8:
                        if x > 0:
                            # Reference previous column in this strip
                            strip[y][x] = strip[y][x - 1]
                        elif x_base > 0:
                            # Reference previous strip in full image
                            strip[y][x] = full_image[y][x_base - 1]
                        # else: leave as 0
                    y += 1
                    if y >= height:
                        y = 0
                        x += 1
        else:  # Normal mode
            run = color >> 4
            if run == 0:
                if pos >= end:
                    break
                run = data[pos]
                pos += 1
            c = color & 0x0F
            for z in range(run):
                if y < height and x < 8:
                    strip[y][x] = c
                y += 1
                if y >= height:
                    y = 0
                    x += 1

    return strip


def save_ppm(path: Path, width: int, height: int, pixels: List[List[int]]):
    """Save image as PPM file using EGA palette."""
    with open(path, 'wb') as f:
        f.write(f'P6\n{width} {height}\n255\n'.encode())
        for row in pixels:
            for color_idx in row:
                if 0 <= color_idx < len(EGA_PALETTE):
                    r, g, b = EGA_PALETTE[color_idx]
                else:
                    r, g, b = 0, 0, 0
                f.write(bytes([r, g, b]))


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Decode SCUMM v4 object images')
    parser.add_argument('path', help='OI.dmp file or object directory')
    parser.add_argument('-o', '--output', help='Output PPM file')
    parser.add_argument('-i', '--info', action='store_true', help='Show info only')
    args = parser.parse_args()

    path = Path(args.path)

    # Find OI.dmp and OBHD.xml
    if path.is_dir():
        oi_path = path / 'OI.dmp'
        obhd_path = path / 'OBHD.xml'
    elif path.name == 'OI.dmp':
        oi_path = path
        obhd_path = path.parent / 'OBHD.xml'
    else:
        print(f"Error: {path} is not a valid object directory or OI.dmp file")
        return 1

    if not oi_path.exists():
        print(f"Error: {oi_path} not found")
        return 1

    if not obhd_path.exists():
        print(f"Error: {obhd_path} not found (needed for dimensions)")
        return 1

    # Read object header
    x, y, width_strips, height, name = read_object_header(obhd_path)
    obj_name = name.replace('@', '').strip()

    print(f"Object: {obj_name or 'unnamed'}")
    print(f"  Position: ({x * 8}, {y * 8})")  # OBHD x and y are both in 8-px cells
    print(f"  Size: {width_strips * 8}x{height} ({width_strips} strips)")

    if width_strips <= 0 or height <= 0:
        print("  (No image data - inventory/non-visual object)")
        return 0

    if args.info:
        return 0

    # Read and decode image
    with open(oi_path, 'rb') as f:
        data = f.read()

    # Check for stub files (header only, no actual image data)
    if len(data) <= 8:
        print("  (Stub OI - no embedded image data)")
        return 0

    pixels = decode_object_image(data, width_strips, height)

    if pixels is None:
        print("  (Unable to decode - possibly referenced/external image)")
        return 0

    # Output path
    if args.output:
        out_path = Path(args.output)
    else:
        out_path = oi_path.parent / 'OI.ppm'

    # Save image
    save_ppm(out_path, width_strips * 8, height, pixels)
    print(f"  Saved: {out_path}")

    return 0


if __name__ == '__main__':
    sys.exit(main())
