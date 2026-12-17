#!/usr/bin/env python3
"""
SCUMM v4 EGA bitmap decoder.

Decodes BM (bitmap) blocks from Monkey Island 1 EGA and similar v4 SCUMM games.

Format discovered by analyzing ScummVM source code and BM.dmp files:
- Bytes 0-3: Block size (little-endian uint32)
- Bytes 4-5: "BM" magic
- Bytes 6-7: SMAP header (part of offset table structure)
- Bytes 8+: Offset table (2 bytes per strip, little-endian, relative to byte 6)

Each strip's data:
- If first byte is 0x00: second byte is row offset, RLE data starts at byte 2
- Otherwise: no row offset (offset=0), RLE data starts immediately

RLE encoding (v3-style):
- 0xC0-0xFF: Alternative/dithering mode - run = byte & 0x3F, next byte has colors
  (high nibble alternated with low nibble)
- 0x80-0xBF: Bleed mode - run = byte & 0x3F, copy from previous column
- 0x00-0x7F: Normal mode - run = byte >> 4, color = byte & 0x0F
- If run == 0, next byte gives extended run length

The row offset shifts the decoded strip down (with wrapping) to place content
at the correct vertical position.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import struct
import sys
from pathlib import Path

# Standard EGA 16-color palette
EGA_PALETTE = [
    (0x00, 0x00, 0x00), (0x00, 0x00, 0xAA), (0x00, 0xAA, 0x00), (0x00, 0xAA, 0xAA),
    (0xAA, 0x00, 0x00), (0xAA, 0x00, 0xAA), (0xAA, 0x55, 0x00), (0xAA, 0xAA, 0xAA),
    (0x55, 0x55, 0x55), (0x55, 0x55, 0xFF), (0x55, 0xFF, 0x55), (0x55, 0xFF, 0xFF),
    (0xFF, 0x55, 0x55), (0xFF, 0x55, 0xFF), (0xFF, 0xFF, 0x55), (0xFF, 0xFF, 0xFF),
]


def decode_strip(data, start, end, height):
    """
    Decode a single 8-pixel-wide strip using ScummVM's EGA algorithm.

    The strip is decoded column-by-column (x from 0 to 7), with each column
    filled top-to-bottom (y from 0 to height-1) before moving to the next.
    """
    strip = [[0] * 8 for _ in range(height)]
    pos = start
    x = 0
    y = 0

    while x < 8 and pos < end:
        color = data[pos]
        pos += 1

        if color & 0x80:  # High bit set
            run = color & 0x3F

            if color & 0x40:  # Alternative/dithering mode (0xC0-0xFF)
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
                    # Alternate between high and low nibble colors
                    c = (color & 0x0F) if (z & 1) else (color >> 4)
                    if y < height and x < 8:
                        strip[y][x] = c
                    y += 1
                    if y >= height:
                        y = 0
                        x += 1

            else:  # Bleed mode (0x80-0xBF) - copy from previous column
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

        else:  # Normal mode (0x00-0x7F)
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


def decode_bitmap(data, width, height):
    """
    Decode a SCUMM v4 EGA BM (bitmap) block.

    Args:
        data: Raw bytes of the BM block (including header)
        width: Image width in pixels
        height: Image height in pixels

    Returns:
        2D list of pixel color indices (0-15)
    """
    num_strips = width // 8
    smap_ptr = 6  # SMAP data starts after 6-byte BM block header

    # Read strip offsets from offset table
    # Offset table starts at smap_ptr + 2 (first 2 bytes are SMAP header)
    offsets = []
    for strip_idx in range(num_strips):
        off_pos = smap_ptr + strip_idx * 2 + 2
        if off_pos + 2 <= len(data):
            offset_val = struct.unpack('<H', data[off_pos:off_pos+2])[0]
            offsets.append(smap_ptr + offset_val)
        else:
            offsets.append(0)

    # Calculate end positions (next strip's start or end of data)
    ends = offsets[1:] + [len(data)]

    # Create output pixel array
    pixels = [[0] * width for _ in range(height)]

    for strip_idx in range(num_strips):
        strip_start = offsets[strip_idx]
        strip_end = ends[strip_idx]

        if strip_start <= smap_ptr or strip_start >= len(data):
            continue

        # Check for row offset prefix
        # If first byte is 0x00, second byte is the row offset
        first_byte = data[strip_start]
        if first_byte == 0x00:
            row_offset = data[strip_start + 1]
            rle_start = strip_start + 2
        else:
            row_offset = 0
            rle_start = strip_start

        # Decode the strip RLE data
        strip = decode_strip(data, rle_start, strip_end, height)

        # Apply row offset (shift down with wrapping)
        if row_offset > 0:
            shifted = [[0] * 8 for _ in range(height)]
            for y in range(height):
                new_y = (y + row_offset) % height
                shifted[new_y] = strip[y]
            strip = shifted

        # Copy strip to output image
        x_base = strip_idx * 8
        for y in range(height):
            for x in range(8):
                if x_base + x < width:
                    pixels[y][x_base + x] = strip[y][x]

    return pixels


def save_ppm(pixels, palette, filename):
    """Save image as PPM (Portable PixMap) format."""
    height = len(pixels)
    width = len(pixels[0]) if height else 0

    with open(filename, 'wb') as f:
        f.write(f"P6\n{width} {height}\n255\n".encode())
        for row in pixels:
            for p in row:
                r, g, b = palette[p & 0x0F]
                f.write(bytes([r, g, b]))

    print(f"Saved {filename}")


def main():
    if len(sys.argv) < 2:
        print("Usage: decode_bitmap_v4_ega.py <BM.dmp> [width height]")
        print("\nDecodes SCUMM v4 EGA bitmap files (e.g., from Monkey Island 1 EGA)")
        sys.exit(1)

    bm_path = Path(sys.argv[1])

    # Default dimensions (can be overridden or read from HD.xml)
    width, height = 320, 144

    # Try to get dimensions from HD.xml in same directory
    hd_path = bm_path.parent / 'HD.xml'
    if hd_path.exists():
        import re
        hd = hd_path.read_text()
        w = re.search(r'<width>(\d+)</width>', hd)
        h = re.search(r'<height>(\d+)</height>', hd)
        if w:
            width = int(w.group(1))
        if h:
            height = int(h.group(1))
        print(f"Dimensions: {width}x{height} (from HD.xml)")

    # Parse command line dimensions if provided
    if len(sys.argv) >= 4:
        width = int(sys.argv[2])
        height = int(sys.argv[3])

    data = bm_path.read_bytes()
    print(f"File: {bm_path} ({len(data)} bytes)")

    pixels = decode_bitmap(data, width, height)

    out_path = bm_path.with_suffix('.ppm')
    save_ppm(pixels, EGA_PALETTE, out_path)

    print(f"\nTo convert to PNG: convert {out_path} {out_path.with_suffix('.png')}")


if __name__ == '__main__':
    main()
