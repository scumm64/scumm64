; conv_actor_scale.s — actorOps Scale body (Bank 18 ROML).
;
; ScummVM Actor::setScale stores _scalex/_scaley and the draw scales the
; figure by it.  A C64 cannot scale a sprite cell per frame, so SCUMM64 ships a
; costume at a few pre-baked sizes (build_crt.py SCALE_TIERS, the room
; perspective ladder: 100/83/67/50 %)
; and here keeps, per actor, WHICH size the script last asked for: the scale
; byte quantized onto that ladder, in VM_ACTOR_CLASS bits 5-6 (romcall.h
; ACLASS_TIER_MASK).  The NPC sprite path (sprite_rom.s npc_pick_size) draws
; that tier instead of the room's when it is non-zero and the costume ships
; tier blobs; a costume without them draws as before.  Scale(255) and
; actorOps Init (initActor: scale 255) clear it.  MI1 only ever sets a
; variable scale on the vista's flying rock (LS_201), the circling vulture
; (SC_037) and the cannon flight (SC_104); the literal ones are baked.
;
; Bank 17 (vm_rom.c, the ACTOROPS_SCALE arm) fetches the operand with
; vm_fetch_word_param(0x80) and calls here through the $1D00 trampoline with
; FUNC_ID CONV_FUNC_ACTOR_SCALE:
;
;   In:  VM_GLOBAL_VAL_LO = the scale byte (1..255), VM_TALKCOLOR_ACTOR = actor
;   Out: nothing (C clear for the stub)
;
; The thresholds are the midpoints of SCALE_TIERS (build_crt.py
; SCALE_TIER_BOUNDS): 233/191/149 -> tier 0 at 234+, 1 at 191..233, 2 at
; 149..190, 3 below.  Change them together.  An actor id >= 16 is a no-op.
; Pure RAM leaf: VMSTATE ($414D) is MAIN's lower half, visible in every cart
; mode.

.export _conv_actor_scale_impl

VM_GLOBAL_VAL_LO   = $CF5B
VM_TALKCOLOR_ACTOR = $CFAF      ; romcall.h: the actorOps target actor
VM_ACTOR_CLASS     = $414D      ; romcall.h
ACLASS_TIER_MASK   = $60

.segment "CODE"

_conv_actor_scale_impl:
        lda VM_TALKCOLOR_ACTOR
        cmp #16
        bcs @done               ; objects carry no actor state
        tax
        ldy #0
        lda VM_GLOBAL_VAL_LO
        cmp #234
        bcs @tier
        iny
        cmp #191
        bcs @tier
        iny
        cmp #149
        bcs @tier
        iny
@tier:  lda VM_ACTOR_CLASS,x
        and #<~ACLASS_TIER_MASK
        ora tier_bits,y
        sta VM_ACTOR_CLASS,x
@done:  clc
        rts

tier_bits:
        .byte $00, $20, $40, $60
