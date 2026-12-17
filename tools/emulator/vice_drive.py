#!/usr/bin/env python3
"""
vice_drive.py — programmatic driver for the SCUMM64 cart running under VICE
3.10 with `-remotemonitor`. Closes the agentic debug loop: `wait-ready`
on boot, `trigger-verb` to fire a SCUMM sentence via the `@` debug hook,
`dump` to read symbolic state, `alive` for crash detection.

Built on top of three input hooks already wired into
`src/game/game.c::handle_input`:

  $0277=$40, $C6=1                         → ui_debug_scene_commit()
  $0277=$23, $C6=1, $0278=slot             → ui_debug_inv_click(slot)
  $0277=$24, $C6=1, $0278=verb             → ui_debug_verb_click(verb)

See `docs/debugging.md` "Agentic Debug Loop" for the workflow this is
designed to automate.

Usage as a library:

    from vice_drive import ViceMonitor, GameDriver, Symbols
    syms = Symbols('src/game.lbl')
    mon  = ViceMonitor()           # connects 127.0.0.1:6510
    drv  = GameDriver(mon, syms)
    drv.wait_ready(expected_room=41)
    drv.trigger_verb('LOOKAT', obj1=324)
    print(drv.dump_state())

Usage as a CLI (run from project root):

    python3 tools/emulator/vice_drive.py alive
    python3 tools/emulator/vice_drive.py wait-ready --room 41
    python3 tools/emulator/vice_drive.py trigger-verb LOOKAT 324
    python3 tools/emulator/vice_drive.py trigger-inv 0
    python3 tools/emulator/vice_drive.py dump
    python3 tools/emulator/vice_drive.py probe                   # read $3F80-$3FFF
    python3 tools/emulator/vice_drive.py reset

`nc -w` always exits 124 against the VICE text monitor (it never closes
the socket from its side); this driver keeps a persistent connection
and parses the prompt explicitly.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import re
import os
import socket
import sys
import time
from pathlib import Path


# ----------------------------------------------------------------------
# Symbol table
# ----------------------------------------------------------------------
class Symbols:
    """Parses cc65's `.lbl` file. Lines look like:
         al 00BD76 ._actor_x
       The leading underscore is cc65's C-symbol prefix.
    """
    _LINE_RE = re.compile(r'^al\s+([0-9a-fA-F]+)\s+\.(\S+)')

    def __init__(self, path):
        self.path = Path(path)
        self.symbols = {}
        if not self.path.exists():
            raise FileNotFoundError(f"label file not found: {path}")
        for line in self.path.read_text().splitlines():
            m = self._LINE_RE.match(line.strip())
            if m:
                self.symbols[m.group(2)] = int(m.group(1), 16)

    def addr(self, name):
        # Try with and without leading underscore (C symbols vs asm exports).
        for key in (name, '_' + name):
            if key in self.symbols:
                return self.symbols[key]
        raise KeyError(f"symbol {name!r} not in {self.path}")

    def has(self, name):
        return name in self.symbols or ('_' + name) in self.symbols


# ----------------------------------------------------------------------
# Monitor connection
# ----------------------------------------------------------------------
class ViceMonitor:
    """Persistent connection to VICE's text remote monitor."""

    _PROMPT = re.compile(rb'\(C:\$[0-9a-fA-F]{4}\)\s*$', re.M)
    _MEM_LINE = re.compile(rb'>C:([0-9a-fA-F]{4})\s+((?:[0-9a-fA-F]{2}\s*)+)')
    _REG_LINE = re.compile(rb'\.;([0-9a-fA-F]{4})\s+([0-9a-fA-F ]+)')

    def __init__(self, host='127.0.0.1', port=6510, settle=0.10, timeout=2.0):
        self.host, self.port = host, port
        self.settle = settle
        self.timeout = timeout
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.setblocking(False)
        # Drain any banner/prompt left over from a previous halt.
        self._drain()
        # VICE remembers the last `bank` setting across connections, so
        # we cannot assume it starts at 'default' — explicitly reset it.
        # `_current_bank` then tracks the bank we last set so that
        # read_range can transparently switch between RAM (for the
        # $4000-$BFFF cc65 CODE/DATA range, which is shadowed by cart
        # ROM whenever the cart is on — ROML at $8000-$9FFF in 8K mode,
        # plus ROMH at $A000-$BFFF in 16K mode) and the CPU view (for
        # I/O at $D000-$DFFF and KERNAL at $E000-$FFFF). See
        # _select_bank_for() for the full rule.
        self.cmd('bank default')
        self._current_bank = 'default'

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    # ------------- low-level command/response ---------------------------

    def _drain(self, settle=None):
        """Read everything currently waiting, return as bytes."""
        time.sleep(settle if settle is not None else self.settle)
        buf = b''
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                chunk = self.sock.recv(8192)
                if not chunk:
                    break
                buf += chunk
                # Stop as soon as we see a prompt at end of buf.
                if self._PROMPT.search(buf):
                    # Allow a small grace window for trailing bytes.
                    time.sleep(0.02)
                    try:
                        buf += self.sock.recv(8192)
                    except (BlockingIOError, OSError):
                        pass
                    break
            except BlockingIOError:
                if buf and self._PROMPT.search(buf):
                    break
                time.sleep(0.02)
        return buf

    def cmd(self, command):
        """Send a command, return raw response bytes.

        VICE's text monitor doesn't pace output cleanly: stale prompt /
        response bytes can sit in the socket from previous commands. We
        flush them before sending the new command, so the response we
        return is unambiguously for `command`.
        """
        self._flush_pending()
        self.sock.sendall(command.encode() + b'\n')
        return self._drain()

    def cmd_nowait(self, command):
        """Fire-and-forget: send a command, don't wait for any prompt.

        Used for commands like `x` (resume) that don't produce a
        response — the CPU resumes and there's nothing to read until
        the *next* command halts again. Trying to drain after `x` just
        burns the whole timeout.
        """
        self._flush_pending()
        self.sock.sendall(command.encode() + b'\n')

    def _flush_pending(self, max_wait=0.05):
        """Read and discard any bytes already waiting on the socket."""
        deadline = time.time() + max_wait
        while time.time() < deadline:
            try:
                chunk = self.sock.recv(8192)
                if not chunk:
                    break
            except BlockingIOError:
                # No more data right now; small wait, then bail.
                time.sleep(0.005)
                try:
                    self.sock.recv(8192)
                except BlockingIOError:
                    return

    # ------------- memory access ---------------------------------------

    def _select_bank_for(self, addr, length):
        """Pick the right monitor bank for a read.

        EasyFlash maps cart ROM over RAM whenever the cart is on:
          - 8K cart mode  ($DE02=$06): ROML at $8000-$9FFF.
          - 16K cart mode ($DE02=$07): ROML at $8000-$9FFF + ROMH at
            $A000-$BFFF.
        ROM calls (and watchpoint halts inside ROM-resident code) leave
        the cart on, so the 'default' bank reading $8000-$BFFF returns
        cart ROM bytes — not the RAM contents the cc65-emitted game
        code actually lives in. 'ram' reads underlying RAM regardless
        of cart state and gives the right values for the entire
        $4000-$BFFF cc65 CODE/DATA region.

        I/O ($D000-$DFFF) needs 'default' so the read goes through the
        CPU's memory config rather than the RAM under it.

        $E000-$FFFF needs 'ram' since the high-RAM reclaim (2026-07-26):
        cc65 BSS lives at $E000 (c64_4000.cfg HIRAM) and the game's
        steady state is KERNAL-out ($01=$35) — but the monitor may halt
        the CPU mid-ROM-call ($01=$37, KERNAL mapped), where 'default'
        would return KERNAL ROM bytes instead of the live BSS values.
        'ram' reads the RAM underneath in every CPU state.

        See docs/debugging.md "_select_bank_for: when cart shadow
        bites" for the gotcha that motivated this.
        """
        end = addr + length - 1
        if 0x4000 <= addr <= 0xBFFF and 0x4000 <= end <= 0xBFFF:
            target = 'ram'
        elif 0xE000 <= addr <= 0xFFFF and 0xE000 <= end <= 0xFFFF:
            target = 'ram'
        else:
            target = 'default'
        if target != self._current_bank:
            self.cmd(f'bank {target}')
            self._current_bank = target

    def read_range(self, addr, length):
        """Return `length` bytes starting at `addr` as a bytes object.

        Parses only the response to the **last** `m` command in the
        buffer — VICE's monitor can replay older output before the new
        response, so we walk lines in reverse and stop at the first
        complete read. This avoids returning stale data from a previous
        command.
        """
        self._select_bank_for(addr, length)
        end = addr + length - 1
        out = self.cmd(f'm {addr:x} {end:x}')
        # Find the start of the most recent `m` response by scanning
        # lines in order and tracking the last block of >C: lines.
        lines = out.splitlines()
        # Walk forward, build a list of contiguous >C: groups.
        groups = []
        cur = []
        for line in lines:
            if self._MEM_LINE.search(line):
                cur.append(line)
            else:
                if cur:
                    groups.append(cur)
                    cur = []
        if cur:
            groups.append(cur)
        if not groups:
            raise IOError(f"no memory data in `m` output: {out!r}")
        last_group = groups[-1]
        data = bytearray()
        for line in last_group:
            m = self._MEM_LINE.search(line)
            if not m:
                continue
            line_addr = int(m.group(1), 16)
            # The hex column is ALWAYS the first 16 tokens; what follows is
            # VICE's ASCII gutter.  _MEM_LINE's `(?:[0-9a-fA-F]{2}\s*)+` does
            # not stop at the column boundary, so a gutter that happens to
            # start with hex-looking letters gets swallowed — and a run with
            # no internal space ("dead", "beef", "cafe") survives .split() as
            # ONE 4-char token, giving `int(tok,16) > 255` and a ValueError
            # deep in the dump.  Bound the row and require 2-char tokens.
            tokens = [t for t in m.group(2).split() if len(t) == 2][:16]
            for i, tok in enumerate(tokens):
                ofs = line_addr - addr + i
                if 0 <= ofs < length:
                    while len(data) <= ofs:
                        data.append(0)
                    data[ofs] = int(tok, 16)
        if len(data) != length:
            raise IOError(f"short read at ${addr:04x}+{length}: got {len(data)} bytes from {last_group!r}")
        return bytes(data)

    def read_byte(self, addr):
        return self.read_range(addr, 1)[0]

    def read_word(self, addr):
        b = self.read_range(addr, 2)
        return b[0] | (b[1] << 8)

    def write_bytes(self, addr, *vals):
        if not vals:
            return
        toks = ' '.join(f'{v & 0xff:02x}' for v in vals)
        self.cmd(f'> {addr:x} {toks}')

    def write_byte(self, addr, val):
        self.write_bytes(addr, val)

    def write_word(self, addr, val):
        self.write_bytes(addr, val & 0xff, (val >> 8) & 0xff)

    # ------------- CPU state -------------------------------------------

    def registers(self):
        """Return a dict with at least 'pc', 'a', 'x', 'y', 'sp', 'cycles'.

        Parses the **last** `.;xxxx` line in the response — the buffer can
        contain stale output from previous commands due to VICE's
        prompt-stream behaviour, and the most recent line is always the
        live one.
        """
        out = self.cmd('r')
        last = None
        for line in out.splitlines():
            m = self._REG_LINE.search(line)
            if m:
                last = m
        if last is None:
            raise IOError(f"could not parse `r` output: {out!r}")
        pc = int(last.group(1), 16)
        cols = last.group(2).split()
        # cols: A X Y SP DDR $01 NV-BDIZC LIN CYC STOPWATCH
        return {
            'pc':  pc,
            'a':   int(cols[0], 16),
            'x':   int(cols[1], 16),
            'y':   int(cols[2], 16),
            'sp':  int(cols[3], 16),
            'cycles': int(cols[-1]) if cols and cols[-1].isdigit() else None,
        }

    def pc(self):
        return self.registers()['pc']

    def reset(self):
        self.cmd('reset 0')

    def keybuf(self, ch):
        """Inject a single ASCII char via the kernel keybuf at $0277/$C6.
        VICE has a `keybuf` monitor command but direct pokes are more
        deterministic; this helper just wraps the two writes."""
        self.write_byte(0x0277, ord(ch))
        self.write_byte(0xC6, 1)


