; =============================================================================
; face_actor.s -- faceActor(actor, obj): drain of the VM_FACEOBJ mailbox
; (vm/vm_rom.c stages it; main_loop.s calls this when it is armed).
;
; SCUMM v4's Actor::faceToObject (ScummVM actor.cpp, the `version <= 4` arm):
;
;     dir = (pos.x < x2) ? right : left;
;     if (abs(pos.x - x2) < width / 2)          // width of the TARGET
;         dir = (pos.y > y2) ? back : front;
;
; i.e. an actor facing something almost straight above or below it turns to
; face up or down.  The C version this replaces implemented the v5 rule (east
; or west only), so a v4 script that reads the facing back could never see
; front/back.  MI1's hell maze reads it as the navigator head's hint (LS_207:
; walk invisible actor 11 three frames toward the target, faceActor(10, 11),
; getActorFacing(10)); a first step straight down or up the maze came back as
; "left" in 7 of 40 samples checked against ScummVM.
;
; Units: SCUMM64 x is half SCUMM x and so is a RoomObject's width, so the test
; `|dx_scumm| < width_scumm / 2` becomes `2*|dx| < width` here.  A target
; actor has ScummVM's default width, 24 (12 in SCUMM64 units); SCUMM64 keeps no
; per-actor width.  An object's width comes from its RoomObject row; when the
; resolver answered with a DIFFERENT row (its nearest-lower-id fallback) or no
; row at all, width 0 gives the plain left/right rule.
;
; Facing codes written (game.c): 0 = East, 1 = West, 2 = South, 3 = North;
; getActorFacing's opcode arm remaps them to SCUMM's old-style directions.
;
; SPACE: HICODE (c64_4000.cfg eligibility): main-loop only, script-beat cold.
; =============================================================================

.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.export _face_actor_apply, _svc_getactor_facing, _walkobj_apply_dist
.import _resolve_getdist_pos, apos_xy
.import _actor_x, _actor_y, _ego_facing, _npc0_facing, _npc2_facing
.importzp tmp1, tmp2, ptr1, ptr2, ptr3

VM_FACEOBJ_ACTOR  = $0BC4       ; romcall.h
VM_FACEOBJ_OBJ_LO = $0BC5
VM_FACEOBJ_OBJ_HI = $0BC6
NPC_SLOT0_ACTOR   = $02D8
NPC_SLOT1_ACTOR   = $02D9
NPC1_X            = $0C00       ; slot 0: x lo/hi, y lo/hi
NPC2_X            = $0C04       ; slot 1: same layout
POS_B             = $0235       ; resolve_getdist_pos output: x lo, x hi, y
VM_GETACTOR_QUERY = $02F7       ; vm_queries.s
VM_GETACTOR_ID    = $02F8
VM_GETACTOR_RESULT_LO = $02F9
VM_GETACTOR_RESULT_HI = $02FA
ACTOR_WIDTH       = 12          ; ScummVM's default 24, halved
ROW_WIDTH         = 5           ; RoomObject.w (game/objects.h)

; The ego's {x, y} is read through the same {x lo, x hi, y lo} block pointer
; as the NPC slots'.
.assert _actor_y = _actor_x + 2, lderror, "face_actor.s: actor_y must follow actor_x"

.segment "HICODE"

_face_actor_apply:
        lda     VM_FACEOBJ_OBJ_LO
        ldx     VM_FACEOBJ_OBJ_HI
        jsr     _resolve_getdist_pos    ; POS_B.. = target, A = class, ptr1 = row
        ; --- the target's width -> ptr3 (class 0 actor, 1 object, 2 other) ---
        ldx     #0
        ldy     #0
        cmp     #1
        bcc     @actor
        bne     @width                  ; class 2: no width, plain left/right
        ; class 1: ptr1 is the matched RoomObject row -- or, when the resolver
        ; fell back to a nearest-lower id, its 11-zero-byte terminator
        ; (build_room.py), whose width is 0.
        ldy     #ROW_WIDTH
        lda     (ptr1),y
        tax
        iny
        lda     (ptr1),y
        tay
        bcs     @width                  ; always (C=1 from the cmp: equal)
