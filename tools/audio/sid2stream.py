#!/usr/bin/env python3
"""PSID → MI64 Format-A SID register stream (.sidstream).

The ingestion step of the SID stream pipeline. Emulates the
tune's 6502 code (via py65): calls init(A=song) once, then play once
per 50 Hz PAL frame, trapping every store to $D400-$D418. Emits one
Format-A record per frame:

    $00-$18   n register writes this frame; n × (reg_index, value)
    $80       JUMP to bank:$page00 — 3-byte cart-only record (gen_snd_track/packer inserted; never emitted here;
              consumed by the cart fetch helper, invisible to the core)
    $81-$FE   ($80|k) k idle frames, k = 1..126
    $FF       end of track (loop or stop per header flag)

Stream semantics: all SID registers and the driver's 25-byte shadow
are ZERO when the stream starts (the driver clears chip+shadow on
SND_START). Writes whose value equals the current shadow value are
dropped (register-delta compression) — safe because SID registers are
level-sensitive; re-writing an identical value has no effect.

Looping: --loop-frame L forces a record boundary at frame L and
prepends to that record the delta writes needed to go from the
end-of-stream register state back to the frame-L entry state, so the
jump is correct by construction. On the first (non-loop) pass those
writes are value-identical no-ops.

.sidstream container layout (little-endian):
    +0   4  magic "MSS1"
    +4   1  flags: bit0 = loop
    +5   2  timer_rate, 8.8 fixed point (VAR_MUSIC_TIMER ticks/frame)
    +7   1  preferred SFX-steal voice (0-2)
    +8   4  loop offset (byte offset into body; 0 = body start)
    +12  4  body length
    +16  .. body (Format-A records, ends with $FF)

Sidecar JSON (per plan §8.1, path = <input>.json or --sidecar), the schema
tools/checks/validate_recipe.py sid checks:
    { "frames": N,              required, int > 0: frames to capture (50 Hz)
      "loop_frame": L | null,   optional, 0 <= L < N: loop target, null = one-shot
      "timer_rate": float,      optional, >= 0: VAR_MUSIC_TIMER ticks per frame
      "steal_voice": 0-2,       optional (default 2): voice an SFX may take
      "song": S,                optional, 1..songs in the PSID header
      "comment": str }          optional, free text
CLI flags override sidecar values.

Usage:
    python3 tools/audio/sid2stream.py data/sid/LF_010/SO_110__....sid \
        --frames 4675 --loop-frame 0 -o build/SO_110.sidstream
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import struct
import sys

from py65.devices.mpu6502 import MPU
from py65.memory import ObservableMemory

PSID_HEADER_V2 = 0x7C
SID_BASE = 0xD400
SID_REGS = 25                    # $D400-$D418
MAX_WRITES_PER_RECORD = 24       # count byte $00-$18
MAX_IDLE_RUN = 126               # $80|k, k <= 126 ($80 itself = the JUMP marker)
END_MARKER = 0xFF

STEP_LIMIT_INIT = 2_000_000
STEP_LIMIT_PLAY = 400_000

SENTINEL = 0xFEFE                # return-address trap for init/play calls


class TuneError(Exception):
    pass


def parse_psid(data: bytes):
    if len(data) < PSID_HEADER_V2 or data[0:4] not in (b"PSID", b"RSID"):
        raise TuneError("not a PSID/RSID file")
    magic = data[0:4].decode()
    version = struct.unpack_from(">H", data, 0x04)[0]
    data_off = struct.unpack_from(">H", data, 0x06)[0]
    load = struct.unpack_from(">H", data, 0x08)[0]
    init = struct.unpack_from(">H", data, 0x0A)[0]
    play = struct.unpack_from(">H", data, 0x0C)[0]
    songs = struct.unpack_from(">H", data, 0x0E)[0]
    start_song = struct.unpack_from(">H", data, 0x10)[0]
    speed = struct.unpack_from(">I", data, 0x12)[0]
    flags = struct.unpack_from(">H", data, 0x76)[0] if version >= 2 else 0
    name = data[0x16:0x36].split(b"\0")[0].decode("latin-1")

    body = data[data_off:]
    if load == 0:
        if len(body) < 2:
            raise TuneError("empty C64 data")
        load = body[0] | (body[1] << 8)
        body = body[2:]

    if magic == "RSID":
        raise TuneError("RSID tunes need a full C64 environment — not supported")
    if play == 0:
        raise TuneError("play address 0 (IRQ-installing tune) — not supported")
    clock = (flags >> 2) & 3
    if version >= 2 and clock == 2:
        raise TuneError("NTSC-only tune — plan requires PAL (§1 non-goals)")
    return {
        "version": version, "load": load, "init": init, "play": play,
        "songs": songs, "start_song": start_song, "speed": speed,
        "flags": flags, "name": name, "body": body,
    }


class Capture:
    """Runs a PSID's init/play under py65, recording SID writes per frame."""

    def __init__(self, psid, song=None):
        self.psid = psid
        self.song = (song if song is not None else psid["start_song"]) - 1
        if psid["speed"] & (1 << min(self.song, 31)):
            raise TuneError(
                "tune is CIA-timed (speed bit set) — plan requires "
                "single-speed vsync tunes (§1 non-goals)")

        self.sid_writes = []       # (reg, value) for the current call
        self.io_violations = {}    # addr -> count
        mem = ObservableMemory()
        mem.subscribe_to_write(range(0xD000, 0xE000), self._io_write)
        body = psid["body"]
        load = psid["load"]
        if load + len(body) > 0x10000:
            raise TuneError("C64 data extends past $FFFF")
        mem[load:load + len(body)] = list(body)
        self.mem = mem
        self.mpu = MPU(memory=mem)

    def _io_write(self, addr, value):
        if SID_BASE <= addr < 0xD800:
            reg = addr & 0x1F      # SID mirrors every $20 bytes
            if reg < SID_REGS:
                self.sid_writes.append((reg, value))
            else:
                self.io_violations[addr] = self.io_violations.get(addr, 0) + 1
        else:
            self.io_violations[addr] = self.io_violations.get(addr, 0) + 1

    def _call(self, addr, a=0, limit=STEP_LIMIT_PLAY):
        mpu = self.mpu
        mpu.pc = addr
        mpu.a = a
        mpu.x = 0
        mpu.y = 0
        mpu.sp = 0xFD
        ret = SENTINEL - 1
        self.mem[0x01FE] = ret & 0xFF
        self.mem[0x01FF] = (ret >> 8) & 0xFF
        steps = 0
        while mpu.pc != SENTINEL:
            mpu.step()
            steps += 1
            if steps >= limit:
                raise TuneError(
                    f"runaway call at ${addr:04X} (> {limit} instructions) — "
                    "multi-speed / raster-waiting tune?")
        return steps

    def run(self, frames, capture_init=True):
        """Returns per-frame ordered SID write lists (raw, un-deduped)."""
        per_frame = []
        self.sid_writes = []
        self._call(self.psid["init"], a=self.song, limit=STEP_LIMIT_INIT)
        init_writes = self.sid_writes if capture_init else []
        for f in range(frames):
            self.sid_writes = []
            self._call(self.psid["play"])
            w = self.sid_writes
            if f == 0 and init_writes:
                w = init_writes + w
            per_frame.append(w)
        return per_frame


