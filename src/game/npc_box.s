; =============================================================================
; npc_box.s — MAIN side of the NPC slots' stored walkbox.
;
; The work is Bank 8's _walk_npc_box_impl (gfx/walkbox_asm.s, where the
; header explains it); the state is NPC_BOX in VMSTATE (romcall.h).  This file
; only stages what Bank 8 cannot see — the two NPC slots' walker slots, which
; are cc65 data — and makes the ROM call.  Kept tiny because MAIN is the
; scarce segment.
;
;   npc_box_update()   npc_sprites.s update_npcs, every frame, after the walk step
;   npc_box_slot       A = slot 0/1 -> A = its box (svc_getactor)
; =============================================================================

.export _npc_box_update, npc_box_slot
.import do_rom_call
.import _npc1_wslot, _npc2_wslot        ; npc_walk.s

PARAM_A          = $CF04                ; walkbox_asm.s reads it as PARAM_AX_LO
PARAM_SLOT       = $CF06
RESULT           = $CF08
BANK_SCROLL      = 8
WALK_FUNC_NPC_BOX = 22

.segment "CODE"

_npc_box_update:
        lda     #2                      ; both slots
npc_box_slot:
        sta     PARAM_SLOT
        lda     _npc1_wslot
        sta     PARAM_A
        lda     _npc2_wslot
        sta     PARAM_A+1
        lda     #WALK_FUNC_NPC_BOX
        ldx     #BANK_SCROLL
        jsr     do_rom_call
        lda     RESULT
        rts