# ----------------------------------------------------------------------
# Game driver
# ----------------------------------------------------------------------
class GameDriver:
    """High-level SCUMM64 actions on top of a ViceMonitor."""

    GLOBAL_BASE = 0xCC20  # Var[N] = $CC20 + N*2

    VERBS = {
        'OPEN':    1, 'CLOSE':   2, 'GIVE':    3, 'TURNON':  4,
        'TURNOFF': 5, 'PUSH':    6, 'PULL':    7, 'USE':     8,
        'LOOKAT':  9, 'WALKTO': 10, 'PICKUP': 11, 'TALKTO': 12,
    }
    VERB_NAME = {v: k for k, v in VERBS.items()}

    BITMAP_LO = 0x2000
    BITMAP_HI = 0x3FFF

    def __init__(self, mon, syms=None):
        self.mon = mon
        self.syms = syms

    # ------------- SCUMM globals --------------------------------------

    def global_addr(self, n):
        return self.GLOBAL_BASE + n * 2

    def read_global(self, n):
        return self.mon.read_word(self.global_addr(n))

    def write_global(self, n, val):
        self.mon.write_word(self.global_addr(n), val)

    # ------------- Hook triggers ---------------------------------------

    def _resolve_verb(self, verb):
        if isinstance(verb, str):
            return self.VERBS[verb.upper()]
        return int(verb)

    def trigger_verb(self, verb, obj1, obj2=0):
        """Poke Var[107..109], inject '@' to fire ui_debug_scene_commit."""
        v = self._resolve_verb(verb)
        self.write_global(107, v)
        self.write_global(108, obj1)
        self.write_global(109, obj2)
        self.mon.write_bytes(0x0277, 0x40)
        self.mon.write_byte(0xC6, 1)

    def trigger_inv_click(self, slot):
        """Inject '#' + slot at $0278 → ui_debug_inv_click(slot)."""
        if not (0 <= slot <= 5):
            raise ValueError(f"slot must be 0..5, got {slot}")
        self.mon.write_bytes(0x0277, 0x23, slot)
        self.mon.write_byte(0xC6, 1)

    def trigger_verb_click(self, verb):
        """Inject '$' + verb_id at $0278 → ui_debug_verb_click(verb)."""
        v = self._resolve_verb(verb)
        if not (1 <= v <= 12):
            raise ValueError(f"verb id must be 1..12, got {v}")
        self.mon.write_bytes(0x0277, 0x24, v)
        self.mon.write_byte(0xC6, 1)

    # ------------- Game state readers ---------------------------------

    def current_room(self):
        return self.mon.read_byte(self.syms.addr('current_room'))

    def actor_pos(self):
        # actor_x / actor_y are signed 16-bit (declared `int`).
        x = self.mon.read_word(self.syms.addr('actor_x'))
        y = self.mon.read_word(self.syms.addr('actor_y'))
        if x >= 0x8000: x -= 0x10000
        if y >= 0x8000: y -= 0x10000
        return (x, y)

    def is_alive(self):
        """Heuristic crash detector. Returns (ok, reason_or_None).

        Note: while a remote-monitor connection is open, VICE *halts*
        the CPU. PC and cycle counts do not advance until the connection
        is closed (auto-resume) or `x` is issued. So "PC unchanged across
        samples" is meaningless under a persistent connection — we only
        flag the unambiguous signal:
          - PC inside bitmap RAM ($2000-$3FFF) → running on garbage,
            certain crash.

        For boot-progression checks (which need the CPU to actually run),
        use `wait_ready()`, which closes and reopens the connection
        between polls.
        """
        pc = self.mon.pc()
        if self.BITMAP_LO <= pc <= self.BITMAP_HI:
            return False, f"PC=${pc:04x} in bitmap RAM ($2000-$3FFF)"
        return True, None

    def vic_in_bitmap_mode(self):
        """True iff $D011 has BMM (bit 5) set without ECM (bit 6)."""
        d011 = self.mon.read_byte(0xD011)
        return bool(d011 & 0x20) and not (d011 & 0x40)

    def wait_ready(self, expected_room=None, timeout=15.0, poll=0.5):
        """Block until cart has reached a playable state.

        VICE halts the CPU while a monitor connection is open, so this
        method **closes and reopens** the connection between polls to
        let the cart actually advance through boot. Each iteration:
          1. Open a fresh connection to the monitor.
          2. Sample current_room, $D011, and PC.
          3. Close the connection (CPU auto-resumes).
          4. Sleep `poll` seconds to let the cart make progress.

        Conditions, all required:
          - PC outside bitmap RAM ($2000-$3FFF)
          - current_room equals `expected_room` (if provided)
          - VIC in legal bitmap mode (BMM set, ECM clear)

        Returns (True, info_dict) on success, (False, reason) on timeout
        or detected crash.
        """
        host, port = self.mon.host, self.mon.port
        deadline = time.time() + timeout
        last_err = "no samples taken yet"
        # Release the existing connection so the cart can boot.
        self.mon.close()
        try:
            while time.time() < deadline:
                time.sleep(poll)
                try:
                    probe = ViceMonitor(host, port)
                except (ConnectionRefusedError, socket.timeout) as e:
                    last_err = f"reconnect failed: {e}"
                    continue
                try:
                    pc = probe.pc()
                    if self.BITMAP_LO <= pc <= self.BITMAP_HI:
                        return False, f"PC=${pc:04x} in bitmap RAM"
                    if self.syms is not None:
                        room = probe.read_byte(self.syms.addr('current_room'))
                    else:
                        room = None
                    d011 = probe.read_byte(0xD011)
                finally:
                    probe.close()
                bitmap_ok = bool(d011 & 0x20) and not (d011 & 0x40)
                room_ok   = expected_room is None or room == expected_room
                if room_ok and bitmap_ok:
                    # Re-open the original monitor for follow-on calls.
                    self.mon = ViceMonitor(host, port)
                    return True, {'room': room, 'pc': pc, 'd011': d011}
                last_err = (
                    f"room={room} (want {expected_room}), "
                    f"d011=${d011:02x} (bitmap_ok={bitmap_ok}), "
                    f"pc=${pc:04x}"
                )
            return False, f"timeout after {timeout}s — last: {last_err}"
        finally:
            # If we returned False, we still need a live connection on self.mon.
            try:
                self.mon.read_byte  # smoke-test attribute access
                # If sock is closed, recreate
                self.mon.sock.getsockname()
            except (AttributeError, OSError):
                self.mon = ViceMonitor(host, port)

    # ------------- Symbolic state dump --------------------------------

    def dump_state(self):
        """Snapshot of the SCUMM dispatch state and ego position."""
        v107 = self.read_global(107)
        v108 = self.read_global(108)
        v109 = self.read_global(109)
        v110 = self.read_global(110)
        v111 = self.read_global(111)
        room = self.current_room()
        ax, ay = self.actor_pos()
        verb = self.VERB_NAME.get(v107 & 0xff, f"?{v107}")
        return {
            'room':            room,
            'actor_xy':        (ax, ay),
            'verb (Var107)':   f"{verb} (#{v107})",
            'obj1 (Var108)':   v108,
            'obj2 (Var109)':   v109,
            'await (Var110)':  v110,
            'verb_remembered (Var111)': v111,
            'pc':              self.mon.pc(),
        }

    # ------------- Probe area helper (item 5 in improvement plan) ------

    def probe_area(self, addr=0x3F80, length=0x80):
        """Read the C-level instrumentation probe area."""
        return self.mon.read_range(addr, length)

    # ------------- Halt-on-write helpers ------------------------------
    # VICE 3.10's `watch store` is unreliable: in this codebase it
    # frequently doesn't halt on real CPU writes (suspected bank-aware
    # quirks for $A000-$BFFF range, plus the auto-resume-on-disconnect
    # path that masks halts when a client closes its socket). For
    # debugging "who wrote this address" questions, polling the address
    # at high frequency over a persistent connection and halting on
    # detection is more deterministic.

    def wait_for_change(self, addr, length=1, timeout=10.0, poll=0.001):
        """Poll `addr..addr+length-1` until its value changes from the
        initial sample, then halt the CPU and return the new value plus
        a snapshot of registers and the 6502 hardware-stack call chain.

        Polls over the existing persistent monitor connection, which
        keeps the CPU halted between samples. We send `x` to resume,
        sleep `poll` seconds, then re-read; if the value has changed,
        the next iteration of the monitor loop will already be halted
        on us (because we're a connected client).

        Returns dict:
          {'changed': True|False,
           'before': bytes, 'after': bytes,
           'registers': {...}, 'stack': [...],
           'iters': int, 'elapsed': float}
        """
        before = self.mon.read_range(addr, length)
        deadline = time.time() + timeout
        iters = 0
        start = time.time()
        while time.time() < deadline:
            iters += 1
            # Resume CPU briefly. We CANNOT close the connection — that
            # triggers auto-resume but loses the connection and risks the
            # accept-queue backlog. Instead: send `x`, the monitor exits,
            # CPU runs, our next command re-enters.
            self.mon.cmd_nowait('x')
            time.sleep(poll)
            after = self.mon.read_range(addr, length)
            if after != before:
                regs = self.mon.registers()
                # 6502 hardware stack: SP+1..$01FF on page 1.
                sp = regs['sp']
                stack_size = 0xFF - sp
                if stack_size > 0:
                    stack_bytes = self.mon.read_range(0x0100 + sp + 1, stack_size)
                    # Return-address pairs (lo, hi) — interpret in pairs.
                    chain = []
                    for i in range(0, stack_size - 1, 2):
                        ret = stack_bytes[i] | (stack_bytes[i+1] << 8)
                        chain.append(ret)
                else:
                    chain = []
                return {
                    'changed': True,
                    'before': before,
                    'after': after,
                    'registers': regs,
                    'stack_chain': chain,
                    'iters': iters,
                    'elapsed': time.time() - start,
                }
        return {
            'changed': False,
            'before': before,
            'after': before,
            'registers': self.mon.registers(),
            'stack_chain': [],
            'iters': iters,
            'elapsed': time.time() - start,
        }

    def wait_for_value(self, addr, target, length=None, timeout=10.0, poll=0.001):
        """Like wait_for_change, but specifically waits for the address
        to take a target value (bytes or int). Useful when you know
        what value the offending write produces."""
        if isinstance(target, int):
            if length is None:
                length = 1
            target_bytes = bytes([(target >> (8*i)) & 0xFF for i in range(length)])
        else:
            target_bytes = bytes(target)
            length = len(target_bytes)
        deadline = time.time() + timeout
        iters = 0
        start = time.time()
        while time.time() < deadline:
            iters += 1
            self.mon.cmd_nowait('x')
            time.sleep(poll)
            current = self.mon.read_range(addr, length)
            if current == target_bytes:
                regs = self.mon.registers()
                return {
                    'matched': True,
                    'value': current,
                    'registers': regs,
                    'iters': iters,
                    'elapsed': time.time() - start,
                }
        return {
            'matched': False,
            'value': self.mon.read_range(addr, length),
            'registers': self.mon.registers(),
            'iters': iters,
            'elapsed': time.time() - start,
        }

    # ------------- Per-frame state-recorder ring ----------------------
    # Layout at $3FE0 (non-visible bitmap RAM tail; the conventional
    # "16-bit-values" sub-region.
    # We avoid $3F80-$3F9F because that's already taken by the per-tick
    # opcode trace, romcall_asm scratch, and FOLLOWCAM_AID).
    #
    #   $3FE0-$3FE1  src_addr  (lo, hi)        — address to snapshot
    #   $3FE2        stride                      — bytes captured per slot
    #   $3FE3        count                       — number of ring slots
    #   $3FE4        index                       — next slot to write (0..count-1)
    #   $3FE5        enabled                     — 0=off, 1=on
    #   $3FE6-$3FE7  frame_counter (lo, hi)      — total ticks seen
    #   $3FE8+       data                        — count * stride bytes
    #
    # The cart-side `probe_ring_tick()` hook (see docs/debugging.md) is
    # called once per game tick and copies `stride` bytes from src_addr
    # into the next ring slot, advancing index and frame_counter. With
    # the layout starting at $3FE0, the data region is $3FE8-$3FFF =
    # 24 bytes (e.g. 16 slots × 1 byte, or 6 slots × 4 bytes).
    RING_CFG_ADDR = 0x3FE0
    RING_DATA_ADDR = 0x3FE8
    RING_MAX_BYTES = 0x18  # 24 bytes of ring data fit in $3FE8-$3FFF

    def setup_ring(self, source_addr, stride=1, count=16, enable=True):
        """Configure the cart's frame-tick state-recorder. Requires the
        cart to be built with `probe_ring_tick()` wired into main loop;
        without it, this just pokes config bytes that nothing reads.

        Returns the resulting layout dict for verification.
        """
        if stride < 1 or stride > 16:
            raise ValueError(f"stride must be 1..16 (got {stride})")
        if count * stride > self.RING_MAX_BYTES:
            raise ValueError(
                f"ring data {count}*{stride}={count*stride} > "
                f"{self.RING_MAX_BYTES} byte budget"
            )
        cfg_bytes = bytes([
            source_addr & 0xFF, (source_addr >> 8) & 0xFF,
            stride, count, 0, 1 if enable else 0, 0, 0,
        ])
        # Disable first to prevent races during setup.
        self.mon.write_byte(self.RING_CFG_ADDR + 5, 0)
        for off, b in enumerate(cfg_bytes):
            self.mon.write_byte(self.RING_CFG_ADDR + off, b)
        # Zero the data region so old samples don't masquerade as fresh.
        for i in range(count * stride):
            self.mon.write_byte(self.RING_DATA_ADDR + i, 0)
        # Enable last.
        if enable:
            self.mon.write_byte(self.RING_CFG_ADDR + 5, 1)
        return {
            'source_addr': source_addr,
            'stride': stride,
            'count': count,
            'enabled': enable,
        }

    def read_ring(self):
        """Read the cart's state-recorder ring. Returns dict with slots
        in chronological order (oldest → newest), the frame counter at
        read time, and the configured source/stride/count. Empty slots
        list means count==0 or the ring is disabled."""
        cfg = self.mon.read_range(self.RING_CFG_ADDR, 8)
        src    = cfg[0] | (cfg[1] << 8)
        stride = cfg[2]
        count  = cfg[3]
        idx    = cfg[4]
        en     = cfg[5]
        fc     = cfg[6] | (cfg[7] << 8)
        if count == 0 or stride == 0:
            return {
                'source_addr': src, 'stride': stride, 'count': count,
                'enabled': bool(en), 'frame_count': fc, 'slots': [],
            }
        data = self.mon.read_range(self.RING_DATA_ADDR, count * stride)
        # `idx` points at the NEXT slot to be written, so the oldest
        # entry is at slot `idx` and the newest at `(idx-1) % count`.
        # If frame_count < count, we've not wrapped — start from slot 0.
        if fc < count:
            start = 0
            valid = fc
        else:
            start = idx
            valid = count
        slots = []
        for i in range(valid):
            si = (start + i) % count
            slots.append(bytes(data[si*stride : (si+1)*stride]))
        return {
            'source_addr': src, 'stride': stride, 'count': count,
            'enabled': bool(en), 'frame_count': fc, 'slots': slots,
        }

    # ------------- Per-room pre-positioning (item 2 in improvement plan)

    @staticmethod
    def _room_dir(room_id, project_root='.'):
        """Find data/rooms/room_NNN_*/ for a given room id (NNN = room_id, zero-padded)."""
        root = Path(project_root) / 'data' / 'rooms'
        prefix = f'room_{room_id:03d}_'
        matches = sorted(root.glob(f'{prefix}*'))
        if not matches:
            raise FileNotFoundError(f"no data/rooms/{prefix}* directory")
        return matches[0]

    # Cart maintains ego's current walkbox at WS_CURRENT_BOX = $CF7D.
    # Pre-positioning that pokes x/y without updating this byte leaves the
    # walking code dereferencing stale walkbox pointers — confirmed crash
    # (PC ends up in bitmap RAM at $2020) when triggering walk-dependent
    # verbs after a pure-xy poke. See test_positions.json schema doc.
    WS_CURRENT_BOX_ADDR = 0xCF7D

    def walk_to_obj(self, obj_id, project_root='.'):
        """Pre-position ego at the registered "next to obj_id" coords from
        the current room's test_positions.json. Returns the entry dict.

        If the entry has a `walkbox` field that is an integer, also poke
        WS_CURRENT_BOX at $CF7D. If `walkbox` is null/missing, only x/y
        get poked and a warning is printed — the cart will likely crash
        on any walk-dependent verb that follows. Populate the field by
        running Guybrush there manually and reading $CF7D.

        Raises FileNotFoundError if no test_positions.json exists for the
        current room, KeyError if the obj_id has no entry.
        """
        room = self.current_room()
        pos_file = self._room_dir(room, project_root) / 'test_positions.json'
        if not pos_file.exists():
            raise FileNotFoundError(
                f"no test_positions.json for room {room} ({pos_file})"
            )
        data = json.loads(pos_file.read_text())
        entry = data.get('objects', {}).get(str(obj_id))
        if entry is None:
            raise KeyError(
                f"obj {obj_id} not in {pos_file} — add an entry to use walk-to-obj"
            )
        self.mon.write_word(self.syms.addr('actor_x'), entry['x'] & 0xFFFF)
        self.mon.write_word(self.syms.addr('actor_y'), entry['y'] & 0xFFFF)
        wb = entry.get('walkbox')
        if isinstance(wb, int):
            self.mon.write_byte(self.WS_CURRENT_BOX_ADDR, wb & 0xFF)
            entry['_walkbox_poked'] = True
        else:
            entry['_walkbox_poked'] = False
            print(
                f"  warning: walkbox missing for obj {obj_id} — pure x/y "
                f"poke without walkbox update WILL crash the cart on "
                f"walk-dependent verbs. Populate `walkbox` in {pos_file}.",
                file=sys.stderr,
            )
        return entry


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def _format_dump(d):
    return '\n'.join(f"  {k:<28}: {v!r}" for k, v in d.items())


