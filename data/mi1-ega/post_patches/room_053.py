import json

# Persistent-hole companion patch.
#
# LS_210 (part-1 cutscene) opens the mansion hole with SETSTATE 885,1
# (image: collapsed frame + hole) + SETSTATE 886,255 (clear untouchable on
# the clickable hotspot) + SETBOXFLAGS 15,128.  getState(885) now persists
# across room changes (Bank-18 overlay) and the entry script already
# re-derives the walkbox flag from it.  But two visuals do NOT survive
# re-entry on their own:
#   (a) 886's CLICKABILITY — class-24 untouchable, which obj_seed_untouchable
#       re-seeds untouchable from static data every entry (SCUMM64 keeps class
#       state data-side, unlike SCUMM's global _classData);
#   (b) 885's IMAGE — 885 is image-only (in the objimg index, NOT the
#       hotspot list), so the engine's room-entry persist-inject (which
#       scopes to hotspot objects for ext-table-overflow safety) skips it,
#       and objimg_draw_revealed (hotspot-list iterator) never draws it.
# Both are fixed the SCUMM-idiomatic way: the entry script re-asserts them
# inside its existing getState(885)==1 branch — setState(885,1) re-appends
# 885 to the transient ext table so objimg_draw_dirty redraws it (the same
# path LS_210 used live), and setState(886,255) re-clears the untouchable.
#
# The branch carries a vestigial 12-byte strand (GETOWN 52 compared against
# Var[1], result unused — JZ falls through to the very next op) overwritten
# in place: SETSTATE 886,255 + SETSTATE 885,1 + JMP to the branch join + NOP.
path = 'data/mi1-ega/rooms/room_053_foyer/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']

PAT = [0x31,0x34, 0x15,0x00, 0x0A,0x00, 0x0A,0x01, 0x20, 0x03,0x3B,0x00]
hits = [i for i in range(len(bc) - 11) if bc[i:i+12] == PAT]
assert len(hits) == 1, \
    f'room 53: expected 1 vestigial GETOWN strand, found {len(hits)} at {hits} (re-derive the patch)'
i = hits[0]
t = i + 12  # the original `JMP join` right after the strand — offset-shift-safe
bc[i:i+12] = [0x07,0x76,0x03,0xFF,       # SETSTATE 886, 255 (clear untouchable)
              0x07,0x75,0x03,0x01,       # SETSTATE 885, 1   (re-assert hole image)
              0x18, t & 0xFF, t >> 8,    # JMP to the original branch-join JMP
              0x00]                      # 1-byte NOP filler
print(f'  room 53: entry re-asserts hole 885 image + 886 untouchable at 0x{i:04x}')

with open(path, 'w') as f:
    json.dump(d, f, indent=4)
