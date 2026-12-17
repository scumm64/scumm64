import json

# Cart-1 seam patch (docs/archive/plan_save_load_and_cart_handoff.md item 3b).
#
# LS_200 (the end-of-part-1 dock cutscene) ends with
#   STOP_SCRIPT 119 ; START_GLOBAL 119 ; STOP     (62 77 2B 77 A0)
# where SC_119 is the whole Part-2 transition (title card room 97 ->
# sailing shot 87 -> part-1 inventory strip -> loadRoom 19).  On the
# two-cart build, part 2 lives on cart 2 — so instead of starting
# SC_119 we jump to an appended handshake that:
#   1. auto-saves to slot 0 through the save/load var-mailbox
#      (Var[62] req / Var[63] res, game.json limits.saveload_*_var;
#      protocol: preset res 255, write $80|slot, yield until res!=255),
#      retrying with an on-screen prompt until a disk accepts the save;
#   2. enters cutscene state (engine-level input freeze) and parks on a
#      terminal "insert cart 2" screen forever.
# It first blanks the screen with loadRoom(0) (no room change: current_room
# stays 83, and the blank branch still services the save mailbox and
# messages).  LS_200 has already done putActorInRoom(ego, 19) — state the
# seam save must carry — so the ego is no longer drawn; in SCUMM SC_119
# cuts to room 97 on the next tick, but the save takes seconds and would
# otherwise leave the dock on screen without Guybrush.
# Cart 2's boot patch does the mirror image: state-only load ($60|0),
# then START_GLOBAL 119 — SC_119 itself runs there unmodified.
#
# The save is VERIFIED with a $C0|slot read-back probe before declaring
# success: KERNAL IEC save_write reports OK from the transfer status
# alone (it does not confirm the file persisted — no-disk, unformatted,
# write-protected, or full-disk can all slip through), and this is the
# one save the player cannot redo later.
#
# Room 83 exists only on cart 1, so this patch needs no cart gating.
path = 'data/mi1-ega/rooms/room_083_cu_dock/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']
msgs = d['messages']

PAT = [0x62, 0x77, 0x2B, 0x77, 0xA0]   # STOP_SCRIPT 119; START_GLOBAL 119; STOP
hits = [i for i in range(len(bc) - 4) if bc[i:i+5] == PAT]
assert len(hits) == 1, \
    f'room 83: expected 1 SC_119 chain site, found {len(hits)} at {hits} (re-derive the patch)'
site = hits[0]

MSG_ERR = len(msgs)
msgs.append("Please put a formatted save disk in drive 8.")
MSG_OK1 = len(msgs)
msgs.append("Your game has been saved.")
MSG_OK2 = len(msgs)
msgs.append("Part One is complete!  Insert cartridge two, then switch your C64 off and on to continue.")
assert MSG_OK2 <= 0xFF, 'room 83: message table grew past 1-byte PRINT ids'

seam = len(bc)
lo, hi = lambda a: a & 0xFF, lambda a: a >> 8
retry = seam + 7
poll1 = seam + 17
err = seam + 32
probe = seam + 42
poll2 = seam + 52
ok = seam + 67
halt = seam + 74
code = [
    0x68,                                   # CURSOR_OFF (hide during handshake)
    0x30, 0x00, 0xFF, 0xFF, 0xFF, 0xFF,     # LDROOM 0 (blank; keep actors)
    # retry:
    0x10, 0xFF, 0x00,                       # LDI 255
    0x15, 0x3F,                             # STG Var[63]  (preset result)
    0x10, 0x80, 0x00,                       # LDI $80      (save, slot 0)
    0x15, 0x3E,                             # STG Var[62]  (request)
    # poll1:
    0x80,                                   # YIELD
    0x0A, 0x3F,                             # LDG Var[63]
    0x10, 0xFF, 0x00,                       # LDI 255
    0x20,                                   # EQ
    0x04, lo(poll1), hi(poll1),             # JNZ poll1    (still pending)
    0x0A, 0x3F,                             # LDG Var[63]
    0x03, lo(probe), hi(probe),             # JZ probe     (write OK -> verify)
    # err: prompt, wait, retry the whole handshake
    0x50, MSG_ERR,                          # PRINT narrator "insert a save disk"
    0xAE, 0x01,                             # WAIT_MESSAGE
    0x2E, 0x96, 0x00,                       # DELAY 150 (~3 s)
    0x18, lo(retry), hi(retry),             # JMP retry
    # probe: read-back verification ($C0|slot 0)
    0x10, 0xFF, 0x00,                       # LDI 255
    0x15, 0x3F,                             # STG Var[63]
    0x10, 0xC0, 0x00,                       # LDI $C0      (probe, slot 0)
    0x15, 0x3E,                             # STG Var[62]
    # poll2:
    0x80,                                   # YIELD
    0x0A, 0x3F,                             # LDG Var[63]
    0x10, 0xFF, 0x00,                       # LDI 255
    0x20,                                   # EQ
    0x04, lo(poll2), hi(poll2),             # JNZ poll2
    0x0A, 0x3F,                             # LDG Var[63]
    0x04, lo(err), hi(err),                 # JNZ err      (probe failed)
    # ok: save written AND read back
    0x40,                                   # CUTSCENE (engine input freeze; never ended)
    0x50, MSG_OK1,                          # PRINT "game saved"
    0xAE, 0x01,                             # WAIT_MESSAGE
    0x50, MSG_OK2,                          # PRINT "insert cartridge two"
    # halt: keep the terminal message on screen forever
    0xAE, 0x01,                             # WAIT_MESSAGE
    0x2E, 0x1E, 0x00,                       # DELAY 30
    0x50, MSG_OK2,                          # PRINT (re-show)
    0x18, lo(halt), hi(halt),               # JMP halt
]
assert code[ok - seam] == 0x40 and code[poll1 - seam] == 0x80 \
    and code[poll2 - seam] == 0x80 and code[retry - seam] == 0x10 \
    and code[err - seam] == 0x50 and code[probe - seam] == 0x10 \
    and code[halt - seam] == 0xAE, \
    'room 83: seam label offsets desynced from the code list (re-derive)'
bc.extend(code)
bc[site:site+5] = [0x18, lo(seam), hi(seam), 0x00, 0x00]   # JMP seam; NOP; NOP

with open(path, 'w') as f:
    json.dump(d, f, indent=4)
print(f'  room 83: seam patch at 0x{site:04x} -> handshake at 0x{seam:04x} '
      f'({len(code)} B appended, msgs {MSG_ERR}..{MSG_OK2})')
