#!/usr/bin/env python3
"""
replay_record.py — record high-level UI events from a live SCUMM64 session.

Installs PC breakpoints at the stable labeled UI commit entry points
in ui.c:

    _ui_commit_scene_click(u16 obj_id)      — every scene-click
    _ui_set_verb(u8 verb)                   — every verb-button click
    _ui_commit_dialogue_choice(u8 index)    — every dialogue-option click

On each hit, snapshots the function's arg (from A/X registers) plus
SCUMM Var[107..110], current room, full-world cursor (VIRT_MOUSE Var[72]/Var[112])
and the music timer (Var[14]) as a monotonic `t`.  For dialogue hits it
also reads the dlg-state block ($02DA..$02E8) to resolve the selected
index into the option's verb_id/msg_id.  The dialogue helper is optional:
if it isn't in the .lbl (older engine build), dialogue clicks aren't
recorded and a warning is printed.

Also written: <output>.state.json, the build-portable STATE
ANCHOR replay_play.py restores before dispatching (see replay_state.py); per
event `inv`, `obj_changes` (+ `obj_base` once) and `frames` (CIA1 TB game
clock) for state scoring and retry budgets; and a final `end` event on
Ctrl-C holding the expected end state.

Output: JSONL, one line per event, e.g.:

    {"kind":"verb","verb":9,"t":12345,"room":38,"cur":[80,120],...}
    {"kind":"scene","obj":42,"v107":9,"v108":42,"v109":0,"v110":0,...}
    {"kind":"dialogue","dlg_index":2,"verb":7,"msg_id":254,"t":12345,...,
     "item":8,"prompt":8,"turn":"opponent","dyn_text":"How appropriate.  You fight like a cow."}
    every event: "progress": {"insult":[1,4,8],"retort":[8]}  (game.json
    "replay.progress_bits" -- the bit-var progress the object yardstick
    cannot see; a dialogue choice on a state-built menu also carries the
    option's item index / text, the insult it answered and whose turn it was)

KNOWN follow-ups (add when a real scenario forces the issue):

1. Inventory-grid clicks.  RESOLVED: ui_handle_click now
   delegates its inventory branch to a labeled ui_commit_inv_click(row)
   helper, and we break on _ui_commit_inv_click to emit "inv" events
   {"kind":"inv","slot":row,"obj":<Var[134+row]>}.  This was required to
   replay an inventory→scene combine (e.g. USE meat WITH petal): the
   inventory click is the only place SC_008 sets the USE_WITH sentinel
   (Var[110]), which can't be faithfully reconstructed by poking the
   sentence vars from the later scene-click snapshot.

2. Boot-state sync in the replayer.  tools/emulator/replay_play.py anchors
   replay timing on `music_timer` at the moment it starts dispatching,
   not on the recorded `t` of the first event.  That's fine if both
   record and replay start from cold boot in roughly the same window,
   but a scenario that needs the game in an exact pre-event state
   should add a "wait until music_timer >= events[0].t" gate before
   event 1 in replay_play.py.

Why not `watch store $cc4c`?
    tools/emulator/vice_drive.py:524 warns that VICE 3.10's `watch store` is
    unreliable in this codebase.  PC `break` is the reliable path.

Usage:
    # terminal 1
    python3 tools/emulator/vice_proxy.py
    # terminal 2 — launch x64sc with -remotemonitor (or +remotemonitor)
    # terminal 3
    python3 tools/emulator/replay_record.py scenarios/foo.jsonl
    # play, Ctrl-C when done.  Add --debug to tee VICE traffic to stderr.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import argparse
import json
import os
import re
import select
import socket
import signal
import sys
import time
from typing import Optional

sys.path.insert(0, str(TOOLS))
from vice_proxy import tune_socket, quickack


PROXY_DEFAULT = ("127.0.0.1", 6511)
# replay_play.py --launch runs its own VICE + proxy on these instead, so a
# recorder started afterwards (--keep) finds them when the default is dead.
PROXY_LAUNCHED = ("127.0.0.1", 7112)


def _check_is_proxy(c: "ProxyClient", host: str, port: int) -> None:
    """Abort when the listener is VICE's own monitor, not vice_proxy.py.

    A VICE whose monitor came up on the proxy's port (x64sc
    listening on 6511, no proxy running) answers BEGIN_TX with `ERROR --
    Wrong syntax`, and everything after that is off by one prompt: the
    condition check "fails", and the breakpoint install reads a register
    dump where it expects `BREAK: n`."""
    c.send("BEGIN_TX")
    out = c.drain(0.3)
    if b"Wrong syntax" in out:
        sys.exit(f"{host}:{port} is VICE's own monitor, not tools/emulator/vice_proxy.py "
                 f"(it rejected BEGIN_TX).  Run the proxy against it -- "
                 f"`python3 tools/emulator/vice_proxy.py --upstream {host}:{port} --listen "
                 f"{port + 1}` -- and pass --port {port + 1}; or launch VICE with "
                 f"-remotemonitoraddress 127.0.0.1:6510 and the proxy with no "
                 f"arguments.")
    c.send("END_TX")
    c.drain(0.1)


def connect_proxy(host: str, port: int, debug: bool = False) -> "ProxyClient":
    """ProxyClient on (host, port); when that is the default and nothing
    listens there, fall back to the proxy replay_play.py --launch starts."""
    try:
        c = ProxyClient(host, port, debug=debug)
        _check_is_proxy(c, host, port)
        return c
    except OSError as e:
        if (host, port) == PROXY_DEFAULT:
            # --launch steps its ports by 10 when a pair is busy
            for lp in range(PROXY_LAUNCHED[1], PROXY_LAUNCHED[1] + 80, 10):
                try:
                    c = ProxyClient(PROXY_LAUNCHED[0], lp, debug=debug)
                    print(f"[proxy] nothing on {host}:{port}; using the proxy "
                          f"replay_play.py --launch left on port {lp}", flush=True)
                    return c
                except OSError:
                    continue
        sys.exit(f"cannot reach a VICE proxy on {host}:{port} ({e}).  Start one "
                 f"with `python3 tools/emulator/vice_proxy.py` next to a VICE launched with "
                 f"-remotemonitor, or use the one replay_play.py --launch --keep "
                 f"leaves on port {PROXY_LAUNCHED[1]} (--port {PROXY_LAUNCHED[1]})")
# Path defaults are REPO-ROOT relative, resolved here so the tools work from
# any cwd (running from src/ used to make every default point nowhere, and
# with --launch VICE's own error was swallowed too).
REPO_ROOT = str(ROOT)
LBL_DEFAULT = os.path.join(REPO_ROOT, "src", "game.lbl")

GLOBALS_BASE = 0xCC20
VAR_TIMER = GLOBALS_BASE + 2 * 14   # $CC3C  music timer (monotonic tick)
VAR_107 = GLOBALS_BASE + 2 * 107    # $CCF6  verb
VAR_108 = GLOBALS_BASE + 2 * 108    # $CCF8  obj1
VAR_109 = GLOBALS_BASE + 2 * 109    # $CCFA  obj2
VAR_110 = GLOBALS_BASE + 2 * 110    # $CCFC  awaiting-target
VAR_134 = GLOBALS_BASE + 2 * 134    # $CD2C  inventory window slot 0 (Var[134..139])
VAR_VMX = GLOBALS_BASE + 2 * 72     # $CCB0  VIRT_MOUSE_X (scroll-adjusted;
                                    #   romcall.h VAR_VIRT_MOUSE_X_SLOT)
VAR_VMY = GLOBALS_BASE + 2 * 112    # $CD00  VIRT_MOUSE_Y (VAR_VIRT_MOUSE_Y_SLOT)
# SCUMM cursor-visibility and input-enable refcounts (game_limits.h
# GS_CURSORSTATE_ADDR / GS_USERPUT_ADDR; MI1 Var[52] / Var[53]).  "On" is the
# engine's signed test: (lo - 1) < 127.  A conversation turns the cursor OFF
# between the menu and its last line, so these are what tell a replayer that
# the player's next click waited for the talking to end
# (the alley, Fester).
VAR_CURSORSTATE = GLOBALS_BASE + 2 * 52    # $CC88
VAR_USERPUT     = GLOBALS_BASE + 2 * 53    # $CC8A
# VAR_VERB_SCRIPT (Var[32]): the script that owns clicks.  A conversation
# installs its own (MI1: 14) for its whole duration and restores the room's
# at the end, while the engine's cursor/userput invariant keeps the cursor
# visible outside cutscenes -- so THIS, not the cursor, is what says "the
# player could not act yet" between a dialogue's last choice and its last
# line (the alley).  Recorded per event; the replayer requires
# the live value to match before firing.
VAR_VERB_SCRIPT = GLOBALS_BASE + 2 * 32    # $CC60


def refcount_on(lo: int) -> bool:
    return ((lo - 1) & 0xFF) < 127

# Dialogue-state block (src/game/dialogue.h, DLG_STATE_BASE = $02DA):
#   +0 dlg_mode  +1 dlg_count  +2..+7 dlg_choice_ids[6]
#   +8..+13 dlg_msg_ids[6]     +14 dlg_selected
DLG_STATE_LO = 0x02DA
DLG_STATE_HI = 0x02E8

# Interactivity flags (romcall.h) — recorded per event so the replayer can
# tell normal gameplay (must be interactive to fire) from an interactive
# cutscene/override (e.g. SC_120 world map; must NOT be skipped).
VM_CUTSCENE_ACTIVE = 0xCFA5
VM_OVERRIDE_ACTIVE = 0xCFA6

# DEBUG_RNG's xorshift8 state (vm_rom.c, Makefile "Deterministic RNG for
# replay").  The triple (1,1,2) is full-period 255 and never yields 0, so this
# single byte IS the position in the random stream.  Recorded per event so a
# replay can tell -- and with --rng-sync, correct -- a stream that has drifted:
# the boot/intro phase is NOT step-gated, so how many draws happen before the
# first event is a function of socket latency, and from then on every
# getRandomNr in the game answers differently.  That is what makes a recording
# of a timed, randomly-scheduled event (the Scumm Bar cook leaving the kitchen)
# fail to replay.  Reads need the monitor's `io` bank; see snapshot().
DEBUG_RNG_STATE = 0xDFEF

PROMPT_RE = re.compile(rb"\(C:\$[0-9a-fA-F]{4}\)")
# VICE break-hit format (PC lives *inside* the parens):
#   #1 (Stop on exec 7657)  100/$064, 46/$2e
# (cf. docs/debugging.md:273, tools/emulator/watch_room_writes.py:38)
BREAK_HIT_RE = re.compile(
    rb"#(\d+)\s+\(Stop on\s+exec\s+([0-9a-fA-F]+)\)", re.IGNORECASE
)
# Any checkpoint hit, exec or store — BREAK_HIT_RE is exec-only and the
# condition self-test below arms a `watch store`.
ANY_HIT_RE = re.compile(rb"#(\d+)\s+\(Stop on\s+\w+", re.IGNORECASE)
MEM_LINE_RE = re.compile(rb">C:([0-9a-fA-F]{4})\s+((?:[0-9a-fA-F]{2}\s+){1,16})")
# VICE's checkpoint-hit message already carries the registers and a free-running
# cycle counter, e.g.
#   #1 (Stop on  exec 82a9)  209/$0d1,  60/$3c
#   .C:82a9  4C BB 82  JMP $82BB  - A:00 X:00 Y:01 SP:ee ..-B.IZ.  319305291
# so the recorder can decide whether a hit is worth a snapshot without issuing
# a single extra monitor command.
HIT_REGS_RE = re.compile(
    rb"A:([0-9a-fA-F]{2})\s+X:([0-9a-fA-F]{2})\s+Y:([0-9a-fA-F]{2}).*?(\d{6,})",
    re.DOTALL)
# The same line also shows the bytes actually present at the PC:
#   .C:836e  20 A5 BE    JSR $BEA5   - A:02 X:00 ...
# which is how a false hit is spotted: see is_false_hit().
HIT_CODE_RE = re.compile(rb"\.C:([0-9a-fA-F]{4})\s+((?:[0-9A-F]{2} )+)")
REG_LINE_RE = re.compile(rb"\.;([0-9a-fA-F]{4})\s+([0-9a-fA-F ]+)")


# ---------- proxy client ---------------------------------------------------


class ProxyClient:
    def __init__(self, host: str, port: int, debug: bool = False):
        self.sock = socket.create_connection((host, port), timeout=10.0)
        tune_socket(self.sock)   # Nagle + delayed ACK = ~40 ms/command: vice_proxy.py
        self.sock.settimeout(0.05)
        self.rxbuf = bytearray()
        self.debug = debug

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def send(self, text: str) -> None:
        if not text.endswith("\n"):
            text += "\n"
        if self.debug:
            sys.stderr.write(f"\x1b[36m>>> {text!r}\x1b[0m\n")
            sys.stderr.flush()
        self.sock.sendall(text.encode())

    def begin_tx(self) -> None:
        self.send("BEGIN_TX")

    def end_tx(self) -> None:
        self.send("END_TX")

    def drain(self, max_seconds: float = 0.02) -> bytes:
        """Read whatever VICE has sent, waiting at most `max_seconds` for the
        FIRST byte and then taking everything already buffered.

        The old version looped on a socket with a 50 ms timeout, so it paid a
        full blocking recv on every call even when the answer had already
        arrived — ~50 ms per monitor command, ~0.4 s per snapshot, with the
        emulator halted for all of it.  That is what made recording crawl: a
        measured ONE main-loop iteration per four seconds of wall clock.
        """
        deadline = time.time() + max_seconds
        out = bytearray()
        first = True
        while True:
            wait = max(0.0, deadline - time.time()) if first else 0.0
            try:
                ready, _, _ = select.select([self.sock], [], [], wait)
            except (OSError, ValueError):
                break
            if not ready:
                break
            try:
                chunk = self.sock.recv(8192)
            except (socket.timeout, BlockingIOError):
                break
            quickack(self.sock)
            if not chunk:
                raise ConnectionError("proxy closed")
            out += chunk
            first = False
        if out and self.debug:
            sys.stderr.write(f"\x1b[33m<<< {bytes(out)!r}\x1b[0m\n")
            sys.stderr.flush()
        self.rxbuf += out
        return bytes(out)

    def wait_for(self, pattern: re.Pattern, timeout: float = 30.0) -> Optional[re.Match]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            m = pattern.search(self.rxbuf)
            if m:
                return m
            self.drain(0.05)
        return None

    def cmd_collect(self, command: str, prompts: int = 1, timeout: float = 5.0) -> bytes:
        """Send a command, return everything VICE emits up through `prompts`
        monitor prompts after the send."""
        mark = len(self.rxbuf)
        self.send(command)
        deadline = time.time() + timeout
        while True:
            # Check BEFORE draining: with prompts=0 (resume) there is nothing
            # to wait for, and the old order burned a 50 ms drain anyway.
            if len(PROMPT_RE.findall(bytes(self.rxbuf[mark:]))) >= prompts:
                break
            left = deadline - time.time()
            if left <= 0:
                break
            self.drain(min(0.05, left))
        return bytes(self.rxbuf[mark:])

    def consume_through(self, pattern: re.Pattern) -> None:
        """Drop everything in rxbuf up through the end of the next `pattern` match."""
        m = pattern.search(self.rxbuf)
        if m:
            del self.rxbuf[: m.end()]


# ---------- halted-window primitives (shared with replay_play.py) ----------


def halt(client: ProxyClient) -> None:
    """Force VICE into the monitor (so subsequent reads/writes are atomic)."""
    client.cmd_collect("r", prompts=2, timeout=5.0)


# --gated-boot: the machine is held stopped (replay_boot.HardPark) from the
# end of the deterministic boot until the recorder is fully set up, so no
# input can slip in unrecorded.  resume() is then a no-op; main() lets go.
HOLD = False


def resume(client: ProxyClient) -> None:
    if HOLD:
        return
    client.cmd_collect("x", prompts=0, timeout=0.2)


def write_bytes(client: ProxyClient, addr: int, *values: int) -> None:
    payload = " ".join(f"{v & 0xff:02x}" for v in values)
    client.cmd_collect(f"> ${addr:04x} {payload}", prompts=1, timeout=2.0)


def read_block(client: ProxyClient, lo: int, hi: int, tries: int = 3) -> bytes:
    """`m lo hi`, parsed.  Retries a torn read: the proxy broadcasts every
    client's traffic, so another client's prompt can land inside our answer
    and a 10-minute replay must not die on one interleaved line."""
    last = None
    for _ in range(tries):
        raw = client.cmd_collect(f"m ${lo:04x} ${hi:04x}", prompts=1, timeout=2.0)
        try:
            return parse_mem(raw, lo, hi - lo + 1)
        except IOError as e:
            last = e
            client.drain(0.1)
    raise last


# CIA1 Timer B counts PAL frames (TA underflows, down from $FFFF; armed at
# boot by snd_irq_install, read-only here -- game/frame_clock.s).  It is the
# only monotonic GAME clock the engine exposes: Var[14] is frozen, and
# _perf_loop_count counts passes, which span 1..46 frames each.  It freezes
# under a monitor halt, so recorder snapshots cost it nothing; it does NOT
# freeze in a DEBUG_STEP park (the CPU spins, the CIA runs), which the
# replayer's StepGate accounts for.  Needs `bank io`.
CIA1_TB_LO = 0xDC06


def read_frame_counter(client: ProxyClient) -> int:
    """Increasing PAL-frame counter (mod 65536), caller holds the halted
    window; leaves `bank ram` selected like every other read here."""
    try:
        client.cmd_collect("bank io", prompts=1, timeout=2.0)
        b = read_block(client, CIA1_TB_LO, CIA1_TB_LO + 1)
    finally:
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
    return (-(b[0] | (b[1] << 8))) & 0xFFFF


# ---------- VICE helpers ---------------------------------------------------


def parse_mem(raw: bytes, base: int, length: int) -> bytes:
    out = bytearray(length)
    have = [False] * length
    for m in MEM_LINE_RE.finditer(raw):
        line_addr = int(m.group(1), 16)
        for i, tok in enumerate(m.group(2).split()):
            ofs = line_addr - base + i
            if 0 <= ofs < length:
                out[ofs] = int(tok, 16)
                have[ofs] = True
    if not all(have):
        raise IOError(f"incomplete mem read for ${base:04x}+{length}: {raw!r}")
    return bytes(out)


def parse_regs(raw: bytes) -> dict:
    """Pull the most recent `.;...` line out of an `r` response."""
    last = None
    for m in REG_LINE_RE.finditer(raw):
        last = m
    if last is None:
        raise IOError(f"could not parse `r` output: {raw!r}")
    cols = last.group(2).split()
    return {
        "pc": int(last.group(1), 16),
        "a":  int(cols[0], 16),
        "x":  int(cols[1], 16),
        "y":  int(cols[2], 16),
    }


def u16le(b: bytes, i: int) -> int:
    return b[i] | (b[i + 1] << 8)


def lookup_addr(lbl_path: str, name: str) -> int:
    with open(lbl_path) as f:
        for line in f:
            m = re.match(r"al\s+([0-9A-Fa-f]+)\s+\.(\w+)$", line.strip())
            if m and m.group(2) == name:
                return int(m.group(1), 16)
    raise KeyError(f"symbol {name} not found in {lbl_path}")


ROMCALL_H_DEFAULT = os.path.join(REPO_ROOT, "src", "rom", "romcall.h")
# The ACTIVE game's header, not whatever game the tree built last
# (game_paths.game_limits_h generates the right one when they differ).
from game_paths import game_limits_h as _game_limits_h
GAME_LIMITS_H_DEFAULT = _game_limits_h()


def romcall_addr_macro(name: str, header: str = ROMCALL_H_DEFAULT):
    """Read an address out of a cast-style macro in romcall.h, e.g.

        #define scroll_x      (*(volatile u16*)0xCFEA)

    romcall_const() only handles plain `#define NAME 0x....`.  Parsing these
    too means no tool has to hardcode an engine address -- which is what made
    the cursor relocation silently corrupt MAIN (the stale $BF40 fallback).
    Returns None if absent, so callers can fall back deliberately.
    """
    pat = re.compile(r"^\s*#define\s+" + re.escape(name) +
                     r"\s+\(\s*\*\s*\(\s*volatile\s+\w+\s*\*\s*\)\s*"
                     r"(0x[0-9A-Fa-f]+|\d+)\s*\)")
    found = None
    try:
        with open(header) as f:
            for line in f:
                m = pat.match(line)
                if m:
                    found = int(m.group(1), 0)
    except OSError:
        return None
    return found


def header_const(name: str, header: str, default=None):
    """Like romcall_const but tolerant: returns `default` if absent."""
    try:
        return romcall_const(name, header)
    except (KeyError, OSError):
        return default


def romcall_const(name: str, header: str = ROMCALL_H_DEFAULT) -> int:
    """Read a fixed-address `#define` out of src/rom/romcall.h.

    Some engine state is no longer a linker symbol at all.  cursor_x/cursor_y
    are the case that matters here: they used to be MAIN DATA (and so had
    `_cursor_x` in game.lbl), but the cursor is now stepped from the raster IRQ
    *and* the SID pump, both of which run with the cart mapped over
    $8000-$BFFF, so the state had to move to fixed low RAM ($1BE4/$1BE6) and
    the C side kept the names as macros.  `lookup_addr` can therefore never
    find them again, and a hardcoded fallback goes stale silently -- which is
    exactly what happened: replay_play.py carried $BF40/$BF42 long after the
    move, and that address is now inside MAIN's CODE segment, so every scene
    event poked four bytes into live engine code.  Parse the header instead.

    Takes the LAST definition, matching C's "later wins" if a name is defined
    more than once (romcall.h does that in a few places).
    """
    pat = re.compile(r"^\s*#define\s+" + re.escape(name) + r"\s+(0x[0-9A-Fa-f]+|\d+)")
    found = None
    with open(header) as f:
        for line in f:
            m = pat.match(line)
            if m:
                found = int(m.group(1), 0)
    if found is None:
        raise KeyError(f"#define {name} not found in {header}")
    return found


def resolve_cursor_addrs(lbl_path: str, header: str = ROMCALL_H_DEFAULT):
    """(cursor_x, cursor_y) addresses, however this engine build exposes them.

    Tries game.lbl first so an older build with real `_cursor_x` DATA symbols
    still works, then falls back to the romcall.h constants.  Never returns a
    hardcoded guess -- if neither source has it, that is a hard error, because
    writing the cursor to a wrong address corrupts whatever lives there.
    """
    try:
        return lookup_addr(lbl_path, "_cursor_x"), lookup_addr(lbl_path, "_cursor_y")
    except (KeyError, OSError):
        pass
    return romcall_const("CURSOR_X_ADDR", header), romcall_const("CURSOR_Y_ADDR", header)


# Visible inventory rows — sized from the generated header so a game.json
# "visible_inv" change can't silently truncate the snapshot's inv window.
VISIBLE_INV = header_const("VISIBLE_INV", GAME_LIMITS_H_DEFAULT, 6)

# The refcount and virtual-mouse slots are per game (gen_game_limits.py, from
# game.json): MI1 has VAR_CURSORSTATE/VAR_USERPUT at Var[52]/[53] and its
# mouse mirror at Var[72]/[112]; Loom (v3) has no such vars, so the engine
# owns Var[241]/[242] and the mirror is Var[223]/[224].  The constants above
# are MI1's and stay the fallback when the header is missing.
VAR_CURSORSTATE = header_const("GS_CURSORSTATE_ADDR", GAME_LIMITS_H_DEFAULT, VAR_CURSORSTATE)
VAR_USERPUT = header_const("GS_USERPUT_ADDR", GAME_LIMITS_H_DEFAULT, VAR_USERPUT)
VAR_VMX = GLOBALS_BASE + 2 * header_const("GS_VIRT_MOUSE_X_SLOT", GAME_LIMITS_H_DEFAULT, 72)
VAR_VMY = GLOBALS_BASE + 2 * header_const("GS_VIRT_MOUSE_Y_SLOT", GAME_LIMITS_H_DEFAULT, 112)


# DEBUG_STEP cursor-path ring (game.c dbg_cpath / dbg_cpath_count), resolved
# in main(); CPATH_SEEN[0] = the count already turned into events.
CPATH_ADDRS = None
CPATH_N = 64     # src/game/dbg_step.s DBG_CPATH_N; set per build by cpath_ring()
CPATH_SEEN = [None]


def cpath_ring(lbl: str) -> tuple:
    """(count addr, ring addr, entries) of a DEBUG_STEP build's cursor-path
    ring.  The size is per game (game.json limits.debug_cpath_n), read back
    from game.lbl as (_dbg_cpath_end - _dbg_cpath) / 5; a build older than
    that label had 64.  Raises KeyError/OSError when the .lbl has no ring."""
    ca = lookup_addr(lbl, "_dbg_cpath_count")
    ra = lookup_addr(lbl, "_dbg_cpath")
    try:
        n = (lookup_addr(lbl, "_dbg_cpath_end") - ra) // 5
    except KeyError:
        n = 64
    return ca, ra, n


def cpath_take(cnt: int, ring: Optional[bytes]) -> tuple:
    """([[loop, x, y], ...] new since the last take, entries lost)."""
    prev = CPATH_SEEN[0]
    CPATH_SEEN[0] = cnt
    if prev is None or ring is None:
        return [], 0
    new = (cnt - prev) & 0xFFFF
    lost = max(0, new - CPATH_N)
    out = []
    for k in range(min(new, CPATH_N), 0, -1):
        i = ((cnt - k) & 0xFFFF) % CPATH_N
        e = ring[5 * i:5 * i + 5]
        out.append([e[0] | (e[1] << 8), e[2] | (e[3] << 8), e[4]])
    return out, lost


def event_model() -> str:
    """game.json replay.event_model: "ui" (default; MI1's verb/scene/inv/
    dialogue commits) or "input" (every input recorded once, at the
    ui_send_scumm_input funnel)."""
    import replay_state as rs
    return str(rs.replay_facts().get("event_model", "ui"))


def snapshot_vars() -> dict:
    """game.json replay.snapshot_vars {name: SCUMM var} -> {name: SCUMM64 var}."""
    import replay_state as rs
    out = {}
    for k, v in (rs.replay_facts().get("snapshot_vars") or {}).items():
        if not str(k).startswith("_"):
            out[k] = rs.scumm_var(int(v))
    return out


MAIN_PRG_DEFAULT = os.path.join(REPO_ROOT, "src", "game_cc65.prg")
MAIN_LOAD_ADDR = 0x4000


def main_image_bytes(addr: int, n: int = 3, prg: str = MAIN_PRG_DEFAULT):
    """The first `n` bytes MAIN has at `addr`, straight from the linked image."""
    try:
        with open(prg, "rb") as f:
            img = f.read()
    except OSError:
        return None
    if len(img) < 4:
        return None
    base = img[0] | (img[1] << 8)
    ofs = 2 + (addr - base)
    if ofs < 2 or ofs + n > len(img):
        return None
    return img[ofs:ofs + n]


def main_bank_cond(pc: int, n: int = 3, prg: str = MAIN_PRG_DEFAULT) -> Optional[str]:
    """A VICE breakpoint condition that holds only when MAIN is the code
    actually mapped at `pc`.

    MAIN occupies $4000-$BFFF and $8000-$BFFF is ALSO the window the cartridge
    banks into; VICE breaks on an address regardless of which bank is mapped,
    so every time a ROM bank executes at one of the hooked addresses the
    checkpoint fires.  Measured in room 28 with NO input: 239 such hits in 10 s
    against 0 real ones.  Rejecting them in Python is not free — VICE has
    already STOPPED THE CPU and stays stopped until the recorder parses the
    message and sends `x`, which is the whole -99%.

    VICE's checkpoint conditions can peek memory through the CPU's current
    mapping (`@cpu:$836e`, mon_parse.y cond_operand), so the same byte compare
    runs inside the emulator and a shadowed hit never stops it.  No false
    negatives: when MAIN really is executing at `pc`, $8000-$BFFF reads RAM
    and the bytes are MAIN's by construction.

    PARENTHESISE EVERY COMPARISON.  VICE's condition grammar declares a single
    `%left<cond_op> COND_OP` token for *all* operators (mon_parse.y), so `==`
    and `&&` share one precedence level and bind left to right:

        @cpu:$836e == $20 && @cpu:$836f == $a5
            parses as   (((($836e) == $20) && ($836f)) == $a5)

    which is 1 == $a5, i.e. always false.  VICE accepts that happily, prints it
    back verbatim, and the breakpoint then never fires — a silent false
    NEGATIVE that looks exactly like "no clicks happened".  Caught by the
    --no-bank-cond A/B: the same synthesised verb click recorded with the flag
    and vanished without it.
    """
    if pc < 0x8000:
        return None                 # below the cart window — never shadowed
    want = main_image_bytes(pc, n, prg)
    if not want:
        return None
    return " && ".join(f"(@cpu:${pc + i:04x} == ${b:02x})"
                       for i, b in enumerate(want))


def verify_build_matches(client, lbl_path: str, probes: dict,
                         prg: str = MAIN_PRG_DEFAULT) -> None:
    """Abort unless the RUNNING cart is the build `lbl_path` describes.

    Every breakpoint address and every data address these tools use comes out
    of game.lbl.  If VICE was launched before the last rebuild it is running an
    older image, the addresses point at whatever now lives there, and nothing
    complains: a 485-event swordfight recording came back with 405 "inv" events
    because $82a9 was ui_commit_inv_click in the *new* build and something hot
    in the *running* one.  Four of the five breakpoints still looked plausible,
    which is what made it so hard to spot.

    Compares 12 bytes of live memory at each probe label against the same
    address in the linked MAIN image.  `bank ram` first: MAIN is shadowed by
    the cart at $8000-$BFFF.
    """
    try:
        with open(prg, "rb") as f:
            img = f.read()
    except OSError as e:
        print(f"[record] WARNING: cannot read {prg} ({e}); skipping the "
              f"build-match check", flush=True)
        return
    if len(img) < 4:
        print(f"[record] WARNING: {prg} is too small to be a MAIN image; "
              f"skipping the build-match check", flush=True)
        return
    base = img[0] | (img[1] << 8)
    if base != MAIN_LOAD_ADDR:
        print(f"[record] WARNING: {prg} loads at ${base:04x}, expected "
              f"${MAIN_LOAD_ADDR:04x}; skipping the build-match check", flush=True)
        return
    client.begin_tx()
    try:
        # First transaction of the session: whatever the proxy buffered from
        # an earlier client (a restore's prompt, a torn line) is still in the
        # pipe, and a one-shot parse of the first `m` died on it with
        # "incomplete mem read ... (C:$7fa1)".  Drain, then read
        # with the retrying helper.
        client.drain(0.3)
        client.rxbuf.clear()
        client.cmd_collect("r", prompts=2, timeout=5.0)
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        live = {}
        for name, addr in probes.items():
            live[name] = read_block(client, addr, addr + 11)
        client.cmd_collect("x", prompts=0, timeout=1.0)
    finally:
        client.end_tx()
    for name, addr in probes.items():
        ofs = 2 + (addr - base)
        want = img[ofs:ofs + 12]
        if live[name] != want:
            sys.exit(
                f"\n[record] ABORT: the running cart does not match {lbl_path}.\n"
                f"  at {name} (${addr:04x}): running={live[name].hex()}\n"
                f"                            built  ={want.hex()}\n"
                f"  VICE is running an older cart image, so every address here "
                f"points somewhere else.\n"
                f"  Relaunch VICE with the current build/<game>/cart1.crt and "
                f"re-record.")
    print(f"[record] build check OK ({len(probes)} probes match {prg})", flush=True)


def install_breakpoint(client: ProxyClient, pc: int,
                       cond: Optional[str] = None) -> int:
    """Set a PC `break` at `pc`, return VICE's assigned checkpoint id."""
    client.begin_tx()
    try:
        client.cmd_collect("r", prompts=2, timeout=5.0)
        cmd = f"break ${pc:04x}" + (f" if {cond}" if cond else "")
        out = client.cmd_collect(cmd, prompts=1, timeout=5.0)
        # VICE prints "BREAK: <N>  C:$xxxx".  The colon is REQUIRED and the
        # match must be case-sensitive: the `r` register dump above lands in
        # the same rxbuf, its header ends in "STOPWATCH", and a case-insensitive
        # /(BREAK|WATCH)\D*?(\d+)/ matches the "WATCH" inside it and then takes
        # the first digits out of the register line.  That returned a junk id
        # (LIN/CYC/XR values), so delete_breakpoints() at exit deleted ids that
        # were never ours and left five live PC breakpoints in VICE after every
        # single run — each one halting the machine on the next UI commit.
        m = re.search(rb"(?:BREAK|WATCH):\s*(\d+)", out)
        if not m:
            raise IOError(f"could not parse break id from: {out!r}")
        cp_id = int(m.group(1))
        resume(client)
    finally:
        client.end_tx()
    return cp_id


