; resolve_getdist_pos — getDist position resolver (hand-written 6502).
; Resolves a thing id to $0235/$0236/$0237 and returns the GD_* class in A.
; (Re-measurement build — see chat: verifying true ONCE-end savings.)

.export _resolve_getdist_pos
.import _actor_x, _actor_y, _obj_state
.import apos_pos                ; game/actor_pos.s (HICODE)
.importzp tmp1, tmp2, tmp3, tmp4, ptr1

.include "game_limits.inc"      ; MAX_OBJECTS
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.segment "CODE"

_resolve_getdist_pos:
        sta     tmp1            ; thing_lo
        stx     tmp2            ; thing_hi

        lda     tmp2
        bne     @not1
        lda     tmp1
        EGO_CMP
        bne     @not1
        jsr     set_actor_pos
        lda     #0
        ldx     #0
        rts
@not1:
        lda     $02D8
        beq     @notslot0
        cmp     tmp1
        bne     @notslot0
        lda     $0C00
        sta     $0235
        lda     $0C01
        sta     $0236
        lda     $0C02
        sta     $0237
        lda     #0
        ldx     #0
        rts
@notslot0:
        lda     $02D9
        beq     @notslot1
        cmp     tmp1
        bne     @notslot1
        lda     $0C04
        sta     $0235
        lda     $0C05
        sta     $0236
        lda     $0C06
        sta     $0237
        lda     #0
        ldx     #0
        rts
@notslot1:
        lda     tmp2
        bne     @default
        ; An actor in this room with no sprite slot still has a position
        ; (ScummVM getObjectOrActorXY reads _pos for any actor in the room).
        ; MI2 room 14's rat measures against actor 5, an invisible marker.
        ; Falling through took it for an object and answered "far away".
        ldx     tmp1
        jsr     apos_pos
        bcs     @no_apos
        lda     #0
        ldx     #0
        rts
@no_apos:
        lda     tmp1
        beq     @default
        cmp     #MAX_OBJECTS
        bcs     @default
        ; owner = _obj_state+1 + id*2 ; split on bit 8 of id*2
        asl     a               ; A = (id*2) lo, C = (id*2) bit 8
        bcc     @glo
        tay
        lda     _obj_state+$101,y   ; id*2 >= 256 (_obj_state+1+256)
        jmp     @gotowner
@glo:
        tay
        lda     _obj_state+1,y      ; id*2 < 256
@gotowner:
        EGO_CMP
        bne     @default
        jsr     set_actor_pos
        lda     #2
        ldx     #0
        rts

@default:
        lda     #$FE
        sta     $0235
        lda     #0
        sta     $0236
        lda     #$FE
        sta     $0237

        lda     $CF18           ; current_room_objects ptr (macro @ $CF18)
        sta     ptr1
        lda     $CF19
        sta     ptr1+1
        ora     ptr1
        beq     @ret_other
        lda     #0
        sta     tmp3
@scan:
        ldy     #0
        lda     (ptr1),y
        ldy     #1
        ora     (ptr1),y
        beq     @scandone
        ldy     #1
        lda     (ptr1),y
        cmp     tmp2
        bne     @notmatch
        ldy     #0
        lda     (ptr1),y
        cmp     tmp1
        bne     @notmatch
        jsr     set_walk_pos
        lda     #1
        ldx     #0
        rts
@notmatch:
        ldy     #1
        lda     (ptr1),y
        cmp     tmp2
        bcc     @islt
        bne     @nextobj
        ldy     #0
        lda     (ptr1),y
        cmp     tmp1
        bcs     @nextobj
@islt:
        jsr     set_walk_pos
        lda     #1
        sta     tmp3
@nextobj:
        lda     ptr1
        clc
        adc     #11
        sta     ptr1
        bcc     @scan
        inc     ptr1+1
        jmp     @scan
@scandone:
        lda     tmp3
        beq     @ret_other
        lda     #1
        ldx     #0
        rts
@ret_other:
        lda     #2
        ldx     #0
        rts

set_actor_pos:
        lda     _actor_x
        sta     $0235
        lda     _actor_x+1
        sta     $0236
        lda     _actor_y
        sta     $0237
        rts

set_walk_pos:
        ldy     #8
        lda     (ptr1),y
        sta     $0235
        iny
        lda     (ptr1),y
        sta     $0236
        iny
        lda     (ptr1),y
        sta     $0237
        rts
