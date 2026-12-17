import json, sys
sys.path.insert(0, 'tools'); import toolpath  # noqa: E401
from scumm2mi64.util import instruction_size
# C64 conversion slack: lengthen the cannon fuse (LS_251's delay 120 -> 360).
#
# LS_251 is the lit fuse: 24 breakHeres, then delay(120), then the cannon
# fires.  To ride the cannon to Monkey Island the player must "use pot" (or
# the nozzle) and have the ego WALK to the nozzle before it ends.  The
# original gives ~44 ticks (4.4 s) and needs ~10 of them for the
# pot -> nozzle sentence pipeline, leaving the player ~3.4 s.  SCUMM64 needs
# ~33 passes for the same pipeline (16 of them before the walk even starts:
# every SC_002 query is a one-pass wait-for-result round trip — measured
# pass-by-pass in docs/plans/sentence_pipeline_latency.md), so with the faithful
# delay the race was lost even with an instant click.  It only ever worked
# because delays counted passes, not ticks, before 2026-09-17.
#
# x3 leaves ~6 s of player time at room 19's pass rate.  Only the 16-bit
# delay OPERAND changes (in place, no offset shifts) and it is checked
# against its original value, so a converter change fails loudly.  Remove
# when the sentence pipeline answers its queries in-pass.
OP_DELAY = 0x2E
EXPECT_OLD, NEW = 120, 360
path = 'data/mi1-ega/rooms/room_019_sh_deck/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']
cs = {int(k): v for k, v in d.get('_collision_sizes', {}).items()}
ls = {s['script_num']: s['offset'] for s in d['local_scripts']}
start = ls[251]
end = min([o for o in ls.values() if o > start] + [len(bc)])
delays, i = [], start
while i < end:
    if bc[i] == OP_DELAY:
        delays.append(i)
    i += instruction_size(bc, i, cs)
assert len(delays) == 1, \
    f'room 19 LS_251: expected 1 delay, found {len(delays)} at {delays} (re-derive the patch)'
off = delays[0]
old = bc[off + 1] | (bc[off + 2] << 8)
assert old == EXPECT_OLD, \
    f'room 19 LS_251 delay@{off}: expected {EXPECT_OLD} got {old} (re-derive the patch)'
bc[off + 1] = NEW & 0xFF
bc[off + 2] = (NEW >> 8) & 0xFF
print(f'  LS_251 (cannon fuse) delay@{off}: {old} -> {NEW} ticks')
with open(path, 'w') as f:
    json.dump(d, f, indent=4)
