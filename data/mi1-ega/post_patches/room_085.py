import json, sys
sys.path.insert(0, 'tools'); import toolpath  # noqa: E401
from scumm2mi64.opcodes import (OP_JZ, OP_JNZ, OP_JMP, OP_CALL,
                                OP_PRINT_BASE, OP_PRINT, OP_PRINTEGO_SCUMM,
                                OP_DIALOGUE_ADD, OP_SETOBJNAME,
                                OP_VERB_SETNAME, OP_WAIT)
# Authoritative opcode sizes for a proper instruction walker (not the buggy
# byte-scan that used to live here, which treated every 0x03 byte as a JZ
# opcode and corrupted LDI data bytes whose hi byte happened to be 0x03).
OPCODE_SIZES = {
    0x00: 1, 0x01: 1, 0x02: 1, 0x03: 3, 0x04: 3, 0x06: 2, 0x07: 4,
    0x0A: 2, 0x0B: 2, 0x0C: 1, 0x0D: 1, 0x0F: 3,
    0x10: 3, 0x12: 3, 0x14: 3, 0x15: 2, 0x16: 3, 0x17: 2, 0x18: 3, 0x19: 2,
    0x1A: 1, 0x1B: 1, 0x1C: 2, 0x1D: 1, 0x1F: 1,
    0x20: 1, 0x21: 1, 0x22: 1, 0x23: 1, 0x24: 1, 0x25: 1, 0x26: 1, 0x27: 1,
    0x28: 1, 0x29: 1, 0x2A: 4, 0x2B: 2, 0x2C: 1, 0x2D: 1, 0x2E: 3,
    0x30: 6, 0x31: 2, 0x32: 3, 0x33: 2, 0x36: 4, 0x37: 4, 0x38: 3, 0x39: 5,
    0x3A: 3, 0x3B: 2, 0x40: 1, 0x41: 2, 0x43: 2, 0x44: 2, 0x45: 3, 0x46: 4,
    0x47: 4, 0x48: 2, 0x4A: 1, 0x4B: 2, 0x4C: 1, 0x4D: 1, 0x4F: 3, 0x50: 2,
    0x52: 1, 0x58: 3, 0x59: 1, 0x5A: 2, 0x5B: 1, 0x5C: 1, 0x5D: 1, 0x5E: 2,
    0x5F: 3, 0x60: 3, 0x61: 2, 0x62: 2, 0x63: 4, 0x64: 2, 0x65: 3, 0x66: 3,
    0x67: 1, 0x68: 1, 0x69: 1, 0x6A: 1, 0x6B: 3, 0x6C: 1, 0x6D: 2, 0x6F: 2,
    0x80: 1, 0xA0: 1, 0xB0: 1, 0xB1: 3, 0xB2: 1, 0xB3: 1, 0xB5: 2,
    0xC0: 1, 0xD8: 2,
    # Masked actor-op bases reuse their base size for all |0x80 variants.
    0x09: 4, 0x89: 4, 0x0E: 6, 0x8E: 6, 0x11: 3, 0x91: 3,
    0x76: 4, 0x9C: 3, 0x9E: 6,
}

def iter_instructions(bc, start, end, collision_sizes):
    """Yield (offset, opcode, size) for each instruction in bc[start:end].
    Uses OPCODE_SIZES; for variable-length opcodes (OP_WAIT, OP_CLASSOFIS)
    consults collision_sizes when available, otherwise falls through to a
    one-byte step (same as the converter's own adjust_message_ids walker)."""
    i = start
    while i < end:
        op = bc[i]
        if i in collision_sizes:
            size = collision_sizes[i]
        elif op == OP_WAIT:  # 0xAE: AE 00 actor or AE 01/02
            subop = bc[i+1] if i+1 < end else 0
            size = 3 if subop == 0 else 2
        else:
            size = OPCODE_SIZES.get(op, 1)
        yield i, op, size
        i += size

