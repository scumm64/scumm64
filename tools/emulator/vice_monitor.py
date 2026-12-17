#!/usr/bin/env python3
"""
VICE Monitor Clients

Two implementations:
  - VICEMonitor:     Binary monitor protocol (VICE 3.5+, -binarymonitor flag)
  - TextVICEMonitor: Text remote monitor protocol (VICE 3.3 snap, -remotemonitor flag)

The text monitor is needed for the vice-jz snap package which only supports
the older text protocol.
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401

import re
import socket
import struct
import time
from typing import List, Optional, Tuple


# ===================================================================
# Text-based remote monitor (VICE 3.3 snap)
# ===================================================================

_PROMPT_RE = re.compile(r'\(C:\$[0-9a-fA-F]{4}\)')


class TextVICEMonitor:
    """Client for VICE text-based remote monitor (-remotemonitor).

    Protocol notes (VICE 3.3):
      - On connect: VICE sends nothing until client sends a command.
      - First command triggers monitor entry: VICE sends an entry prompt,
        then the command response, then a response prompt (2 prompts total).
      - Subsequent commands while in monitor: 1 prompt per command.
      - ``x`` resumes emulation.  The next command after ``x`` again produces
        2 prompts (re-entry + response).
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 6502):
        self.host = host
        self.port = port
        self.sock: Optional[socket.socket] = None
        self._need_extra_prompt = True  # first command after connect/resume

    def connect(self, timeout: float = 5.0) -> bool:
        """Connect and synchronise with the monitor."""
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect((self.host, self.port))
            # Sync: send dummy command, consume entry prompt + response prompt
            self._need_extra_prompt = True
            self._command("r")
            return True
        except (socket.error, socket.timeout):
            self.sock = None
            return False

    def disconnect(self):
        """Close the connection.  VICE resumes emulation."""
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
            self.sock = None

    # -- Low-level protocol helpers --

    def _read_prompts(self, n: int, timeout: float = 5.0) -> str:
        """Read data until *n* prompt patterns have been seen."""
        if not self.sock:
            raise ConnectionError("Not connected")
        buf = b""
        self.sock.settimeout(timeout)
        while True:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("Connection closed")
            buf += chunk
            text = buf.decode("latin-1")
            if len(_PROMPT_RE.findall(text)) >= n:
                return text

    def _command(self, cmd: str) -> str:
        """Send a command and return the response text (between prompts).

        Handles the extra entry-prompt that appears after connect or resume.
        """
        if not self.sock:
            raise ConnectionError("Not connected")
        n = 2 if self._need_extra_prompt else 1
        self._need_extra_prompt = False
        self.sock.sendall((cmd + "\n").encode("latin-1"))
        text = self._read_prompts(n)
        # Extract response: text between the last two prompts (or before the
        # only prompt if n==1).
        matches = list(_PROMPT_RE.finditer(text))
        if len(matches) >= 2:
            return text[matches[-2].end():matches[-1].start()].strip()
        elif matches:
            return text[:matches[0].start()].strip()
        return text.strip()

    # -- Public API (same interface as VICEMonitor where possible) --

    def read_memory(self, start: int, end: int) -> bytes:
        """Read memory from *start* to *end* (inclusive).  Returns bytes."""
        resp = self._command(f"m {start:04x} {end:04x}")
        data = bytearray()
        for line in resp.split("\n"):
            line = line.strip()
            if not (line.startswith(">C:") or line.startswith(">c:")):
                continue
            # Format (VICE 3.3, 16 bytes/line, 4-byte groups):
            #   >C:cf20  fd 00 55 01  00 00 55 01  ...   ..U...U.........
            # Hex and ASCII sections are separated by 3+ spaces.
            remainder = line[7:]  # everything after ">C:xxxx"
            hex_section = remainder.split("   ")[0]  # before ASCII column
            for tok in hex_section.split():
                if len(tok) == 2:
                    try:
                        data.append(int(tok, 16))
                    except ValueError:
                        pass
        return bytes(data)

    def write_memory(self, start: int, data: bytes):
        """Write *data* to memory beginning at *start*."""
        for offset in range(0, len(data), 8):
            chunk = data[offset : offset + 8]
            addr = start + offset
            hex_str = " ".join(f"{b:02x}" for b in chunk)
            self._command(f"> {addr:04x} {hex_str}")

    def resume(self):
        """Resume emulation (``x`` command).

        The next read/write call will automatically consume the re-entry
        prompt that VICE sends when the monitor is re-entered.
        """
        if not self.sock:
            raise ConnectionError("Not connected")
        self.sock.sendall(b"x\n")
        self._need_extra_prompt = True

    def ping(self) -> bool:
        try:
            self._command("r")
            return True
        except Exception:
            return False


