"""Static bytecode validator for all game scripts.

Walks every script's bytecode opcode-by-opcode, validating structure,
jump targets, message indices, and variable bounds. Catches converter
encoding bugs without needing VICE.

Run:
    python3 -m pytest tools/tests/test_bytecode_validator.py -v
"""
import json
import sys
import warnings
from pathlib import Path

import pytest

# Import opcodes from convert_scripts (single source of truth)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scumm2mi64.util import instruction_size, message_byte_offset  # noqa: E402
from scumm2mi64.high_locals import MAX_NATIVE_LOCAL, max_local  # noqa: E402
from scumm2mi64.opcodes import OP_LOCALS  # noqa: E402
from convert_scripts import (
    OP_NOP, OP_LDI, OP_LDG, OP_STG, OP_LDL, OP_STL,
    OP_ADD, OP_SUB, OP_MUL, OP_DIV, OP_MOD,
    OP_EQ, OP_NE, OP_LT, OP_GT, OP_LE, OP_GE,
    OP_AND, OP_OR, OP_NOT, OP_NEG,
    OP_JMP, OP_JZ, OP_JNZ,
    OP_DUP, OP_DROP,
    OP_INCG, OP_DECG,
    OP_YIELD, OP_DELAY, OP_STOP, OP_CALL, OP_RAND,
    OP_LDROOM, OP_WALKTO_BASE, OP_PRINT_BASE, OP_PRINTEGO_SCUMM,
    OP_ACTOROPS_BASE, OP_WAIT,
    OP_VERBOP, OP_PICKUP, OP_GETOWN, OP_SETOWN, OP_FINDOBJ,
    OP_SETSTATE, OP_GETSTATE,
    OP_GETACTX, OP_GETACTY, OP_SETOBJNAME, OP_WALKDIST,
    OP_WALKOBJ_BASE, OP_PUTACT_BASE, OP_CUTSCENE, OP_ENDCUTSCENE,
    OP_BEGINOVERRIDE, OP_ENDOVERRIDE, OP_STARTOBJ,
    OP_SOUND_CMD, OP_SOUND_QUERY, OP_GETACTFACING, OP_GETACTFACING_V,
    OP_FACEACTOR_BASE, OP_ANIMCOSTUME_BASE,
    OP_DIALOGUE_BEGIN, OP_DIALOGUE_ADD, OP_DIALOGUE_WAIT, OP_DIALOGUE_END,
    OP_PANCAMERA, OP_SETCAMERA, OP_ROOMSCROLL, OP_FOLLOWCAM,
    OP_START_GLOBAL, OP_WALKTOACTOR, OP_PRINT,
)

# Opcodes that contain jump target addresses
JUMP_OPCODES = {OP_JMP, OP_JZ, OP_JNZ, OP_CALL, OP_BEGINOVERRIDE}

# Opcodes that reference global variable indices
GLOBAL_VAR_OPCODES = {OP_LDG, OP_STG, OP_INCG, OP_DECG}

# Opcodes that reference local variable indices
LOCAL_VAR_OPCODES = {OP_LDL, OP_STL}


# ---------------------------------------------------------------------------
# Script discovery
# ---------------------------------------------------------------------------
from game_paths import GamePaths  # noqa: E402
_ROOMS_DIR = GamePaths().rooms     # data/<game-id>/rooms ($SCUMM64_GAME)


def _discover_scripts():
    """Yield (room_name, script_name, offset, end, bytecode, messages, collision_sizes)
    for every script across all rooms."""
    for room_dir in sorted(_ROOMS_DIR.iterdir()):
        scripts_path = room_dir / "scripts.json"
        if not scripts_path.exists():
            continue
        data = json.loads(scripts_path.read_text())
        bc = data.get("bytecode", [])
        msgs = data.get("messages", [])
        collision_sizes = {int(k): v for k, v in data.get("_collision_sizes", {}).items()}

        if not bc:
            continue

        room_name = room_dir.name

        # Collect all script start offsets
        script_starts = []  # (name, offset)

        entry = data.get("entry_script")
        if entry is not None:
            script_starts.append(("entry", entry))

        exit_s = data.get("exit_script")
        if exit_s is not None:
            script_starts.append(("exit", exit_s))

        for ls in data.get("local_scripts", []):
            script_starts.append((f"LS_{ls['script_num']}", ls["offset"]))

        for obj_script in data.get("object_scripts", []):
            name = f"obj_{obj_script['obj_id']}_v{obj_script['verb']}"
            script_starts.append((name, obj_script["offset"]))

        # Deduplicate by offset (shared handlers) and sort
        seen_offsets = {}
        for name, off in script_starts:
            if off not in seen_offsets:
                seen_offsets[off] = name
            else:
                seen_offsets[off] += f"+{name}"
        sorted_scripts = sorted(seen_offsets.items())

        # Determine end offset for each script
        for i, (off, name) in enumerate(sorted_scripts):
            if i + 1 < len(sorted_scripts):
                end = sorted_scripts[i + 1][0]
            else:
                end = len(bc)
            yield room_name, name, off, end, bc, msgs, collision_sizes