def verify_cond_machinery(client: ProxyClient, cond: str,
                          loop_addr: int) -> bool:
    """Prove VICE evaluates `cond` the way we mean it, before trusting it.

    A condition VICE *accepts* but mis-parses is a SILENT FALSE NEGATIVE: the
    checkpoint simply never fires and the recorder logs nothing, which looks
    exactly like "nobody clicked".  The first version of main_bank_cond() did
    precisely that (see its docstring on operator precedence) and the only
    reason it was caught is that somebody happened to run the --no-bank-cond
    A/B.  Nothing should depend on that again.

    So prove it against an event guaranteed to happen: MAIN bumps
    _perf_loop_count once per main-loop pass, and at that moment MAIN is the
    code mapped at the hooked addresses — which is the whole claim the
    condition makes.  Arm `watch store <loop_addr> if <cond>`, wait a beat, and
    see whether it fires.  Fires: the peek, the comparison and the `&&`
    chaining all behave.  Does not: the caller falls back to plain breakpoints,
    which are slow but cannot lose an event.
    """
    client.begin_tx()
    try:
        client.cmd_collect("r", prompts=2, timeout=5.0)
        out = client.cmd_collect(f"watch store ${loop_addr:04x} if {cond}",
                                 prompts=1, timeout=5.0)
        m = re.search(rb"(?:BREAK|WATCH):\s*(\d+)", out)
        if not m:
            client.cmd_collect("x", prompts=0, timeout=1.0)
            return False
        cp = int(m.group(1))
        client.cmd_collect("x", prompts=0, timeout=1.0)
    finally:
        client.end_tx()

    hit = client.wait_for(ANY_HIT_RE, timeout=5.0)

    client.begin_tx()
    try:
        client.cmd_collect("r", prompts=2, timeout=5.0)
        client.cmd_collect(f"del {cp}", prompts=1, timeout=2.0)
        client.cmd_collect("x", prompts=0, timeout=1.0)
    finally:
        client.end_tx()
    client.rxbuf.clear()
    return hit is not None