CONTROL_REGS = {0x04, 0x0B, 0x12}    # gate/test transitions are meaningful


def collapse_frame(writes):
    """Within one frame, keep only the final value of each level-sensitive
    register (an intermediate value that lives for a few instructions is
    inaudible). Control registers keep every transition — gate off→on in
    one frame is a retrigger. Order of the surviving writes preserved."""
    last_index = {}
    for i, (reg, _) in enumerate(writes):
        if reg not in CONTROL_REGS:
            last_index[reg] = i
    out = []
    prev_ctrl = {}
    for i, (reg, val) in enumerate(writes):
        if reg in CONTROL_REGS:
            if prev_ctrl.get(reg) != val:
                out.append((reg, val))
                prev_ctrl[reg] = val
        elif last_index[reg] == i:
            out.append((reg, val))
    return out


def dedup_frames(per_frame):
    """Collapse within frames, drop writes whose value equals the current
    shadow (global walk), then re-frame so no frame exceeds
    MAX_WRITES_PER_RECORD — overflow spills into the following frame
    (global write order is preserved, so the shadow walk stays valid; the
    spilled tail lands ≤20 ms late). Returns (frames, entry_states,
    spill_info)."""
    shadow = [0] * SID_REGS
    deduped = []
    for writes in per_frame:
        kept = []
        for reg, val in collapse_frame(writes):
            if shadow[reg] != val:
                kept.append((reg, val))
                shadow[reg] = val
        deduped.append(kept)

    out = []
    carry = []
    spilled_writes = 0
    spilled_frames = 0
    for writes in deduped:
        cur = carry + writes
        if len(cur) > MAX_WRITES_PER_RECORD:
            out.append(cur[:MAX_WRITES_PER_RECORD])
            carry = cur[MAX_WRITES_PER_RECORD:]
            spilled_writes += len(carry)
            spilled_frames += 1
        else:
            out.append(cur)
            carry = []
    while carry:
        out.append(carry[:MAX_WRITES_PER_RECORD])
        carry = carry[MAX_WRITES_PER_RECORD:]

    entry_states = []
    shadow = [0] * SID_REGS
    for writes in out:
        entry_states.append(list(shadow))
        for reg, val in writes:
            shadow[reg] = val
    entry_states.append(list(shadow))   # state after the last frame
    return out, entry_states, {"spilled_writes": spilled_writes,
                               "spilled_frames": spilled_frames}


