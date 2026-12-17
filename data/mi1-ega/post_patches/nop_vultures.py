# Shared post-conversion step (was regenerate_scripts.sh nop_vultures), run for rooms
# 001/011/015/020/080 with args "{output} 4" (convert.json).
#
# Curation: drop the SECOND circling vulture.
#
# SC_045 is the ambient-bird wanderer (costume 17, random walk inside per-room
# bounds).  Five room entries start it twice — `startScript(45,[3],F,R)` and
# `startScript(45,[4],F,R)` — so rooms 001/011/015/020/080 each put TWO birds
# in play.  The script is freeze-resistant and loops forever, so the birds
# follow the player onto the island map (rooms 002-006), where SCUMM64's two NPC
# sprite slots are then both taken and the MONKEY — the actor room 002's verb
# script needs you to click to reach room 021 — gets no sprite at all.
#
# SCUMM64 also has no recursive startScript: the converter warns "instances will
# collapse", so the second start kills the first instance's run and leaves
# actor 3 configured but abandoned (a bird frozen mid-map).  Dropping the
# second start therefore both frees the slot AND fixes that, leaving one bird
# that actually circles.
#
# NOPs only the 2-byte START_GLOBAL 45; the arg stores before it stay, inert
# (same shape as the SC_047 curation above).  To drop the OTHER bird as well,
# add 3 to the args in convert.json.
#
# Usage: python3 nop_vultures.py <scripts.json> <args...>
import json, sys
path, args = sys.argv[1], [int(a) for a in sys.argv[2].split()]
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']
for arg in args:
    # LDI <arg> ; STG G20 ; LDI 0 ; STG Var[21] ; START_GLOBAL 45
    PAT = [0x10, arg, 0x00, 0x15, 0x14, 0x10, 0x00, 0x00, 0x15, 0x15, 0x2B, 0x2D]
    hits = [i for i in range(len(bc) - len(PAT) + 1) if bc[i:i+len(PAT)] == PAT]
    assert len(hits) == 1, \
        f'{path}: expected 1 startScript(45,[{arg}]) site, found {len(hits)} at {hits} (re-derive the patch)'
    i = hits[0] + len(PAT) - 2
    bc[i:i+2] = [0x00, 0x00]     # OP_NOP over START_GLOBAL 45
    print(f'  {path.split("/")[-2]}: NOPed startScript(45,[{arg}]) at 0x{i:04x}')
with open(path, 'w') as f:
    json.dump(d, f, indent=4)
