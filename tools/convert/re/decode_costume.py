#!/usr/bin/env python3
"""
SCUMM v4 costume decoder.

Decodes CO_XXX.dmp files extracted by ScummPacker and renders
costume animation frames.

Costume format:
- Bytes 0-3: chunk size (LE)
- Bytes 4-5: "CO" magic
- Byte 6: number of animations
- Byte 7: format (0x58 = 16 colors, 0x59 = 32 colors) | (mirror << 7)
- Bytes 8+: palette (16 or 32 bytes)
- After palette:
  - 2 bytes: offset to animation commands
  - Frame offsets table (num_anim * 2 bytes)
  - ...
  - Data offsets table (for limb images)
  - Animation command sequences
  - Cel/limb image data

Cel format:
- 2 bytes: width
- 2 bytes: height
- 2 bytes: relative X (signed)
- 2 bytes: relative Y (signed)
- 2 bytes: move X (signed)
- 2 bytes: move Y (signed)
- RLE compressed pixel data

RLE format (16 colors):
- Each byte: high 4 bits = color, low 4 bits = run length
- If run length = 0, next byte is extended run length
- Pixels are column-major (vertical strips)
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
from pathlib import Path
from dataclasses import dataclass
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


@dataclass
class CelData:
    """A single costume cel (limb image)."""
    width: int
    height: int
    rel_x: int
    rel_y: int
    move_x: int
    move_y: int
    pixels: List[List[int]]  # 2D array of color indices


@dataclass
class CostumeHeader:
    """Costume file header."""
    num_anim: int
    format_code: int
    mirror: bool
    num_colors: int
    palette: List[int]
    anim_cmd_offset: int
    frame_offsets: List[int]
    data_offsets: List[int]


def decode_rle_16color(data: bytes, width: int, height: int) -> List[List[int]]:
    """Decode 16-color costume RLE data.

    Format: each byte = (color << 4) | run_length
    If run_length == 0, next byte is extended run length.
    Pixels are column-major.
    """
    pixels = [[0] * width for _ in range(height)]
    pos = 0
    x = 0
    y = 0

    while x < width and pos < len(data):
        byte = data[pos]
        pos += 1

        color = (byte >> 4) & 0x0F
        run = byte & 0x0F

        # Extended run length
        if run == 0:
            if pos >= len(data):
                break
            run = data[pos]
            pos += 1

        # Write pixels column-major
        for _ in range(run):
            if y < height and x < width:
                pixels[y][x] = color
            y += 1
            if y >= height:
                y = 0
                x += 1

    return pixels


def parse_costume_header(data: bytes) -> CostumeHeader:
    """Parse costume file header."""
    # Verify magic
    if data[4:6] != b'CO':
        raise ValueError(f"Invalid costume magic: {data[4:6]}")

    num_anim = data[6]
    format_byte = data[7]
    mirror = (format_byte & 0x80) != 0
    format_code = format_byte & 0x7F

    # Determine number of colors
    if format_code == 0x58:
        num_colors = 16
    elif format_code == 0x59:
        num_colors = 32
    else:
        num_colors = 16  # Default

    # Palette
    palette = list(data[8:8+num_colors])

    # Pointer position after palette
    ptr = 8 + num_colors

    # Animation commands offset
    anim_cmd_offset = struct.unpack('<H', data[ptr:ptr+2])[0]

    # Frame offsets table (one per animation)
    frame_offsets_start = ptr + 2
    frame_offsets = []
    for i in range(num_anim):
        off = struct.unpack('<H', data[frame_offsets_start + i*2:frame_offsets_start + i*2 + 2])[0]
        frame_offsets.append(off)

    # Data offsets table (starts 34 bytes after ptr for non-v0 format)
    data_offsets_start = ptr + 34
    data_offsets = []
    for i in range(32):  # Read up to 32 limb offsets
        if data_offsets_start + i*2 + 2 <= len(data):
            off = struct.unpack('<H', data[data_offsets_start + i*2:data_offsets_start + i*2 + 2])[0]
            data_offsets.append(off)

    return CostumeHeader(
        num_anim=num_anim,
        format_code=format_code,
        mirror=mirror,
        num_colors=num_colors,
        palette=palette,
        anim_cmd_offset=anim_cmd_offset,
        frame_offsets=frame_offsets,
        data_offsets=data_offsets
    )


def find_cels(data: bytes, costume_base: int = 6) -> List[Tuple[int, CelData]]:
    """Find and decode all cels in the costume data.

    Searches for valid cel headers by looking for reasonable
    width/height values followed by valid relative positions.
    """
    cels = []

    # Search for cel headers
    for offset in range(100, len(data) - 12):
        width = struct.unpack('<H', data[offset:offset+2])[0]
        height = struct.unpack('<H', data[offset+2:offset+4])[0]

        # Valid size check
        if not (1 <= width <= 64 and 1 <= height <= 128):
            continue

        rel_x = struct.unpack('<h', data[offset+4:offset+6])[0]
        rel_y = struct.unpack('<h', data[offset+6:offset+8])[0]
        move_x = struct.unpack('<h', data[offset+8:offset+10])[0]
        move_y = struct.unpack('<h', data[offset+10:offset+12])[0]

        # Valid position check
        if not (-100 <= rel_x <= 100 and -100 <= rel_y <= 100):
            continue
        if not (-50 <= move_x <= 50 and -50 <= move_y <= 50):
            continue

        # Try to decode RLE data
        rle_start = offset + 12
        try:
            pixels = decode_rle_16color(data[rle_start:], width, height)

            cel = CelData(
                width=width,
                height=height,
                rel_x=rel_x,
                rel_y=rel_y,
                move_x=move_x,
                move_y=move_y,
                pixels=pixels
            )
            cels.append((offset, cel))
        except Exception:
            continue

    return cels


def render_cel_to_ppm(cel: CelData, palette: List[int], output_path: Path):
    """Render a cel to a PPM file."""
    width = cel.width
    height = cel.height

    with open(output_path, 'wb') as f:
        f.write(f'P6\n{width} {height}\n255\n'.encode())
        for y in range(height):
            for x in range(width):
                color_idx = cel.pixels[y][x]
                # Map through costume palette, then EGA palette
                ega_idx = palette[color_idx] if color_idx < len(palette) else color_idx
                if ega_idx < len(EGA_PALETTE):
                    r, g, b = EGA_PALETTE[ega_idx]
                else:
                    r, g, b = 0, 0, 0
                f.write(bytes([r, g, b]))


def render_all_cels_sprite_sheet(cels: List[Tuple[int, CelData]], palette: List[int],
                                  output_path: Path, cols: int = 8):
    """Render all cels to a sprite sheet."""
    if not cels:
        print("No cels to render")
        return

    # Calculate dimensions
    max_width = max(cel.width for _, cel in cels)
    max_height = max(cel.height for _, cel in cels)
    padding = 2
    cell_w = max_width + padding
    cell_h = max_height + padding

    rows = (len(cels) + cols - 1) // cols
    sheet_w = cols * cell_w
    sheet_h = rows * cell_h

    # Create sheet with transparent background (magenta)
    sheet = [[(255, 0, 255)] * sheet_w for _ in range(sheet_h)]

    # Render each cel
    for i, (offset, cel) in enumerate(cels):
        col = i % cols
        row = i // cols
        base_x = col * cell_w
        base_y = row * cell_h

        for y in range(cel.height):
            for x in range(cel.width):
                color_idx = cel.pixels[y][x]
                ega_idx = palette[color_idx] if color_idx < len(palette) else color_idx
                if ega_idx < len(EGA_PALETTE):
                    r, g, b = EGA_PALETTE[ega_idx]
                else:
                    r, g, b = 0, 0, 0

                # Skip transparent (color 0)
                if color_idx != 0:
                    px = base_x + x
                    py = base_y + y
                    if 0 <= px < sheet_w and 0 <= py < sheet_h:
                        sheet[py][px] = (r, g, b)

    # Write PPM
    with open(output_path, 'wb') as f:
        f.write(f'P6\n{sheet_w} {sheet_h}\n255\n'.encode())
        for row in sheet:
            for r, g, b in row:
                f.write(bytes([r, g, b]))

    print(f"Rendered {len(cels)} cels to sprite sheet: {output_path}")


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Decode SCUMM v4 costumes')
    parser.add_argument('costume_file', help='CO_XXX.dmp file to decode')
    parser.add_argument('-o', '--output', help='Output directory or file')
    parser.add_argument('-l', '--list', action='store_true', help='List cels only')
    parser.add_argument('-s', '--sheet', action='store_true', help='Render sprite sheet')
    parser.add_argument('-c', '--cols', type=int, default=8, help='Columns in sprite sheet')
    args = parser.parse_args()

    # Read costume data
    costume_path = Path(args.costume_file)
    with open(costume_path, 'rb') as f:
        data = f.read()

    # Parse header
    header = parse_costume_header(data)
    print(f"Costume: {costume_path.name}")
    print(f"  Animations: {header.num_anim}")
    print(f"  Format: 0x{header.format_code:02x} ({header.num_colors} colors)")
    print(f"  Mirror: {header.mirror}")
    print(f"  Palette: {header.palette[:8]}...")

    # Find all cels
    cels = find_cels(data)
    print(f"  Found {len(cels)} cels")

    if args.list:
        for offset, cel in cels:
            print(f"    Offset {offset}: {cel.width}x{cel.height} at ({cel.rel_x}, {cel.rel_y})")
        return

    if not cels:
        print("No cels found in costume")
        return

    # Output path
    if args.output:
        out_path = Path(args.output)
    else:
        out_path = costume_path.parent / f"{costume_path.stem}_sheet.ppm"

    if args.sheet or not args.output:
        render_all_cels_sprite_sheet(cels, header.palette, out_path, args.cols)
    else:
        # Render individual cels
        out_dir = Path(args.output)
        out_dir.mkdir(parents=True, exist_ok=True)
        for i, (offset, cel) in enumerate(cels):
            cel_path = out_dir / f"cel_{i:03d}.ppm"
            render_cel_to_ppm(cel, header.palette, cel_path)
        print(f"Rendered {len(cels)} cels to {out_dir}/")


if __name__ == '__main__':
    main()
