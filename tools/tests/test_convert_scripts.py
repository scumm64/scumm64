"""Tests for convert_scripts.py — SCUMM64 SCUMM script converter.

Priority order:
  1. adjust_message_ids regressions (Bugs #1, #3)
  3. OPCODE_SIZES completeness meta-tests
  4. Core emit operations
  5. Coordinate scaling
  6. Message table
  7. Variable helpers
  8. Labels and fixups

Sections 2 (object-id byte widths) and 9 (parse_condition/parse_actor), and
the parse_text_content tests, exercised the descumm-TEXT converter API
(convert_instruction & co.) removed in the 2026-03-14 binary-reader rewrite;
tests/test_bytecode_validator.py now walks every converted script with the
converter's own instruction_size() instead.
"""
import pytest
import convert_scripts
from scumm2mi64.opcodes import bit_to_packed
from convert_scripts import (
    ScriptConverter,
    adjust_message_ids,
    bit_to_var_and_bit,
    _var_literal,
    _var_global_id,
    _var_local_id,
    _var_bit_id,
    _emit_var_load,
    _emit_var_store,
    _global_remap,
    OP_NOP, OP_LDI, OP_LDG, OP_STG, OP_ADD, OP_SUB, OP_MUL,
    OP_EQ, OP_NE, OP_LT, OP_GT, OP_LE, OP_GE, OP_AND, OP_OR, OP_NOT,
    OP_JMP, OP_JZ, OP_JNZ, OP_YIELD, OP_DELAY, OP_STOP,
    OP_LDROOM, OP_WALKTO_BASE, OP_PRINT_BASE, OP_PRINTEGO_SCUMM,
    OP_ACTOROPS_BASE, OP_INCG, OP_DECG,
    OP_WAIT, OP_CALL, OP_RAND, OP_DIV, OP_NEG, OP_DUP, OP_DROP,
    OP_VERBOP, OP_PICKUP, OP_GETOWN, OP_SETOWN, OP_FINDOBJ,
    OP_SETSTATE, OP_GETSTATE, OP_LDL, OP_STL,
    OP_GETACTX, OP_GETACTY, OP_SETOBJNAME, OP_WALKDIST,
    OP_WALKOBJ_BASE, OP_PUTACT_BASE, OP_CUTSCENE, OP_ENDCUTSCENE,
    OP_BEGINOVERRIDE, OP_ENDOVERRIDE, OP_STARTOBJ,
    OP_SOUND_CMD, OP_FACEACTOR_BASE, OP_ANIMCOSTUME_BASE,
    OP_DIALOGUE_BEGIN, OP_DIALOGUE_ADD, OP_DIALOGUE_WAIT, OP_DIALOGUE_END,
    OP_PANCAMERA, OP_SETCAMERA, OP_ROOMSCROLL, OP_FOLLOWCAM,
    OP_START_GLOBAL, OP_WALKTOACTOR, OP_BAND,
    OP_IS_SCRIPT_RUNNING,
    OP_SETSTATE_VAR, OP_GETSTATE_VAR, OP_SETOWN_VAR, OP_GETOWN_VAR, OP_PICKUP_VAR,
    WAIT_ACTOR, WAIT_MESSAGE, WAIT_CAMERA,
    WAIT_MARKER, NEWLINE_MARKER,
    VAR_EGO,
)


# ═══════════════════════════════════════════════════════════════════════
# 1. REGRESSION: adjust_message_ids()
# ═══════════════════════════════════════════════════════════════════════

