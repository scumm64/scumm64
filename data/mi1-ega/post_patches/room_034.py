import json

# Curation: remove the wandering-NPC spawner (SC_047).
#
# The original gates it behind VAR_MACHINE_SPEED > 0 — SC_149's intro
# benchmark times a loadRoom and classifies slow machines ("Molasses
# machine", speed 0) to skip ambient NPCs.  SCUMM64 always classifies as
# fast (SC_001 seeds speed=2; VAR_TMR_1 is never incremented, so the
# benchmark reads 0 elapsed), so the spawner runs.  With sprite
# rendering still embryonic the only visible effect is doors opening
# and closing by themselves (SC_047 -> LS_200 walk-ins -> SC_025/026
# door open/close).  Decision: kill only this — the other
# machine-speed ambience (bar LS_204 business, underwater fish) stays.
#
# NOP the two start sites: EN and obj 444 "town" Walk-to (which
# restarts the spawner after the pan to the right half).  The pattern
# is STOP_SCRIPT 47 ($62 $2F, the duplicate-kill) + START_GLOBAL 47
# ($2B $2F).  Arg-setup stores (G20/Var[21]) before it stay — inert.
path = 'data/mi1-ega/rooms/room_034_village/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']

PAT = [0x62, 0x2F, 0x2B, 0x2F]   # STOP_SCRIPT 47 ; START_GLOBAL 47
hits = [i for i in range(len(bc) - 3) if bc[i:i+4] == PAT]
assert len(hits) == 2, \
    f'room 34: expected 2 SC_047 start sites, found {len(hits)} at {hits} (re-derive the patch)'
for i in hits:
    bc[i:i+4] = [0x00] * 4       # OP_NOP
    print(f'  room 34: NOPed startScript(47) at 0x{i:04x}')

with open(path, 'w') as f:
    json.dump(d, f, indent=4)
