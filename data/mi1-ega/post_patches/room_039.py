import json

# LS_202 (the two-screen treadmill) must not read the ego's x in the same tick
# the entry chain teleports it.  The entry runs LS_204 (cave-mouth teleport:
# putActorAtObject(ego, cave)) and then LS_202, whose first getActorX(ego)
# decides which half the ego is on.  SCUMM's putActor is synchronous; SCUMM64's
# is queued until the entry script yields, while getActorX answers at once --
# so LS_202 read the PRE-teleport x, took the wrong half, and ran its
# seam-crossing walk from the cave mouth.  Where no path exists SCUMM refuses
# to move; SCUMM64's walk frontier-fallback moved the ego anyway, and out of cave
# 538 in right layout 18 that dumped it in walkbox 1, sealed in.  (See
# docs/known_limitations.md, "A queued putActor is invisible to a getActorX".)
#
# LS_202 takes no arguments, so its 4-byte arg prologue (LDG G20; STL Local[0])
# is dead -- it sets Local[0] itself before reading it.  Replace it with a
# YIELD so LS_202 starts one tick later, after the teleport has landed.
path = 'data/mi1-ega/rooms/room_039_hellmaze/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']
off = next(s['offset'] for s in d['local_scripts'] if s['script_num'] == 202)
PRO = [0x0A, 0x14, 0x06, 0x00, 0x43, 0x01]   # LDG G20; STL L0; GETACTX ego
assert bc[off:off + 6] == PRO, \
    f'room 39: LS_202 does not start with its arg prologue + getActorX (re-derive the patch)'
bc[off:off + 4] = [0x80, 0x00, 0x00, 0x00]   # YIELD; NOP x3
print(f'  room 39: LS_202 arg prologue -> YIELD at 0x{off:04x}')
with open(path, 'w') as f:
    json.dump(d, f, indent=4)
