import json
with open('data/mi1-ega/rooms/room_035_village_street/scripts.json') as f:
    d = json.load(f)
bc = d['bytecode']

# Curation: remove the wandering-NPC spawner (SC_047) and
# the window-toggler (LS_209).  See regenerate_034's twin patch for the
# full machine-speed background; room 35 additionally runs LS_209,
# which flips random unnamed window objects 462-470 every 10-15 s —
# objects this recipe already --exclude-object's, so the toggles hit
# nothing that exists in the bundle.  Decision: drop both; keep
# the citizens/rat/Men-of-Low-Moral-Fiber ambience (ungated) live.
#
# SC_047 start sites (EN, LS_216 and LS_218 post-dialogue restarts):
# STOP_SCRIPT 47 ($62 $2F) + START_GLOBAL 47 ($2B $2F).
PAT47 = [0x62, 0x2F, 0x2B, 0x2F]
hits = [i for i in range(len(bc) - 3) if bc[i:i+4] == PAT47]
assert len(hits) == 3, \
    f'room 35: expected 3 SC_047 start sites, found {len(hits)} at {hits} (re-derive the patch)'
for i in hits:
    bc[i:i+4] = [0x00] * 4       # OP_NOP
    print(f'  room 35: NOPed startScript(47) at 0x{i:04x}')

# LS_209 start sites (EN, LS_218 restart): STOP_SCRIPT 209 ($62 $D1) +
# CALL_BG off_lo off_hi 209 ($63 xx xx $D1).  The offset bytes shift
# whenever earlier scripts change size, so they are wildcarded.
# LS_218's bare stopScript(209) is left alone — a no-op once nothing
# starts 209.
hits = [i for i in range(len(bc) - 5)
        if bc[i] == 0x62 and bc[i+1] == 0xD1
        and bc[i+2] == 0x63 and bc[i+5] == 0xD1]
assert len(hits) == 2, \
    f'room 35: expected 2 LS_209 start sites, found {len(hits)} at {hits} (re-derive the patch)'
for i in hits:
    bc[i:i+6] = [0x00] * 6       # OP_NOP
    print(f'  room 35: NOPed startScript(209) at 0x{i:04x}')

with open('data/mi1-ega/rooms/room_035_village_street/scripts.json', 'w') as f:
    json.dump(d, f, indent=4)
