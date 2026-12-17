#!/usr/bin/env python3
"""
SCUMM v4 EGA Z-Plane decoder.

Extracts z-plane (mask) data from BM (bitmap) blocks in Monkey Island 1 EGA.

Z-planes are stored after the main SMAP data in the BM block. Each z-plane
uses a simple RLE encoding where each byte represents 8 horizontal pixels:

Encoding:
- If byte & 0x80: RLE mode
  - count = byte & 0x7F
  - data = next byte (8 pixels, bit 7 = leftmost)
  - Repeat data byte `count` times (count rows)
- Else: Literal mode
  - count = byte
  - Read `count` literal bytes (each = 8 pixels for one row)

In output PBM convention:
- 1 (black) = foreground = sprites should be hidden/masked
- 0 (white) = background = sprites visible

Usage:
    python3 decode_zplane.py <BM.dmp> [width height]

Outputs zplane.pbm (and zplane2.pbm if present) in the same directory.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import struct
import sys
from pathlib import Path


def decode_zplane_strip(data, start, end, height):
    """
    Decode a single z-plane strip using SCUMM's simple RLE encoding.

    Each strip is 8 pixels wide. Each decoded byte represents 8 horizontal
    pixels for one row (bit 7 = leftmost pixel).

    Returns a list of height bytes (each byte = 8 pixels for that row).
    """
    result = []
    pos = start

    while len(result) < height and pos < end:
        byte = data[pos]
        pos += 1

        if byte & 0x80:
            # RLE mode: repeat next byte `count` times
            count = byte & 0x7F
            if pos >= end:
                break
            value = data[pos]
            pos += 1
            for _ in range(count):
                if len(result) < height:
                    result.append(value)
        else:
            # Literal mode: read `count` literal bytes
            count = byte
            for _ in range(count):
                if pos >= end or len(result) >= height:
                    break
                result.append(data[pos])
                pos += 1

    # Pad with zeros if we didn't get enough rows
    while len(result) < height:
        result.append(0)

    return result


def decode_zplane(data, zplane_start, width, height):
    """
    Decode a single z-plane from the BM block.

    Args:
        data: Raw BM block bytes
        zplane_start: Offset where this z-plane starts
        width: Image width in pixels
        height: Image height in pixels

    Returns:
        2D list of pixel values (0 or 1), or None if decoding fails
    """
    num_strips = width // 8

    # Read z-plane size
    zp_size = struct.unpack_from('<H', data, zplane_start)[0]
    zp_data_end = zplane_start + 2 + zp_size

    # Offset table starts after the 2-byte size field
    offset_table_start = zplane_start + 2

    # Read strip offsets
    offsets = []
    for strip_idx in range(num_strips):
        off_pos = offset_table_start + strip_idx * 2
        if off_pos + 2 > len(data):
            return None
        offset_val = struct.unpack_from('<H', data, off_pos)[0]
        # Offsets are relative to the z-plane start (NOT offset table)
        offsets.append(zplane_start + offset_val)

    # Calculate end positions for each strip
    ends = offsets[1:] + [zp_data_end]

    # Create output pixel array
    pixels = [[0] * width for _ in range(height)]

    for strip_idx in range(num_strips):
        strip_start = offsets[strip_idx]
        strip_end = ends[strip_idx]

        if strip_start < offset_table_start + num_strips * 2:
            # Strip data overlaps with offset table - skip
            continue
        if strip_start >= len(data):
            continue

        # Decode the strip - returns one byte per row
        strip_bytes = decode_zplane_strip(data, strip_start, strip_end, height)

        # Convert bytes to pixels
        # Each byte represents 8 horizontal pixels (bit 7 = leftmost)
        x_base = strip_idx * 8
        for y, byte_val in enumerate(strip_bytes):
            for bit in range(8):
                x = x_base + bit
                if x < width:
                    # Bit 7 is leftmost pixel
                    pixels[y][x] = 1 if (byte_val & (0x80 >> bit)) else 0

    return pixels


def find_zplane_starts(data, main_smap_end, num_strips):
    """
    Find z-plane start positions by looking for valid offset tables.
    """
    zplane_starts = []
    pos = main_smap_end

    while pos < len(data) - num_strips * 2 - 10:
        # Read potential z-plane size
        zp_size = struct.unpack_from('<H', data, pos)[0]

        if zp_size < 50 or zp_size > 0x2000:
            break

        # Verify this looks like a valid z-plane by checking offset table
        offset_table_start = pos + 2
        first_offset = struct.unpack_from('<H', data, offset_table_start)[0]

        # First offset should point past the offset table
        min_valid_offset = num_strips * 2
        if first_offset >= min_valid_offset and first_offset < zp_size:
            zplane_starts.append(pos)
            pos += 2 + zp_size
        else:
            break

    return zplane_starts


def save_pbm(pixels, filename):
    """Save image as PBM (Portable BitMap) ASCII format."""
    height = len(pixels)
    width = len(pixels[0]) if height else 0

    with open(filename, 'w') as f:
        f.write("P1\n")
        f.write(f"{width} {height}\n")
        for row in pixels:
            f.write(' '.join(str(p) for p in row) + '\n')

    print(f"Saved {filename} ({width}x{height})")


def save_png(pixels, filename):
    """Save image as PNG (requires PIL)."""
    try:
        from PIL import Image
        height = len(pixels)
        width = len(pixels[0]) if height else 0

        img = Image.new('1', (width, height))
        for y, row in enumerate(pixels):
            for x, p in enumerate(row):
                # In PIL '1' mode: 0=black, 1=white (opposite of PBM)
                # We want mask=1 to appear as black (foreground)
                img.putpixel((x, y), 0 if p else 1)

        img.save(filename)
        print(f"Saved {filename}")
    except ImportError:
        print("PIL not available, skipping PNG output")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    bm_path = Path(sys.argv[1])

    # Default dimensions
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

    # Verify BM block
    if len(data) < 8:
        print("Error: File too small")
        sys.exit(1)

    block_size = struct.unpack_from('<I', data, 0)[0]
    magic = data[4:6]
    if magic != b'BM':
        print(f"Warning: Expected 'BM' magic, got {magic}")

    print(f"Block size: {block_size}")

    # SMAP header at offset 6 contains the size of main bitmap data
    num_strips = width // 8
    smap_ptr = 6
    smap_size = struct.unpack_from('<H', data, smap_ptr)[0]
    main_smap_end = smap_ptr + smap_size

    print(f"Main SMAP size: 0x{smap_size:04x}, ends at 0x{main_smap_end:04x}")
    print(f"Room has {num_strips} strips ({width} pixels wide)")

    # Find z-planes
    zplane_starts = find_zplane_starts(data, main_smap_end, num_strips)

    if not zplane_starts:
        print("\nNo z-planes found in this BM block")
        sys.exit(0)

    print(f"\nFound {len(zplane_starts)} z-plane(s)")

    # Decode and save each z-plane
    out_dir = bm_path.parent

    for i, zp_start in enumerate(zplane_starts):
        zp_num = i + 1
        zp_size = struct.unpack_from('<H', data, zp_start)[0]
        print(f"\nZ-plane {zp_num} at 0x{zp_start:04x}, size 0x{zp_size:04x}")

        pixels = decode_zplane(data, zp_start, width, height)

        if pixels:
            # Count mask pixels
            count = sum(sum(row) for row in pixels)
            total = height * width
            pct = count * 100.0 / total
            print(f"  Mask coverage: {count}/{total} pixels ({pct:.1f}%)")

            # Save files
            suffix = "" if zp_num == 1 else str(zp_num)
            pbm_path = out_dir / f"zplane{suffix}.pbm"
            png_path = out_dir / f"zplane{suffix}.png"

            save_pbm(pixels, pbm_path)
            save_png(pixels, png_path)
        else:
            print(f"  Failed to decode z-plane {zp_num}")


if __name__ == '__main__':
    main()