class TestAdjustMessageIds:
    """Tests for the function that caused Bugs #1 (OP_CUTSCENE size) and
    #3 (data-byte-as-opcode desync cascade)."""

    def test_msg_base_zero_is_noop(self):
        """msg_base=0 should leave bytecode unchanged."""
        bc = [OP_PRINTEGO_SCUMM, 0x02, OP_STOP]
        original = list(bc)
        adjust_message_ids(bc, 0)
        assert bc == original

    def test_printego_scumm_adjusted(self):
        """PRINTEGO_SCUMM (0xD8) msg_id at [1] gets adjusted."""
        bc = [OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 5)
        assert bc[1] == 5

    def test_print_base_adjusted(self):
        """PRINT_BASE (0x14) msg_id at [2] gets adjusted."""
        bc = [OP_PRINT_BASE, 0x03, 0x00, OP_STOP]
        adjust_message_ids(bc, 3)
        assert bc[1] == 0x03  # actor unchanged
        assert bc[2] == 3     # msg_id adjusted

    def test_dialogue_add_adjusted(self):
        """DIALOGUE_ADD (0xB1) msg_id at [2] gets adjusted."""
        bc = [OP_DIALOGUE_ADD, 0x01, 0x02, OP_STOP]
        adjust_message_ids(bc, 10)
        assert bc[1] == 0x01  # choice_id unchanged
        assert bc[2] == 12    # msg_id adjusted (2 + 10)

    def test_setobjname_adjusted(self):
        """SETOBJNAME (0x46) msg_id at [3] gets adjusted."""
        bc = [OP_SETOBJNAME, 0x05, 0x00, 0x01, OP_STOP]
        adjust_message_ids(bc, 7)
        assert bc[1] == 0x05  # obj_lo unchanged
        assert bc[2] == 0x00  # obj_hi unchanged
        assert bc[3] == 8     # msg_id adjusted (1 + 7)

    def test_cutscene_is_one_byte(self):
        """REGRESSION: OP_CUTSCENE must be 1 byte, not 2.
        Bug #1: OPCODE_SIZES had OP_CUTSCENE:2, causing 1-byte
        desync that cascade-corrupted all subsequent PRINT/DLG_ADD message IDs.
        Room 28 LS_220 showed "cook" instead of proper greeting."""
        # If CUTSCENE were treated as 2 bytes, the parser would skip over
        # the PRINTEGO_SCUMM opcode and try to adjust wrong bytes.
        bc = [OP_CUTSCENE, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 5)
        assert bc[2] == 5  # msg_id correctly adjusted

    def test_multibyte_opcodes_skip_args(self):
        """Multi-byte opcodes must skip their argument bytes correctly."""
        # JMP (3 bytes) followed by PRINTEGO_SCUMM
        bc = [OP_JMP, 0x10, 0x00, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 2)
        assert bc[1] == 0x10  # JMP arg unchanged
        assert bc[4] == 2     # msg_id adjusted

    def test_setstate_skips_correctly(self):
        """SETSTATE (4 bytes) must not have its args treated as opcodes."""
        bc = [OP_SETSTATE, 0x05, 0x00, 0x01, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 3)
        assert bc[1] == 0x05  # obj_lo unchanged
        assert bc[5] == 3     # msg_id adjusted

    def test_ldroom_skips_correctly(self):
        """LDROOM (6 bytes) must skip all 5 argument bytes."""
        bc = [OP_LDROOM, 0x01, 0x50, 0x00, 0x40, 0x00, OP_PRINTEGO_SCUMM, 0x02, OP_STOP]
        adjust_message_ids(bc, 1)
        assert bc[7] == 3  # msg_id adjusted (2 + 1)

    def test_setown_skips_correctly(self):
        """SETOWN (3 bytes) must not have owner byte treated as opcode."""
        bc = [OP_SETOWN, 0x05, 0x01, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 4)
        assert bc[1] == 0x05  # obj_id unchanged
        assert bc[2] == 0x01  # owner unchanged
        assert bc[4] == 4     # msg_id adjusted

    def test_getown_skips_correctly(self):
        """GETOWN (2 bytes) skip obj_id."""
        bc = [OP_GETOWN, 0x05, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 2)
        assert bc[1] == 0x05  # obj_id unchanged
        assert bc[3] == 2     # msg_id adjusted

    def test_pickup_skips_correctly(self):
        """PICKUP (2 bytes) skip obj_id."""
        bc = [OP_PICKUP, 0x05, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 2)
        assert bc[1] == 0x05  # obj_id unchanged
        assert bc[3] == 2     # msg_id adjusted

    def test_data_byte_equals_print_opcode_not_treated_as_opcode(self):
        """REGRESSION: data bytes matching opcode values must not be adjusted.
        Bug #3: obj_lo=0x14 (=OP_PRINT_BASE) inside SETOWN was treated as
        an opcode, adding msg_offset to the owner byte."""
        # SETOWN with obj_id=0x14 (== OP_PRINT_BASE value)
        bc = [OP_SETOWN, OP_PRINT_BASE, 0x01, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 5)
        assert bc[1] == OP_PRINT_BASE  # data byte unchanged (not treated as opcode)
        assert bc[2] == 0x01           # owner unchanged
        assert bc[4] == 5              # msg_id adjusted

    def test_wait_for_actor_three_bytes(self):
        """OP_WAIT with WaitForActor (sub-op 0x00) is 3 bytes."""
        bc = [OP_WAIT, WAIT_ACTOR, 0x03, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 1)
        assert bc[2] == 0x03  # actor_id unchanged
        assert bc[4] == 1     # msg_id adjusted

    def test_wait_for_message_two_bytes(self):
        """OP_WAIT with WaitForMessage (sub-op 0x01) is 2 bytes."""
        bc = [OP_WAIT, WAIT_MESSAGE, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 1)
        assert bc[3] == 1  # msg_id adjusted

    def test_wait_for_camera_two_bytes(self):
        """OP_WAIT with WaitForCamera (sub-op 0x02) is 2 bytes."""
        bc = [OP_WAIT, WAIT_CAMERA, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 1)
        assert bc[3] == 1  # msg_id adjusted

    def test_collision_override_size(self):
        """colliding_opcode_sizes overrides the size for specific positions.
        0x1C is OP_SOUND_CMD (4 bytes; OP_SUB moved to 0x2C, so nothing
        collides there today) — the override must still win over the table."""
        # Position 0: OP_SOUND_CMD (4 bytes via override), position 4: PRINTEGO
        bc = [OP_SOUND_CMD, 0x00, 0x05, 0x00, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 3, colliding_opcode_sizes={0: 4})
        assert bc[2] == 0x05  # sound_id unchanged
        assert bc[5] == 3     # msg_id adjusted

    def test_sub_is_single_byte(self):
        """OP_SUB is a single-byte opcode (0x2C on main, no collision)."""
        bc = [OP_SUB, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 3)
        assert bc[2] == 3  # msg_id adjusted (SUB is 1 byte)

    def test_complex_mixed_sequence(self):
        """End-to-end: mixed opcodes with multiple message IDs."""
        bc = [
            OP_LDI, 0x01, 0x00,          # 3 bytes
            OP_CUTSCENE,                   # 1 byte (the bug that was fixed)
            OP_SETSTATE, 0x20, 0x00, 0x02, # 4 bytes
            OP_PRINTEGO_SCUMM, 0x00,       # msg_id at [9]
            OP_PRINT_BASE, 0x03, 0x01,     # msg_id at [12]
            OP_DIALOGUE_ADD, 0x01, 0x02,   # msg_id at [15]
            OP_STOP,
        ]
        adjust_message_ids(bc, 10)
        assert bc[9] == 10   # PRINTEGO msg_id: 0 + 10
        assert bc[12] == 11  # PRINT msg_id: 1 + 10
        assert bc[15] == 12  # DLG_ADD msg_id: 2 + 10

    def test_beginoverride_skips_correctly(self):
        """BEGINOVERRIDE (3 bytes) must skip addr_lo addr_hi."""
        bc = [OP_BEGINOVERRIDE, 0x10, 0x00, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        adjust_message_ids(bc, 2)
        assert bc[4] == 2  # msg_id adjusted

    def test_camera_opcodes_skip_correctly(self):
        """Camera opcodes must skip their argument bytes."""
        # PANCAMERA (3), SETCAMERA (3), ROOMSCROLL (5), FOLLOWCAM (2)
        bc = [
            OP_PANCAMERA, 0x50, 0x00,          # 3 bytes
            OP_SETCAMERA, 0x60, 0x00,          # 3 bytes
            OP_ROOMSCROLL, 0x00, 0x00, 0xFF, 0x00,  # 5 bytes
            OP_FOLLOWCAM, 0x01,                # 2 bytes
            OP_PRINTEGO_SCUMM, 0x00, OP_STOP,
        ]
        adjust_message_ids(bc, 1)
        assert bc[14] == 1  # msg_id adjusted


# ═══════════════════════════════════════════════════════════════════════
# 3. OPCODE_SIZES completeness meta-tests
# ═══════════════════════════════════════════════════════════════════════

class TestOpcodeSizesCompleteness:
    """Probe every multi-byte opcode by building a test bytecode sequence
    and verifying that a trailing message ID gets correctly adjusted."""

    # Every opcode in the OPCODE_SIZES table with its declared size.  A |0x80
    # form takes its actor as a variable (2-byte operand), so it is one byte
    # longer than the literal-actor base form.
    MULTI_BYTE_OPCODES = {
        OP_JZ: 3, OP_JNZ: 3, OP_JMP: 3, OP_CALL: 4,
        OP_STL: 2, OP_LDG: 2, OP_LDL: 2, OP_LDI: 3,
        OP_STG: 2, OP_RAND: 3, OP_INCG: 2, OP_DECG: 2,
        OP_WALKDIST: 2,
        OP_SETSTATE: 4, OP_GETSTATE: 3,
        OP_LDROOM: 6, OP_GETOWN: 2, OP_SETOWN: 3, OP_PICKUP: 2,
        OP_FACEACTOR_BASE: 4, 0x89: 5,
        OP_PUTACT_BASE: 6, 0x8E: 7,
        OP_ANIMCOSTUME_BASE: 3, 0x91: 4,
        OP_WALKOBJ_BASE: 4, 0xB6: 5,
        0x9E: 7,
        OP_DELAY: 3, OP_CUTSCENE: 1, OP_BEGINOVERRIDE: 3,
        OP_PANCAMERA: 3, OP_SETCAMERA: 3, OP_ROOMSCROLL: 5, OP_FOLLOWCAM: 2,
        OP_GETACTX: 2, OP_GETACTY: 2,
        OP_VERBOP: 3, OP_STARTOBJ: 4, OP_START_GLOBAL: 2,
        OP_IS_SCRIPT_RUNNING: 2,
        OP_SETSTATE_VAR: 2, OP_GETSTATE_VAR: 1,
        OP_SETOWN_VAR: 2, OP_GETOWN_VAR: 1, OP_PICKUP_VAR: 1,
    }

    @pytest.mark.parametrize("opcode,size", MULTI_BYTE_OPCODES.items(),
                             ids=[f"0x{op:02X}_size{sz}" for op, sz in MULTI_BYTE_OPCODES.items()])
    def test_opcode_size_correct(self, opcode, size):
        """For each multi-byte opcode: [opcode] + [filler] + [PRINTEGO_SCUMM, 0]
        → the trailing message ID must get adjusted."""
        filler_count = size - 1  # bytes after the opcode
        bc = [opcode] + [0x00] * filler_count + [OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
        msg_idx = size + 1  # index of msg_id byte in PRINTEGO_SCUMM
        adjust_message_ids(bc, 7)
        assert bc[msg_idx] == 7, (
            f"Opcode 0x{opcode:02X} declared size={size} but msg_id at [{msg_idx}] "
            f"was {bc[msg_idx]}, expected 7"
        )

    def test_single_byte_opcodes_advance_one(self):
        """Opcodes not in OPCODE_SIZES table are treated as 1 byte."""
        for op in [OP_ADD, OP_SUB, OP_MUL, OP_EQ, OP_NE, OP_NOT,
                    OP_DUP, OP_DROP, OP_YIELD, OP_STOP, OP_NEG,
                    OP_ENDCUTSCENE, OP_ENDOVERRIDE,
                    OP_DIALOGUE_BEGIN, OP_DIALOGUE_WAIT, OP_DIALOGUE_END]:
            bc = [op, OP_PRINTEGO_SCUMM, 0x00, OP_STOP]
            adjust_message_ids(bc, 1)
            assert bc[2] == 1, f"Single-byte opcode 0x{op:02X} didn't advance by 1"


# ═══════════════════════════════════════════════════════════════════════
# 4. Core emit operations
# ═══════════════════════════════════════════════════════════════════════

class TestEmit:

    def test_emit_single_byte(self, conv):
        conv.emit(0x42)
        assert conv.bytecode == [0x42]

    def test_emit_multiple_bytes(self, conv):
        conv.emit(0x01, 0x02, 0x03)
        assert conv.bytecode == [0x01, 0x02, 0x03]

    def test_emit_masks_to_byte(self, conv):
        """Values > 0xFF should be masked to low byte."""
        conv.emit(0x1FF)
        assert conv.bytecode == [0xFF]

    def test_emit_negative_masks(self, conv):
        """Negative values should be masked to byte."""
        conv.emit(-1)
        assert conv.bytecode == [0xFF]

    def test_emit_word_little_endian(self, conv):
        """emit_word should emit little-endian 16-bit value."""
        conv.emit_word(0x1234)
        assert conv.bytecode == [0x34, 0x12]

    def test_emit_word_zero(self, conv):
        conv.emit_word(0)
        assert conv.bytecode == [0x00, 0x00]

    def test_first_stop_offset_tracked(self, conv):
        """emit() should track the offset of the first OP_STOP."""
        conv.emit(OP_YIELD)  # Use non-zero opcode as filler
        conv.emit(OP_STOP)
        assert conv.first_stop_offset == 1
        conv.emit(OP_STOP)  # Second STOP — offset should not change
        assert conv.first_stop_offset == 1


# ═══════════════════════════════════════════════════════════════════════
# 5. Coordinate scaling
# ═══════════════════════════════════════════════════════════════════════

class TestCoordinateScaling:

    def test_scale_x_identity(self, conv):
        assert conv.scale_x(100) == 100

    def test_scale_x_half(self, conv_half):
        assert conv_half.scale_x(320) == 160
        assert conv_half.scale_x(159) == 79

    def test_scale_y_identity(self, conv):
        """Y scale defaults to 1.0."""
        assert conv.scale_y(144) == 144


# ═══════════════════════════════════════════════════════════════════════
# 6. Message table
# ═══════════════════════════════════════════════════════════════════════

class TestMessageTable:

    def test_add_message_returns_index(self, conv):
        idx = conv.add_message("Hello")
        assert idx == 0

    def test_add_message_deduplicates(self, conv):
        idx0 = conv.add_message("Hello")
        idx1 = conv.add_message("World")
        idx2 = conv.add_message("Hello")  # duplicate
        assert idx0 == 0
        assert idx1 == 1
        assert idx2 == 0  # same as first


# ═══════════════════════════════════════════════════════════════════════
# 7. Variable helpers
# ═══════════════════════════════════════════════════════════════════════

class TestVarHelpers:

    def test_var_literal_int(self):
        assert _var_literal(42) == 42

    def test_var_literal_dict(self):
        assert _var_literal({'type': 'literal', 'value': 99}) == 99

    def test_var_literal_non_literal(self):
        assert _var_literal({'type': 'global', 'id': 5}) is None

    def test_var_global_id(self):
        assert _var_global_id({'type': 'global', 'id': 10}) == 10

    def test_var_global_id_not_global(self):
        assert _var_global_id({'type': 'local', 'id': 1}) is None

    def test_var_local_id(self):
        assert _var_local_id({'type': 'local', 'id': 2}) == 2

    def test_var_local_id_not_local(self):
        assert _var_local_id({'type': 'global', 'id': 5}) is None

    def test_var_bit_id(self):
        assert _var_bit_id({'type': 'bit', 'id': 32}) == 32

    def test_var_bit_id_not_bit(self):
        assert _var_bit_id({'type': 'literal', 'value': 5}) is None


# First SCUMM global above 255 with no _global_remap entry (the set shrinks as
# remaps are added, so it is looked up rather than hardcoded).
_UNMAPPED_GID = next(g for g in range(256, 0x10000) if g not in _global_remap)


class TestEmitVarLoad:

    def test_load_literal(self, conv):
        result = _emit_var_load(conv, {'type': 'literal', 'value': 42})
        assert result is True
        assert conv.bytecode == [OP_LDI, 42, 0]

    def test_load_literal_int(self, conv):
        result = _emit_var_load(conv, 100)
        assert result is True
        assert conv.bytecode == [OP_LDI, 100, 0]

    def test_load_global(self, conv):
        result = _emit_var_load(conv, {'type': 'global', 'id': 15})
        assert result is True
        assert conv.bytecode == [OP_LDG, 15]

    def test_load_global_too_large(self, conv):
        # Globals > 255 load only through _global_remap; take one it lacks.
        result = _emit_var_load(conv, {'type': 'global', 'id': _UNMAPPED_GID})
        assert result is False

    def test_load_local(self, conv):
        result = _emit_var_load(conv, {'type': 'local', 'id': 2})
        assert result is True
        assert conv.bytecode == [OP_LDL, 2]

    def test_load_local_zero_called_script(self, conv):
        """Local[0] in called scripts uses LDL (per-slot locals)."""
        conv.is_called_script = True
        result = _emit_var_load(conv, {'type': 'local', 'id': 0})
        assert result is True
        assert conv.bytecode == [OP_LDL, 0]

    def test_load_local_zero_verb_script(self, conv):
        """Local[0] in verb scripts uses LDL (per-slot locals)."""
        conv.is_verb_script = True
        result = _emit_var_load(conv, {'type': 'local', 'id': 0})
        assert result is True
        assert conv.bytecode == [OP_LDL, 0]

    def test_load_local_too_large(self, conv):
        # Slots hold Local[0..6]; Local[7+] needs a high-local pool slot,
        # and a bare converter has none.
        result = _emit_var_load(conv, {'type': 'local', 'id': 7})
        assert result is False

    def test_load_bit_var(self, conv):
        result = _emit_var_load(conv, {'type': 'bit', 'id': 17})
        assert result is True
        # bit_to_var_and_bit(17) = (1, 1), read as LDG packed; LDI mask; BAND
        gid, pos = bit_to_packed(1, 1)
        mask = 1 << pos
        assert conv.bytecode == [OP_LDG, gid, OP_LDI, mask & 0xFF, mask >> 8,
                                 OP_BAND]


class TestEmitVarStore:

    def test_store_global(self, conv):
        result = _emit_var_store(conv, {'type': 'global', 'id': 5})
        assert result is True
        assert conv.bytecode == [OP_STG, 5]

    def test_store_global_too_large(self, conv):
        result = _emit_var_store(conv, {'type': 'global', 'id': _UNMAPPED_GID})
        assert result is False

    def test_store_local(self, conv):
        result = _emit_var_store(conv, {'type': 'local', 'id': 3})
        assert result is True
        assert conv.bytecode == [OP_STL, 3]

    def test_store_local_zero_called_script(self, conv):
        """Local[0] store in called scripts uses STL (per-slot locals)."""
        conv.is_called_script = True
        result = _emit_var_store(conv, {'type': 'local', 'id': 0})
        assert result is True
        assert conv.bytecode == [OP_STL, 0]

    def test_store_local_zero_verb_script(self, conv):
        """Local[0] store in verb scripts uses STL (per-slot locals)."""
        conv.is_verb_script = True
        result = _emit_var_store(conv, {'type': 'local', 'id': 0})
        assert result is True
        assert conv.bytecode == [OP_STL, 0]

    def test_store_literal_fails(self, conv):
        """Cannot store into a literal."""
        result = _emit_var_store(conv, {'type': 'literal', 'value': 5})
        assert result is False


class TestBitToVarAndBit:

    def test_bit_zero(self):
        assert bit_to_var_and_bit(0) == (0, 0)

    def test_bit_fifteen(self):
        assert bit_to_var_and_bit(15) == (0, 15)

    def test_bit_sixteen(self):
        """Boundary: Bit[16] → Var[1], bit 0."""
        assert bit_to_var_and_bit(16) == (1, 0)

    def test_bit_thirty_two(self):
        assert bit_to_var_and_bit(32) == (2, 0)

    def test_bit_arbitrary(self):
        # Bit[35] → Var[2], bit 3
        assert bit_to_var_and_bit(35) == (2, 3)


# ═══════════════════════════════════════════════════════════════════════
# 8. Labels and fixups
# ═══════════════════════════════════════════════════════════════════════

class TestLabelsAndFixups:

    def test_record_label(self, conv):
        conv.emit(OP_NOP)  # offset 0
        conv.record_label(0x0100)
        assert conv.labels[0x0100] == 1  # after the NOP

    def test_emit_jump_fixup(self, conv):
        """emit_jump_fixup records fixup and emits placeholder word."""
        conv.emit_jump_fixup(0x0200)
        assert len(conv.fixups) == 1
        assert conv.fixups[0] == (0, 0x0200)
        assert conv.bytecode == [0x00, 0x00]  # placeholder

    def test_resolve_fixups_exact(self, conv):
        """Exact label match resolves correctly."""
        conv.record_label(0x0000)
        conv.emit(OP_JMP)
        conv.emit_jump_fixup(0x0010)
        conv.record_label(0x0010)
        conv.emit(OP_STOP)
        conv.resolve_fixups()
        # JMP target should be offset of the STOP we emitted (byte 3)
        target = conv.bytecode[1] | (conv.bytecode[2] << 8)
        assert target == 3

    def test_resolve_fixups_fuzzy_before(self, conv):
        """Fuzzy matching: target not found but label just before (within 10) works."""
        conv.record_label(0x0000)
        conv.emit(OP_JMP)
        conv.emit_jump_fixup(0x0015)  # Target doesn't exist
        conv.record_label(0x0010)      # But this is within 10 bytes before
        conv.emit(OP_STOP)
        conv.resolve_fixups()
        target = conv.bytecode[1] | (conv.bytecode[2] << 8)
        assert target == 3  # Points to STOP at offset 3

    def test_adjust_jump_offsets(self, conv):
        """adjust_jump_offsets adds base_offset to all resolved targets."""
        conv.record_label(0x0000)
        conv.emit(OP_JMP)
        conv.emit_jump_fixup(0x0010)
        conv.record_label(0x0010)
        conv.emit(OP_STOP)
        conv.resolve_fixups()
        conv.adjust_jump_offsets(100)
        target = conv.bytecode[1] | (conv.bytecode[2] << 8)
        assert target == 103  # 3 + 100
