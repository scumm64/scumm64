#!/usr/bin/env python3
"""
Decode SCUMM v5 Object Code (OC.dmp) files.

OC chunks contain verb handler scripts for objects.

Format:
  0-3:   Chunk size (LE)
  4-5:   "OC" magic
  6-7:   Object ID (LE)
  8:     Unknown/flags
  9:     X position
  10:    Y position
  11:    Width
  12:    Unknown
  13-14: Walk X (LE)
  15-16: Walk Y (LE)
  17:    Height
  18:    Offset to object name string
  19+:   Verb table: [verb_id (1 byte), offset (2 bytes LE)]... terminated by 0x00
  name:  Object name string (null-terminated)
  ...:   Script bytecode for each verb handler
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
import os
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Standard verb IDs
VERB_NAMES = {
    1: 'Open',
    2: 'Close',
    3: 'Give',
    4: 'Turn-on',
    5: 'Turn-off',
    6: 'Push',
    7: 'Pull',
    8: 'Use',
    9: 'Look-at',
    10: 'Walk-to',
    11: 'Pick-up',
    12: 'Talk-to',
    13: 'What-is',
    0xFF: 'DEFAULT'
}

# Path to descumm binary
from toolpath import DESCUMM as DESCUMM_PATH  # noqa: E402


class ObjectScript:
    """Parsed object script data."""

    def __init__(self):
        self.object_id: int = 0
        self.name: str = ""
        self.x: int = 0
        self.y: int = 0
        self.width: int = 0
        self.height: int = 0
        self.walk_x: int = 0
        self.walk_y: int = 0
        self.verbs: List[Dict] = []
        self.strings: List[str] = []
        self.raw_data: bytes = b""


def extract_string(data: bytes, start: int) -> Tuple[str, int]:
    """Extract a null-terminated string from data."""
    end = start
    while end < len(data) and data[end] != 0:
        end += 1
    try:
        s = data[start:end].decode('ascii', errors='replace')
    except:
        s = ""
    return s, end + 1


def disassemble_oc_dmp(filepath: str) -> str:
    """Disassemble an OC.dmp file using external descumm -n.

    Returns the raw descumm output (Events header + disassembled instructions).
    """
    result = subprocess.run(
        [DESCUMM_PATH, '-n', filepath],
        capture_output=True, text=True, timeout=10
    )
    # descumm may print warnings to stderr but still produce valid output
    return result.stdout


def decode_oc_file(filepath: str) -> ObjectScript:
    """Decode an OC.dmp file and return structured data."""
    with open(filepath, 'rb') as f:
        data = f.read()

    script = ObjectScript()
    script.raw_data = data

    if len(data) < 19:
        return script

    # Parse header
    chunk_size = struct.unpack('<I', data[0:4])[0]
    magic = data[4:6]

    if magic != b'OC':
        return script

    # Parse object data
    script.object_id = struct.unpack('<H', data[6:8])[0]
    script.x = data[9]
    script.y = data[10]
    script.width = data[11]
    script.walk_x = struct.unpack('<H', data[13:15])[0]
    script.walk_y = struct.unpack('<H', data[15:17])[0]
    script.height = data[17]

    name_offset = data[18]

    # Parse verb table (between byte 19 and name_offset)
    ptr = 19
    while ptr < name_offset and ptr < len(data) - 2:
        verb_id = data[ptr]
        if verb_id == 0:
            break
        offset = struct.unpack('<H', data[ptr+1:ptr+3])[0]

        verb_name = VERB_NAMES.get(verb_id, f"verb_{verb_id}")
        script.verbs.append({
            'id': verb_id,
            'name': verb_name,
            'offset': offset
        })
        ptr += 3

    # Extract object name
    if name_offset < len(data):
        script.name, _ = extract_string(data, name_offset)

    return script


def decompile_to_text(script: ObjectScript, filepath: str = None) -> str:
    """Generate descumm-like text output for an object script.

    If filepath is provided, uses external descumm for accurate disassembly.
    """
    lines = []

    lines.append(f"; Object {script.object_id}: {script.name}")
    lines.append(f"; Position: ({script.x}, {script.y}) Size: {script.width}x{script.height}")
    lines.append(f"; Walk to: ({script.walk_x}, {script.walk_y})")
    lines.append("")

    if filepath:
        # Use external descumm for accurate disassembly
        output = disassemble_oc_dmp(filepath)
        lines.append(output)
    else:
        lines.append("; (no disassembly available - provide filepath for descumm)")

    return '\n'.join(lines)


def to_ir_json(script: ObjectScript, filepath: str = None,
               include_bytecode: bool = False) -> dict:
    """Convert object script to IR-compatible JSON format."""
    ir = {
        'version': '1.0',
        'type': 'object_script',
        'id': script.object_id,
        'metadata': {
            'name': script.name,
            'x': script.x,
            'y': script.y,
            'width': script.width,
            'height': script.height,
            'walk_x': script.walk_x,
            'walk_y': script.walk_y,
        },
        'verbs': []
    }

    data = script.raw_data
    sorted_verbs = sorted(script.verbs, key=lambda v: v['offset'])

    for i, verb in enumerate(sorted_verbs):
        start_offset = verb['offset']
        if i + 1 < len(sorted_verbs):
            end_offset = sorted_verbs[i + 1]['offset']
        else:
            end_offset = len(data)

        verb_entry = {
            'verb_id': verb['id'],
            'verb_name': verb['name'],
            'offset': verb['offset'],
            'size': end_offset - start_offset
        }
        ir['verbs'].append(verb_entry)

    return ir


def to_descumm_format(script: ObjectScript, filepath: str = None) -> str:
    """Generate descumm-compatible text output.

    Uses external descumm -n on the OC.dmp file for accurate disassembly.
    Output format matches what convert_scripts.py --object-file expects:
      Events:
         B - 0034
         9 - 0044
      [0034] (29) setOwnerOf(378,VAR_EGO);
      ...
      END
    """
    if filepath:
        output = disassemble_oc_dmp(filepath)
        if output.strip():
            return output.strip()

    # Fallback: emit just the Events header with no instructions
    lines = ["Events:"]
    sorted_verbs = sorted(script.verbs, key=lambda v: v['offset'])
    for verb in sorted_verbs:
        lines.append(f"   {verb['id']:X} - {verb['offset']:04X}")
    lines.append("END")
    return '\n'.join(lines)


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Decode SCUMM v5 object scripts')
    parser.add_argument('input', help='OC.dmp file to decode')
    parser.add_argument('-o', '--output', help='Output file (default: stdout)')
    parser.add_argument('-f', '--format', choices=['text', 'json', 'descumm'], default='text',
                       help='Output format: text (human), json (IR), descumm (parseable)')
    parser.add_argument('-b', '--bytecode', action='store_true',
                       help='Include disassembled bytecode in JSON output')
    parser.add_argument('-v', '--verbose', action='store_true',
                       help='Verbose output')

    args = parser.parse_args()

    script = decode_oc_file(args.input)

    if args.format == 'json':
        ir = to_ir_json(script, filepath=args.input, include_bytecode=args.bytecode)
        output = json.dumps(ir, indent=2)
    elif args.format == 'descumm':
        output = to_descumm_format(script, filepath=args.input)
    else:
        output = decompile_to_text(script, filepath=args.input)

    if args.output:
        with open(args.output, 'w') as f:
            f.write(output)
    else:
        print(output)


if __name__ == '__main__':
    main()
