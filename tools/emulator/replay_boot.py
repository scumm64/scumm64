#!/usr/bin/env python3
"""
replay_boot.py — a deterministic boot for recordings and replays.

A recording that starts after a free-running boot cannot be reproduced: the
scripts already running when the recorder attaches (their timers, their
random draws) are in no state anchor, and timer/random puzzles then land in
another phase -- MI2's cartographer and his monocle, the laundry rat.  A
VICE snapshot fixes that but pins the build (MAIN's code comes out of the
.vsf).  This module fixes the BOOT instead, so a recording stays a test of
whatever cart is built:

  1. VICE starts halted at reset (`-initbreak reset`): nothing has run.
  2. A breakpoint on the first main-loop entry; there the step-gate is
     armed for the next pass, in the same halted window.
  3. The parked game is stepped forward in fixed chunks of passes; at each
     park, a skippable cutscene/override gets the skip key.  Every decision
     reads game state at a game-chosen pass, so two boots make the same
     decisions at the same passes.
  4. It stops, parked, at gameplay: replay.json "boot_ready" holds, no
     cutscene/override, the room settled for `stable` chunks (and, when the
     game declares one, replay.json "boot_room").

The emulation is deterministic and the only inputs a boot gets are those
skips, so the state at the returned pass is the same on every run of one
cart -- `fingerprint` checks exactly that.

Needs a `make DEBUG_STEP=1` cart (frame-indexed gate) and VICE launched with
`-initbreak reset` plus the remote monitor (see launch_args()).
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import hashlib
import os
import sys
import time
from typing import Optional

sys.path.insert(0, str(TOOLS))
import replay_record as rr          # noqa: E402
import replay_state as rs           # noqa: E402

VM_CUTSCENE_ACTIVE = 0xCFA5
VM_OVERRIDE_ACTIVE = 0xCFA6
KBD_BUF_0, KBD_KEYNUM, KEY_SKIP = 0x0277, 0x00C6, 0x26    # '&' (dbg_keys.s)
DEBUG_RNG_STATE = 0xDFEF


def launch_args() -> list:
    """The VICE arguments a gated boot needs on top of the usual launch."""
    return ["-initbreak", "reset"]


def _halted(client, fn):
    client.begin_tx()
    try:
        rr.halt(client)
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        return fn()
    finally:
        rr.resume(client)
        client.end_tx()


def _state(client, room_addr: int) -> dict:
    def f():
        fl = rr.read_block(client, VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE)
        return {"room": rr.read_block(client, room_addr, room_addr)[0],
                "cut": fl[0], "ovr": fl[1], "ready": rs.boot_ready_halted(client)}
    return _halted(client, f)


class HardPark:
    """Stop the WHOLE machine at the top of a given pass, with a VICE
    breakpoint -- not with the engine's step-gate spin.  A spin park lets the
    raster and music IRQs run on for as long as the tool takes, and MI2's
    intro waits on the music (SC_52's soundKludge loops): two gated boots
    made the same 7 skips and still reached gameplay 8 passes apart.  A
    monitor stop freezes CPU, VIC, CIAs and SID together, so it costs the
    game nothing at all.  Breaks on _dbg_step_frame (called once a pass)
    when perf_loop_count == the target; the MAIN-bytes condition
    (replay_record.main_bank_cond) rejects cart code shadowing the address."""

    def __init__(self, client, lbl: str, prg: Optional[str] = None):
        self.client = client
        self.pc = rr.lookup_addr(lbl, "_dbg_step_frame")
        self.loop_addr = rr.lookup_addr(lbl, "_perf_loop_count")
        kw = {"prg": prg} if prg else {}
        self.main_cond = rr.main_bank_cond(self.pc, **kw)
        self.bp = None

    def _set(self, target: int):
        target &= 0xFFFF
        if self.bp is not None:
            self.client.cmd_collect(f"del {self.bp}", prompts=1, timeout=5.0)
        conds = [f"(@cpu:${self.loop_addr:04x} == ${target & 0xFF:02x})",
                 f"(@cpu:${self.loop_addr + 1:04x} == ${target >> 8:02x})"]
        if self.main_cond:
            conds.insert(0, f"({self.main_cond})")
        cond = conds[0]
        for c in conds[1:]:
            cond = f"({cond} && {c})"
        out = self.client.cmd_collect(f"break exec ${self.pc:04x} if {cond}",
                                      prompts=1, timeout=5.0)
        import re
        m = re.search(rb"BREAK:\s*(\d+)", out)
        if not m:
            raise RuntimeError(f"could not set the park breakpoint: {out!r}")
        self.bp = int(m.group(1))

    def run_to(self, target: int, timeout: float = 120.0) -> int:
        """From a stopped machine: run until the top of pass `target`, stop
        there.  Returns the pass (perf_loop_count) actually stopped at."""
        self._set(target)
        self.client.rxbuf.clear()
        self.client.send("x")
        if self.client.wait_for(rr.BREAK_HIT_RE, timeout=timeout) is None:
            raise RuntimeError(f"pass {target} never reached")
        self.client.wait_for(rr.PROMPT_RE, timeout=5.0)
        self.client.rxbuf.clear()
        self.client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        b = rr.read_block(self.client, self.loop_addr, self.loop_addr + 1)
        return b[0] | (b[1] << 8)

    def release(self):
        """Drop the breakpoint and let the machine run free."""
        if self.bp is not None:
            self.client.cmd_collect(f"del {self.bp}", prompts=1, timeout=5.0)
            self.bp = None
        self.client.send("x")
        self.client.drain(0.1)


def _rd(client, addr: int) -> int:
    return rr.read_block(client, addr, addr)[0]


def gated_boot(client, lbl: str, chunk: int = 8, stable: int = 3,
               timeout: float = 600.0, log=print, prg: Optional[str] = None,
               skip: bool = True) -> dict:
    """The deterministic boot (module docstring), from a machine halted at
    reset.  Returns {"loop", "room", "skips", "park"}: the machine is left
    STOPPED by `park` (a HardPark) at the top of pass `loop`."""
    room_addr = rr.lookup_addr(lbl, "_current_room")
    want_room = rs.replay_facts().get("boot_room")
    park = HardPark(client, lbl, prg)
    loop = park.run_to(1)
    seen, skips, t_end = 0, 0, time.time() + timeout
    while time.time() < t_end:
        room = _rd(client, room_addr)
        cut, ovr = _rd(client, VM_CUTSCENE_ACTIVE), _rd(client, VM_OVERRIDE_ACTIVE)
        ready = rs.boot_ready_halted(client)
        idle = (room and not cut and not ovr and ready
                and (want_room is None or room == want_room))
        seen = seen + 1 if idle else 0
        if seen >= stable:
            log(f"[boot] gameplay at pass {loop} in room {room} ({skips} skip(s))")
            return {"loop": loop, "room": room, "skips": skips, "park": park}
        if skip and (ovr or cut):
            # The skip key at a game-chosen pass: handle_input reads it on
            # this pass, as a player's would (dbg_keys.s '&', a no-op
            # outside a skippable cutscene).
            rr.write_bytes(client, KBD_BUF_0, KEY_SKIP)
            rr.write_bytes(client, KBD_KEYNUM, 1)
            skips += 1
        loop = park.run_to(loop + chunk)
    raise RuntimeError("the gated boot never reached gameplay")


def fingerprint(client) -> str:
    """A digest of the state a replay depends on: the globals, the save-vector
    regions, the VM slot table and the RNG -- for comparing two boots.  The
    machine must be STOPPED (a HardPark): no halt/resume of our own, which
    would let it run on."""
    def f():
        h = hashlib.sha1()
        h.update(bytes(rr.read_block(client, 0xCC20, 0xCE1F)))
        for name, data in sorted(rs.read_regions_halted(client).items()):
            h.update(name.encode() + (data.encode() if isinstance(data, str) else bytes(data)))
        for slot, sid in rs.read_running_scripts_halted(client):
            h.update(bytes([slot, sid]))
        return h
    client.cmd_collect("bank ram", prompts=1, timeout=2.0)
    h = f()
    client.cmd_collect("bank io", prompts=1, timeout=2.0)
    h.update(bytes(rr.read_block(client, DEBUG_RNG_STATE, DEBUG_RNG_STATE)))
    client.cmd_collect("bank ram", prompts=1, timeout=2.0)
    return h.hexdigest()[:16]