def wait_for_text_vice(host: str = "127.0.0.1", port: int = 6502,
                       timeout: float = 30.0,
                       poll_interval: float = 0.5) -> Optional[TextVICEMonitor]:
    """Wait for VICE text remote monitor to become available.

    Returns a connected TextVICEMonitor or None on timeout.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        monitor = TextVICEMonitor(host, port)
        if monitor.connect(timeout=2.0):
            return monitor
        time.sleep(poll_interval)
    return None


# ===================================================================
# Binary monitor (VICE 3.5+)
# ===================================================================

class VICEMonitor:
    """Client for VICE binary monitor protocol."""

    # Command codes
    CMD_MEMORY_GET = 0x01
    CMD_MEMORY_SET = 0x02
    CMD_REGISTERS_GET = 0x31
    CMD_EXIT = 0xAA
    CMD_QUIT = 0xBB
    CMD_PING = 0x81
    CMD_RESET = 0xCC

    # Response types
    RESP_MEMORY = 0x01
    RESP_REGISTERS = 0x31

    API_VERSION = 0x02

    def __init__(self, host: str = "127.0.0.1", port: int = 6502):
        self.host = host
        self.port = port
        self.sock: Optional[socket.socket] = None
        self.request_id = 0

    def connect(self, timeout: float = 5.0) -> bool:
        """Connect to VICE binary monitor."""
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(timeout)
            self.sock.connect((self.host, self.port))

            # Consume any initial unsolicited messages from VICE
            self.sock.setblocking(False)
            try:
                while True:
                    data = self.sock.recv(4096)
                    if not data:
                        break
            except BlockingIOError:
                pass  # No more data
            self.sock.setblocking(True)
            self.sock.settimeout(timeout)

            return True
        except (socket.error, socket.timeout) as e:
            self.sock = None
            return False

    def disconnect(self):
        """Disconnect from VICE."""
        if self.sock:
            try:
                self.sock.close()
            except:
                pass
            self.sock = None

    def _next_request_id(self) -> int:
        self.request_id += 1
        return self.request_id

    def _send_command(self, cmd_type: int, body: bytes = b'') -> int:
        """Send a command and return the request ID."""
        if not self.sock:
            raise ConnectionError("Not connected")

        req_id = self._next_request_id()

        # Build header
        # STX (1) + API version (1) + body length (4) + request ID (4) + cmd type (1) = 11 bytes
        header = struct.pack('<BBIIB',
            0x02,               # STX
            self.API_VERSION,   # API version
            len(body),          # Body length (4 bytes)
            req_id,             # Request ID (4 bytes)
            cmd_type            # Command type (1 byte)
        )

        self.sock.sendall(header + body)
        return req_id

    def _recv_response(self, expected_req_id: int = None) -> Tuple[int, int, int, bytes]:
        """
        Receive a response, skipping unsolicited messages if needed.
        Returns: (response_type, error_code, request_id, body)
        """
        if not self.sock:
            raise ConnectionError("Not connected")

        while True:
            # Read header (12 bytes): STX(1) + API(1) + body_len(4) + resp_type(1) + error(1) + req_id(4)
            header = b''
            while len(header) < 12:
                chunk = self.sock.recv(12 - len(header))
                if not chunk:
                    raise ConnectionError("Connection closed")
                header += chunk

            # Parse header: <BBIBBI = 1+1+4+1+1+4 = 12 bytes
            stx, api_ver, body_len, resp_type, error_code, req_id = struct.unpack('<BBIBBI', header)

            if stx != 0x02:
                raise ValueError(f"Invalid STX byte: {stx:#x}")

            # Read body
            body = b''
            while len(body) < body_len:
                chunk = self.sock.recv(body_len - len(body))
                if not chunk:
                    raise ConnectionError("Connection closed")
                body += chunk

            # If we're waiting for a specific request, skip unsolicited messages
            if expected_req_id is not None and req_id != expected_req_id:
                continue  # Skip this message and read next

            return resp_type, error_code, req_id, body

    def read_memory(self, start: int, end: int, bank: int = 0) -> bytes:
        """
        Read memory from start to end address (inclusive).

        Args:
            start: Start address (0x0000-0xFFFF)
            end: End address (0x0000-0xFFFF)
            bank: Bank ID (0 for main memory)

        Returns:
            Bytes read from memory
        """
        # Command body: side_effects (1) + start (2) + end (2) + memspace (1) + bank (2)
        body = struct.pack('<BHHBH',
            0x00,       # Side effects: 0 = no side effects
            start,      # Start address
            end,        # End address
            0x00,       # Memory space: 0 = main memory
            bank        # Bank ID
        )

        req_id = self._send_command(self.CMD_MEMORY_GET, body)
        resp_type, error, resp_req_id, resp_body = self._recv_response(req_id)

        if error != 0:
            raise RuntimeError(f"Memory read error: {error:#x}")

        # Response body: length (2) + data
        if len(resp_body) >= 2:
            length = struct.unpack('<H', resp_body[:2])[0]
            return resp_body[2:2+length]

        return b''

    def write_memory(self, start: int, data: bytes, bank: int = 0):
        """Write data to memory starting at address."""
        # Command body: side_effects (1) + start (2) + end (2) + memspace (1) + bank (2) + data
        end = start + len(data) - 1
        body = struct.pack('<BHHBH',
            0x01,       # Side effects: 1 = allow
            start,      # Start address
            end,        # End address
            0x00,       # Memory space: 0 = main memory
            bank        # Bank ID
        ) + data

        req_id = self._send_command(self.CMD_MEMORY_SET, body)
        resp_type, error, resp_req_id, resp_body = self._recv_response(req_id)

        if error != 0:
            raise RuntimeError(f"Memory write error: {error:#x}")

    def exit_monitor(self):
        """Return control to emulation."""
        req_id = self._send_command(self.CMD_EXIT)
        self._recv_response(req_id)

    def quit_vice(self):
        """Terminate VICE."""
        try:
            req_id = self._send_command(self.CMD_QUIT)
            self._recv_response(req_id)
        except:
            pass  # VICE may close connection immediately

    def ping(self) -> bool:
        """Check if connection is alive."""
        try:
            req_id = self._send_command(self.CMD_PING)
            resp_type, error, resp_req_id, resp_body = self._recv_response(req_id)
            return error == 0
        except:
            return False


# ===================================================================
# VMStateReader (works with either monitor type)
# ===================================================================

class VMStateReader:
    """Read SCUMM64 VM state from VICE memory."""

    # Memory addresses (from romcall.h / vm_rom.c)
    # VM state is in $CF00-$CFFF region
    VM_EVAL_STACK = 0xCF20      # 8 entries × 2 bytes = 0xCF20-0xCF2F
    VM_STACK_PTR = 0xCF30       # 1 byte: stack pointer (0-7)
    VM_SLOTS_ADDR = 0xCF31      # 4 slots × 7 bytes each
    VM_ACTIVE_SLOT = 0xCF4D     # Currently executing slot
    VM_PC = 0xCF4E              # 2 bytes: current PC (lo/hi)
    VM_HALTED = 0xCF50          # Working halt flag
    VM_YIELD_FLAG = 0xCF58      # 0=continue, 1=yield, 2=delay, 3=stop
    VM_GLOBALS = 0xCC20         # Global variables (256 × 2 bytes)

    # Slot structure (7 bytes each):
    # +0,+1: PC (lo/hi)
    # +2: state (0=inactive, 1=running, 2=waiting)
    # +3: wait_type
    # +4,+5: delay (lo/hi)
    # +6: reserved
    SLOT_SIZE = 7

    def __init__(self, monitor):
        self.monitor = monitor

    def read_vm_state(self) -> dict:
        """Read VM state from memory."""
        # Read VM state block ($CF20-$CF5F)
        state_block = self.monitor.read_memory(0xCF20, 0xCF5F)

        # Parse eval stack (8 entries, 16 bytes)
        stack = []
        sp = state_block[0x10]  # VM_STACK_PTR at $CF30, offset 0x10
        for i in range(min(sp, 8)):
            lo = state_block[i * 2]
            hi = state_block[i * 2 + 1]
            stack.append(lo | (hi << 8))

        # Parse current execution state
        pc_lo = state_block[0x2E]  # $CF4E - $CF20 = 0x2E
        pc_hi = state_block[0x2F]
        pc = pc_lo | (pc_hi << 8)

        active_slot = state_block[0x2D]  # $CF4D - $CF20
        halted = state_block[0x30]       # $CF50 - $CF20
        yield_flag = state_block[0x38]   # $CF58 - $CF20

        # Parse slot states
        slots = []
        for i in range(4):
            base = 0x11 + i * self.SLOT_SIZE  # $CF31 - $CF20 = 0x11
            slot_pc = state_block[base] | (state_block[base + 1] << 8)
            slot_state = state_block[base + 2]
            slot_wait = state_block[base + 3]
            slot_delay = state_block[base + 4] | (state_block[base + 5] << 8)
            slots.append({
                'pc': slot_pc,
                'state': slot_state,
                'wait_type': slot_wait,
                'delay': slot_delay
            })

        return {
            'pc': pc,
            'sp': sp,
            'stack': stack,
            'active_slot': active_slot,
            'halted': halted,
            'yield_flag': yield_flag,
            'slots': slots
        }

    def read_globals(self, start: int = 0, count: int = 16) -> List[int]:
        """Read VM global variables."""
        addr = self.VM_GLOBALS + start * 2
        data = self.monitor.read_memory(addr, addr + count * 2 - 1)
        return [data[i*2] | (data[i*2+1] << 8) for i in range(count)]


def wait_for_vice(host: str = "127.0.0.1", port: int = 6502,
                  timeout: float = 30.0, poll_interval: float = 0.5) -> Optional[VICEMonitor]:
    """
    Wait for VICE to become available on the binary monitor port.

    Returns a connected VICEMonitor or None if timeout.
    """
    start = time.time()
    while time.time() - start < timeout:
        monitor = VICEMonitor(host, port)
        if monitor.connect(timeout=1.0):
            return monitor
        time.sleep(poll_interval)
    return None


if __name__ == "__main__":
    import sys

    # Simple test: connect and read memory
    print("Connecting to VICE binary monitor...")
    monitor = VICEMonitor()

    if not monitor.connect():
        print("Failed to connect. Make sure VICE is running with -binarymonitor")
        sys.exit(1)

    print("Connected!")

    # Read first 256 bytes
    try:
        data = monitor.read_memory(0x0000, 0x00FF)
        print(f"Read {len(data)} bytes from zero page")

        # Read VM state
        reader = VMStateReader(monitor)
        state = reader.read_vm_state()
        print(f"VM State: PC=${state['pc']:04X} SP={state['sp']} Active={state['active_slot']}")
        print(f"  Halted={state['halted']} Yield={state['yield_flag']}")
        print(f"  Stack: {[f'${v:04X}' for v in state['stack']]}")
        print("  Slots:")
        for i, slot in enumerate(state['slots']):
            print(f"    [{i}] PC=${slot['pc']:04X} state={slot['state']} wait={slot['wait_type']} delay={slot['delay']}")

        # Read first 8 globals
        globals_vals = reader.read_globals(0, 8)
        print(f"  Globals[0-7]: {[f'${v:04X}' for v in globals_vals]}")

    finally:
        monitor.disconnect()
        print("Disconnected.")
