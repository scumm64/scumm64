; =============================================================================
; objstore.s -- object state that an id reuse would lose at a cart swap
;
; MI2's carts reuse a compact id between objects that never meet on a cart
; (docs/plans/plan_mi2_hub_carts.md 5.1, gen_object_defs_wholegame.py).  obj_state
; holds only this cart's objects there, so their state waits in the store, a
; whole-game block in HIRAM and in every save.  One byte per object: nothing in
; the store is pickupable, so its owner is always 15.
;
; Runs from saveload.s with the KERNAL out, so HICODE and HIRAM are visible.
; =============================================================================
.include "game_limits.inc"

.if OBJSTORE_N

.export objstore_out, objstore_in

OBJ_STATE = $1DF4
STORE     = OBJSTORE_ADDR + OBJSTORE_BASE

.segment "HICODE"

; This cart's objects -> the store.  Before a save.
objstore_out:
        ldy     #OBJSTORE_N - 1
@next:  lda     ids,y
        asl     a
        tax
        bcs     @hi
        lda     OBJ_STATE,x
        bcc     @put
@hi:    lda     OBJ_STATE + 256,x
@put:   sta     STORE,y
        dey
        bpl     @next
        rts

; The store -> this cart's objects.  After a load.
objstore_in:
        ldy     #OBJSTORE_N - 1
@next:  lda     ids,y
        asl     a
        tax
        lda     STORE,y
        bcs     @hi
        sta     OBJ_STATE,x
        lda     #15
        sta     OBJ_STATE + 1,x
        bcc     @done
@hi:    sta     OBJ_STATE + 256,x
        lda     #15
        sta     OBJ_STATE + 257,x
@done:  dey
        bpl     @next
        rts

ids:    .byte   OBJSTORE_IDS

.endif
