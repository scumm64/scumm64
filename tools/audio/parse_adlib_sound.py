#!/usr/bin/env python3
"""AdLib sound parser for MI1 EGA (and other v3/v4 SCUMM titles).

Parses the AD.dmp sub-chunk extracted from a SO_<id> resource and produces
a human-readable disassembly + optional IR JSON.

Format reference: ScummVM engines/scumm/players/player_ad.cpp (startMusic,
parseCommand, parseVLQ). The SCUMM v3/v4 chunk header is [size:4 LE][tag:2]
which here is always "AD". After stripping the 6-byte header the music
payload begins. The discriminator at payload offset 2 is 0x80 for music
and otherwise (typically 0x01) for an SFX resource — SFX use a different
event format (handled by startSfx) and are not decoded here yet.

Music payload layout (matches player_ad.cpp:430+):

    payload[0..1]    priority, hardware channel
    payload[2]       0x80 = music
    payload[3]       music tick divider (tempo coarse)
    payload[4]       loop flag (0 = loop, 1 = play once)
    payload[5..6]    loop start offset (LE) relative to event-stream start (0x93)
    payload[7..9]    unknown / reserved (3 bytes)
    payload[10]      instrument count N (<=16)
    payload[11..10+N]  per-instrument channel index (1-based)
    payload[16+i*16+3 .. +18]  16-byte AdLib instrument block i
    payload[0x93..]  event stream

Event stream:
    [command + payload][delta]  -- delta is the gap BEFORE the next event.
    Player uses an implicit pre-delay of 40 ticks before the first event.
    Delta encoding:
      - 0          (1 byte): immediate, no time gap
      - 1..127     (1 byte): N ticks
      - 0x80..0xFF (2 bytes): VLQ (cust): ((b0-0x80)<<7) | b1

Commands:
    0x80..0x8F  NOTE OFF, channel = cmd-0x80, then [note][vel]   (3 bytes total)
    0x90..0x9F  NOTE ON,  channel = cmd-0x90, then [note][vel]   (3 bytes total)
    0xFF        META: next byte = type
                  type 47 (0x2F): end-of-track, no payload
                  type 88 (0x58): debug/time-sig, fixed 5-byte payload
                  type 81 (0x51): tempo, [len][len bytes]
                  other:          [len][len bytes]

Usage:
    python3 tools/audio/parse_adlib_sound.py path/to/SO_xxx/AD.dmp
    python3 tools/audio/parse_adlib_sound.py path/to/AD.dmp --out data/ir/sounds/...json
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import sys
from typing import Dict, List, Tuple


CHUNK_HEADER_SIZE = 6        # 4-byte LE size + 2-char tag
MUSIC_FLAG = 0x80
EVENT_STREAM_START = 0x93    # offset within payload


def read_file(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def strip_chunk_header(blob: bytes) -> Tuple[bytes, int, str]:
    """Return (payload, declared_size, tag). Validates tag is 'AD'."""
    if len(blob) < CHUNK_HEADER_SIZE:
        sys.exit(f"file too short ({len(blob)} bytes) to contain chunk header")
    declared = int.from_bytes(blob[0:4], "little")
    tag = blob[4:6].decode("latin-1")
    if tag != "AD":
        sys.exit(f"expected chunk tag 'AD', got {tag!r}")
    if declared != len(blob):
        # MI1 EGA AD.dmps observed have declared == file size.
        print(f"// warning: declared chunk size {declared} != file size {len(blob)}",
              file=sys.stderr)
    return blob[CHUNK_HEADER_SIZE:], declared, tag


def parse_header(payload: bytes) -> Dict:
    if len(payload) < EVENT_STREAM_START:
        sys.exit(f"payload too short ({len(payload)}) for music header (need {EVENT_STREAM_START})")
    music_flag = payload[2]
    if music_flag != MUSIC_FLAG:
        sys.exit(f"not a music resource (payload[2] = 0x{music_flag:02X}, expected 0x80). "
                 f"SFX format is not parsed yet.")
    instr_count = payload[10]
    instr_channels = list(payload[11:11 + instr_count])
    instruments = []
    # ScummVM: _instrumentOffset[chan-1] = i*16 + 16 + 3
    # Per-instrument block of 16 bytes lives at payload[i*16+19 .. i*16+34]
    # (the +3 offset reserves the first 3 bytes of each 16-byte slot for header
    # bookkeeping — but the player actually reads operator data starting there
    # via _musicData[instrOffset .. instrOffset+13]).
    for i, chan_1based in enumerate(instr_channels):
        start = i * 16 + 16 + 3
        block = payload[start:start + 14]   # 13 bytes used by setupChannel + 1 rhythm flag
        instruments.append({
            "instr_index": i,
            "channel_1based": chan_1based,
            "channel": chan_1based - 1,
            "block_offset_payload": start,
            "raw": block.hex(),
            "rhythm_flag": block[13] if len(block) >= 14 else 0,
        })
    return {
        "priority":             payload[0],
        "hw_channel":           payload[1],
        "music_flag":           music_flag,
        "ticks":                payload[3],
        "loop_flag_raw":        payload[4],
        "looping":              payload[4] == 0,
        "loop_offset_payload":  int.from_bytes(payload[5:7], "little"),
        "reserved_7_9":         payload[7:10].hex(),
        "instr_count":          instr_count,
        "instr_channels":       instr_channels,
        "instruments":          instruments,
    }


def parse_vlq(payload: bytes, off: int) -> Tuple[int, int]:
    """Return (value, new_off). Custom 2-byte max VLQ used by player_ad."""
    b0 = payload[off]
    off += 1
    if b0 & 0x80:
        b1 = payload[off]
        off += 1
        return ((b0 - 0x80) << 7) | b1, off
    return b0, off


IMPLICIT_FIRST_DELTA = 40   # player_ad.cpp:455 _nextEventTimer = 40


def parse_events(payload: bytes) -> Tuple[List[Dict], int]:
    """Parse the event stream from EVENT_STREAM_START until EOT or buffer end.

    Each emitted event carries the delta CONSUMED before it: event 0 gets the
    implicit 40-tick pre-delay; subsequent events get the delta byte(s) that
    followed the previous event in the file. ``t`` is the cumulative tick at
    which the event fires.

    Returns (events, end_offset_in_payload).
    """
    events: List[Dict] = []
    off = EVENT_STREAM_START
    cum_t = 0
    pending_delta = IMPLICIT_FIRST_DELTA
    n = len(payload)

    def read_delta_after_event(o: int) -> Tuple[int, int]:
        """Read the gap that follows a just-parsed event.

        A 0 byte means immediate (delta=0); otherwise the byte starts a VLQ
        (1 or 2 bytes per parse_vlq).
        """
        if o >= n:
            return 0, o
        if payload[o] == 0:
            return 0, o + 1
        return parse_vlq(payload, o)

    while off < n:
        cum_t += pending_delta
        delta_used = pending_delta
        if off >= n:
            break
        cmd = payload[off]
        off += 1
        if cmd == 0xFF:
            if off >= n:
                events.append({"t": cum_t, "delta": delta_used, "type": "meta",
                               "meta_type": None, "data": "", "truncated": True})
                break
            mtype = payload[off]
            off += 1
            if mtype == 47:  # End of Track — no payload
                events.append({"t": cum_t, "delta": delta_used, "type": "meta",
                               "meta_type": mtype, "name": "end_of_track",
                               "data": ""})
                break
            elif mtype == 88:  # Debug/time-sig, fixed 5 bytes
                data = payload[off:off + 5]
                off += 5
                events.append({"t": cum_t, "delta": delta_used, "type": "meta",
                               "meta_type": mtype, "name": "debug_or_timesig",
                               "data": data.hex()})
            elif mtype == 81:  # Tempo: [len][len bytes]
                length = payload[off]
                off += 1
                data = payload[off:off + length]
                off += length
                events.append({"t": cum_t, "delta": delta_used, "type": "meta",
                               "meta_type": mtype, "name": "tempo",
                               "length": length, "data": data.hex()})
            else:
                length = payload[off]
                off += 1
                data = payload[off:off + length]
                off += length
                events.append({"t": cum_t, "delta": delta_used, "type": "meta",
                               "meta_type": mtype, "name": f"meta_{mtype}",
                               "length": length, "data": data.hex()})
        elif 0x80 <= cmd <= 0x9F:
            channel = cmd & 0x0F
            kind = "note_on" if cmd >= 0x90 else "note_off"
            if off + 1 >= n:
                events.append({"t": cum_t, "delta": delta_used, "type": kind,
                               "channel": channel, "truncated": True})
                break
            note = payload[off]
            vel = payload[off + 1]
            off += 2
            events.append({"t": cum_t, "delta": delta_used, "type": kind,
                           "channel": channel, "note": note, "vel": vel})
        else:
            events.append({"t": cum_t, "delta": delta_used, "type": "unknown",
                           "cmd": cmd, "offset_payload": off - 1})
            break

        pending_delta, off = read_delta_after_event(off)

    return events, off


def stats_for(events: List[Dict]) -> Dict:
    note_on = note_off = meta = unknown = 0
    notes_per_channel: Dict[int, int] = {}
    distinct_notes = set()
    for e in events:
        t = e["type"]
        if t == "note_on":
            note_on += 1
            notes_per_channel[e["channel"]] = notes_per_channel.get(e["channel"], 0) + 1
            distinct_notes.add(e["note"])
        elif t == "note_off":
            note_off += 1
        elif t == "meta":
            meta += 1
        else:
            unknown += 1
    return {
        "total_events":       len(events),
        "note_on":            note_on,
        "note_off":           note_off,
        "meta":               meta,
        "unknown":            unknown,
        "notes_per_channel":  dict(sorted(notes_per_channel.items())),
        "distinct_notes":     sorted(distinct_notes),
        "duration_ticks":     events[-1]["t"] if events else 0,
    }


def print_disasm(path: str, blob: bytes, payload: bytes, declared: int,
                 header: Dict, events: List[Dict], end_off_payload: int) -> None:
    name = os.path.basename(os.path.dirname(path))
    parent = os.path.basename(os.path.dirname(os.path.dirname(path)))
    print(f"=== AdLib Sound: {name} ({parent}) ===")
    print(f"File:        {path}")
    print(f"File size:   {len(blob)} bytes (chunk header {CHUNK_HEADER_SIZE} + payload {len(payload)})")
    print(f"Declared:    {declared} bytes")
    print()
    print("Header (payload offsets):")
    print(f"  [00] priority    : 0x{header['priority']:02X}  ({header['priority']})")
    print(f"  [01] hw channel  : 0x{header['hw_channel']:02X}")
    print(f"  [02] type flag   : 0x{header['music_flag']:02X}  (MUSIC)")
    print(f"  [03] music ticks : 0x{header['ticks']:02X}  ({header['ticks']})")
    print(f"  [04] loop flag   : 0x{header['loop_flag_raw']:02X}  ({'LOOPING' if header['looping'] else 'ONE-SHOT'})")
    print(f"  [05] loop offset : 0x{header['loop_offset_payload']:04X}  (relative to event stream @ 0x93)")
    print(f"  [07] reserved    : {header['reserved_7_9']}")
    print(f"  [0A] instr count : {header['instr_count']}")
    print(f"  [0B] instr->chan : {header['instr_channels']}")
    print()
    print(f"Instruments ({len(header['instruments'])}):")
    for ins in header['instruments']:
        print(f"  i={ins['instr_index']} ch={ins['channel']:2d} "
              f"@payload[0x{ins['block_offset_payload']:02X}]  "
              f"raw={ins['raw']}  rhythm=0x{ins['rhythm_flag']:02X}")
    print()
    print(f"Event stream (payload 0x{EVENT_STREAM_START:02X} -> 0x{end_off_payload:04X}, "
          f"file 0x{EVENT_STREAM_START + CHUNK_HEADER_SIZE:04X} -> 0x{end_off_payload + CHUNK_HEADER_SIZE:04X}):")
    print(f"{'#':>5}  {'t':>6}  {'dt':>5}  ch  type      detail")
    for i, e in enumerate(events):
        t = e["t"]
        dt = e["delta"]
        if e["type"] in ("note_on", "note_off"):
            kind = "NOTE_ON " if e["type"] == "note_on" else "NOTE_OFF"
            ch = e["channel"]
            note = e.get("note", -1)
            vel = e.get("vel", 0)
            print(f"{i:>5}  {t:>6}  {dt:>5}  {ch:>2}  {kind}  note={note:>3} ({note_name(note)})  vel=0x{vel:02X}")
        elif e["type"] == "meta":
            mt = e.get("meta_type")
            name_ = e.get("name", "")
            data = e.get("data", "")
            print(f"{i:>5}  {t:>6}  {dt:>5}   -  META      type={mt}  {name_}  data={data}")
        else:
            print(f"{i:>5}  {t:>6}  {dt:>5}   -  UNKNOWN   {e}")
    print()
    s = stats_for(events)
    print("Stats:")
    print(f"  total events:    {s['total_events']}")
    print(f"  note_on:         {s['note_on']}")
    print(f"  note_off:        {s['note_off']}")
    print(f"  meta:            {s['meta']}")
    print(f"  unknown:         {s['unknown']}")
    print(f"  duration ticks:  {s['duration_ticks']}")
    print(f"  notes per chan:  {s['notes_per_channel']}")
    print(f"  distinct notes:  {s['distinct_notes']}")


# AdLib note number is fed into setupFrequency where it's decomposed into
# (note - 31) -> octave/12 + semitone. Note 0x2C (44) decoded -> (44-31)=13
# -> octave 1, semitone 1 -> approximately C#3 in concert pitch terms.
# We label semitones relative to that mapping.
_PITCH_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(n: int) -> str:
    if n < 0:
        return "?"
    # AdLib effective semitone after the -31 bias used in setupFrequency
    sem = n - 31
    if sem < 0:
        return f"sub{n}"
    octave = sem // 12 + 2  # +2 puts it roughly at concert; arbitrary base
    pitch = _PITCH_NAMES[sem % 12]
    return f"{pitch}{octave}"


REPO_ROOT = str(ROOT)


def build_ir(path):
    """IR dict for one AD.dmp.  metadata.source_file is repo-relative, so the
    output does not depend on where the checkout lives."""
    blob = read_file(path)
    payload, declared, tag = strip_chunk_header(blob)
    header = parse_header(payload)
    events, end_off = parse_events(payload)
    src = os.path.abspath(path)
    if src.startswith(REPO_ROOT + os.sep):
        src = os.path.relpath(src, REPO_ROOT)
    return blob, payload, declared, tag, header, events, end_off, {
        "version": "1.0",
        "type": "adlib_sound",
        "metadata": {
            "source_file": src,
            "file_size": len(blob),
            "chunk_tag": tag,
            "chunk_declared_size": declared,
            "payload_size": len(payload),
        },
        "header": {k: header[k] for k in (
            "priority", "hw_channel", "music_flag", "ticks", "loop_flag_raw", "looping",
            "loop_offset_payload", "reserved_7_9", "instr_count", "instr_channels")},
        "instruments": header["instruments"],
        "events": events,
        "event_stream_end_payload": end_off,
        "stats": stats_for(events),
    }


def emit_music_ir(unpacked, out_root):
    """--emit-music-ir: the IR of every MUSIC sound (payload[2] == 0x80) under
    an unpacked/ tree, as <out_root>/LF_rrr/SO_nnn.json -- what
    tools/audio/music_curation.py reads (docs/archive/plan_vanilla_and_recipes.md M2)."""
    import glob
    n = 0
    for ad in sorted(glob.glob(os.path.join(unpacked, "DISK*", "LE", "LF_*", "**", "SO_*", "AD.dmp"),
                               recursive=True)):
        parts = ad.split(os.sep)
        lf = next(p for p in parts if p.startswith("LF_"))
        so = parts[-2]
        blob = read_file(ad)
        payload, _declared, _tag = strip_chunk_header(blob)
        if len(payload) < 3 or payload[2] != MUSIC_FLAG:
            continue
        ir = build_ir(ad)[-1]
        out = os.path.join(out_root, lf, so + ".json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w") as f:
            json.dump(ir, f, indent=2)
        n += 1
    print(f"parse_adlib_sound: {n} music IR files -> {out_root}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("path", nargs="?", help="path to AD.dmp")
    ap.add_argument("--out", help="optional path to write IR JSON", default=None)
    ap.add_argument("--quiet", action="store_true", help="suppress text disassembly")
    ap.add_argument("--emit-music-ir", nargs=2, metavar=("UNPACKED", "OUT_ROOT"),
                    help="write the IR of every music sound under UNPACKED to OUT_ROOT/LF_rrr/SO_nnn.json")
    args = ap.parse_args()
    if args.emit_music_ir:
        return emit_music_ir(*args.emit_music_ir)
    if not args.path:
        ap.error("path required (or --emit-music-ir UNPACKED OUT_ROOT)")

    blob = read_file(args.path)
    payload, declared, tag = strip_chunk_header(blob)
    header = parse_header(payload)
    events, end_off = parse_events(payload)
    s = stats_for(events)

    if not args.quiet:
        print_disasm(args.path, blob, payload, declared, header, events, end_off)

    if args.out:
        ir = build_ir(args.path)[-1]
        os.makedirs(os.path.dirname(args.out), exist_ok=True)
        with open(args.out, "w") as f:
            json.dump(ir, f, indent=2)
        print(f"// wrote IR: {args.out}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
