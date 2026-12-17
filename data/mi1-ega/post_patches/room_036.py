import json
# Shorten the dog meat-throw devour delays in LS_201.  In the original the dogs
# LOOP their devour animation for the full ~5s these delays budget; SCUMM64 plays a
# single one-shot eat (~1s), so the untouched delays leave the dogs frozen-asleep
# for ~10s of dead air before the "sleeping piranha poodles" sign fires.  We trim
# the three devour-stage delays and the pre-sign beat so the sign follows our
# shorter eat.  Only the 16-bit delay OPERANDS change (in place — no offset
# shifts); each is validated against its expected original value so a converter
# change fails loudly instead of corrupting bytes.  (Frames; tune in VICE.)
#
# Authoritative opcode sizes (the table the converter's message-id walker uses,
# tools/convert/scumm2mi64/util.py adjust_message_ids) — a plain byte scan would misread
# LDI data bytes as opcodes and desync.
OPCODE_SIZES = {
    0x00:1,0x01:1,0x02:1,0x03:3,0x04:3,0x06:2,0x07:4,0x0A:2,0x0B:2,0x0C:1,
    0x0D:1,0x0F:3,0x10:3,0x12:3,0x14:3,0x15:2,0x16:3,0x17:2,0x18:3,0x19:2,
    0x1A:1,0x1B:1,0x1C:2,0x1D:1,0x1F:1,0x20:1,0x21:1,0x22:1,0x23:1,0x24:1,
    0x25:1,0x26:1,0x27:1,0x28:1,0x29:1,0x2A:4,0x2B:2,0x2C:1,0x2D:1,0x2E:3,
    0x30:6,0x31:2,0x32:3,0x33:2,0x36:4,0x37:4,0x38:3,0x39:5,0x3A:3,0x3B:2,
    0x40:1,0x41:2,0x43:2,0x44:2,0x45:3,0x46:4,0x47:4,0x48:2,0x4A:1,0x4B:2,
    0x4C:1,0x4D:1,0x4F:3,0x50:2,0x52:1,0x58:3,0x59:1,0x5A:2,0x5B:1,0x5C:1,
    0x5D:1,0x5E:2,0x5F:3,0x60:3,0x61:2,0x62:2,0x63:4,0x64:2,0x65:3,0x66:3,
    0x67:1,0x68:1,0x69:1,0x6A:1,0x6B:3,0x6C:1,0x6D:2,0x6F:2,0x80:1,0xA0:1,
    0xB0:1,0xB1:3,0xB2:1,0xB3:1,0xB5:2,0xC0:1,0xD8:2,0x09:4,0x89:4,0x0E:6,
    0x8E:6,0x11:3,0x91:3,0x76:4,0x9C:3,0x9E:6,
}
OP_DELAY = 0x2E
path = 'data/mi1-ega/rooms/room_036_mansion_e/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']
cs = {int(k): v for k, v in d.get('_collision_sizes', {}).items()}
ls = {s['script_num']: s['offset'] for s in d['local_scripts']}
start = ls[201]
end = min([o for o in ls.values() if o > start] + [len(bc)])

def instrs(bc, start, end, cs):
    i = start
    while i < end:
        op = bc[i]
        if i in cs:
            size = cs[i]
        elif op == 0xAE:                     # OP_WAIT: AE 00 actor | AE 01/02
            size = 3 if (i + 1 < end and bc[i + 1] == 0) else 2
        else:
            size = OPCODE_SIZES.get(op, 1)
        yield i, op, size
        i += size

# LS_201's delays, in script order: 3 devour stages (after animate(3,9/10/11))
# then the pre-sign beat (after animate(3,13)).
EXPECT_OLD = [60, 60, 120, 60]
NEW        = [30,  4,   4, 10]
delays = [off for off, op, sz in instrs(bc, start, end, cs) if op == OP_DELAY]
assert len(delays) == len(NEW), \
    f'LS_201: expected {len(NEW)} delays, found {len(delays)} at {delays}'
for k, off in enumerate(delays):
    old = bc[off + 1] | (bc[off + 2] << 8)
    assert old == EXPECT_OLD[k], \
        f'LS_201 delay #{k}@{off}: expected {EXPECT_OLD[k]} got {old} (re-derive the patch)'
    bc[off + 1] = NEW[k] & 0xFF
    bc[off + 2] = (NEW[k] >> 8) & 0xFF
    print(f'  LS_201 delay #{k}@{off}: {old} -> {NEW[k]} frames')

with open(path, 'w') as f:
    json.dump(d, f, indent=4)
