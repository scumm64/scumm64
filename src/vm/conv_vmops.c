// SCUMM64 — cold VM opcode bodies relocated to Bank 18 (BMPTEXT_ROM module).
// ============================================================================
// The Bank-17 VM ROM (vm_rom.c) is full.  These three handlers are COLD
// (verb-UI setup, room change, camera-follow — none run per-frame or per
// expression) and, after operand fetch, are pure RAM/IO leaves, so they
// relocate cleanly: Bank-18 code may touch fixed RAM/IO but must NOT JSR back
// into Bank-17 ROM.  See gfx/conv_drawobj.s for the original example; the
// dispatch ABI follows.
//
// Per-opcode split (mirrors OP_DRAW_OBJECT):
//   - The vm_rom.c dispatcher does operand FETCH_BYTE (a Bank-17 call) and any
//     stack pop / global resolve (also Bank-17), staging the results into
//     fixed "comm" RAM, then `jsr $1D00` (the Bank-17->18 cart-on trampoline)
//     with FUNC_ID ($CF07) selecting the body below.
//   - PC advance and any yield/stop decision stay caller-side in vm_rom.c.
//   - The body here reads the staged comm bytes + fixed VM state and writes
//     only fixed RAM/IO.  No Bank-17 calls, no multiplication (cc65 emits a
//     runtime call for `*` that is unsafe in this bank — none needed here).
//
// Comm bytes (single-opcode lifetime, like conv_drawobj.s's $02BF block):
//   $03AE  verbops operand byte 2 (text/color/x/var-idx)
//   $03AF  verbops operand byte 3 (y/var-idx)
//   $03B0  verbops Var[byte2] pre-resolved (SETXY_VAR x)
//   $03B1  verbops Var[byte3] pre-resolved (SETXY_VAR y)
//   $03B2  verbops PC-advance count returned to caller
//   $03B3  followcam staged actor id
//   $03B4  sound staged subop/flags byte (M2, vm/conv_sound.s)
//   $03B5  sound staged id_lo / global var idx
//   $03B6  sound staged id_hi (immediate form)
// verbops sub-op/slot stay at their established $CFFE/$CFFF scratch.
// ldroom reads/writes only the named VM_* fixed RAM it always used.
// ============================================================================

#include "mi64_types.h"
#include "compat.h"
#include "romcall.h"

#define VOPS_B2     (*(volatile u8*)0x03AE)
#define VOPS_B3     (*(volatile u8*)0x03AF)
#define VOPS_V2     (*(volatile u8*)0x03B0)
#define VOPS_V3     (*(volatile u8*)0x03B1)
#define VOPS_ADV    (*(volatile u8*)0x03B2)
#define VOPS_SUBOP  (*(volatile u8*)0xCFFE)
#define VOPS_SLOT   (*(volatile u8*)0xCFFF)
#define FCAM_AID    (*(volatile u8*)0x03B3)

#define ACTOR_ROOM_BASE 0xCEE6   // actor _room table; [+1] = ego room
                                 // (romcall.h ACTOR_ROOM_TABLE — keep in sync)

#define VAR_CAMERA_POS_X  (*(volatile u16*)0xCC24)   // SCUMM Var[2]
// Settled camera-centre Var[2] (VM_SETTLED_CAM_VAR2) is recomputed every
// pass by game/cam_gate.s from the live ego x, room_width and camera bounds,
// which the VM cannot read synchronously.