def _param_id(room, name, off, end, bc, msgs, collision_sizes):
    return f"{room}-{name}@{off}"


_ALL_SCRIPTS = list(_discover_scripts())


def walk_bytecode(bc, start, end, collision_sizes):
    """Walk bytecode from start to end, returning (opcode_positions, issues, has_unresolved_collisions).

    Sizes come from scumm2mi64.util.instruction_size — the SAME walk
    adjust_message_ids does — so this validator can never drift from the
    converter's own idea of the format (it used to carry a private copy of
    the size table, which went stale and failed 150 healthy scripts).

    opcode_positions: set of bytecode offsets that are opcode boundaries
    issues: list of (offset, message) for structural problems
    has_unresolved_collisions: always False (no opcode collisions remain)
    """
    positions = set()
    issues = []
    i = start
    while i < end:
        positions.add(i)
        size = instruction_size(bc, i, collision_sizes)
        if i + size > end:
            issues.append((i, f"Opcode 0x{bc[i]:02X} at {i} extends past script end ({i + size} > {end})"))
            break
        i += size
    return positions, issues, False


# ---------------------------------------------------------------------------
# Parametrized test IDs
# ---------------------------------------------------------------------------
_SCRIPT_IDS = [_param_id(*s) for s in _ALL_SCRIPTS]