def delete_breakpoints(client: ProxyClient, cp_ids: list[int]) -> None:
    client.begin_tx()
    try:
        client.cmd_collect("r", prompts=2, timeout=5.0)
        for cp in cp_ids:
            client.cmd_collect(f"del {cp}", prompts=1, timeout=2.0)
        client.cmd_collect("x", prompts=0, timeout=1.0)
    finally:
        client.end_tx()


def snapshot(client: ProxyClient,
             room_addr: int, cursor_addr: int,
             actor_x_addr: int, actor_y_addr: int,
             loop_addr: int = 0,
             read_dlg: bool = False, read_target: bool = False,
             read_inv: bool = False, need_regs: bool = True,
             read_input: bool = False) -> dict:
    """Halted at a break hit — read registers + memory and resume.

    Always captures the ego position (actor_x/actor_y).  When read_dlg is set,
    also reads the dialogue-state block ($02DA..$02E8) so a dialogue-choice
    event can resolve its selected index to verb_id/msg_id.  When read_target
    is set (a game_change_room hit), reads the target room from the cc65 param
    stack — at entry room_id sits at (sp)+2 (sp = ZP $02/$03), matching the
    asm's `ldy #2; lda (sp),y`.  All reads MUST happen inside this halted
    window — the CPU resumes below."""
    # The window must reach the END of the visible inventory mirror, not just
    # its first slot: an inv-click event resolves its row through
    # Var[134 + row].  It used to stop at VAR_134 + 1, so every inv click on a
    # row above 0 indexed past the block -- "snapshot error: index out of
    # range", i.e. inventory clicks were unrecordable.
    #
    # MI1: $CC3C .. $CD37.  The span widens only for a game whose per-game
    # slots (cursor/userput/mouse, game_limits.h) or declared snapshot_vars
    # lie outside it (Loom: Var[223..242] -> $CE05).
    svars = snapshot_vars()
    need = [VAR_TIMER, VAR_134 + 2 * VISIBLE_INV - 1, VAR_VERB_SCRIPT,
            VAR_CURSORSTATE, VAR_USERPUT, VAR_VMX + 1, VAR_VMY + 1]
    need += [GLOBALS_BASE + 2 * v + o for v in svars.values() for o in (0, 1)]
    GLOBALS_LO, GLOBALS_HI = min(need), max(need)
    GLOBALS_LEN = GLOBALS_HI - GLOBALS_LO + 1

    # Two blocks, NOT one min..max span.  room/ego are in the cc65 DATA image
    # ($E2xx) but the cursor is at fixed low RAM ($1BE4) since it became
    # IRQ-stepped, so one span across all of them asks the monitor for ~50 KB
    # in a single `m` command and then indexes rc[50781].
    rc_addrs = [room_addr, room_addr + 1,
                actor_x_addr, actor_x_addr + 1,
                actor_y_addr, actor_y_addr + 1]
    # perf_loop_count is the main-loop frame clock, and it is the ONLY working
    # one: Var[14] (the music timer) is frozen on this build, which is why the
    # recorder's `t` is useless and --time-anchor cannot work.  It lives beside
    # room/actor in HITAIL, so it costs nothing to fold into the same block.
    if loop_addr:
        rc_addrs += [loop_addr, loop_addr + 1]
    rc_lo, rc_hi = min(rc_addrs), max(rc_addrs)
    rc_len = rc_hi - rc_lo + 1
    if rc_len > 256:
        raise RuntimeError(
            f"room/ego span ${rc_lo:04x}-${rc_hi:04x} is {rc_len} bytes — these "
            f"are read as one block, so they must stay close together; split "
            f"the read if the engine moved one of them")

    client.begin_tx()
    try:
        # `bank ram` FIRST, every time.  current_room and the actor coords live
        # in the HITAIL image at $E2xx, i.e. UNDER the KERNAL, and the monitor's
        # default bank follows the CPU's mapping at the moment of the halt.  The
        # inv-click path halts with $01=$37 (KERNAL in) while the scene/verb
        # paths halt with $01=$35 (out), so those reads silently returned KERNAL
        # ROM for some event kinds and RAM for others -- recording room=255 and
        # ego=[160,47648] for every inv event while scene events looked fine.
        # Re-selected per snapshot rather than once at startup so another proxy
        # client changing the bank cannot corrupt a recording.
        client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        # The registers are a BREAKPOINT's payload (verb id, object id,
        # option index).  The `end` capture on Ctrl-C has none to read and
        # lands at an arbitrary point of the socket conversation, where `r`
        # answered with a bare prompt four times running and the
        # recording lost its verdict for nothing.
        try:
            regs = parse_regs(client.cmd_collect("r", prompts=1, timeout=2.0))
        except IOError:
            if need_regs:
                raise
            regs = None
        globs = parse_mem(
            client.cmd_collect(f"m ${GLOBALS_LO:04x} ${GLOBALS_HI:04x}"),
            GLOBALS_LO, GLOBALS_LEN,
        )
        rc = parse_mem(
            client.cmd_collect(f"m ${rc_lo:04x} ${rc_hi:04x}"),
            rc_lo, rc_len,
        )
        cur = parse_mem(
            client.cmd_collect(f"m ${cursor_addr:04x} ${cursor_addr + 2:04x}"),
            cursor_addr, 3,
        )
        dlg = None
        if read_dlg:
            dlg = parse_mem(
                client.cmd_collect(f"m ${DLG_STATE_LO:04x} ${DLG_STATE_HI:04x}"),
                DLG_STATE_LO, DLG_STATE_HI - DLG_STATE_LO + 1,
            )
        flags = parse_mem(
            client.cmd_collect(f"m ${VM_CUTSCENE_ACTIVE:04x} ${VM_OVERRIDE_ACTIVE:04x}"),
            VM_CUTSCENE_ACTIVE, VM_OVERRIDE_ACTIVE - VM_CUTSCENE_ACTIVE + 1,
        )
        # obj_state[] (472 B): the yardstick a replay is scored against --
        # inventory (owner == 1) and the state of the objects the player
        # touched -- recorded as a delta per event (see replay_state.py).
        from replay_state import read_obj_halted
        import replay_state as rs
        obj = read_obj_halted(client)
        # Game-declared progress bits (game.json "replay.progress_bits"):
        # what the fight teaches lives in Bit[], not in any object.
        progress = rs.read_progress_halted(client)
        # A choice on a STATE-BUILT menu (MSG_ID_DYNAMIC): record what the
        # option WAS -- its item index, text, the insult it answered and
        # whose turn it was -- so a divergence in the fight can explain
        # itself and a policy replay can be checked against the player's.
        dyn = None
        if dlg is not None and regs is not None:
            dyn = rs.read_dyn_choice_halted(client, dlg, regs["a"])
        # $DFEF is EasyFlash cart RAM: it needs `bank io`, and with `bank ram`
        # it silently reads the RAM *underneath* I/O2 -- a constant $FF, which
        # looks like a perfectly plausible PRNG state.  Put the bank back
        # afterwards, because every other read in this function assumes `ram`.
        rng = None
        frames = None
        try:
            client.cmd_collect("bank io", prompts=1, timeout=2.0)
            rb = parse_mem(
                client.cmd_collect(f"m ${DEBUG_RNG_STATE:04x} ${DEBUG_RNG_STATE:04x}"),
                DEBUG_RNG_STATE, 1)
            rng = rb[0] if rb else None
            tb = parse_mem(client.cmd_collect(f"m ${CIA1_TB_LO:04x} ${CIA1_TB_LO + 1:04x}"),
                           CIA1_TB_LO, 2)
            frames = (-(tb[0] | (tb[1] << 8))) & 0xFFFF
        finally:
            client.cmd_collect("bank ram", prompts=1, timeout=2.0)
        cpath = None
        if CPATH_ADDRS:
            # DEBUG_STEP cursor-path ring (game.c dbg_cpath): the count, and
            # the ring when it moved (main() takes the new entries).
            ca, ra = CPATH_ADDRS
            cb = parse_mem(client.cmd_collect(f"m ${ca:04x} ${ca + 1:04x}"), ca, 2)
            cnt = cb[0] | (cb[1] << 8)
            ring = None
            if cnt != CPATH_SEEN[0]:
                ring = parse_mem(client.cmd_collect(f"m ${ra:04x} ${ra + CPATH_N * 5 - 1:04x}"),
                                 ra, CPATH_N * 5)
            cpath = (cnt, ring)
        inp = None
        if read_input:
            # ui_send_scumm_input(u8 area, u16 code, u8 mode) at ENTRY: cc65
            # passes the last argument in A (mode) and pushes the others,
            # first argument deepest -- area at (sp)+2, code at (sp)+0..1
            # (pers/loom/ui_click.s builds exactly this frame by hand).
            sp = parse_mem(client.cmd_collect("m $0002 $0003"), 0x0002, 2)
            sa = sp[0] | (sp[1] << 8)
            fr = parse_mem(client.cmd_collect(f"m ${sa:04x} ${sa + 2:04x}"), sa, 3)
            inp = (fr[2], fr[0] | (fr[1] << 8), regs["a"] if regs else None)
        to_room = None
        if read_target:
            sp = parse_mem(client.cmd_collect("m $0002 $0003"), 0x0002, 2)
            ta = (sp[0] | (sp[1] << 8)) + 2     # room_id at (sp)+2
            to_room = parse_mem(client.cmd_collect(f"m ${ta:04x} ${ta:04x}"), ta, 1)[0]
        client.cmd_collect("x", prompts=0, timeout=0.2)
    finally:
        client.end_tx()

    def g16(addr): return u16le(globs, addr - GLOBALS_LO)
    def g8(addr):  return globs[addr - GLOBALS_LO]
    room = rc[room_addr - rc_lo]
    cur_x = cur[0] | (cur[1] << 8)
    cur_y = cur[2]
    ego_x = rc[actor_x_addr - rc_lo] | (rc[actor_x_addr - rc_lo + 1] << 8)
    ego_y = rc[actor_y_addr - rc_lo] | (rc[actor_y_addr - rc_lo + 1] << 8)
    loop = (rc[loop_addr - rc_lo] | (rc[loop_addr - rc_lo + 1] << 8)) if loop_addr else None

    snap = {
        "regs": regs,
        "t":    g16(VAR_TIMER),
        "room": room,
        "v107": g16(VAR_107),
        "v108": g16(VAR_108),
        "v109": g16(VAR_109),
        "v110": g16(VAR_110),
        "vmx":  g16(VAR_VMX),
        "vmy":  g16(VAR_VMY),
        "cur":  [cur_x, cur_y],
        "ego":  [ego_x, ego_y],
        "cut":  flags[0],   # vm_cutscene_active
        "ovr":  flags[1],   # vm_override_active
        "cursor_on":  refcount_on(g8(VAR_CURSORSTATE)),
        "userput_on": refcount_on(g8(VAR_USERPUT)),
        "verb_script": g16(VAR_VERB_SCRIPT),
        "obj":  obj,        # raw obj_state[]; main() turns it into inv/obj_changes
    }
    if svars:
        # game.json replay.snapshot_vars: the game's own input-state globals
        # (Loom: SC_6's double-click bookkeeping), recorded by name.
        snap["vars"] = {k: g16(GLOBALS_BASE + 2 * v) for k, v in svars.items()}
    if inp is not None:
        snap["input"] = inp
    if cpath is not None:
        snap["_cpath"] = cpath
    if progress is not None:
        snap["progress"] = progress
    if dyn:
        snap.update(dyn)
    if loop is not None:
        # Frame-indexed replay keys off this: the DELTA between consecutive
        # events is the inter-event delay in game frames, which is what lets a
        # replay reproduce the original PACING and not merely the order.
        snap["loop"] = loop
    if frames is not None:
        # GAME frames elapsed (CIA1 TB, mod 65536).  The replayer budgets a
        # retry group by the span of this between the group and the event
        # after it -- loops cannot do that job: script delays advance by
        # min(elapsed, Var[19]) jiffies per pass, so 243 slow passes with
        # walking and scrolling are ~1500-2700 jiffies while 600 idle passes
        # are 600 (the Scumm Bar cook's 1800-3000-jiffy timer).
        snap["frames"] = frames
    if rng is not None:
        # Position in the DEBUG_RNG stream.  Only meaningful on a DEBUG_RNG
        # build; on a shipping build this byte is somebody else's (VMTRACE's
        # ring index) or untouched cart RAM, so a replayer must not sync to it
        # blindly -- replay_play's --rng-sync is opt-in for that reason.
        snap["rng"] = rng
    if to_room is not None:
        snap["to_room"] = to_room
    if read_inv:
        # Var[134..139] mirror the visible inventory window (ui_sync_inv_globals);
        # an inv-click event resolves its slot (row) to an obj_id through this
        # window. GLOBALS_HI above is sized to include all VISIBLE_INV slots.
        snap["inv_window"] = [g16(VAR_134 + 2 * i) for i in range(VISIBLE_INV)]
    if dlg is not None:
        # $02DA mode, $02DB count, $02DC..$02E1 choice_ids[6],
        # $02E2..$02E7 msg_ids[6], $02E8 selected.  (src/game/dialogue.h)
        snap["dlg_count"]      = dlg[1]
        snap["dlg_choice_ids"] = list(dlg[2:8])
        snap["dlg_msg_ids"]    = list(dlg[8:14])
        snap["dlg_selected"]   = dlg[14]
    return snap