// ============================================================================
// OP_FOLLOWCAM (0x3B) body — setCameraFollows(actor).
// Mirrors ScummVM setCameraFollows: when the followed actor lives in a room
// other than the displayed one, queue a room change (the main loop's
// handle_room_change runs it).  Caller staged the fetched actor id at FCAM_AID.
// ============================================================================
void conv_vm_followcam_impl(void)
{
    u8 aid = FCAM_AID;
    u8 actor_rm;

    *(volatile u8*)VM_CAMERA_FOLLOW = aid;
    *(volatile u8*)VM_CAMERA_PANNING = 0;
    if (aid != 0 && aid < 16) {
        actor_rm = *(volatile u8*)(ACTOR_ROOM_BASE + aid);
        // A loadRoom(0) blank leaves the room number at the old room (SCUMM64
        // only paints the screen black, VM_BLANK_SCREEN), but in SCUMM the
        // current room IS 0 then, so a follow loads the actor's room even
        // when it is the room that was blanked.  Zak SC_112 (dig with the
        // tree branch, room 12): cutscene, loadRoom(0), endCutscene -> SC_029
        // actorFollowCamera(VAR_EGO) is what brings room 12 back; without
        // this the screen stayed black for good.
        if (actor_rm != 0 && (actor_rm != *(volatile u8*)ACTOR_ROOM_BASE
                              || *(volatile u8*)VM_BLANK_SCREEN)) {
            *(volatile u8*)VM_PENDING_ROOM = actor_rm;
            // posts after this follow the actor into its room (VM_ROOMCHG_SERIAL)
            *(volatile u8*)VM_ROOMCHG_SERIAL = *(volatile u8*)CHORE_SERIAL;
            *(volatile u8*)VM_SPAWN_X_LO = 0;
            *(volatile u8*)VM_SPAWN_X_HI = 0;
            *(volatile u8*)VM_SPAWN_Y_LO = 0;
            *(volatile u8*)VM_SPAWN_Y_HI = 0;
            // SCUMM-faithful: the camera switches to wherever the actor already
            // is; don't move the actor.  Tell game_change_room to preserve
            // actor _room and _x/_y, snapshotting ego room for the restore.
#if !GAME_EGO_DYNAMIC
            // (written but no longer read)
            *(volatile u8*)VM_LDROOM_SAVED_EGO_ROOM = *(volatile u8*)(ACTOR_ROOM_BASE + 1);
#endif
#if GAME_EGO_DYNAMIC
            *(volatile u8*)VM_LDROOM_PRESERVE_ACTORS = 2;  // keep the follow
#else
            *(volatile u8*)VM_LDROOM_PRESERVE_ACTORS = 1;
#endif
            return;   // room change owns the camera/Var[2] reset
        }
    }

    // Same-room (re)engage.  actorFollowCamera() drops camera._movingToActor;
    // the rest of setCameraFollows() (actor already beyond the triggers ->
    // setCameraAt(actor x): snap if over half a screen away, else glide) needs
    // actor_x, which the VM cannot read, so hand it the ENGAGE flag.
    // cam_gate.s's camera block consumes it on its next run.
    *(volatile u8*)VM_CAMERA_MOVING = 0;
    *(volatile u8*)VM_CAMERA_ENGAGE = 1;
    // ScummVM's setCameraAt here moves camera._dest to the actor, so a
    // waitForCamera in the same tick (SC_125, room 19 LS_204) waits for the
    // catch-up.  Hold WAIT_CAMERA until the next camera pass (cam_gate.s)
    // recomputes BUSY (0 at once when the actor is inside the triggers).
    *(volatile u8*)VM_CAMERA_BUSY = 1;

    // Same-room follow (re)engage: prime Var[2] with the SETTLED camera
    // centre the camera will glide to, so a script that captures Var[2] on
    // its next opcode sees the post-follow value, not the panned peak.  A
    // panCameraTo -> endCutscene -> followCamera sequence otherwise reads the
    // glide back as a leftward scroll and trips "did the player walk away?"
    // watchdogs (room 37's parrot: LS_201 compares Var[2] with a Local[4]
    // captured right after ENDCUTSCENE).  cam_gate.s rewrites Var[2] on its
    // next pass, so this only fills the one-tick window; the visible glide is
    // unchanged.
    if (aid != 0) {
        VAR_CAMERA_POS_X = *(volatile u16*)VM_SETTLED_CAM_VAR2;
    }
}