@pytest.fixture(params=range(len(_ALL_SCRIPTS)), ids=_SCRIPT_IDS)
def script_data(request):
    """Fixture providing (room, name, start, end, bc, msgs, collision_sizes)."""
    return _ALL_SCRIPTS[request.param]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestWalkIntegrity:
    """Verify opcode walk reaches script end cleanly."""

    def test_walk_completes(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        positions, issues, _ = walk_bytecode(bc, start, end, collision_sizes)

        assert not issues, (
            f"{room}/{name}: bytecode walk issues:\n" +
            "\n".join(f"  [{off}] {msg}" for off, msg in issues)
        )

        # Walk should land exactly on 'end' (or on a STOP inside the script)
        assert len(positions) > 0, f"{room}/{name}: empty script"


class TestJumpTargets:
    """Verify jump targets are within bounds and land on opcode boundaries."""

    def test_jump_bounds_and_alignment(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        positions, _, unresolved = walk_bytecode(bc, start, end, collision_sizes)
        if unresolved:
            pytest.skip("collision_sizes missing — regenerate scripts.json")
        bc_len = len(bc)
        issues = []

        for pos in sorted(positions):
            op = bc[pos]
            if op not in JUMP_OPCODES:
                continue

            if pos + 2 >= bc_len:
                issues.append(f"[{pos}] Jump 0x{op:02X} missing target bytes")
                continue

            target = bc[pos + 1] | (bc[pos + 2] << 8)

            # Bounds check — targets should be within total bytecode
            if target >= bc_len:
                issues.append(f"[{pos}] Jump 0x{op:02X} target {target} >= bytecode length {bc_len}")
                continue

            # Alignment check — target should land on an opcode boundary
            # But we can only check within our own script's walk, plus targets
            # may point to other scripts (CALL). So only check if target is
            # within our script range.
            if start <= target < end and target not in positions:
                issues.append(f"[{pos}] Jump 0x{op:02X} target {target} not on opcode boundary")

        assert not issues, (
            f"{room}/{name}: jump target issues:\n" +
            "\n".join(f"  {msg}" for msg in issues)
        )


class TestMessageIndices:
    """Verify message index bytes reference valid entries."""

    def test_message_bounds(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        positions, _, unresolved = walk_bytecode(bc, start, end, collision_sizes)
        if unresolved:
            pytest.skip("collision_sizes missing — regenerate scripts.json")
        num_msgs = len(msgs)

        if num_msgs == 0:
            return  # No messages to validate

        issues = []
        for pos in sorted(positions):
            op = bc[pos]
            msg_byte_offset = message_byte_offset(bc, pos)
            if msg_byte_offset is None:
                continue
            msg_pos = pos + msg_byte_offset
            if msg_pos >= len(bc):
                issues.append(f"[{pos}] Msg opcode 0x{op:02X} missing msg index byte")
                continue

            msg_idx = bc[msg_pos]
            if msg_idx >= num_msgs:
                issues.append(
                    f"[{pos}] 0x{op:02X} msg index {msg_idx} >= num_messages {num_msgs}"
                )

        assert not issues, (
            f"{room}/{name}: message index issues:\n" +
            "\n".join(f"  {msg}" for msg in issues)
        )


class TestVariableBounds:
    """Verify global and local variable indices are in range."""

    def test_global_bounds(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        positions, _, unresolved = walk_bytecode(bc, start, end, collision_sizes)
        if unresolved:
            pytest.skip("collision_sizes missing — regenerate scripts.json")
        issues = []

        for pos in sorted(positions):
            op = bc[pos]
            if op not in GLOBAL_VAR_OPCODES:
                continue

            if pos + 1 >= len(bc):
                issues.append(f"[{pos}] Global var opcode 0x{op:02X} missing index byte")
                continue

            var_idx = bc[pos + 1]
            # VM supports 256 globals (0-255)
            # No check needed since u8 is always < 256

        # Just verify we can read all var indices without issues
        assert not issues

    def test_local_bounds(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        positions, _, unresolved = walk_bytecode(bc, start, end, collision_sizes)
        if unresolved:
            pytest.skip("collision_sizes missing — regenerate scripts.json")
        issues = []

        for pos in sorted(positions):
            op = bc[pos]
            if op not in LOCAL_VAR_OPCODES:
                continue

            if pos + 1 >= len(bc):
                issues.append(f"[{pos}] Local var opcode 0x{op:02X} missing index byte")
                continue

            local_idx = bc[pos + 1]
            # Local[7..max_local] live in the slot's frame, which only a
            # script that STARTS with OP_LOCALS has (plan_vm_high_locals.md).
            top = max_local() if bc[start] == OP_LOCALS else MAX_NATIVE_LOCAL
            if local_idx > top:
                issues.append(
                    f"[{pos}] 0x{op:02X} local index {local_idx} > {top} "
                    f"(Local[7+] need OP_LOCALS first; max_local "
                    f"{max_local()})"
                )

        assert not issues, (
            f"{room}/{name}: local variable issues:\n" +
            "\n".join(f"  {msg}" for msg in issues)
        )


class TestCollisionInfo:
    """Informational: report scripts with opcode byte collisions."""

    def test_collision_report(self, script_data):
        room, name, start, end, bc, msgs, collision_sizes = script_data
        collisions_in_range = {
            pos: size for pos, size in collision_sizes.items()
            if start <= pos < end
        }
        if collisions_in_range:
            collision_details = ", ".join(
                f"0x{bc[pos]:02X}@{pos}({size}B)"
                for pos, size in sorted(collisions_in_range.items())
                if pos < len(bc)
            )
            warnings.warn(f"{room}/{name}: {len(collisions_in_range)} collision(s): {collision_details}")


# ---------------------------------------------------------------------------
# Summary test — overall statistics
# ---------------------------------------------------------------------------

class TestScriptDiscovery:
    """Meta-test: verify we discover a reasonable number of scripts."""

    def test_minimum_scripts(self):
        """We should find at least 50 scripts across all rooms."""
        assert len(_ALL_SCRIPTS) >= 50, (
            f"Only found {len(_ALL_SCRIPTS)} scripts — expected at least 50"
        )

    def test_minimum_rooms(self):
        """We should find scripts in at least 5 rooms."""
        rooms = {s[0] for s in _ALL_SCRIPTS}
        assert len(rooms) >= 5, (
            f"Only found scripts in {len(rooms)} rooms — expected at least 5"
        )