@actor: ldx     #ACTOR_WIDTH
@width: stx     ptr3
        sty     ptr3+1
        ; --- consume the mailbox; pick the facing actor ---
        ldx     VM_FACEOBJ_ACTOR
        lda     #0
        sta     VM_FACEOBJ_ACTOR        ; one-shot: consume it either way
        lda     POS_B+1
        bne     @found
        lda     POS_B
        cmp     #$FE
        beq     @rts                    ; ($FE,0): no such thing -- leave it
@found: ldy     #0                      ; Y = 0 ego, 1 slot 0, 2 slot 1
        EGO_CPX
        beq     @sel
        iny
        cpx     NPC_SLOT0_ACTOR
        beq     @sel
        iny
        cpx     NPC_SLOT1_ACTOR
        bne     @rts                    ; actor not rendered here
@sel:   lda     pos_lo,y
        sta     ptr1
        lda     pos_hi,y
        sta     ptr1+1
        lda     fac_lo,y
        sta     ptr2
        lda     fac_hi,y
        sta     ptr2+1
        ; --- dx = target.x - actor.x -> tmp1/tmp2; X = left/right answer ---
        ldx     #1                      ; West unless the target is to the right
        ldy     #0                      ; (X first: the bmi below must see the
        sec                             ;  sbc's N, not an ldx's)
        lda     POS_B
        sbc     (ptr1),y
        sta     tmp1
        iny
        lda     POS_B+1
        sbc     (ptr1),y
        sta     tmp2
        bmi     @neg                    ; dx < 0
        ora     tmp1
        beq     @abs                    ; dx == 0: West (pos.x < x2 is false)
        dex                             ; East
        beq     @abs                    ; always
@neg:   sec
        lda     #0
        sbc     tmp1
        sta     tmp1
        lda     #0
        sbc     tmp2
        sta     tmp2
@abs:   asl     tmp1                    ; 2*|dx|
        rol     tmp2
        ; --- 2*|dx| < width -> face up/down instead ---
        lda     tmp1
        cmp     ptr3
        lda     tmp2
        sbc     ptr3+1
        bcs     @store                  ; 2*|dx| >= width: keep left/right
        ldy     #2
        lda     (ptr1),y                ; actor y (y < 256: lo byte only)
        ldx     #2                      ; South (front)
        cmp     POS_B+2
        beq     @store                  ; pos.y > y2 is false: front
        bcc     @store
        inx                             ; North (back)
@store: txa
        ldy     #0
        sta     (ptr2),y
@rts:   rts

; ----------------------------------------------------------------------------
; getActorFacing servicer (svc_getactor query 7, vm_queries.s jumps here).
; Answers SCUMM64's facing code (0=E 1=W 2=S 3=N; the opcode arm remaps to SCUMM's
; old-style directions), 0 for an actor holding no sprite slot.  A faceActor
; still pending for THIS actor is applied first: SCUMM's is synchronous, so a
; script reading the facing right after turning must see the turn.
; ----------------------------------------------------------------------------
_svc_getactor_facing:
        lda     VM_FACEOBJ_ACTOR
        beq     @look
        cmp     VM_GETACTOR_ID
        bne     @look
        jsr     _face_actor_apply
@look:  ldx     VM_GETACTOR_ID
        lda     #0
        ldy     #0
        EGO_CPX
        beq     @hit
        iny
        cpx     NPC_SLOT0_ACTOR
        beq     @hit
        iny
        cpx     NPC_SLOT1_ACTOR
        bne     @sto                    ; no sprite slot: 0
@hit:   lda     fac_lo,y
        sta     ptr1
        lda     fac_hi,y
        sta     ptr1+1
        ldy     #0
        lda     (ptr1),y
@sto:   sta     VM_GETACTOR_RESULT_LO
        ldx     #0
        stx     VM_GETACTOR_RESULT_HI   ; releases the VM wait
        stx     VM_GETACTOR_QUERY
        rts