// ============================================================================
// OP_LDROOM (0x30) body — the sentinel/preserve decision + room-0 blank.
// Caller already staged the 5 fetched bytes into VM_PENDING_ROOM / VM_SPAWN_*
// and does the #6 PC advance + the slot-bank yield decision afterwards.
//
// (0xFFFF,0xFFFF) spawn = SCUMM loadRoom "preserve actor _room and don't
// override x/y" (startScene(room, NULL, 0)); plain coords skip preservation.
// Room 0 = SCUMM blank-screen: zero screen+color RAM, hide sprites, black bg.
// The ego room is snapshotted here because game_change_room restores from it.
// ============================================================================
void conv_vm_ldroom_impl(void)
{
    // VARIABLE-room loadRoom (SCUMM 0xF2).  OP_LDROOM's room operand is an
    // inline immediate, so the converter stages the runtime value into
    // Global[LDROOM_VAR_SCRATCH] immediately before the opcode and writes the
    // LDROOM_ROOM_VAR sentinel ($FF) in the room byte; resolved here, not in
    // the Bank-17 caller, since this body runs on every LDROOM anyway.
    // Must come first — the room-0 blank test below reads the resolved value.
    // $FF is not a reachable room id (ids run 1..98, pseudo-room aliases to
    // 220), so there is nothing to disambiguate.
    // MI1 users: SC_106 (the hell maze's wrong-cave `loadRoom(Local[0])`)
    // and SC_125.
    if (*(volatile u8*)VM_PENDING_ROOM == LDROOM_ROOM_VAR) {
        *(volatile u8*)VM_PENDING_ROOM =
            *(volatile u8*)(VM_GLOBALS_ADDR + 2 * LDROOM_VAR_SCRATCH);
    }

    if (*(volatile u8*)VM_SPAWN_X_LO == 0xFF &&
        *(volatile u8*)VM_SPAWN_X_HI == 0xFF &&
        *(volatile u8*)VM_SPAWN_Y_LO == 0xFF &&
        *(volatile u8*)VM_SPAWN_Y_HI == 0xFF) {
#if !GAME_EGO_DYNAMIC
        *(volatile u8*)VM_LDROOM_SAVED_EGO_ROOM = *(volatile u8*)(ACTOR_ROOM_BASE + 1);
#endif
        *(volatile u8*)VM_LDROOM_PRESERVE_ACTORS = 1;
        *(volatile u8*)VM_SPAWN_X_LO = 0;
        *(volatile u8*)VM_SPAWN_X_HI = 0;
        *(volatile u8*)VM_SPAWN_Y_LO = 0;
        *(volatile u8*)VM_SPAWN_Y_HI = 0;
    } else {
        *(volatile u8*)VM_LDROOM_PRESERVE_ACTORS = 0;
    }

    if (*(volatile u8*)VM_PENDING_ROOM == 0) {
        // Screen RAM is 1000 bytes ($0400-$07E7), NOT four full pages.  The
        // 24-byte tail $07E8-$07FF is not screen at all — $07F8-$07FF is the
        // VIC sprite POINTER table, so a blind 1024-byte
        // fill zeroes every sprite pointer and each sprite starts rendering
        // block 0 = $0000-$003F (zero page + stack), i.e. constantly-changing
        // garbage.  update_npcs() re-POKEs pointers 3-6 every frame, and
        // load_view() re-POKEs 0-6 — but load_view runs only on the
        // SINGLE-SCREEN room path.  A wide room is rendered by
        // load_wide_view(), which has no such restore, so a `loadRoom(0)`
        // blank followed by a wide room left the cursor (0) and the ego
        // (1-2) pointing at block 0 for the whole room: the scrambled
        // sprites on the Lucasfilm logo (room 10, wide+fullscreen) and on the
        // rooms entered off the "Part Two"/"Part Three" cards (rooms 19/20,
        // both wide).  Stop the $0700 page at $E8 and the table survives.
        // Colour RAM IS a full 1024 bytes, so the $D8xx fills stay as they are.
        __asm__(
            "ldx #0\n"
            "lda #0\n"
            "rblk_b18: "
            "sta $0400,x\n sta $0500,x\n sta $0600,x\n"
            "sta $D800,x\n sta $D900,x\n sta $DA00,x\n sta $DB00,x\n"
            "cpx #$E8\n"   // last screen page ends at $07E7
            "bcs rblk_b18_tail\n"
            "sta $0700,x\n"
            "rblk_b18_tail: "
            "inx\n bne rblk_b18\n"
            "sta $D021\n"  // bg color = black
            "sta $D015\n"  // hide all sprites
        );
        // VM_BLANK_SCREEN = 2, "just blanked": vm_msg_and_tick drops the
        // line still up from the old room and settles it to 1
        // (game/vm_msg_tick.s).
        *(volatile u8*)0x0332 = 2;
    }
}

