#!/usr/bin/env python3
"""
SCUMM64 Memory Map Visualizer

Parses cc65 linker map files and generates visual memory maps.
Also shows the complete C64 memory layout with ROM/IO regions.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import sys
import re
from collections import namedtuple

Segment = namedtuple('Segment', ['name', 'start', 'end', 'size'])

def parse_map_file(map_path):
    """Parse cc65 map file and extract segment info."""
    segments = []

    with open(map_path, 'r') as f:
        content = f.read()

    # Find segment list section
    match = re.search(r'Segment list:\s*-+\s*Name\s+Start\s+End\s+Size.*?\n-+\n(.*?)\n\n',
                      content, re.DOTALL)
    if not match:
        print("Could not find segment list in map file")
        return segments

    segment_text = match.group(1)
    for line in segment_text.strip().split('\n'):
        parts = line.split()
        if len(parts) >= 4:
            name = parts[0]
            start = int(parts[1], 16)
            end = int(parts[2], 16)
            size = int(parts[3], 16)
            segments.append(Segment(name, start, end, size))

    return segments

def parse_module_sizes(map_path):
    """Parse per-module segment sizes from map file."""
    modules = {}

    with open(map_path, 'r') as f:
        content = f.read()

    # Find modules list section
    match = re.search(r'Modules list:\s*-+\s*(.*?)Segment list:', content, re.DOTALL)
    if not match:
        return modules

    module_text = match.group(1)
    current_module = None

    for line in module_text.strip().split('\n'):
        if line.endswith('.o:'):
            current_module = line[:-1]
            modules[current_module] = {}
        elif current_module and '=' in line:
            # Parse segment info: "    CODE              Offs=000000  Size=001259  Align=00001  Fill=0000"
            parts = line.strip().split()
            if len(parts) >= 2:
                seg_name = parts[0]
                for part in parts[1:]:
                    if part.startswith('Size='):
                        size = int(part[5:], 16)
                        modules[current_module][seg_name] = size

    return modules

def print_memory_bar(start, end, total_start, total_end, label, color_code=None):
    """Print a visual bar representing memory region."""
    width = 60
    total_range = total_end - total_start

    bar_start = int((start - total_start) / total_range * width)
    bar_end = int((end - total_start) / total_range * width)
    bar_len = max(1, bar_end - bar_start)

    bar = ' ' * bar_start + '█' * bar_len + ' ' * (width - bar_start - bar_len)
    size = end - start

    print(f"${start:04X}-${end:04X} ({size:5d}) [{bar}] {label}")

def print_c64_memory_map(segments):
    """Print complete C64 memory map with game segments."""
    print("\n" + "=" * 80)
    print("C64 MEMORY MAP - SCUMM64 Game")
    print("=" * 80)

    # Define C64 memory regions
    c64_regions = [
        (0x0000, 0x00FF, "Zero Page", "ZP"),
        (0x0100, 0x01FF, "CPU Stack", "STACK"),
        (0x0200, 0x02FF, "ROM Trampoline", "TRAMP"),
        (0x0300, 0x033F, "Temp / Loader", "TEMP"),
        (0x0340, 0x03BF, "Sprite Temp Buffer", "SPRTMP"),
        (0x0400, 0x07FF, "Screen RAM", "SCREEN"),
        (0x0800, 0x0BFF, "Sprite Data", "SPRITES"),
        (0x0C00, 0x1FFF, "Free (not used)", "FREE"),
        (0x2000, 0x3FFF, "Bitmap (8KB)", "BITMAP"),
    ]

    # Add game code segments
    for seg in segments:
        if seg.name in ['STARTUP', 'CODE', 'RODATA', 'DATA', 'INIT', 'ONCE', 'BSS']:
            c64_regions.append((seg.start, seg.end, f"Game {seg.name}", seg.name))

    # Add remaining C64 regions
    c64_regions.extend([
        (0xA440, 0xBFFF, "Free (BASIC ROM area)", "BASIC"),
        (0xC000, 0xC8FF, "Mask Buffer / Wide Mask", "MASK"),
        (0xC900, 0xCC1F, "Actor Save Buffers", "ACTSAVE"),
        (0xCC20, 0xCEFF, "Room Bundle RAM", "BUNDLE"),
        (0xCF00, 0xCFFF, "ROM Params / VM State", "VMSTATE"),
        (0xD000, 0xDFFF, "I/O (VIC/SID/CIA)", "IO"),
        (0xE000, 0xFFFF, "KERNAL ROM", "KERNAL"),
    ])

    # Sort by start address
    c64_regions.sort(key=lambda x: x[0])

    # Print header
    print(f"\n{'Address':<14} {'Size':>6}  {'Visual':<62} {'Region'}")
    print("-" * 100)

    # Print each region
    for start, end, label, short in c64_regions:
        size = end - start + 1
        print_memory_bar(start, end + 1, 0x0000, 0x10000, label)

    print()

def print_game_segments(segments, modules):
    """Print detailed game segment breakdown."""
    print("\n" + "=" * 80)
    print("GAME CODE SEGMENTS (RAM $4000-$A43F)")
    print("=" * 80)

    total_used = 0
    for seg in segments:
        if seg.name in ['STARTUP', 'CODE', 'RODATA', 'DATA', 'INIT', 'ONCE', 'BSS']:
            print(f"\n{seg.name}:")
            print(f"  Address: ${seg.start:04X} - ${seg.end:04X}")
            print(f"  Size:    {seg.size} bytes ({seg.size/1024:.1f} KB)")
            total_used += seg.size

    # Calculate free space
    game_start = 0x4000
    game_end = 0xA440
    game_total = game_end - game_start
    free_space = game_total - total_used

    print(f"\n{'─' * 40}")
    print(f"Total Used:  {total_used:5d} bytes ({total_used/1024:.1f} KB)")
    print(f"Total Avail: {game_total:5d} bytes ({game_total/1024:.1f} KB)")
    print(f"Free Space:  {free_space:5d} bytes ({free_space/1024:.1f} KB)")
    print(f"Usage:       {total_used/game_total*100:.1f}%")

def print_module_breakdown(modules):
    """Print per-module size breakdown."""
    print("\n" + "=" * 80)
    print("PER-MODULE SIZE BREAKDOWN")
    print("=" * 80)

    # Filter to game modules only (not cc65 library)
    game_modules = {k: v for k, v in modules.items() if not k.startswith('/')}

    # Calculate totals per segment type
    totals = {'CODE': 0, 'RODATA': 0, 'DATA': 0, 'BSS': 0}

    print(f"\n{'Module':<20} {'CODE':>8} {'RODATA':>8} {'DATA':>8} {'BSS':>8} {'Total':>8}")
    print("-" * 72)

    for module, segs in sorted(game_modules.items()):
        code = segs.get('CODE', 0)
        rodata = segs.get('RODATA', 0)
        data = segs.get('DATA', 0)
        bss = segs.get('BSS', 0)
        total = code + rodata + data + bss

        totals['CODE'] += code
        totals['RODATA'] += rodata
        totals['DATA'] += data
        totals['BSS'] += bss

        print(f"{module:<20} {code:>8} {rodata:>8} {data:>8} {bss:>8} {total:>8}")

    print("-" * 72)
    grand_total = sum(totals.values())
    print(f"{'TOTAL':<20} {totals['CODE']:>8} {totals['RODATA']:>8} {totals['DATA']:>8} {totals['BSS']:>8} {grand_total:>8}")

def print_fixed_ram_map():
    """Print fixed RAM address usage."""
    print("\n" + "=" * 80)
    print("FIXED RAM ADDRESSES (VM/ROM Communication)")
    print("=" * 80)

    regions = [
        (0xC000, 0xC8FF, "Mask buffer (wide mask: 50 bytes/row × 144 rows)"),
        (0xC900, 0xCAFF, "Actor save buffer 1 (512 bytes)"),
        (0xCB00, 0xCBFF, "Actor save buffer 2 (256 bytes)"),
        (0xCC00, 0xCC1F, "Actor save buffer 3 (32 bytes)"),
        (0xCC20, 0xCEFF, "Room bundle RAM (736 bytes max)"),
        (0xCF00, 0xCF0F, "ROM call parameters"),
        (0xCF20, 0xCF2F, "VM eval stack (8 × 16-bit)"),
        (0xCF30, 0xCF30, "VM stack pointer"),
        (0xCF31, 0xCF4C, "VM script slots (4 × 7 bytes)"),
        (0xCF4D, 0xCF4D, "VM active slot"),
        (0xCF4E, 0xCF4F, "VM PC (current slot)"),
        (0xCF60, 0xCF73, "VM<->Game communication"),
        (0xCF74, 0xCF8E, "WalkState structure"),
        (0xCF90, 0xCF94, "VM verb/message state"),
        (0xCF95, 0xCFA3, "Phase 8 object/inventory"),
        (0xCFE0, 0xCFE0, "Mask bytes per row"),
        (0xCFEA, 0xCFEF, "Scroll state"),
    ]

    print(f"\n{'Address':<14} {'Size':>5}  {'Purpose'}")
    print("-" * 70)

    for start, end, purpose in regions:
        size = end - start + 1
        print(f"${start:04X}-${end:04X}  {size:>5}  {purpose}")

def main():
    if len(sys.argv) < 2:
        map_path = 'src/c64/walktest_c/game.map'
    else:
        map_path = sys.argv[1]

    print(f"Parsing: {map_path}")

    segments = parse_map_file(map_path)
    modules = parse_module_sizes(map_path)

    if not segments:
        print("No segments found!")
        return 1

    print_c64_memory_map(segments)
    print_game_segments(segments, modules)
    print_module_breakdown(modules)
    print_fixed_ram_map()

    return 0

if __name__ == '__main__':
    sys.exit(main())