def serialize(frames, entry_states, loop_frame):
    """Format-A body. Returns (body_bytes, loop_offset)."""
    body = bytearray()
    idle_run = 0
    loop_offset = None
    over = []

    def flush_idle():
        nonlocal idle_run
        while idle_run > 0:
            k = min(idle_run, MAX_IDLE_RUN)
            body.append(0x80 | k)
            idle_run -= k

    loop_inject = []
    if loop_frame is not None:
        end_state = entry_states[len(frames)]
        target_state = entry_states[loop_frame]
        loop_inject = [(r, target_state[r]) for r in range(SID_REGS)
                       if end_state[r] != target_state[r]]

    for f, writes in enumerate(frames):
        if loop_frame is not None and f == loop_frame:
            flush_idle()
            loop_offset = len(body)
            writes = loop_inject + writes
        if not writes:
            idle_run += 1
            continue
        flush_idle()
        if len(writes) > MAX_WRITES_PER_RECORD:
            over.append((f, len(writes)))
            writes = writes[:MAX_WRITES_PER_RECORD]
        body.append(len(writes))
        for reg, val in writes:
            body.append(reg)
            body.append(val)
    # a loop frame that lands inside/after the trailing idle run
    if loop_frame is not None and loop_offset is None:
        flush_idle()
        loop_offset = len(body)
    flush_idle()
    body.append(END_MARKER)

    if over:
        detail = ", ".join(f"frame {f}: {n}" for f, n in over[:8])
        raise TuneError(
            f"{len(over)} frame(s) exceed {MAX_WRITES_PER_RECORD} deduped "
            f"writes ({detail}) — Format A record limit; needs a denser "
            "encoding or a less write-happy source tune")
    return bytes(body), loop_offset