// ============================================================================
// OP_VERB_OPS (0x7A) body — verb-table sub-op dispatch.
// Caller staged: sub-op at $CFFE, slot ($FF = no slot) at $CFFF, operand
// bytes 2/3 at $03AE/$03AF, and Var[byte2]/Var[byte3] pre-resolved at
// $03B0/$03B1 (for SETXY_VAR; the global reads are side-effect-free so the
// caller does them unconditionally).  We return the PC-advance count at $03B2.
// ============================================================================
void conv_vm_verbops_impl(void)
{
    u8 subop = VOPS_SUBOP;
    u8 slot  = VOPS_SLOT;
    u8 adv   = 2;

    if (subop == VERB_OP_NEW) {
        if (slot != 0xFF) {
            VERB_DIRTY_RAISE(VERB_DIRTY_SHOWN);
            *(volatile u8*)(VERB_TABLE_FLAGS + slot) = 0;  // incl. colour
            *(volatile u8*)(VERB_TABLE_X     + slot) = 0;
            *(volatile u8*)(VERB_TABLE_Y     + slot) = 0;
            *(volatile u8*)(VERB_TABLE_TEXT  + slot) = 0;
#ifdef VERB_TABLE_HICOLOR
            *(volatile u8*)(VERB_TABLE_HICOLOR + slot) = 0;
#endif
        }
    } else if (subop == VERB_OP_ON || subop == VERB_OP_OFF
#if !GAME_HAS_IMAGE_VERBS
               || subop == VERB_OP_DIM
#endif
               ) {
        // Repaint only when the On bit flips: SC_012 re-issues On() for the
        // sentence verb on every hover change, and an unconditional
        // VERB_DIRTY_SHOWN repainted the whole inventory window each time —
        // a visible flicker in a crowded room.  Dim (text verbs only; the
        // bit is IMAGE for an image-verb game, which never dims): On + DIM
        // — drawn in the dim colour, not clickable; On / Off clear it.
        if (slot != 0xFF) {
            u8 f = *(volatile u8*)(VERB_TABLE_FLAGS + slot);
            u8 g;
#if !GAME_HAS_IMAGE_VERBS
            g = (subop == VERB_OP_DIM) ? (u8)(f | VERB_FLAG_ON | VERB_FLAG_DIM)
              : (subop == VERB_OP_ON)  ? (u8)((f | VERB_FLAG_ON) & (u8)~VERB_FLAG_DIM)
                                       : (u8)(f & (u8)~(VERB_FLAG_ON | VERB_FLAG_DIM));
#else
            g = (subop == VERB_OP_ON) ? (u8)(f | VERB_FLAG_ON)
                                      : (u8)(f & (u8)~VERB_FLAG_ON);
#endif
            if (g != f) {
                *(volatile u8*)(VERB_TABLE_FLAGS + slot) = g;
                VERB_DIRTY_RAISE(VERB_DIRTY_SHOWN);
            }
        }
    } else if (subop == VERB_OP_CENTER) {
        if (slot != 0xFF)
            *(volatile u8*)(VERB_TABLE_FLAGS + slot) |= VERB_FLAG_CENTER;
    } else if (subop == VERB_OP_TEXT || subop == VERB_OP_TEXT_NAMEVAR) {
        // A message id, or (NAMEVAR) the Var whose object names the verb at
        // draw time — ScummVM resolves a verb's getName escape in drawVerb.
        if (slot != 0xFF) {
            *(volatile u8*)(VERB_TABLE_TEXT + slot) = VOPS_B2;
            // Bit 3 is NAMEVAR on a text verb but DRAWN on an image verb
            // (game/ui_verbimg.s): leave an image verb's bit alone.
            if (!(*(volatile u8*)(VERB_TABLE_FLAGS + slot) & VERB_FLAG_IMAGE))
                *(volatile u8*)(VERB_TABLE_FLAGS + slot) &= (u8)~VERB_FLAG_NAMEVAR;
            if (subop == VERB_OP_TEXT_NAMEVAR) {
                *(volatile u8*)(VERB_TABLE_FLAGS + slot) |= VERB_FLAG_NAMEVAR;
                VERB_DIRTY_RAISE(VERB_DIRTY_SHOWN);
            }
        }
        adv = 3;
    } else if (subop == VERB_OP_COLOR) {
        if (slot != 0xFF) { // colour = FLAGS bits 4-7 (layout v2, M5.1)
            u8 f = (u8)((*(volatile u8*)(VERB_TABLE_FLAGS + slot) & 0x0F)
                        | (u8)(VOPS_B2 << VERB_FLAG_COLOR_SHIFT));
            // A script recolouring a verb (MI1 SC_023 lights the hovered
            // object's default verb) is a change the UI must show.
            if (f != *(volatile u8*)(VERB_TABLE_FLAGS + slot)) {
                *(volatile u8*)(VERB_TABLE_FLAGS + slot) = f;
                VERB_DIRTY_RAISE(VERB_DIRTY_COLOUR);
            }
        }
        adv = 3;
    } else if (subop == VERB_OP_HICOLOR) {
        *(volatile u8*)VERB_UI_HI_COLOR = VOPS_B2;  // global (image verbs)
#ifdef VERB_TABLE_HICOLOR
        // ...and per verb, as ScummVM's VerbSlot::hicolor: the verb under
        // the cursor is drawn in its own.
        // The high nibble is the verb's SAVE ID (OP_SAVE_VERBS, vm_rom.c):
        // a HiColor change keeps it.
        if (slot != 0xFF)
            *(volatile u8*)(VERB_TABLE_HICOLOR + slot) =
                (u8)((*(volatile u8*)(VERB_TABLE_HICOLOR + slot) & 0xF0) | (VOPS_B2 & 0x0F));
#endif
        adv = 3;
    } else if (subop == VERB_OP_DIMCOLOR) {
        *(volatile u8*)VERB_UI_DIM_COLOR = VOPS_B2;
        adv = 3;
    } else if (subop == VERB_OP_KEY) {
        adv = 3;  // no-op: SCUMM64 has no keyboard verb dispatch
    } else if (subop == VERB_OP_SETXY) {
        if (slot != 0xFF) {
            *(volatile u8*)(VERB_TABLE_X + slot) = VOPS_B2;
            *(volatile u8*)(VERB_TABLE_Y + slot) = VOPS_B3;
        }
        adv = 4;
#if GAME_HAS_IMAGE_VERBS
    } else if (subop == VERB_OP_IMAGE || subop == VERB_OP_IMAGE_VAR) {
        adv = 4;    // obj lo/hi or gid,0: game/ui_verbimg.s does the binding
#endif
    } else if (subop == VERB_OP_SETXY_VAR) {
        if (slot != 0xFF) {
            *(volatile u8*)(VERB_TABLE_X + slot) = VOPS_V2;
            *(volatile u8*)(VERB_TABLE_Y + slot) = VOPS_V3;
        }
        adv = 4;
    }
    // else: unknown sub-op — advance 2 (op + sub_op) and continue.

    VOPS_ADV = adv;
}

// ============================================================================
// Sound opcodes (M2): the $1C/$3F bodies live in vm/conv_sound.s — written
// in asm because this bank is nearly full too (the C versions overflowed
// ROML by 143 B).  They follow the same ABI: caller stages the raw operand
// bytes at $03B4-$03B6, the body resolves var-form ids itself (Var[idx] is
// a fixed-RAM read) and touches only fixed RAM + EasyFlash RAM.
// ============================================================================