with open('data/mi1-ega/rooms/room_085_melee/scripts.json') as f:
    d = json.load(f)
bc = d['bytecode']
# _collision_sizes maps string offsets; normalise to ints.
collision_sizes = {int(k): v for k, v in d.get('_collision_sizes', {}).items()}

entry_end = 298

# verb_script = 0 workaround (RE-ENABLED after Phase 7 landed):
#
# Phase 7 got findObject working end-to-end (OP_FINDOBJ_V + 16-bit result),
# which fixed LS_201's own obj-869-bridge path. But LS_201 chains to SC_33
# for non-bridge clicks, and SC_33 gates its action on
# `classOfIs(Local[2], 152)` — SCUMM64 has no class-bit map for the shore
# hotspots (864-872), so the check returns 0, the script falls through to
# startScript(114), and clicks get lost in game-script territory SCUMM64
# hasn't fully wired.
#
# Direct dispatch via engine-side per-object verb handlers (verb_script=0)
# emits LDROOM from each obj's verb-10 handler directly, which is what the
# pre-Phase-7 path did and what ships correctly for room 85. LS_201 still
# runs (bridge polling works through LS_200 / getDist), but its click-to-
# exit branch is bypassed in favor of direct dispatch.
#
# Remove once one of these lands:
#   (a) class-bit map entries for shore obj 864/865/867/868/870/871/872,
#       so classOfIs(obj, 152) returns 1 and SC_33 routes correctly;
#   (b) a native SCUMM64 fallback in verb_dispatch.s that, on LS_201 returning
#       without a consumed sentence, falls through to obj_dispatch_verb.
for off, op, size in iter_instructions(bc, 0, entry_end, collision_sizes):
    # Match "LDI X; STG 32" (verb-script override hook). Pre-fix this was
    # "LDI offset; STG 24" (0x15 0x18); the engine→converter rework moved
    # VAR_VERB_SCRIPT to Global[32] (STG 32 = 0x15 0x20) and made the
    # value the SCUMM script_num. Same neutralization (zero the LDI value)
    # applies.
    if op == 0x10 and size == 3 and off + 4 < len(bc) and bc[off+3] == 0x15 and bc[off+4] == 0x20:
        bc[off+1] = 0
        bc[off+2] = 0
        break
d['verb_script'] = 0

# (A "bridge box lock" patch used to live here: while the troll blocked, it
# spliced a trampoline into EN that also locked boxes 34-42, the path beyond
# the bridge, because the ego outran LS_200's getDist poll.  Removed.
# Its premises were gone: walkSpeed is implemented, the walker's
# Y-dominant slope bug that bent the ego off the bridge line is fixed, and
# since 2026-09-16 a lock only redirects a walk's DESTINATION -- so the lock
# sent clicks beyond the bridge back to the bridge end, loading room 59 or
# walking the ego back from Smirk's.  The original locks only 43-45.  The
# splice also left local_scripts[] 3 bytes stale.)

# --- Synthetic verb-10 handlers for ambient pirate actors ---
# actors 8/9/10 register in actor_obj_map with virtual obj_ids 0xE008/9/A
# so the click path produces a non-zero clicked_id. The handler body is a
# single OP_STOP — click just dismisses the sentence without falling
# through to SC_003's generic "I don't see anything special" message.
# (A more interesting response — close-up, ambient line — can replace the
# STOP later without changing the wiring.)
synthetic_handler_off = len(bc)
bc.append(0xA0)  # OP_STOP
for pid in (0xE008, 0xE009, 0xE00A):
    d['object_scripts'].append({
        'obj_id': pid, 'verb': 10, 'offset': synthetic_handler_off,
    })
print(f'  Synthetic pirate handlers: 0xE008/9/A verb 10 -> offset {synthetic_handler_off}')

with open('data/mi1-ega/rooms/room_085_melee/scripts.json', 'w') as f:
    json.dump(d, f, indent=4)
print(f'  Final bytecode: {len(bc)} bytes')
