#!/usr/bin/env python3
"""
SCUMM v4 sound decoder.

Decodes AD.dmp (AdLib music) and WA.dmp (PC speaker SFX) files.

AD.dmp format (after 6-byte chunk header):
- Byte 0: 0x80 = music, other = SFX
- For music (0x80):
  - Byte 1: ticks (tempo)
  - Byte 2: play_once flag (0 = loop, 1 = play once)
  - Bytes 3-8: unknown
  - Byte 8: num_instruments (typically 8)
  - Bytes 9-16: channel assignments (8 bytes)
  - Bytes 17-144: instrument data (8 instruments * 16 bytes)
  - Bytes 145+: MIDI-like track data

WA.dmp format (PC speaker sound effects):
- Custom bytecode format for PC speaker driver
- Commands use 0xFF as parameter setter, 0xFE for loops
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import struct
import sys
from pathlib import Path
from typing import List, Tuple, Optional, Dict
from dataclasses import dataclass


@dataclass
class AdLibInstrument:
    """AdLib OPL instrument definition."""
    channel: int
    # Modulator parameters
    mod_char: int
    mod_scale_level: int
    mod_attack_decay: int
    mod_sustain_release: int
    mod_waveform: int
    # Carrier parameters
    car_char: int
    car_scale_level: int
    car_attack_decay: int
    car_sustain_release: int
    car_waveform: int
    # Other
    feedback: int
    percussion: int


@dataclass
class AdLibMusic:
    """Parsed AdLib music resource."""
    is_music: bool
    ticks: int
    play_once: bool
    num_instruments: int
    instruments: List[AdLibInstrument]
    track_data: bytes


def parse_adlib_instrument(channel: int, data: bytes) -> AdLibInstrument:
    """Parse a 16-byte AdLib instrument definition."""
    return AdLibInstrument(
        channel=channel,
        mod_char=data[3],
        mod_scale_level=data[4],
        mod_attack_decay=data[5],
        mod_sustain_release=data[6],
        mod_waveform=data[7],
        car_char=data[8],
        car_scale_level=data[9],
        car_attack_decay=data[10],
        car_sustain_release=data[11],
        car_waveform=data[12],
        feedback=data[2],
        percussion=data[13]
    )


def parse_ad_resource(data: bytes) -> Optional[AdLibMusic]:
    """Parse an AD.dmp resource."""
    if len(data) < 10:
        return None

    # Verify magic
    if data[4:6] != b'AD':
        return None

    # Skip chunk header (6 bytes) + 2 unknown bytes
    ptr = 8

    is_music = data[ptr] == 0x80

    if is_music:
        if len(data) < ptr + 145:
            return None

        ticks = data[ptr + 1]
        play_once = data[ptr + 2] != 0
        num_instruments = data[ptr + 8]

        # Channel assignments
        channels = list(data[ptr + 9:ptr + 17])

        # Instrument data (8 instruments * 16 bytes)
        instruments = []
        instr_start = ptr + 17
        for i in range(min(num_instruments, 8)):
            instr_data = data[instr_start + i*16:instr_start + (i+1)*16]
            if len(instr_data) == 16:
                ch = channels[i] - 1 if i < len(channels) else i
                instruments.append(parse_adlib_instrument(ch, instr_data))

        track_start = ptr + 17 + 8 * 16
        track_data = data[track_start:]

        return AdLibMusic(
            is_music=True,
            ticks=ticks,
            play_once=play_once,
            num_instruments=num_instruments,
            instruments=instruments,
            track_data=track_data
        )
    else:
        # SFX - simpler format
        return AdLibMusic(
            is_music=False,
            ticks=0,
            play_once=True,
            num_instruments=0,
            instruments=[],
            track_data=data[ptr:]
        )


def write_midi_file(music: AdLibMusic, output_path: Path):
    """Convert AdLib music to a basic MIDI file."""
    # MIDI header
    midi_data = bytearray()

    # MThd chunk
    midi_data.extend(b'MThd')
    midi_data.extend(struct.pack('>I', 6))  # Header length
    midi_data.extend(struct.pack('>H', 0))  # Format 0
    midi_data.extend(struct.pack('>H', 1))  # 1 track
    midi_data.extend(struct.pack('>H', 480))  # PPQN

    # Build track data
    track = bytearray()

    # Tempo meta event
    # tempo = 500000 * 256 / ticks (microseconds per beat)
    if music.ticks > 0:
        tempo = 500000 * 256 // music.ticks
    else:
        tempo = 500000

    track.extend(b'\x00\xff\x51\x03')
    track.append((tempo >> 16) & 0xFF)
    track.append((tempo >> 8) & 0xFF)
    track.append(tempo & 0xFF)

    # Program change for each instrument channel
    for instr in music.instruments:
        if 0 <= instr.channel <= 15:
            track.append(0x00)  # Delta time
            track.append(0xC0 | instr.channel)  # Program change
            track.append(0)  # Program 0 (piano - placeholder)

    # Add track data as raw (won't be valid MIDI but preserves data)
    # In a real implementation, you'd parse the SCUMM music commands

    # End of track
    track.extend(b'\x00\xff\x2f\x00')

    # MTrk chunk
    midi_data.extend(b'MTrk')
    midi_data.extend(struct.pack('>I', len(track)))
    midi_data.extend(track)

    with open(output_path, 'wb') as f:
        f.write(midi_data)


def analyze_wa_resource(data: bytes) -> Dict:
    """Analyze a WA.dmp PC speaker resource."""
    if len(data) < 8:
        return {'error': 'Too short'}

    if data[4:6] != b'WA':
        return {'error': 'Invalid magic'}

    size = struct.unpack('<I', data[0:4])[0]

    # Analyze the bytecode
    ptr = 6
    commands = []

    while ptr < len(data) and len(commands) < 100:
        if ptr >= len(data):
            break

        byte = data[ptr]

        if byte == 0xFF:
            # Set parameter command
            if ptr + 3 <= len(data):
                param = data[ptr + 1]
                value = struct.unpack('<H', data[ptr + 2:ptr + 4])[0]
                commands.append(('SET_PARAM', param, value))
                ptr += 4
            else:
                break
        elif byte == 0xFE:
            # Loop command
            if ptr + 3 <= len(data):
                param = data[ptr + 1]
                offset = struct.unpack('<h', data[ptr + 2:ptr + 4])[0]
                commands.append(('LOOP', param, offset))
                ptr += 4
            else:
                break
        elif byte >= 0xF8:
            # Other control commands
            commands.append(('CTRL', byte))
            ptr += 1
        else:
            # Note/duration data
            commands.append(('DATA', byte))
            ptr += 1

    return {
        'size': size,
        'data_size': len(data) - 6,
        'commands': commands[:20],  # First 20 commands
        'total_commands': len(commands)
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description='Decode SCUMM v4 sounds')
    parser.add_argument('path', help='Sound directory (SO_XXX) or AD.dmp/WA.dmp file')
    parser.add_argument('-o', '--output', help='Output file')
    parser.add_argument('-m', '--midi', action='store_true', help='Export AD to MIDI')
    parser.add_argument('-i', '--info', action='store_true', help='Show info only')
    args = parser.parse_args()

    path = Path(args.path)

    # Find AD.dmp and WA.dmp
    if path.is_dir():
        ad_path = path / 'AD.dmp'
        wa_path = path / 'WA.dmp'
    elif path.name == 'AD.dmp':
        ad_path = path
        wa_path = path.parent / 'WA.dmp'
    elif path.name == 'WA.dmp':
        wa_path = path
        ad_path = path.parent / 'AD.dmp'
    else:
        print(f"Error: {path} is not a valid sound directory or file")
        return 1

    sound_id = path.parent.name if path.is_file() else path.name
    print(f"Sound: {sound_id}")

    # Process AD.dmp (AdLib)
    if ad_path.exists():
        with open(ad_path, 'rb') as f:
            ad_data = f.read()

        print(f"\n  AD.dmp (AdLib): {len(ad_data)} bytes")

        music = parse_ad_resource(ad_data)
        if music:
            if music.is_music:
                print(f"    Type: Music")
                print(f"    Tempo ticks: {music.ticks}")
                print(f"    Loop: {'No' if music.play_once else 'Yes'}")
                print(f"    Instruments: {music.num_instruments}")
                for i, instr in enumerate(music.instruments):
                    print(f"      [{i}] Ch{instr.channel}: feedback={instr.feedback}")
                print(f"    Track data: {len(music.track_data)} bytes")

                if args.midi and not args.info:
                    out_path = Path(args.output) if args.output else ad_path.with_suffix('.mid')
                    write_midi_file(music, out_path)
                    print(f"    MIDI saved: {out_path}")
            else:
                print(f"    Type: SFX")
                print(f"    Data: {len(music.track_data)} bytes")
        else:
            print(f"    (Could not parse)")

    # Process WA.dmp (PC Speaker)
    if wa_path.exists():
        with open(wa_path, 'rb') as f:
            wa_data = f.read()

        print(f"\n  WA.dmp (PC Speaker): {len(wa_data)} bytes")

        analysis = analyze_wa_resource(wa_data)
        if 'error' not in analysis:
            print(f"    Commands found: {analysis['total_commands']}")
            if args.info:
                print(f"    First commands:")
                for cmd in analysis['commands'][:10]:
                    print(f"      {cmd}")
        else:
            print(f"    Error: {analysis['error']}")

    if not ad_path.exists() and not wa_path.exists():
        print("  No sound files found")
        return 1

    return 0


if __name__ == '__main__':
    sys.exit(main())