def parse_regs_from_slice(rxbuf: bytearray, start: int, end: int) -> Optional[dict]:
    """Find the LAST `.;<pc> <a> <x> ...` line in rxbuf[start:end]."""
    last = None
    for m in REG_LINE_RE.finditer(bytes(rxbuf[start:end])):
        last = m
    if last is None:
        return None
    cols = last.group(2).split()
    return {
        "pc": int(last.group(1), 16),
        "a":  int(cols[0], 16),
        "x":  int(cols[1], 16),
        "y":  int(cols[2], 16),
    }


# ---------- main loop ------------------------------------------------------


def main() -> int:
    import replay_state as rs
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("output", help="path to JSONL log")
    ap.add_argument("--lbl", default=LBL_DEFAULT, help=f"cc65 label file (default {LBL_DEFAULT})")
    ap.add_argument("--host", default=PROXY_DEFAULT[0])
    ap.add_argument("--port", type=int, default=PROXY_DEFAULT[1])
    ap.add_argument("--snapshot", nargs="?", const="", default=None,
                    metavar="FILE",
                    help="write a VICE snapshot (.vsf) the moment recording "
                         "starts, so a replay can resume from a BIT-IDENTICAL "
                         "machine instead of from boot.  Defaults to "
                         "<output>.vsf, which is where replay_play.py looks.  "
                         "This is what makes a replay reproducible: seeding the "
                         "RNG byte alone is not enough (measured), because the "
                         "un-gated boot/intro phase also leaves every ambient "
                         "script at a different delay phase")
    ap.add_argument("--state", nargs="?", const="", default=None, metavar="FILE",
                    help="write the story-state ANCHOR (Var[], obj_state, ... + "
                         "room/ego; progress_snapshot schema) the moment "
                         "recording starts, so replay_play.py can restore it on "
                         "ANY build.  Default on, to <output minus .jsonl>"
                         ".state.json; --no-state disables.  Unlike a .vsf this "
                         "carries no code, so it survives engine rebuilds")
    ap.add_argument("--no-state", action="store_true",
                    help="do not write the state anchor")
    ap.add_argument("--no-bank-cond", action="store_true",
                    help="install plain PC breakpoints instead of the "
                         "bank-discriminating conditional ones.  Cart-shadow "
                         "hits then stop the CPU and are rejected in Python "
                         "(room 28: 2%% of baseline instead of 92%%).  Here as "
                         "the A/B control for main_bank_cond(): if a click is "
                         "captured with this flag and not without it, the "
                         "condition is wrong.")
    ap.add_argument("--coalesce-ms", type=float, default=400.0,
                    help="drop an identical repeat hit arriving within this many "
                         "ms of the previous one (a held button re-registers); "
                         "0 disables (default 400)")
    ap.add_argument("--main-prg", default=MAIN_PRG_DEFAULT,
                    help=f"linked MAIN image, compared against the running cart "
                         f"to catch a stale VICE (default {MAIN_PRG_DEFAULT})")
    ap.add_argument("--romcall-h", default=ROMCALL_H_DEFAULT,
                    help=f"engine header holding the fixed-address #defines "
                         f"(default {ROMCALL_H_DEFAULT})")
    ap.add_argument("--force", action="store_true",
                    help="overwrite an existing recording and its .state.json "
                         "anchor (refused otherwise: a recording named like an "
                         "old one silently replaced it AND its anchor, 2026-10-08)")
    ap.add_argument("--gated-boot", action="store_true",
                    help="VICE was launched with -initbreak reset: run the "
                         "deterministic boot (tools/emulator/replay_boot.py) first, so the "
                         "recording replays from a reproducible start on ANY "
                         "build")
    ap.add_argument("--launch", default=None, metavar="CRT",
                    help="--gated-boot: start VICE (windowed, halted at reset) + "
                         "a proxy on this cart yourself, so nothing has to be "
                         "launched by hand.  A FRAGMENTED SESSION segment "
                         "(docs/debugging.md) adds --disk")
    ap.add_argument("--disk", default=None, metavar="D64",
                    help="--launch: drive 8 (KERNAL traps) on a working copy of "
                         "this disk.  A frozen copy is kept as <output>.d64 -- the "
                         "segment's input, which the replayer attaches by itself "
                         "-- and the working disk is saved as <output>.end.d64 "
                         "when recording stops (the new travel save: the next "
                         "segment's --disk).  The original is never written")
    ap.add_argument("--no-boot-skip", action="store_true",
                    help="--gated-boot: boot without skipping cutscenes (record "
                         "the arrival: sail, dock, arrest...)")
    ap.add_argument("--debug", action="store_true",
                    help="tee VICE traffic to stderr")
    args = ap.parse_args()
    if (args.launch or args.disk or args.no_boot_skip) and not args.gated_boot:
        sys.exit("[record] --launch / --disk / --no-boot-skip need --gated-boot")
    if args.disk and not args.launch:
        sys.exit("[record] --disk needs --launch (the recorder attaches the disk "
                 "copy to the VICE it starts)")
    if not args.force and (os.path.exists(args.output)
                           or os.path.exists(os.path.splitext(args.output)[0] + ".state.json")):
        sys.exit(f"[record] REFUSED: {args.output} (or its .state.json anchor) already "
                 f"exists; pick a new name, or --force to overwrite both")

    model = event_model()
    pc_input = lookup_addr(args.lbl, "_ui_send_scumm_input") if model == "input" else None
    pc_scene = lookup_addr(args.lbl, "_ui_commit_scene_click")
    pc_verb = lookup_addr(args.lbl, "_ui_set_verb")
    room_addr = lookup_addr(args.lbl, "_current_room")
    cursor_addr, cursor_y_addr = resolve_cursor_addrs(args.lbl, args.romcall_h)
    # snapshot() reads the cursor as one block and takes y at cursor_addr+2,
    # so a layout that ever separates them must fail here rather than quietly
    # record the wrong byte as the cursor's y.
    if cursor_y_addr != cursor_addr + 2:
        sys.exit(f"cursor_y (${cursor_y_addr:04x}) is not cursor_x+2 "
                 f"(${cursor_addr + 2:04x}); snapshot() reads them as one block")
    actor_x_addr = lookup_addr(args.lbl, "_actor_x")
    actor_y_addr = lookup_addr(args.lbl, "_actor_y")
    try:
        loop_addr = lookup_addr(args.lbl, "_perf_loop_count")
    except KeyError:
        loop_addr = 0
        print("[record] WARNING: _perf_loop_count not in the .lbl — recording "
              "without a frame clock; replay_play.py --step-gate will fall back "
              "to settle-based stepping", flush=True)
    # Dialogue-choice commit is optional: older engine builds predate the
    # labeled helper, in which case dialogue selections simply aren't recorded.
    try:
        pc_dialogue = lookup_addr(args.lbl, "_ui_commit_dialogue_choice")
    except KeyError:
        pc_dialogue = None
    # Inventory-slot commit: the only place an inventory item becomes the
    # sentence's first object (and where SC_008 sets the USE_WITH sentinel).
    # Without it, an inventory→scene combine can't be replayed. Optional for
    # engine builds predating the labeled ui_commit_inv_click helper.
    try:
        pc_inv = lookup_addr(args.lbl, "_ui_commit_inv_click")
    except KeyError:
        pc_inv = None
    # Room-change observer: captures proximity-intercepted loads (the bridge,
    # pirate fights) that never produce a UI commit. Optional for old builds.
    try:
        pc_room = lookup_addr(args.lbl, "_game_change_room")
    except KeyError:
        pc_room = None
    # EVERY game-area click, object or not (pers/mi1/ui_pers.c ui_scene_click).
    # An empty-space click walks the ego and, until 2026-10-15, committed
    # NOTHING in most rooms (ui_commit_scene_click(0) only fired under a
    # non-default verb script; now it fires for every click, obj 0), so it
    # was invisible here -- and the Scumm Bar kitchen's seagull puzzle is
    # nothing but a walk to an unmarked plank.  Recorded as kind "click"
    # with the world position (vmx/vmy); the replayer drops the ones an
    # object commit follows, folds a `scene obj=0` commit into its click,
    # and SYNTHESISES the clicks as real clicks.
    try:
        pc_click = lookup_addr(args.lbl, "_ui_scene_click")
    except KeyError:
        pc_click = None
    print(f"[record] scene-click entry = ${pc_scene:04x}", flush=True)
    print(f"[record] verb-click  entry = ${pc_verb:04x}", flush=True)
    if pc_dialogue is not None:
        print(f"[record] dlg-choice  entry = ${pc_dialogue:04x}", flush=True)
    else:
        print("[record] dlg-choice  entry = (not in lbl — dialogue NOT recorded; rebuild engine)", flush=True)
    if pc_inv is not None:
        print(f"[record] inv-click   entry = ${pc_inv:04x}", flush=True)
    else:
        print("[record] inv-click   entry = (not in lbl — inventory clicks NOT recorded; rebuild engine)", flush=True)
    if pc_room is not None:
        print(f"[record] room-change entry = ${pc_room:04x}", flush=True)
    else:
        print("[record] room-change entry = (not in lbl — room transitions NOT recorded)", flush=True)
    if pc_click is not None:
        print(f"[record] scene-click entry = ${pc_click:04x} (every game-area click)", flush=True)
    else:
        print("[record] scene-click entry = (not in lbl — empty-space WALK clicks NOT recorded)", flush=True)
    if model == "input":
        # One event per input, at the funnel every personality goes through
        # (ui_core.c ui_send_scumm_input).  The UI-commit hooks would see
        # the same clicks a second time (Loom's ui_scene_click and
        # ui_commit_scene_click both call the funnel), and its verb/inv
        # ones are stubs there.  The room observer stays, and so does the
        # dialogue commit: a menu choice never reaches the funnel (it posts
        # the option's verb to the dialogue slot itself), so without it
        # MI2's toll-bridge answer to Largo (LS_204) was missing from the
        # recording and the replay waited at the menu.  Loom
        # has no menus, so it never fires there.
        pc_scene = pc_verb = pc_inv = pc_click = None
        print(f"[record] event model: input -- funnel entry = ${pc_input:04x}; "
              f"UI-commit hooks off but the dialogue choice", flush=True)
    print(f"[record] _current_room     = ${room_addr:04x}", flush=True)
    print(f"[record] cursor_x          = ${cursor_addr:04x}", flush=True)
    print(f"[record] _actor_x/_actor_y = ${actor_x_addr:04x}/${actor_y_addr:04x}", flush=True)
    print(f"[record] frame clock       = ${loop_addr:04x}"
          f"{' (perf_loop_count)' if loop_addr else ' NONE'}", flush=True)


    out_dir = os.path.dirname(args.output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    out_fp = open(args.output, "w")

    seg = None
    if args.launch:
        # Fragmented session segment: launch VICE ourselves, halted at reset,
        # drive 8 on a WORKING copy of --disk (the cart consumes the travel
        # save it boots from); keep the input frozen next to the recording.
        import shutil
        import replay_play as _rp
        import replay_boot as _rb
        base = os.path.splitext(args.output)[0]
        seg = {"in": base + ".d64", "end": base + ".end.d64", "work": None}
        if args.disk:
            for f in (seg["in"], seg["end"]):
                if os.path.exists(f) and not args.force:
                    sys.exit(f"[record] REFUSED: {f} exists; --force to overwrite")
            shutil.copy(args.disk, seg["in"])
            wdir = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"record_{os.getpid()}")
            os.makedirs(wdir, exist_ok=True)
            seg["work"] = os.path.join(wdir, os.path.basename(args.disk))
            shutil.copy(args.disk, seg["work"])
            drive = f"-trapdevice8 -drive8type 1541 +drive8truedrive -8 {seg['work']}"
        else:
            drive = ""
        _rp.KEEP_LAUNCHED = True            # the window stays when recording stops
        args.host, args.port = _rp.launch_vice(
            args.launch, extra=" ".join(_rb.launch_args()) + " " + drive)
        for _ in range(40):                 # the proxy needs a moment
            try:
                ProxyClient(args.host, args.port).close()
                break
            except OSError:
                time.sleep(0.5)
        if args.disk:
            print(f"[record] segment input frozen as {seg['in']}; drive 8 = "
                  f"{seg['work']}", flush=True)

    client = connect_proxy(args.host, args.port, debug=args.debug)

    global HOLD
    boot = None
    if args.gated_boot:
        # From reset, under the hard park: the same boot every run of this
        # cart makes, stopped at the top of the gameplay pass.  The machine
        # stays stopped (HOLD) through the whole setup below.
        import replay_boot
        boot = replay_boot.gated_boot(client, args.lbl, prg=args.main_prg,
                                      skip=not args.no_boot_skip, timeout=3600.0,
                                      log=lambda m: print(m.replace("[boot]", "[record] boot:"),
                                                          flush=True))
        client.cmd_collect(f"del {boot['park'].bp}", prompts=1, timeout=5.0)
        HOLD = True

    # Before installing anything: is VICE even running this build?  Needs the
    # client, so it goes here rather than next to the symbol resolution.
    verify_build_matches(client, args.lbl, {
        "scene-click entry": pc_scene,
        "verb-click entry":  pc_verb,
        "inv-click entry":   pc_inv if pc_inv is not None else pc_scene,
    } if model != "input" else {
        "input funnel entry": pc_input,
        "room-change entry": pc_room if pc_room is not None else pc_input,
    }, args.main_prg)

    # Bank-discriminating conditions, evaluated inside VICE so a cart-shadow
    # execution at a hooked address never stops the CPU.  See main_bank_cond().
    conds = {pc: (None if args.no_bank_cond
                  else main_bank_cond(pc, 3, args.main_prg))
             for pc in (pc_scene, pc_verb, pc_dialogue, pc_room, pc_inv, pc_click,
                        pc_input)
             if pc is not None}
    unguarded = [f"${pc:04x}" for pc, c in conds.items()
                 if c is None and pc >= 0x8000]
    if args.no_bank_cond:
        print("[record] --no-bank-cond: plain breakpoints, every cart-shadow "
              "hit stops the CPU (slow)", flush=True)
    else:
        # Never ship a condition we have not seen VICE honour — a mis-parsed
        # one records NOTHING and says nothing.  See verify_cond_machinery().
        probe = next((c for c in conds.values() if c), None)
        if probe is None:
            pass                        # nothing to guard, nothing to prove
        elif not loop_addr:
            print("[record] WARNING: no frame clock in the .lbl, so the "
                  "breakpoint conditions cannot be self-tested; falling back "
                  "to plain breakpoints", flush=True)
            conds = {pc: None for pc in conds}
        elif args.gated_boot:
            # The self-test needs the machine RUNNING, and a gated boot holds
            # it stopped until the recorder is set up; the conditions are the
            # ones the other recordings have used all along.
            print("[record] gated boot: condition self-test skipped (machine held)",
                  flush=True)
        elif verify_cond_machinery(client, probe, loop_addr):
            print(f"[record] condition self-test OK ({probe})", flush=True)
        else:
            print(f"[record] WARNING: VICE did not honour the breakpoint "
                  f"condition\n           {probe}\n"
                  f"         so it would silently record nothing.  Falling "
                  f"back to plain breakpoints (slow but lossless); "
                  f"cart-shadow hits are rejected in Python instead.",
                  flush=True)
            conds = {pc: None for pc in conds}

    if not args.no_bank_cond and unguarded:
        print(f"[record] WARNING: no MAIN image bytes for "
              f"{', '.join(unguarded)}; cart-shadow hits there will stop the "
              f"CPU and be rejected in Python instead (slow)", flush=True)

    # Wait for a quiet game (and a standing ego) BEFORE the breakpoints go
    # in: a click while they stand and wait_quiescent is polling would stop
    # on one between our reads and be resumed unrecorded.  The anchor itself
    # is taken right after the breakpoints, below.
    quiet = True
    if not args.no_state:
        from replay_state import wait_quiescent
        try:
            walking_addr = lookup_addr(args.lbl, "_walking")
        except KeyError:
            walking_addr = None
        quiet = wait_quiescent(client, halt, resume, timeout=30.0,
                               walking_addr=walking_addr)

    pc_to_kind, cp_ids = {}, []
    if pc_scene is not None:
        cp_scene = install_breakpoint(client, pc_scene, conds[pc_scene])
        cp_verb  = install_breakpoint(client, pc_verb, conds[pc_verb])
        pc_to_kind = {pc_scene: "scene", pc_verb: "verb"}
        cp_ids = [cp_scene, cp_verb]
        print(f"[record] break #{cp_scene} @ ${pc_scene:04x} (scene)", flush=True)
        print(f"[record] break #{cp_verb}  @ ${pc_verb:04x} (verb)",  flush=True)
    if pc_input is not None:
        cp_input = install_breakpoint(client, pc_input, conds[pc_input])
        pc_to_kind[pc_input] = "input"
        cp_ids.append(cp_input)
        print(f"[record] break #{cp_input} @ ${pc_input:04x} (input)", flush=True)
    if pc_dialogue is not None:
        cp_dialogue = install_breakpoint(client, pc_dialogue, conds[pc_dialogue])
        pc_to_kind[pc_dialogue] = "dialogue"
        cp_ids.append(cp_dialogue)
        print(f"[record] break #{cp_dialogue} @ ${pc_dialogue:04x} (dialogue)", flush=True)
    if pc_room is not None:
        cp_room = install_breakpoint(client, pc_room, conds[pc_room])
        pc_to_kind[pc_room] = "room"
        cp_ids.append(cp_room)
        print(f"[record] break #{cp_room} @ ${pc_room:04x} (room)", flush=True)
    if pc_inv is not None:
        cp_inv = install_breakpoint(client, pc_inv, conds[pc_inv])
        pc_to_kind[pc_inv] = "inv"
        cp_ids.append(cp_inv)
        print(f"[record] break #{cp_inv} @ ${pc_inv:04x} (inv)", flush=True)
    if pc_click is not None:
        cp_click = install_breakpoint(client, pc_click, conds[pc_click])
        pc_to_kind[pc_click] = "click"
        cp_ids.append(cp_click)
        print(f"[record] break #{cp_click} @ ${pc_click:04x} (click)", flush=True)
    if args.snapshot is not None:
        snap_path = args.snapshot or (os.path.splitext(args.output)[0] + ".vsf")
        snap_path = os.path.abspath(snap_path)
        client.begin_tx()
        try:
            client.cmd_collect("r", prompts=2, timeout=5.0)
            client.cmd_collect(f'dump "{snap_path}"', prompts=1, timeout=30.0)
            client.cmd_collect("x", prompts=0, timeout=1.0)
        finally:
            client.end_tx()
        if os.path.exists(snap_path):
            print(f"[record] snapshot written: {snap_path} "
                  f"({os.path.getsize(snap_path)} bytes) — replay it with "
                  f"`replay_play.py {args.output} --from-snapshot`", flush=True)
        else:
            print(f"[record] WARNING: VICE wrote no snapshot at {snap_path}; "
                  f"replays of this recording will start from boot and will "
                  f"NOT be reproducible", flush=True)

    if not args.no_state:
        from replay_state import capture_anchor
        state_path = args.state or (os.path.splitext(args.output)[0] + ".state.json")
        if not quiet:
            print("[record] WARNING: game not quiescent (cutscene/speech/menu/"
                  "walk) after 30 s; taking the state anchor anyway", flush=True)
        anchor = capture_anchor(client, halt, resume, room_addr,
                                actor_x_addr, actor_y_addr,
                                note=f"anchor for {os.path.basename(args.output)}")
        if boot is not None:
            # replay_play sees this and replays from the same gated boot
            # instead of restoring the anchor.
            anchor["boot"] = {"gated": True, "loop": boot["loop"],
                              "room": boot["room"], "skips": boot["skips"],
                              "skip": not args.no_boot_skip}
            if seg and args.disk:
                anchor["boot"]["disk"] = os.path.basename(seg["in"])
        with open(state_path, "w") as f:
            json.dump(anchor, f, indent=1)
            f.write("\n")
        print(f"[record] state anchor written: {state_path} (room {anchor['room']}, "
              f"ego ({anchor['ego_x']},{anchor['ego_y']}), map_hash "
              f"{'$%02x' % anchor['map_hash'] if anchor.get('map_hash') is not None else '?'})"
              f" — replay with `replay_play.py {args.output} --step-gate`",
              flush=True)

    global CPATH_ADDRS, CPATH_N
    try:
        ca, ra, CPATH_N = cpath_ring(args.lbl)
        CPATH_ADDRS = (ca, ra)
    except (KeyError, OSError):
        CPATH_ADDRS = None
    if CPATH_ADDRS and model == "input":
        client.begin_tx()
        try:
            halt(client)
            client.cmd_collect("bank ram", prompts=1, timeout=2.0)
            cb = read_block(client, CPATH_ADDRS[0], CPATH_ADDRS[0] + 1)
            room_now = read_block(client, room_addr, room_addr)[0]
            resume(client)
        finally:
            client.end_tx()
        cnt = cb[0] | (cb[1] << 8)
        # Started in the boot's own wait room: the replay starts from the
        # boot, so keep the moves made there before recording began (as much
        # as the ring holds).
        if room_now in rs.replay_facts().get("boot_wait_rooms", []):
            cnt0 = (cnt - min(cnt, CPATH_N)) & 0xFFFF
        else:
            cnt0 = cnt
        CPATH_SEEN[0] = cnt0
        print(f"[record] cursor path ring = ${CPATH_ADDRS[1]:04x} x{CPATH_N} (count {cnt})", flush=True)
    elif model == "input":
        CPATH_ADDRS = None
        print("[record] WARNING: no _dbg_cpath in the .lbl (not a DEBUG_STEP build): "
              "the mouse's path between inputs is NOT recorded, and a Loom replay "
              "will drift where hover mattered", flush=True)
    if HOLD:
        HOLD = False
        resume(client)          # let go: the player takes it from here
    print(f"[record] recording to {args.output} — play, then Ctrl-C", flush=True)

    n = 0
    false_hits = 0
    # MAIN's own first bytes at each hooked address, for the false-hit check.
    expect_bytes = {pc: main_image_bytes(pc, 3, args.main_prg)
                    for pc in pc_to_kind}
    missing = [f"${pc:04x}" for pc, b in expect_bytes.items() if b is None]
    if missing:
        print(f"[record] WARNING: no MAIN image bytes for {', '.join(missing)}; "
              f"cart-shadow false hits at those addresses cannot be filtered",
              flush=True)
    coalesced = 0
    last_key = None
    last_cyc = None
    prev_obj = None     # obj_state[] at the previous event, for the delta

    def state_fields(ev: dict, snap: dict) -> None:
        """inv + obj_changes (and obj_base once) from the raw obj_state read."""
        nonlocal prev_obj
        from replay_state import inv_of, obj_delta
        obj = snap.pop("obj", None)
        if obj is None:
            return
        ev["inv"] = inv_of(obj)
        if prev_obj is None:
            ev["obj_base"] = obj.hex()
            ev["obj_changes"] = {}
        else:
            ev["obj_changes"] = obj_delta(prev_obj, obj)
        prev_obj = obj
    # PAL C64 is ~985248 cycles/s.
    coalesce_cycles = int(985248 * args.coalesce_ms / 1000.0)
    shut = False

    def shutdown(*_):
        # Idempotent, and tolerant of already-closed resources.  Ctrl-C lands
        # here while the socket is blocked in recv(); the sys.exit(0) below
        # then unwinds through main()'s `finally: shutdown()`, which used to
        # call this a SECOND time -- delete_breakpoints() hit "Bad file
        # descriptor" on the closed socket, the nested flush() hit "I/O
        # operation on closed file", and that ValueError replaced SystemExit(0),
        # so a clean Ctrl-C printed three tracebacks and exited 1.  Breakpoint
        # removal had actually succeeded; only the report looked like failure.
        nonlocal shut, n
        if shut:
            return
        shut = True
        if seg and seg["work"]:
            # The disk as the game left it -- after the insert-cart save, it
            # holds the travel save the next segment boots from.
            try:
                import shutil
                shutil.copy(seg["work"], seg["end"])
                print(f"\n[record] segment end disk saved: {seg['end']} (the next "
                      f"segment's --disk)", flush=True)
            except OSError as e:
                print(f"\n[record] WARNING: could not save the end disk ({e}); it is "
                      f"still at {seg['work']}", flush=True)
        # Terminal `end` event: the state the scenario is expected to END in.
        # Nothing else records what happened after the last click, and the
        # replayer's verdict is a comparison against exactly this.
        # Ctrl-C lands at an arbitrary point of the socket conversation, so
        # the first attempt can parse a stale prompt (it did: "incomplete mem
        # read for $cc3c").  Drain, then retry a few times.
        # Breakpoints FIRST.  Ctrl-C lands at an arbitrary point of the
        # socket conversation, and while the breakpoints stand the monitor
        # keeps delivering hits: the end snapshot's reads were torn by one
        # twice running (`r` answered with a bare prompt; `m $cc3c` answered
        # with a hit's cycle counter).  Nothing can interrupt the
        # capture once they are gone.
        try:
            delete_breakpoints(client, cp_ids)
        except OSError as e:
            print(f"\n[record] WARNING: could not remove breakpoints ({e}) — "
                  f"run `break` in the VICE monitor and `del <id>` any that "
                  f"are left, or they will halt the machine on the next click.",
                  flush=True)
        client.drain(0.5)
        client.rxbuf.clear()
        last = None
        for _ in range(4):
            try:
                client.drain(0.3)
                client.rxbuf.clear()
                snap = snapshot(client, room_addr, cursor_addr,
                                actor_x_addr, actor_y_addr, loop_addr,
                                need_regs=False)
                state_fields(snap, snap)
                cp = snap.pop("_cpath", None)
                ev = {"kind": "end", **snap}
                if cp is not None:
                    path, lost = cpath_take(*cp)
                    if path:
                        ev["path"] = path
                    if lost:
                        ev["path_lost"] = lost
                ev.pop("regs", None)
                if model == "input":
                    for k in ("v107", "v108", "v109", "v110"):
                        ev.pop(k, None)
                out_fp.write(json.dumps(ev) + "\n")
                n += 1
                last = None
                break
            except Exception as e:
                last = e
                try:
                    client.cmd_collect("x", prompts=0, timeout=0.2)
                except OSError:
                    pass
        if last is not None:
            print(f"\n[record] WARNING: could not record the end state ({last}); "
                  f"the replay will have no final verdict", flush=True)
        try:
            out_fp.flush()
            out_fp.close()
        except ValueError:
            pass          # already closed by an earlier shutdown
        client.close()
        print(f"\n[record] {n} events written to {args.output}"
              + (f" ({coalesced} repeats coalesced)" if coalesced else "")
              + (f" ({false_hits} cart-shadow false hits rejected)"
                 if false_hits else ""),
              flush=True)
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)

    try:
        while True:
            hit = client.wait_for(BREAK_HIT_RE, timeout=3600.0)
            if hit is None:
                continue
            # Drop everything in rxbuf BEFORE the hit so stale prompts
            # left behind by the previous snapshot's r/m/m/x cycle don't
            # poison the post-hit prompt search below.
            del client.rxbuf[: hit.start()]
            hit = BREAK_HIT_RE.search(client.rxbuf)   # re-match at offset 0
            pc_hit = int(hit.group(2), 16)
            # Now the FIRST prompt in rxbuf is unambiguously the one VICE
            # emits right after the hit line.
            prompt = client.wait_for(PROMPT_RE, timeout=2.0)
            if prompt is None:
                sys.stderr.write(f"[record] no prompt after hit at ${pc_hit:04x}\n")
                continue
            # Bound the parse slice on that prompt, i.e. everything VICE
            # emitted for THIS hit and nothing from the next one.
            #
            # This used to be `min(len(rxbuf), hit.end() + 200)` computed
            # BEFORE the wait above, so the slice normally stopped partway
            # through the detail line
            #   .C:836e  20 A5 BE  JSR $BEA5  - A:02 X:00 Y:01 SP:ee ..-B.IZ.  319305291
            # that was still arriving.  HIT_CODE_RE wants the bytes, near the
            # front, and usually matched; HIT_REGS_RE wants the registers AND
            # the free-running cycle counter, the very last field, and almost
            # never did.  That one off-by-order explains BOTH open symptoms in
            # the handoff: coalescing never fired a single time, and when the
            # slice stopped before the `.C:` line arrived at all the byte
            # filter leaked too -- which is what made a run of cart-shadow
            # hits look like "~40 genuine ui_set_verb(2) calls with no input"
            # and sent a whole session hunting a nonexistent engine storm.
            hit_end = prompt.end()
            # Coalesce a repeat BEFORE paying for a snapshot.  ui_handle_click
            # routes a click in the verb grid straight to ui_set_verb, and a
            # single button press re-registers for as long as it is held: one
            # recorded session had verb 2 logged 233 times in runs of 20, 158
            # and 53.  Each of those cost a full halted snapshot (~8 monitor
            # commands), which is what made recording crawl — worst around a
            # room load, where the room-change checkpoint joins in.
            #
            # The hit message already carries the registers (the event's
            # payload: verb id, object id, dialogue index) and a cycle counter,
            # so an identical hit arriving within --coalesce-ms of the previous
            # one is dropped for free.  Repeats further apart are kept: that is
            # a deliberate second click, not a held button.
            hregs = HIT_REGS_RE.search(client.rxbuf[:hit_end] or b"")
            hcode = HIT_CODE_RE.search(client.rxbuf[:hit_end] or b"")
            client.consume_through(PROMPT_RE)

            # FALSE HIT?  MAIN occupies $4000-$BFFF, but $8000-$BFFF is also
            # the window the cartridge is banked into, and VICE breaks on an
            # ADDRESS regardless of which bank is mapped there.  Four of the
            # five UI entry points live above $8000, so every time a ROM bank
            # executes at one of those addresses the checkpoint fires and the
            # recorder paid a full halted snapshot for it.
            #
            # Measured with a breakpoint on _ui_set_verb and NO input at all:
            # 21 hits in 12 s, every one showing `A9 00` at the PC where MAIN
            # has `20 A5 BE`.  One real click, by contrast, produced exactly
            # ONE hit. So the storm was never the clicks — it was Bank 17 (the
            # VM, $8000-$BFFF) running, and worst during a room load, when
            # Bank 18 hammers $8000-$9FFF. That is the "it crawls when a room
            # loads" report.
            #
            # The hit message shows the bytes actually at the PC, so the check
            # is free: if they are not MAIN's bytes, it was somebody else's
            # code and we resume without snapshotting.
            if hcode is not None and pc_hit in expect_bytes:
                want = expect_bytes[pc_hit]
                got = bytes.fromhex(hcode.group(2).decode().replace(" ", ""))
                k = min(len(want), len(got)) if want else 0
                if k and want[:k] != got[:k]:
                    false_hits += 1
                    client.begin_tx()
                    try:
                        client.cmd_collect("x", prompts=0, timeout=0.2)
                    finally:
                        client.end_tx()
                    continue

            kind = pc_to_kind.get(pc_hit, f"unknown@${pc_hit:04x}")
            if hregs is not None and pc_to_kind.get(pc_hit) != "input":
                # Never for "input": a double-click IS two identical hits in
                # quick succession (Loom SC_6), and keys are edge-triggered.
                # Key on the bytes that actually carry the argument.  A u8
                # parameter (verb id, inventory row, dialogue index) arrives in
                # A alone; X is leftover and varies between otherwise identical
                # hits, which defeated coalescing entirely: room 28 produced 40
                # ui_set_verb(2) hits in 10 s with NO input and not one of them
                # coalesced.  Only a u16 argument (scene obj_id) uses A and X.
                wide = pc_to_kind.get(pc_hit) == "scene"
                if pc_to_kind.get(pc_hit) == "click":
                    key = (pc_hit,)            # no argument: coalesce on time alone
                elif wide:
                    key = (pc_hit, hregs.group(1), hregs.group(2))
                else:
                    key = (pc_hit, hregs.group(1))
                cyc = int(hregs.group(4))
                if (key == last_key and last_cyc is not None
                        and 0 <= cyc - last_cyc < coalesce_cycles):
                    coalesced += 1
                    last_cyc = cyc
                    client.begin_tx()
                    try:
                        client.cmd_collect("x", prompts=0, timeout=0.2)
                    finally:
                        client.end_tx()
                    continue
                last_key, last_cyc = key, cyc
            try:
                snap = snapshot(client, room_addr, cursor_addr,
                                actor_x_addr, actor_y_addr, loop_addr,
                                read_dlg=(kind == "dialogue"),
                                read_target=(kind == "room"),
                                read_inv=(kind == "inv"),
                                read_input=(kind == "input"))
            except Exception as e:
                # Never leave the CPU halted — emergency resume.
                sys.stderr.write(f"[record] snapshot error @ ${pc_hit:04x}: {e}\n")
                try:
                    client.begin_tx()
                    client.cmd_collect("x", prompts=0, timeout=0.2)
                finally:
                    client.end_tx()
                continue
            state_fields(snap, snap)      # pops the raw table off snap first
            cp = snap.pop("_cpath", None)
            ev = {"kind": kind, "pc": pc_hit, **snap}
            if cp is not None:
                path, lost = cpath_take(*cp)
                if path:
                    ev["path"] = path
                if lost:
                    ev["path_lost"] = lost
            if kind == "scene":
                # u16 obj_id arrives in A/X (LSB/MSB) per cc65 fastcall.
                ev["obj"] = snap["regs"]["a"] | (snap["regs"]["x"] << 8)
                # Cross-check against the game's object directory: every
                # object click commits on the click's own frame (since
                # 2026-10-15 SC_002 walks; before, only map shortcuts did),
                # so this breakpoint fires right after the click's and the
                # register line can be read torn -- obj 57353 (0xE009) was
                # recorded for the Sword Master's house (234) that way.
                # Recorded as is: replay_play.py's
                # resolve_click_events replays the preceding `click` instead,
                # and a real click resolves and commits the object itself.
                known = rs.known_object_ids()
                if (known is not None and ev["obj"] and ev["obj"] not in known):
                    print(f"[record] WARNING: scene obj {ev['obj']} is no known "
                          f"id (torn register read?); recorded as is, the replay "
                          f"falls back to the click", flush=True)
            elif kind == "verb":
                ev["verb"] = snap["regs"]["a"]
            elif kind == "dialogue":
                # u8 dlg_index arrives in A per cc65 fastcall. Resolve it to the
                # option's verb_id/msg_id from the dlg tables read in snapshot().
                idx = snap["regs"]["a"]
                ev["dlg_index"] = idx
                choice = snap.get("dlg_choice_ids", [])
                msgs   = snap.get("dlg_msg_ids", [])
                ev["verb"]   = choice[idx] if idx < len(choice) else None
                ev["msg_id"] = msgs[idx]   if idx < len(msgs)   else None
            elif kind == "inv":
                # u8 visible-window row arrives in A per cc65 fastcall. Resolve
                # it to the slot's obj_id from the inv window read in snapshot()
                # so the replayer can re-find the slot even if inventory order
                # drifts between record and replay.
                row = snap["regs"]["a"]
                ev["slot"] = row
                window = snap.pop("inv_window", [])
                ev["obj"] = window[row] if row < len(window) else None
            elif kind == "click":
                pass        # payload is the world position already in snap (vmx/vmy/cur)
            elif kind == "input":
                ev["area"], ev["code"], ev["mode"] = ev.pop("input")
            elif kind == "room":
                # Proximity-intercepted (or scripted) room load. snap["room"] is
                # the OLD room (current_room at entry); to_room is the target.
                # ego is where the ego stood when the load fired — the position
                # the replayer walks back to in order to re-trigger it.
                ev["from"] = snap["room"]
                ev["room"] = snap.pop("to_room", None)
            ev.pop("regs", None)
            if model == "input":
                # MI1's sentence vars mean nothing to an input-model game
                for k in ("v107", "v108", "v109", "v110"):
                    ev.pop(k, None)
            out_fp.write(json.dumps(ev) + "\n")
            out_fp.flush()
            n += 1
            if n <= 3 or n % 10 == 0:
                print(f"[record] event #{n}: {kind}", flush=True)
    finally:
        shutdown()


if __name__ == "__main__":
    sys.exit(main())
