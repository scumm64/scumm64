import json
with open('data/mi1-ega/rooms/room_057_bridge/scripts.json') as f:
    d = json.load(f)
bc = d['bytecode']

# --- Fix exit paths: append LDROOM handlers for the "path" exits ---
# The SCUMM source has the bridge-room exits wired through a verb_script
# chain that SCUMM64 doesn't fully emulate, so the converter emits STOP-only
# bodies for obj 635 (left path) and obj 636 (right path) verb 10 WalkTo.
# Without these appended LDROOM handlers, clicking either path walks ego
# off-screen but never triggers the room transition back to Melee (85).
off_635 = len(bc)
bc.extend([0x30, 85, 83, 0, 131, 0, 0xA0])
off_636 = len(bc)
bc.extend([0x30, 85, 85, 0, 135, 0, 0xA0])
for os in d['object_scripts']:
    if os['obj_id'] == 635 and os['verb'] == 10:
        os['offset'] = off_635
    elif os['obj_id'] == 636 and os['verb'] == 10:
        os['offset'] = off_636

# (Historical context: this block used to also NOP out a 12-byte
# putActor(20,...)/loadRoom(111) pair that earlier versions of the
# scumm_disasm incorrectly produced from actor_ops + set_class bytes.
# The current disasm parses those bytes correctly, so the NOP step is
# gone. Converter-side put_actor(actor>=16) and load_room(room not in
# rooms_dir) guardrails now catch the same class of bug upstream —
# see tools/convert/scumm2mi64/ls.py and oc.py.)

with open('data/mi1-ega/rooms/room_057_bridge/scripts.json', 'w') as f:
    json.dump(d, f, indent=4)
print(f'  Patched: {len(bc)} bytes (exit paths appended)')