def main(argv=None):
    p = argparse.ArgumentParser(description="Drive SCUMM64 via VICE remote monitor.")
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=6510)
    p.add_argument('--lbl',  default='src/game.lbl',
                   help='cc65 label file (default: src/game.lbl)')

    sub = p.add_subparsers(dest='cmd', required=True)

    sub.add_parser('alive', help='check whether cart is still running')
    sub.add_parser('dump',  help='symbolic dump of SCUMM dispatch state')
    sub.add_parser('reset', help='reset the C64')
    sub.add_parser('probe', help='read probe area $3F80-$3FFF')

    s = sub.add_parser('screenshot', help='save a PNG of the VICE GTK window')
    s.add_argument('path')

    s = sub.add_parser('wait-ready', help='block until cart is in expected state')
    s.add_argument('--room', type=int)
    s.add_argument('--timeout', type=float, default=15.0)

    s = sub.add_parser('trigger-verb',
                       help='poke Var[107..109] and fire SC_004 via @ hook')
    s.add_argument('verb', help='verb name (OPEN, LOOKAT, ...) or id 1..12')
    s.add_argument('obj1', type=int, help='primary object SCUMM id')
    s.add_argument('--obj2', type=int, default=0,
                   help='secondary object id (USE WITH / GIVE)')

    s = sub.add_parser('trigger-inv', help='click an inventory slot (0..5)')
    s.add_argument('slot', type=int)

    s = sub.add_parser('trigger-verb-click',
                       help='click a verb button (1..12 or name)')
    s.add_argument('verb')

    s = sub.add_parser('walk-to-obj',
                       help='pre-position ego per data/rooms/.../test_positions.json')
    s.add_argument('obj_id', type=int)

    s = sub.add_parser('wait-change',
                       help='poll an address until value changes; dump regs + stack chain')
    s.add_argument('addr', help='hex address')
    s.add_argument('--length', type=int, default=1)
    s.add_argument('--timeout', type=float, default=10.0)
    s.add_argument('--poll',    type=float, default=0.001,
                   help='resume-and-resample interval, seconds')

    s = sub.add_parser('wait-value',
                       help='poll until an address holds a target value')
    s.add_argument('addr',  help='hex address')
    s.add_argument('value', help='hex value (e.g. 7f or 0144 for word)')
    s.add_argument('--length', type=int, default=None,
                   help='bytes (default: derived from value width)')
    s.add_argument('--timeout', type=float, default=10.0)
    s.add_argument('--poll',    type=float, default=0.001)

    s = sub.add_parser('ring-setup',
                       help='configure cart frame-tick state-recorder ring')
    s.add_argument('source_addr', help='hex addr to snapshot each tick')
    s.add_argument('--stride', type=int, default=1, help='bytes per slot (1..16)')
    s.add_argument('--count',  type=int, default=16, help='number of ring slots')
    s.add_argument('--disable', action='store_true', help='set enabled=0 instead of 1')

    sub.add_parser('ring-read', help='read cart frame-tick ring buffer')

    s = sub.add_parser('peek',  help='read a memory range')
    s.add_argument('addr', help='hex address, e.g. CCF6')
    s.add_argument('length', type=int, nargs='?', default=1)

    s = sub.add_parser('poke', help='write bytes to memory')
    s.add_argument('addr', help='hex address')
    s.add_argument('bytes', nargs='+', help='hex bytes')

    args = p.parse_args(argv)

    try:
        mon = ViceMonitor(args.host, args.port)
    except (ConnectionRefusedError, socket.timeout) as e:
        print(f"could not connect to VICE monitor at {args.host}:{args.port}: {e}",
              file=sys.stderr)
        return 2

    try:
        syms = Symbols(args.lbl) if Path(args.lbl).exists() else None
    except Exception as e:
        print(f"warning: could not load symbols from {args.lbl}: {e}",
              file=sys.stderr)
        syms = None

    drv = GameDriver(mon, syms)

    if args.cmd == 'alive':
        ok, why = drv.is_alive()
        if ok:
            regs = mon.registers()
            print(f"alive  PC=${regs['pc']:04x}  cycles={regs['cycles']}")
            return 0
        print(f"CRASHED: {why}", file=sys.stderr)
        return 1

    if args.cmd == 'dump':
        print(_format_dump(drv.dump_state()))
        return 0

    if args.cmd == 'reset':
        mon.reset()
        return 0

    if args.cmd == 'screenshot':
        import subprocess
        from vice_env import display_env
        xenv = display_env('vice_drive')
        wid = subprocess.check_output(
            ['xdotool', 'search', '--name', 'VICE'], env=xenv,
        ).decode().split()
        if not wid:
            print("no VICE window found", file=sys.stderr)
            return 1
        # Pick the window belonging to the emulator we are TALKING to.  With a
        # second VICE up (the common case while testing a new build beside a
        # running session) the old `wid[-1]` silently grabbed the other one —
        # a screenshot of a different machine's screen presented as evidence
        # for this one.  Match on the pid whose command line carries our
        # monitor port; fall back to the old guess only when nothing matches.
        target = None
        for d in os.listdir('/proc'):
            if not d.isdigit():
                continue
            try:
                cmd = open(f'/proc/{d}/cmdline', 'rb').read().decode(errors='replace')
            except OSError:
                continue
            # argv[0] must BE an x64 binary, not merely mention one: the
            # shell wrapper that launched VICE carries the whole command line
            # (port included) in its own cmdline, matches first, and then owns
            # no window -- which drops us into the fallback that this block
            # exists to avoid.
            argv0 = cmd.split('\0', 1)[0]
            if os.path.basename(argv0).startswith('x64') and f':{args.port}' in cmd:
                target = d
                break
        chosen = wid[-1]
        if target:
            for w in wid:
                try:
                    wpid = subprocess.check_output(
                        ['xdotool', 'getwindowpid', w], env=xenv,
                    ).decode().strip()
                except subprocess.CalledProcessError:
                    continue
                if wpid == target:
                    chosen = w
                    break
            else:
                print(f"warning: no window for the VICE on port {args.port}; "
                      f"capturing {chosen} instead", file=sys.stderr)
        rc = subprocess.call(
            ['import', '-window', chosen, args.path],
            env=xenv,
        )
        if rc != 0:
            print(f"import failed: rc={rc}", file=sys.stderr)
            return 1
        print(f"saved {args.path}")
        return 0

    if args.cmd == 'probe':
        data = drv.probe_area()
        print(f"$3F80-$3FFF ({len(data)} bytes):")
        for i in range(0, len(data), 16):
            row = data[i:i+16]
            hexpart = ' '.join(f'{b:02x}' for b in row)
            print(f"  ${0x3F80+i:04x}  {hexpart}")
        return 0

    if args.cmd == 'wait-ready':
        ok, info = drv.wait_ready(expected_room=args.room, timeout=args.timeout)
        if ok:
            print(f"ready: {info}")
            return 0
        print(f"NOT READY: {info}", file=sys.stderr)
        return 1

    if args.cmd == 'trigger-verb':
        drv.trigger_verb(args.verb, args.obj1, args.obj2)
        print(f"fired: verb={args.verb} obj1={args.obj1} obj2={args.obj2}")
        return 0

    if args.cmd == 'trigger-inv':
        drv.trigger_inv_click(args.slot)
        print(f"fired: inv-click slot {args.slot}")
        return 0

    if args.cmd == 'trigger-verb-click':
        drv.trigger_verb_click(args.verb)
        print(f"fired: verb-button-click {args.verb}")
        return 0

    if args.cmd == 'walk-to-obj':
        try:
            entry = drv.walk_to_obj(args.obj_id)
        except (FileNotFoundError, KeyError) as e:
            print(f"walk-to-obj failed: {e}", file=sys.stderr)
            return 1
        print(f"ego placed at ({entry['x']}, {entry['y']}): {entry.get('_note', '')}")
        return 0

    if args.cmd == 'wait-change':
        addr = int(args.addr, 16)
        result = drv.wait_for_change(addr, length=args.length,
                                     timeout=args.timeout, poll=args.poll)
        if result['changed']:
            r = result['registers']
            before_hex = result['before'].hex()
            after_hex  = result['after'].hex()
            print(f"CHANGED at iter {result['iters']} ({result['elapsed']:.2f}s):"
                  f"  ${addr:04x}: {before_hex} → {after_hex}")
            print(f"  PC=${r['pc']:04x}  A=${r['a']:02x}  X=${r['x']:02x}  "
                  f"Y=${r['y']:02x}  SP=${r['sp']:02x}")
            chain = result['stack_chain']
            if chain:
                print(f"  return chain (top→bottom, {len(chain)} entries):")
                for ret in chain[:8]:
                    # JSR pushes (PC-1)hi, (PC-1)lo so the actual return is +1.
                    print(f"    ${ret:04x}  (caller likely ${(ret+1) & 0xFFFF:04x})")
            return 0
        print(f"NO CHANGE in {result['elapsed']:.2f}s ({result['iters']} samples). "
              f"value still {result['before'].hex()}", file=sys.stderr)
        return 1

    if args.cmd == 'ring-setup':
        addr = int(args.source_addr, 16)
        info = drv.setup_ring(addr, stride=args.stride, count=args.count,
                              enable=not args.disable)
        print(f"ring configured: src=${info['source_addr']:04x}  "
              f"stride={info['stride']}  count={info['count']}  "
              f"enabled={info['enabled']}")
        if not info['enabled']:
            print("  note: cart-side probe_ring_tick() must be wired into "
                  "main loop for the ring to fill — see docs/debugging.md.")
        return 0

    if args.cmd == 'ring-read':
        ring = drv.read_ring()
        print(f"ring config: src=${ring['source_addr']:04x}  "
              f"stride={ring['stride']}  count={ring['count']}  "
              f"enabled={ring['enabled']}  frame_count={ring['frame_count']}")
        if not ring['slots']:
            print("  (no slots — ring empty / not yet ticked / cart hook "
                  "not wired)")
            return 0
        print(f"  slots (oldest → newest, {len(ring['slots'])} valid):")
        for i, slot in enumerate(ring['slots']):
            print(f"    [{i:2d}]  {slot.hex()}")
        return 0

    if args.cmd == 'wait-value':
        addr = int(args.addr, 16)
        # Try to derive width from value string if --length not given.
        if args.length is None:
            args.length = max(1, (len(args.value) + 1) // 2)
        target = int(args.value, 16)
        result = drv.wait_for_value(addr, target, length=args.length,
                                    timeout=args.timeout, poll=args.poll)
        if result['matched']:
            r = result['registers']
            print(f"MATCHED at iter {result['iters']} ({result['elapsed']:.2f}s):"
                  f"  ${addr:04x} = {result['value'].hex()}")
            print(f"  PC=${r['pc']:04x}  SP=${r['sp']:02x}")
            return 0
        print(f"NO MATCH in {result['elapsed']:.2f}s ({result['iters']} samples). "
              f"current value {result['value'].hex()}", file=sys.stderr)
        return 1

    if args.cmd == 'peek':
        addr = int(args.addr, 16)
        data = mon.read_range(addr, args.length)
        if args.length == 1:
            print(f"${addr:04x}: {data[0]:02x}")
        else:
            print(f"${addr:04x}: {' '.join(f'{b:02x}' for b in data)}")
        return 0

    if args.cmd == 'poke':
        addr = int(args.addr, 16)
        vals = [int(b, 16) for b in args.bytes]
        mon.write_bytes(addr, *vals)
        print(f"poke ${addr:04x} <- {' '.join(f'{v:02x}' for v in vals)}")
        return 0

    return 1


if __name__ == '__main__':
    sys.exit(main())
