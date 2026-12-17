#!/usr/bin/env python3
"""AdLib SFX parser for MI1 EGA (and other v3/v4 SCUMM titles).

Companion to parse_adlib_sound.py, which handles the music payloads
(discriminator byte payload[2] == 0x80).  This parses the OTHER kind —
payload[2] == 0x01 — the procedural SFX mini-language interpreted by
ScummVM's Player_AD::startSfx/parseSlot/updateSlot
(engines/scumm/players/player_ad.cpp).

Payload layout (after the 6-byte [size:4 LE][tag "AD"] chunk header):

    payload[0]   priority (allocation arbitration, 0-255)
    payload[1]   hardware channel hint (ignored by ScummVM, and by us)
    payload[2]   first byte of channel 0's token stream (the 0x01
                 discriminator doubles as channel 0's first INSTRUMENT
                 record — every corpus SFX starts with one)

Token stream (per channel; channel 0 starts at payload[2], channel N+1
starts right AFTER the start-of-channel marker byte):

    0x01  INSTRUMENT (15 bytes incl. cmd):
            +1  0xA0 value (F-num low)
            +2  0xB0 value (gate|block|F-num high; player writes & 0xDF)
            +3  0xC0 value (feedback/connection)
            +4..+8   modulator 0x20/0x40/0x60/0x80/0xE0
            +9..+13  carrier   0x20/0x40/0x60/0x80/0xE0
            +14 unused pad (setupChannel never reads it)
    0x02  NOTE (11 bytes incl. cmd): two 5-byte note specs.
            spec[0] flags: bit7 active, bits0-2 target param
                    (0=A0 freq, 1=C0 feedback, 2=carrier TL, 3=carrier
                     0x20, 4=mod TL, 5=mod 0x20, 6=none),
                    bit3 loop note (retrigger forever), bit4 re-gate on
                    retrigger, bit5 playTime enabled, bit6 randomize
                    sustain duration
            spec[1] attack:  steps idx (hi) / target idx (lo)
            spec[2] decay:   steps idx (hi) / target idx (lo)
            spec[3] sustain steps idx (hi) / release steps idx (lo)
            spec[4] playTime: hi*118 + lo*8 update ticks
    0x80  LOOP: channel stream restarts at its first token
    0xFF  end of resource
    else  START OF NEXT CHANNEL (max 3 channels)

Envelope timing: updateSfx runs at 472/4 = 118 Hz (the "update tick"
used by playTime and the _numStepsTable step counts).

Usage:
    python3 tools/audio/parse_adlib_sfx.py path/to/SO_xxx/AD.dmp [--out ir.json]
    python3 tools/audio/parse_adlib_sfx.py --survey data/unpacked
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import hashlib
import json
import os
import sys
from typing import Dict, List, Tuple

CHUNK_HEADER_SIZE = 6
MUSIC_FLAG = 0x80

PARAM_NAMES = ["freq_A0", "feedback_C0", "carrier_TL", "carrier_20",
               "mod_TL", "mod_20", "none", "none7"]

NUM_STEPS_TABLE = [1, 4, 6, 8, 10, 14, 18, 24,
                   36, 64, 100, 160, 240, 340, 600, 1200]


def strip_chunk_header(blob: bytes) -> Tuple[bytes, int]:
    if len(blob) < CHUNK_HEADER_SIZE:
        sys.exit(f"file too short ({len(blob)} bytes) for chunk header")
    declared = int.from_bytes(blob[0:4], "little")
    tag = blob[4:6].decode("latin-1")
    if tag != "AD":
        sys.exit(f"expected chunk tag 'AD', got {tag!r}")
    return blob[CHUNK_HEADER_SIZE:], declared


def parse_note_spec(spec: bytes) -> Dict:
    flags = spec[0]
    return {
        "raw": spec.hex(),
        "active": bool(flags & 0x80),
        "param": flags & 0x07,
        "param_name": PARAM_NAMES[flags & 0x07],
        "loop_note": bool(flags & 0x08),
        "regate_on_retrigger": bool(flags & 0x10),
        "use_playtime": bool(flags & 0x20),
        "random_sustain": bool(flags & 0x40),
        "attack_steps": NUM_STEPS_TABLE[spec[1] >> 4],
        "attack_target_idx": spec[1] & 0x0F,
        "decay_steps": NUM_STEPS_TABLE[spec[2] >> 4],
        "decay_target_idx": spec[2] & 0x0F,
        "sustain_steps": NUM_STEPS_TABLE[spec[3] >> 4],
        "release_target_idx": spec[3] & 0x0F,
        "playtime_ticks": (spec[4] >> 4) * 118 + (spec[4] & 0x0F) * 8,
    }


def parse_channels(payload: bytes) -> Tuple[List[Dict], int]:
    """Tokenize the stream into per-channel record lists.

    Mirrors startSfx's channel scan exactly: channel 0 begins at
    payload[2]; every non-record byte both terminates the previous
    channel and starts the next one.  Returns (channels, end_offset).
    """
    channels: List[Dict] = [{"start_offset": 2, "records": []}]
    pos = 2
    n = len(payload)
    while pos < n:
        cmd = payload[pos]
        if cmd == 0xFF:
            return channels, pos + 1
        if cmd == 0x01:
            if pos + 15 > n:
                sys.exit(f"truncated INSTRUMENT record at payload+{pos}")
            raw = payload[pos + 1:pos + 15]
            channels[-1]["records"].append({
                "type": "instrument", "offset": pos,
                "a0": raw[0], "b0": raw[1], "c0": raw[2],
                "modulator": raw[3:8].hex(), "carrier": raw[8:13].hex(),
                "raw": raw.hex(),
            })
            pos += 15
        elif cmd == 0x02:
            if pos + 11 > n:
                sys.exit(f"truncated NOTE record at payload+{pos}")
            channels[-1]["records"].append({
                "type": "note", "offset": pos,
                "notes": [parse_note_spec(payload[pos + 1:pos + 6]),
                          parse_note_spec(payload[pos + 6:pos + 11])],
            })
            pos += 11
        elif cmd == 0x80:
            channels[-1]["records"].append({"type": "loop", "offset": pos})
            pos += 1
        else:
            if len(channels) >= 3:
                sys.exit(f"more than 3 channels (marker 0x{cmd:02X} "
                         f"at payload+{pos})")
            channels.append({"start_offset": pos + 1, "marker": cmd,
                             "records": []})
            pos += 1
    # No 0xFF before end of buffer — treat buffer end as terminator
    # (updateSlot would read garbage in the original; corpus never hits
    # this, but keep the parser total).
    return channels, pos


def parse_sfx(payload: bytes) -> Dict:
    if len(payload) < 3:
        sys.exit(f"payload too short ({len(payload)}) for an SFX resource")
    if payload[2] == MUSIC_FLAG:
        sys.exit("this is a MUSIC resource (payload[2] == 0x80) — "
                 "use parse_adlib_sound.py")
    channels, end = parse_channels(payload)
    return {
        "priority": payload[0],
        "hw_channel_hint": payload[1],
        "channels": channels,
        "stream_end_payload": end,
        "payload_size": len(payload),
        "content_md5": hashlib.md5(payload).hexdigest(),
    }


def sfx_stats(sfx: Dict) -> Dict:
    per_chan = []
    for ch in sfx["channels"]:
        kinds = [r["type"] for r in ch["records"]]
        per_chan.append({
            "instruments": kinds.count("instrument"),
            "notes": kinds.count("note"),
            "loops": kinds.count("loop"),
        })
    return {
        "num_channels": len(sfx["channels"]),
        "per_channel": per_chan,
        "has_loop": any(c["loops"] for c in per_chan),
    }


def print_disasm(path: str, sfx: Dict) -> None:
    name = os.path.basename(os.path.dirname(path))
    print(f"=== AdLib SFX: {name} ===")
    print(f"File:      {path}")
    print(f"Payload:   {sfx['payload_size']} bytes "
          f"(stream ends at +{sfx['stream_end_payload']})")
    print(f"Priority:  {sfx['priority']}")
    print(f"HW hint:   {sfx['hw_channel_hint']}")
    print(f"MD5:       {sfx['content_md5']}")
    for ci, ch in enumerate(sfx["channels"]):
        marker = f" (marker 0x{ch['marker']:02X})" if "marker" in ch else ""
        print(f"\nChannel {ci} @payload+{ch['start_offset']}{marker}:")
        for r in ch["records"]:
            if r["type"] == "instrument":
                print(f"  +{r['offset']:3d} INSTRUMENT a0={r['a0']:02X} "
                      f"b0={r['b0']:02X} c0={r['c0']:02X} "
                      f"mod={r['modulator']} car={r['carrier']}")
            elif r["type"] == "note":
                print(f"  +{r['offset']:3d} NOTE")
                for ni, nt in enumerate(r["notes"]):
                    if not nt["active"]:
                        print(f"        [{ni}] inactive ({nt['raw']})")
                        continue
                    fl = [f for f in ("loop_note", "regate_on_retrigger",
                                      "use_playtime", "random_sustain")
                          if nt[f]]
                    print(f"        [{ni}] param={nt['param_name']} "
                          f"A={nt['attack_steps']}#{nt['attack_target_idx']} "
                          f"D={nt['decay_steps']}#{nt['decay_target_idx']} "
                          f"S={nt['sustain_steps']} "
                          f"R#{nt['release_target_idx']} "
                          f"playtime={nt['playtime_ticks']} "
                          f"{','.join(fl) or '-'}")
            else:
                print(f"  +{r['offset']:3d} LOOP -> channel start")
    s = sfx_stats(sfx)
    print(f"\nStats: {s['num_channels']} channel(s), "
          f"loop={'yes' if s['has_loop'] else 'no'}, "
          f"per-channel={s['per_channel']}")


def survey(root: str) -> int:
    """Corpus sweep: one line per unique SO id, grouped by content hash."""
    by_id: Dict[str, Dict] = {}
    for dirpath, _dirs, files in os.walk(root):
        if "AD.dmp" not in files:
            continue
        so = os.path.basename(dirpath)
        path = os.path.join(dirpath, "AD.dmp")
        with open(path, "rb") as f:
            payload, _ = strip_chunk_header(f.read())
        if len(payload) > 2 and payload[2] == MUSIC_FLAG:
            continue
        if so in by_id:
            continue
        sfx = parse_sfx(payload)
        sfx["_path"] = path
        by_id[so] = sfx
    groups: Dict[str, List[str]] = {}
    for so, sfx in sorted(by_id.items()):
        groups.setdefault(sfx["content_md5"], []).append(so)
    print(f"{len(by_id)} SFX ids, {len(groups)} unique payloads")
    for md5, ids in sorted(groups.items(), key=lambda kv: kv[1][0]):
        sfx = by_id[ids[0]]
        s = sfx_stats(sfx)
        print(f"  {ids[0]}  prio={sfx['priority']:3d} "
              f"size={sfx['payload_size']:3d} ch={s['num_channels']} "
              f"loop={'Y' if s['has_loop'] else 'n'} "
              f"notes={[c['notes'] for c in s['per_channel']]} "
              f"ids={','.join(i.replace('SO_', '') for i in ids)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("path", nargs="?", help="path to an SFX AD.dmp")
    ap.add_argument("--out", help="optional path to write IR JSON")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--survey", metavar="ROOT",
                    help="sweep ROOT for SFX AD.dmps, print a corpus table")
    args = ap.parse_args()

    if args.survey:
        return survey(args.survey)
    if not args.path:
        ap.error("path required (or --survey ROOT)")

    with open(args.path, "rb") as f:
        blob = f.read()
    payload, declared = strip_chunk_header(blob)
    sfx = parse_sfx(payload)

    if not args.quiet:
        print_disasm(args.path, sfx)

    if args.out:
        ir = {
            "version": "1.0",
            "type": "adlib_sfx",
            "metadata": {"source_file": args.path,
                         "file_size": len(blob),
                         "chunk_declared_size": declared},
            "sfx": sfx,
            "stats": sfx_stats(sfx),
        }
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w") as f:
            json.dump(ir, f, indent=2)
        print(f"// wrote IR: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