;----------------------------------------------------------------------------
; walkobj_apply_dist() -- walkActorToActor's dist, applied to a resolved
; walk-to-object target (main_loop.s's walk drain, right after
; resolve_getdist_pos).  ScummVM ScummEngine_v5::walkActorToActor
; (script_v5.cpp:3362):
;
;     x = to.x;  if (x < a.x) x += dist; else x -= dist;
;
; i.e. the walker stops `dist` short of the target on its own side.  The
; converter stages dist (already halved to SCUMM64 units) in VM_WALKOBJ_DIST via
; OP_WALKDIST (1..127); bit 7 set = empty, nothing to do.  $FF, not 0, is the
; empty value because this RAM sits under the KERNAL, which the boot loader's
; clear never reaches: apos_init (boot and after a load) fills it with $FF
; along with the ACTOR_POS table it follows.  The mailbox is
; consumed here even when the target or walker does not resolve, so a dropped
; walk cannot leave a stale dist for the next one.  The main-loop drain snaps
; the shifted point into a walkbox afterwards (rom_walk_adjust_pos), which is
; ScummVM's adjustXYToBeInBox; a shift past the left edge clamps to x = 0
; (that path never saw a negative target before this).  dist == 255 (SCUMM's
; "half-widths" form) is never staged -- see ls.py.
;----------------------------------------------------------------------------
VM_WALKOBJ_DIST  = $FFBE        ; romcall.h
VM_WALKOBJ_ACTOR = $CEF7

_walkobj_apply_dist:
        lda     VM_WALKOBJ_DIST
        bmi     @rts                    ; $FF: empty
        sta     ptr3                    ; not tmp1: apos_xy (apos_mask) clobbers it
        lda     #$FF
        sta     VM_WALKOBJ_DIST         ; one-shot: consume it either way
        ldx     POS_B+1
        bne     @found
        ldx     POS_B
        cpx     #$FE
        beq     @rts                    ; ($FE,0): target did not resolve
@found: ldx     VM_WALKOBJ_ACTOR
        ldy     #0                      ; Y = 0 ego, 1 slot 0, 2 slot 1
        EGO_CPX
        beq     @sel
        iny
        cpx     NPC_SLOT0_ACTOR
        beq     @sel
        iny
        cpx     NPC_SLOT1_ACTOR
        beq     @sel
        ; A walker with no slot (a planted actor): its remembered position.
        ; ScummVM applies dist to every actor; skipping it landed room 25's
        ; cannibals ON Guybrush (SC_103's walkActorToActor 36/66/96).
        jsr     apos_xy                 ; A/Y = x lo/hi, C set = none
        bcs     @rts
        sta     ptr2
        sty     ptr2+1
        lda     #<ptr2
        sta     ptr1
        lda     #0
        sta     ptr1+1
        beq     @cmp                    ; always
@sel:   lda     pos_lo,y
        sta     ptr1
        lda     pos_hi,y
        sta     ptr1+1
@cmp:   ldy     #0                      ; signed target.x < walker.x ?
        lda     POS_B
        cmp     (ptr1),y
        iny
        lda     POS_B+1
        sbc     (ptr1),y
        bvc     @nv
        eor     #$80
@nv:    bmi     @plus
        sec                             ; target right of (or on) the walker
        lda     POS_B
        sbc     ptr3
        sta     POS_B
        bcs     @rts
        lda     POS_B+1
        beq     @zero                   ; past the left edge: clamp to 0
        dec     POS_B+1
        rts
@zero:  sta     POS_B                   ; A = 0 (POS_B+1 was 0)
        rts
@plus:  clc                             ; target left of the walker
        lda     POS_B
        adc     ptr3
        sta     POS_B
        bcc     @rts
        inc     POS_B+1
@rts:   rts

pos_lo: .byte   <_actor_x, <NPC1_X, <NPC2_X
pos_hi: .byte   >_actor_x, >NPC1_X, >NPC2_X
fac_lo: .byte   <_ego_facing, <_npc0_facing, <_npc2_facing
fac_hi: .byte   >_ego_facing, >_npc0_facing, >_npc2_facing
