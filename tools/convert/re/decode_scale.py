#!/usr/bin/env python3
"""
SCUMM v4 scale table decoder.

Decodes SA.dmp files to understand actor scaling by Y position.

SA.dmp format:
- Bytes 0-3: chunk size (LE)
- Bytes 4-5: "SA" magic
- Bytes 6+: scale slot data

For older games, scale data is a lookup table:
- 200 bytes, one for each Y coordinate (0-199)
- Value 1-255 = scale percentage (255 = 100%, 1 = minimal)

For v4 games with scale slots:
- Multiple scale slots with (x1, y1, scale1, x2, y2, scale2) interpolation data
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
from pathlib import Path
from typing import List, Tuple, Optional


def parse_sa_resource(data: bytes) -> dict:
    """Parse an SA.dmp resource."""
    if len(data) < 8:
        return {'error': 'Too short'}

    # Verify magic
    if data[4:6] != b'SA':
        return {'error': f'Invalid magic: {data[4:6]}'}

    chunk_size = struct.unpack('<I', data[0:4])[0]
    payload = data[6:]

    result = {
        'chunk_size': chunk_size,
        'payload_size': len(payload),
        'raw_data': payload
    }

    # Try to interpret as scale table (200 bytes)
    if len(payload) >= 200:
        scale_table = list(payload[:200])
        result['scale_table'] = scale_table
        result['min_scale'] = min(scale_table)
        result['max_scale'] = max(scale_table)

        # Find where scaling starts/ends
        first_non_max = next((i for i, v in enumerate(scale_table) if v != 255), None)
        last_non_max = next((199 - i for i, v in enumerate(reversed(scale_table)) if v != 255), None)

        result['scale_range'] = {
            'top_y': first_non_max,
            'bottom_y': last_non_max
        }
    else:
        # Parse as scale slot format
        # Each slot is 8 bytes: scale1(2), y1(2), scale2(2), y2(2)
        result['scale_slots'] = []
        pos = 0
        slot_num = 1
        while pos + 8 <= len(payload):
            scale1 = struct.unpack('<H', payload[pos:pos+2])[0]
            y1 = struct.unpack('<H', payload[pos+2:pos+4])[0]
            scale2 = struct.unpack('<H', payload[pos+4:pos+6])[0]
            y2 = struct.unpack('<H', payload[pos+6:pos+8])[0]

            # Check if slot is active (non-zero values)
            if scale1 != 0 or y1 != 0 or scale2 != 0 or y2 != 0:
                result['scale_slots'].append({
                    'slot': slot_num,
                    'y1': y1,
                    'scale1': scale1,
                    'y2': y2,
                    'scale2': scale2,
                    'scale1_pct': round(scale1 / 255 * 100, 1),
                    'scale2_pct': round(scale2 / 255 * 100, 1)
                })
            slot_num += 1
            pos += 8

    return result


def visualize_scale_table(scale_table: List[int]) -> str:
    """Create ASCII visualization of scale table."""
    lines = []
    lines.append("Scale by Y position (0=top, 199=bottom):")
    lines.append("Y     Scale  Bar")
    lines.append("-" * 50)

    # Show every 10th row
    for y in range(0, 200, 10):
        scale = scale_table[y]
        bar_len = scale // 10  # Scale 0-255 to 0-25
        bar = '#' * bar_len
        lines.append(f"{y:3d}   {scale:3d}    {bar}")

    return '\n'.join(lines)


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Decode SCUMM v4 scale tables')
    parser.add_argument('path', help='SA.dmp file or room directory')
    parser.add_argument('-v', '--visual', action='store_true', help='Show visualization')
    parser.add_argument('-a', '--all', action='store_true', help='Process all SA.dmp files')
    args = parser.parse_args()

    if args.all:
        # Process all SA.dmp files
        results = []
        for sa_path in sorted(Path('unpacked').rglob('SA.dmp')):
            with open(sa_path, 'rb') as f:
                data = f.read()
            result = parse_sa_resource(data)
            room = sa_path.parent.parent.name
            results.append((room, result))

        print(f"{'Room':<10} {'Size':>6} {'Min':>4} {'Max':>4} {'Top Y':>6} {'Bot Y':>6}")
        print("-" * 50)
        for room, r in results:
            if 'scale_table' in r:
                sr = r['scale_range']
                top = sr['top_y'] if sr['top_y'] is not None else '-'
                bot = sr['bottom_y'] if sr['bottom_y'] is not None else '-'
                print(f"{room:<10} {r['payload_size']:>6} {r['min_scale']:>4} {r['max_scale']:>4} {str(top):>6} {str(bot):>6}")
            elif 'scale_slots' in r and r['scale_slots']:
                slot = r['scale_slots'][0]  # Show first slot
                print(f"{room:<10} {r['payload_size']:>6} Y {slot['y2']:>3}-{slot['y1']:<3} {slot['scale2_pct']:>5.0f}%-{slot['scale1_pct']:.0f}%")
            elif 'error' in r:
                print(f"{room:<10} ERROR: {r['error']}")
            else:
                print(f"{room:<10} {r.get('payload_size', 0):>6} (empty)")
        return 0

    path = Path(args.path)

    # Find SA.dmp
    if path.is_dir():
        sa_path = path / 'SA.dmp'
        if not sa_path.exists():
            sa_path = path / 'RO' / 'SA.dmp'
    elif path.name == 'SA.dmp':
        sa_path = path
    else:
        print(f"Error: {path} is not a valid room directory or SA.dmp file")
        return 1

    if not sa_path.exists():
        print(f"Error: {sa_path} not found")
        return 1

    room = sa_path.parent.parent.name if sa_path.parent.name == 'RO' else sa_path.parent.name

    with open(sa_path, 'rb') as f:
        data = f.read()

    result = parse_sa_resource(data)

    print(f"Room: {room}")
    print(f"  Chunk size: {result.get('chunk_size', 'N/A')}")
    print(f"  Payload size: {result.get('payload_size', 'N/A')} bytes")

    if 'error' in result:
        print(f"  Error: {result['error']}")
        return 1

    if 'scale_table' in result:
        print(f"  Scale range: {result['min_scale']} - {result['max_scale']}")
        sr = result['scale_range']
        if sr['top_y'] is not None:
            print(f"  Scaling starts at Y={sr['top_y']}, ends at Y={sr['bottom_y']}")
        else:
            print(f"  No scaling (constant at {result['max_scale']})")

        if args.visual:
            print()
            print(visualize_scale_table(result['scale_table']))
    elif 'scale_slots' in result:
        print(f"  Scale slots: {len(result['scale_slots'])}")
        for slot in result['scale_slots']:
            print(f"    Slot {slot['slot']}: Y {slot['y2']}-{slot['y1']} = {slot['scale2_pct']:.0f}%-{slot['scale1_pct']:.0f}%")

    return 0


if __name__ == '__main__':
    sys.exit(main())
