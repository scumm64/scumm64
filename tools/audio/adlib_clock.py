#!/usr/bin/env python3
"""Player_AD's music clock, as a tick -> seconds map (Loom plan M8.2).

The SID pipeline places every AdLib event on the 50 Hz frame grid from its
file tick `t`.  For MI1-style games that is one constant rate taken from the
header, `generate_sid_tune.music_tick_hz(ticks)` = 472 * ticks / 128 units/s
(ScummVM players/player_ad.cpp: a 472 Hz callback adds `_musicTicks` to a
timer and steps once per 256; each delay waits `delta >> 1` steps).  Games
that declare nothing keep exactly that code path, so their output does not
move by a byte.

Loom (game.json `dialect.adlib_clock: "loom"`) runs the same player with
three Loom-only branches (player_ad.cpp:460-563):
  - timer limit 473 instead of 256;
  - `_musicTicks = header ticks * 2`;
  - each delay waits `delta >> 2` steps;
  - meta event 81 sets `_musicTicks = 0x73000 / timing` mid-song.
Nearly every Loom track opens with a tempo event that replaces the doubled
header value, so most tracks end up within ~10% of the MI1 clock; a few do
not (SO_20 runs 2.6x faster than the MI1 clock gives it, SO_19 1.4x).

Times are taken from the raw tick `t` (as the existing pipeline does for MI1),
piecewise-linear between tempo events.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
from bisect import bisect_right
import json
from pathlib import Path
from typing import Dict, Optional

PLAYER_HZ = 472.0           # Player_AD callback rate (player_ad.cpp)
FRAME_HZ = 50               # the C64 player's frame rate
LEAD_STEPS = 40             # Player_AD's implicit first delay, in steps

# Per-dialect clock parameters: (timer limit, header-ticks multiplier,
# delay shift).  "mi1" is the default and documents the constant rate.
CLOCKS = {
    "mi1": (256, 1, 1),
    "loom": (473, 2, 2),
}


def game_clock(start: Path) -> Optional[str]:
    """The `dialect.adlib_clock` declared by the game.json above `start`
    (a sound's AD.dmp or IR path), else None (the default clock)."""
    for p in [Path(start)] + list(Path(start).parents):
        gj = p / "game.json"
        if gj.exists():
            return json.loads(gj.read_text()).get("dialect", {}).get("adlib_clock")
    return None


def _tempo_ticks(e: Dict) -> Optional[int]:
    """`_musicTicks` set by a tempo meta event (type 81), or None.  The IR's
    `data` excludes the length byte; ScummVM reads timing = cur+2 | cur+1<<8
    with cur on the length byte, i.e. data[1] | data[0] << 8."""
    if e.get("type") != "meta" or e.get("meta_type") != 81:
        return None
    b = bytes.fromhex(e.get("data") or "")
    if len(b) < 2:
        return None
    timing = b[1] | (b[0] << 8)
    return (0x73000 // timing) if timing else None


class Clock:
    """Tick -> seconds for one AdLib IR.  Only built for a declared clock;
    callers keep their constant-rate code for the default."""

    def __init__(self, ir: Dict, kind: str):
        limit, mult, shift = CLOCKS[kind]
        self.kind = kind
        self._unit = limit / (PLAYER_HZ * (1 << shift))   # seconds per tick at _musicTicks=1
        ticks = ir["header"]["ticks"] * mult
        self.t0 = [0]
        self.s0 = [0.0]
        self.spu = [self._unit / ticks]
        # Player_AD opens with `_nextEventTimer = 40` STEPS (player_ad.cpp:455)
        # while the IR stores that lead-in as 40 file ticks; under a shift of
        # 2 those ticks are 10 steps, so every event after it is 30 steps late
        # on the tick clock.  Measured against the step-exact reference player
        # (adlib_music_render.Player): -3% on the short jingles without this.
        self.lead = (LEAD_STEPS - (LEAD_STEPS >> shift)) * limit / (PLAYER_HZ * ticks)
        for e in sorted((e for e in ir["events"] if _tempo_ticks(e)),
                        key=lambda e: e["t"]):
            t = e["t"]
            s = self.sec(t) - (self.lead if t >= LEAD_STEPS else 0.0)
            if t == self.t0[-1]:
                self.spu[-1] = self._unit / _tempo_ticks(e)
            else:
                self.t0.append(t)
                self.s0.append(s)
                self.spu.append(self._unit / _tempo_ticks(e))

    def sec(self, t: float) -> float:
        i = bisect_right(self.t0, t) - 1
        s = self.s0[i] + (t - self.t0[i]) * self.spu[i]
        return s + self.lead if t >= LEAD_STEPS else s

    def frame(self, t: float) -> int:
        return int(round(self.sec(t) * FRAME_HZ))

    def steps_per_sec(self, t: float = 0) -> float:
        """Player_AD steps per second at tick t: 472 * _musicTicks / limit."""
        i = bisect_right(self.t0, t) - 1
        limit = CLOCKS[self.kind][0]
        return PLAYER_HZ * (self._unit / self.spu[i]) / limit


def clock_of(ir: Dict) -> Optional[Clock]:
    """The IR's declared clock (music_curation.load_ir tags `adlib_clock`),
    or None for the default constant rate.  Build it once per IR at the call
    site; it is not cached on the IR, which callers may serialise."""
    kind = ir.get("adlib_clock")
    if not kind or kind == "mi1":
        return None
    return Clock(ir, kind)
