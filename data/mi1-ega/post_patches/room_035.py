import json
with open('data/mi1-ega/rooms/room_035_village_street/scripts.json') as f:
    d = json.load(f)
bc = d['bytecode']

# Fix obj 459 ("archway", left exit) Walk-to handler.
# The converter emits CUTSCENE + camera ops + walkActorToObject that aren't
# fully implemented, causing a hang. Replace with direct LDROOM 34.
for os in d['object_scripts']:
    if os['obj_id'] == 459 and os['verb'] == 10:
        off = os['offset']
        # Find LDROOM in the handler
        for j in range(off, min(off + 50, len(bc))):
            if bc[j] == 0x30:  # LDROOM
                # NOP everything before LDROOM, keep LDROOM + STOP
                for k in range(off, j):
                    bc[k] = 0x00  # NOP
                print(f'  Patched obj 459 Walk-to: NOPed cutscene at [{off}..{j-1}], LDROOM {bc[j+1]} at {j}')
                break
        break

with open('data/mi1-ega/rooms/room_035_village_street/scripts.json', 'w') as f:
    json.dump(d, f, indent=4)