def compute_stats(frames, body, loop_frame, loop_offset):
    n_frames = len(frames)
    wcounts = [len(w) for w in frames]
    hist = {}
    for c in wcounts:
        hist[c] = hist.get(c, 0) + 1
    voice_writes = [0, 0, 0]
    global_writes = 0
    for w in frames:
        for reg, _ in w:
            if reg < 21:
                voice_writes[reg // 7] += 1
            else:
                global_writes += 1
    seconds = n_frames / 50.0
    return {
        "frames": n_frames,
        "seconds": round(seconds, 2),
        "body_bytes": len(body),
        "bytes_per_min": round(len(body) * 60.0 / seconds, 1) if seconds else 0,
        "total_writes": sum(wcounts),
        "max_writes_per_frame": max(wcounts) if wcounts else 0,
        "writes_per_frame_histogram": {str(k): hist[k] for k in sorted(hist)},
        "voice_writes": {"V1": voice_writes[0], "V2": voice_writes[1],
                         "V3": voice_writes[2], "global": global_writes},
        "loop_frame": loop_frame,
        "loop_offset": loop_offset,
    }


def write_sidstream(path, body, loop, timer_rate, steal_voice, loop_offset):
    flags = 1 if loop else 0
    tr = int(round(timer_rate * 256)) & 0xFFFF
    hdr = struct.pack("<4sBHBII", b"MSS1", flags, tr, steal_voice,
                      loop_offset or 0, len(body))
    with open(path, "wb") as f:
        f.write(hdr + body)


def read_sidstream(path):
    """Shared reader for downstream tools (build_stream_player, packer)."""
    with open(path, "rb") as f:
        data = f.read()
    magic, flags, tr, steal, loop_off, blen = struct.unpack_from(
        "<4sBHBII", data, 0)
    if magic != b"MSS1":
        raise TuneError(f"{path}: not a .sidstream (bad magic)")
    body = data[16:16 + blen]
    if len(body) != blen:
        raise TuneError(f"{path}: truncated body")
    return {
        "loop": bool(flags & 1), "timer_rate": tr / 256.0,
        "steal_voice": steal, "loop_offset": loop_off, "body": body,
    }


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.split("\n\n", 1)[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sid", help="input PSID v2 file")
    ap.add_argument("-o", "--out", help="output .sidstream path "
                    "(default: <input>.sidstream)")
    ap.add_argument("--frames", type=int, help="frames to capture (50 Hz)")
    ap.add_argument("--loop-frame", type=int, default=None,
                    help="frame index to loop back to; omit for one-shot")
    ap.add_argument("--no-loop", action="store_true",
                    help="force one-shot even if the sidecar says loop")
    ap.add_argument("--timer-rate", type=float, default=None,
                    help="VAR_MUSIC_TIMER increments per frame (8.8 fixed)")
    ap.add_argument("--steal-voice", type=int, choices=(0, 1, 2), default=None,
                    help="preferred SFX-steal voice (default 2 = V3)")
    ap.add_argument("--song", type=int, default=None,
                    help="song number (1-based)")
    ap.add_argument("--sidecar", help="JSON sidecar path (default <input>.json)")
    ap.add_argument("--no-capture-init", action="store_true",
                    help="do not fold init-phase SID writes into frame 0")
    ap.add_argument("--allow-io", action="store_true",
                    help="downgrade non-SID I/O writes from error to warning")
    ap.add_argument("--stats-json", help="write stats JSON here")
    ap.add_argument("--dump-frames", help="(debug) write deduped per-frame "
                    "write lists as JSON here")
    args = ap.parse_args()

    sidecar = {}
    sc_path = args.sidecar or args.sid + ".json"
    if os.path.exists(sc_path):
        with open(sc_path) as f:
            sidecar = json.load(f)

    frames = args.frames or sidecar.get("frames")
    if not frames:
        sys.exit("error: --frames required (or 'frames' in the sidecar)")
    loop_frame = args.loop_frame
    if loop_frame is None and not args.no_loop:
        loop_frame = sidecar.get("loop_frame")
    if args.no_loop:
        loop_frame = None
    timer_rate = args.timer_rate
    if timer_rate is None:
        timer_rate = sidecar.get("timer_rate", 0.0)
    steal = args.steal_voice
    if steal is None:
        steal = sidecar.get("steal_voice", 2)

    with open(args.sid, "rb") as f:
        raw = f.read()
    try:
        psid = parse_psid(raw)
        cap = Capture(psid, song=args.song if args.song is not None
                      else sidecar.get("song"))
        per_frame = cap.run(frames, capture_init=not args.no_capture_init)
    except TuneError as e:
        sys.exit(f"error: {e}")

    if cap.io_violations:
        lines = ", ".join(f"${a:04X}×{n}" for a, n in
                          sorted(cap.io_violations.items())[:10])
        msg = (f"tune writes non-SID I/O during init/play: {lines} — "
               "these side effects will not exist on the cart (plan §8.1)")
        if args.allow_io:
            print(f"warning: {msg}", file=sys.stderr)
        else:
            sys.exit(f"error: {msg} (use --allow-io to override)")

    deduped, entry_states, spill = dedup_frames(per_frame)
    if spill["spilled_frames"]:
        print(f"note: {spill['spilled_frames']} frame(s) exceeded "
              f"{MAX_WRITES_PER_RECORD} writes; {spill['spilled_writes']} "
              "write(s) spilled into the following frame (≤20 ms late)",
              file=sys.stderr)
    if args.dump_frames:
        with open(args.dump_frames, "w") as f:
            json.dump(deduped, f)
    if loop_frame is not None and not (0 <= loop_frame < frames):
        sys.exit(f"error: loop frame {loop_frame} outside 0..{frames - 1}")
    try:
        body, loop_offset = serialize(deduped, entry_states, loop_frame)
    except TuneError as e:
        sys.exit(f"error: {e}")

    out = args.out or os.path.splitext(args.sid)[0] + ".sidstream"
    write_sidstream(out, body, loop_frame is not None, timer_rate, steal,
                    loop_offset)

    stats = compute_stats(deduped, body, loop_frame, loop_offset)
    stats["spill"] = spill
    stats["source"] = args.sid
    stats["name"] = psid["name"]
    stats["timer_rate"] = timer_rate
    stats["steal_voice"] = steal
    print(f"Wrote {out}")
    print(f"  {stats['frames']} frames = {stats['seconds']} s, "
          f"body {stats['body_bytes']} B "
          f"({stats['bytes_per_min']} B/min)")
    print(f"  writes: {stats['total_writes']} total, "
          f"max {stats['max_writes_per_frame']}/frame; "
          f"voices {stats['voice_writes']}")
    if loop_frame is not None:
        print(f"  loop: frame {loop_frame} @ body offset {loop_offset}")
    else:
        print("  one-shot (no loop)")
    if args.stats_json:
        with open(args.stats_json, "w") as f:
            json.dump(stats, f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
