import json

# LeChuck's "how / who / but / what" mumble (part 4, church close-up).
#
# LS_200 sets VAR_VERB_SCRIPT = 201, opens the Governor dialogue, then
#     while (!Bit[544]) { print(9, "^how^" .. "^um^"); WaitForMessage(); }
#     unless (Var[193]) goto <wait>
# In SCUMM a dialogue click runs the room's LS_201, which sets Bit[544]
# (ending the mumble), faces LeChuck to the ego and chains SC_014, which
# posts Var[193].  SCUMM64 routes a dialogue click only to the Var[205]
# mailbox (ui_commit_dialogue_choice) and the converter's injected
# click-wait poll -- and here that poll is dead: the mumble loop never
# exits (nothing sets Bit[544]) and its exit jump targets the Var[193]
# wait past the poll anyway.  The game hung in the mumble forever.
#
# Fix: the loop's back-jump (and the Var[193] wait below) go through an
# appended block that, once a pick is in Var[205], performs LS_201's effect inline (Bit[544]=1 is
# Var[174] bit 0; faceActor(9, ego)) plus the converter's standard
# SC_014 start (G21 = verb, clear Var[205], G20 = 1), then returns to the
# loop head, which now exits to the Var[193] wait.  Pick latency is one
# mumble cycle -- the same as the original, whose `while` also only
# re-tests after the whole message.
path = 'data/mi1-ega/rooms/room_045_cu_church/scripts.json'
with open(path) as f:
    d = json.load(f)
bc = d['bytecode']

HEAD = [0x0A, 0xAE, 0x10, 0x01, 0x00, 0x01, 0x04]   # LDG Var[174]; LDI 1; BAND; JNZ
heads = [i for i in range(len(bc) - 6) if bc[i:i+7] == HEAD]
assert len(heads) == 1, f'room 45: expected 1 mumble-loop head, found {heads}'
head = heads[0]
lo, hi = head & 0xFF, head >> 8
backs = [i for i in range(len(bc) - 2) if bc[i:i+3] == [0x18, lo, hi]]
assert len(backs) == 1, f'room 45: expected 1 mumble back-jump, found {backs}'

# The loop head's JNZ (Bit[544] set) targets the Var[193] wait loop
#     YIELD; LDG Var[193]; JZ <self>
# which every LATER round also reaches directly (Bit[543] "already
# mumbled" skip), again past the converter's poll -- so it gets the same
# pick check, returning to itself.
exit_ = bc[head+7] | (bc[head+8] << 8)
assert bc[exit_:exit_+6] == [0x80, 0x0A, 0xC1, 0x03, exit_ & 0xFF, exit_ >> 8], \
    f'room 45: Var[193] wait at 0x{exit_:04x} not in the expected shape'

def pick_check(ret):
    """On a pick in Var[205]: LS_201's effect + the standard SC_014 start;
    either way continue at `ret`."""
    rl, rh = ret & 0xFF, ret >> 8
    return [
        0x0A, 0xCD,                     # LDG Var[205]      (dialogue pick mailbox)
        0x03, rl, rh,                   # JZ  ret           (no pick yet)
        0x0A, 0xAE, 0x10, 0x01, 0x00,   # LDG Var[174]; LDI 1
        0x02, 0x15, 0xAE,               # BOR; STG Var[174] (Bit[544] = 1, LS_201)
        0x09, 0x09, 0x01, 0x00,         # FACEACTOR 9 -> ego (LS_201)
        0x0A, 0xCD, 0x15, 0x15,         # G21 = Var[205]    (SC_014's Local[1])
        0x10, 0x00, 0x00, 0x15, 0xCD,   # Var[205] = 0
        0x10, 0x01, 0x00, 0x15, 0x14,   # G20 = 1           (SC_014 mode 1)
        0x62, 0x0E, 0x2B, 0x0E,         # STOP_SCRIPT 14; START_GLOBAL 14
        0x18, rl, rh,                   # JMP ret
    ]

seam_a = len(bc)
bc.extend(pick_check(head))             # mumble loop: back to the Bit[544] test
seam_b = len(bc)
bc.extend(pick_check(exit_))            # Var[193] wait: back to its YIELD
b = backs[0]
bc[b+1], bc[b+2] = seam_a & 0xFF, seam_a >> 8
bc[exit_+4], bc[exit_+5] = seam_b & 0xFF, seam_b >> 8
with open(path, 'w') as f:
    json.dump(d, f, indent=4)
print(f'  room 45: mumble loop 0x{head:04x} -> pick check 0x{seam_a:04x}; '
      f'Var[193] wait 0x{exit_:04x} -> pick check 0x{seam_b:04x}')
