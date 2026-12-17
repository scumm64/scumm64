; ============================================================================
; orphan_trace_main.s - the orphan-slot lifecycle ring: emitter + MAIN hooks.
; DEBUG BUILD ONLY (`make ORPHANTRACE=1`).  See vm/orphantrace.inc for the
; ring layout, the record format, and why the emitter lives here in MAIN
; rather than in Bank 17 with the three VM hooks that call it.
;
; WHAT THE RECORD STREAM PROVES
; -----------------------------
; The bug it chases: room 77 accumulates VM slots that are
; RUNNING but carry SCRIPT_ID_TABLE == 0.  An id of 0 cannot be matched by
; _vm_stop_script, so the SCUMM restart idiom (STOP_SCRIPT n; CALL_BG n)
; stops replacing and starts stacking - one permanent resident per restart,
; until the getDist channel and the sentence system deadlock.  The open
; question is what strips the id.  Two candidates, and the pairing of
; ALLOC ($81) with LIVE0 ($05) tells them apart:
;
;   (A) the slot is ALLOCATED with INIT_SCRIPT_ID == 0.
;       Signature: an $81 record whose +2 is 00.  Its +6/+7 is the return
;       address of _vm_find_and_init_slot's caller, which names the
;       vm_rom.c call site outright.
;
;   (B) a LIVE slot loses its id, then keeps running.  The per-frame cleanup
;       below zeroes the id of any slot whose STATE reads 0 at that instant;
;       if the STATE is then restored - restore_slot_4_7_region was the
;       standing suspect until it was removed (slot 4-7 state
;       moved to MAIN) - the instance is back and unkillable.
;       Signature: an $05 record for slot N with NO $81 for slot N since
;       that slot's last $02/$83/$84.  The $02 carries the id it had.
;
; A room-object verb script runs with id 0 legitimately, so $05 on its own
; proves nothing - which is exactly why the boring paths ($83, $84, $02) are
; logged too.  Without them there is no way to say whether a live id-less
; slot was allocated that way or resurrected into it.
;
; ot_observe RECORDS ONLY.  It runs immediately before main_loop.s's `siclr`
; cleanup loop and clears nothing, so the shipping loop stays exactly as it
; is in every build and there is no second copy of it to keep in sync.
;
; That ordering is what makes a pure observer sufficient: STRIP is
; `STATE == 0 && id != 0`, which is precisely the state that exists just
; BEFORE siclr zeroes the id, and LIVE0 is `STATE != 0 && id == 0`, which
; siclr never touches.  An earlier version of this file replaced the cleanup
; loop outright to get at the same information; that left two implementations
; of one loop, and a comment asking future editors to keep them in sync — the
; species of invariant this repo has already watched go stale (the hand-synced
; OBJ_STATE_OWNER equate, months of reading obj_state[N-1]).  A probe that
; silently measures a schedule the game is no longer running is worse than no
; probe at all.
;
; EVERYTHING HERE IS IN LOWCODE ($4000-$7FFF).  Bank 17 calls ot_emit with
; the cart mapped over $8000-$BFFF and $01=$37, so the emitter may not sit
; in MAIN's CODE segment (which the linker can place above $8000) and may
; not READ anything at $E000-$FFFF (KERNAL-shadowed under $37) - the bit
; table below is therefore in LOWCODE and not in RODATA.  Writes to $F400
; are fine from either bank: writes up there always land in RAM.
; ============================================================================

.ifdef ORPHANTRACE

.ifdef VMTRACE
.error "ORPHANTRACE and VMTRACE share the $F400 ring and $DFEF - pick one"
.endif

.include "orphantrace.inc"

.export ot_observe
.export ot_emit

.import vd_slot_base_lo, vd_slot_base_hi

SCRIPT_ID_TABLE = $1688
; Same ZP pair Bank 17 uses.  ot_emit saves and restores it because its
; Bank-17 callers hold a live slot pointer there; ot_frame_scan may use it
; freely (the main loop has nothing live in $F7/$F8).
ZP_PTR_LO       = $F7
ZP_PTR_HI       = $F8

.segment "LOWCODE"

; ----------------------------------------------------------------------------
; ot_emit - append one record.
;
; CONTRACT  A = event type, X = slot, ZP_PTR = that slot's 7-byte record.
;           Preserves X and ZP_PTR; clobbers A, Y and the flags.  A and the
;           flags are dead at all five call sites.
;
; STACK FRAME.  The payload rides on the 6502 stack: the one ZP pointer
; available is needed for the ring, and no other scratch is reserved for it.
;
; Let S0 be the stack pointer at the `jsr ot_emit` site.  After the prologue
; and after `jsr ot_setup` has returned, SP = S0-10 and (addr = $0100+SP+n):
;
;   n=1 ZP_HI  2 ZP_LO  3 STATE  4 BANK  5 PC_HI  6 PC_LO  7 slot  8 type
;   n=9 ot_emit-return lo   n=10 ot_emit-return hi
;   n=11 HOOKED ROUTINE's return lo   n=12 ... hi
;
; n=11/n=12 is the field that earns the probe.  For an $81 record it is the
; return address of _vm_find_and_init_slot's caller.  Two things make it
; sound: the Bank-17 thunk reaches here by `jmp (OT_VECTOR)`, which adds no
; stack level, and the stack depth at the @found hook equals the depth at
; _vm_find_and_init_slot's entry (the one push/pull pair on the path, the
; INIT_BANK stash around _vm_stop_script, is balanced and nothing else on
; the way pushes).  Re-check both before moving a hook.
; ----------------------------------------------------------------------------
ot_emit:
        pha                     ; type
        txa
        pha                     ; slot
        ; Lift the slot-record fields onto the stack while ZP_PTR still
        ; points at the record - it is about to become the ring pointer.
        ldy #0
        lda (ZP_PTR_LO),y
        pha                     ; PC_LO
        iny
        lda (ZP_PTR_LO),y
        pha                     ; PC_HI
        ldy #6
        lda (ZP_PTR_LO),y
        pha                     ; BANK
        ldy #2
        lda (ZP_PTR_LO),y
        pha                     ; STATE
        lda ZP_PTR_LO
        pha
        lda ZP_PTR_HI
        pha
        jsr ot_setup
        bcs @out

        tsx                     ; frame as documented above
        ldy #0
        lda $0108,x             ; +0 type
        sta (ZP_PTR_LO),y
        ldy #3
        lda $0106,x             ; +3 PC_LO
        sta (ZP_PTR_LO),y
        iny
        lda $0105,x             ; +4 PC_HI
        sta (ZP_PTR_LO),y
        iny
        lda $0104,x             ; +5 BANK
        sta (ZP_PTR_LO),y
        iny                     ; Y = 6
        lda $0108,x             ; type again: bit 7 = raised from Bank 17
        bpl @main_tail
        lda $010B,x             ; +6/+7 = hooked routine's caller
        sta (ZP_PTR_LO),y
        iny
        lda $010C,x
        sta (ZP_PTR_LO),y
        jmp @slot_tail
@main_tail:
        lda $0103,x             ; +6 = STATE, +7 = 0
        sta (ZP_PTR_LO),y
        iny
        lda #0
        sta (ZP_PTR_LO),y
@slot_tail:
        ; Slot last: reading its script id needs X, which until now has been
        ; the stack index.
        lda $0107,x
        ldy #1
        sta (ZP_PTR_LO),y       ; +1 slot
        tax
        lda SCRIPT_ID_TABLE,x
        iny
        sta (ZP_PTR_LO),y       ; +2 script id
        inc ORPHANTRACE_INDEX

@out:   pla
        sta ZP_PTR_HI
        pla
        sta ZP_PTR_LO
        pla                     ; STATE
        pla                     ; BANK
        pla                     ; PC_HI
        pla                     ; PC_LO
        pla
        tax                     ; slot - the one register the hooks need back
        pla                     ; type
        rts

; ----------------------------------------------------------------------------
; ot_setup - C=0 and ZP_PTR = ring base + index*8 when armed; C=1 when the
; ring is full or disarmed (and it disarms itself on the first overflow, so
; the ring FILLS AND STOPS - see orphantrace.inc).
;
; index*8 as a 16-bit value: the low byte is (index & $1F) * 8, which three
; ASLs produce directly by discarding the top 3 bits, and the page offset is
; index >> 5.
; ----------------------------------------------------------------------------
ot_setup:
        lda ORPHANTRACE_INDEX
        cmp #$FF
        beq @dis
        cmp #ORPHANTRACE_MAXREC
        bcc @ok
        lda #$FF
        sta ORPHANTRACE_INDEX   ; full -> disarm, keep what we have
@dis:   sec
        rts
@ok:    lda ORPHANTRACE_INDEX
        asl a
        asl a
        asl a
        sta ZP_PTR_LO
        lda ORPHANTRACE_INDEX
        lsr a
        lsr a
        lsr a
        lsr a
        lsr a
        clc
        adc #ORPHANTRACE_RING_HI
        sta ZP_PTR_HI
        clc
        rts

; ----------------------------------------------------------------------------
; ot_observe - called once per frame from main_loop.s, immediately BEFORE the
; `siclr` slot-id cleanup loop.  Records; never writes game state.
; ----------------------------------------------------------------------------
ot_observe:
        ldx #0
@loop:  lda vd_slot_base_lo,x
        sta ZP_PTR_LO
        lda vd_slot_base_hi,x
        sta ZP_PTR_HI
        ldy #2
        lda (ZP_PTR_LO),y       ; STATE
        bne @live

        ; --- slot is INACTIVE ------------------------------------------
        lda SCRIPT_ID_TABLE,x
        beq @unlatch            ; already clean - the common case
        lda #OT_EV_STRIP
        jsr ot_emit
        ; NB: no clear here.  main_loop.s's siclr loop does that on the very next
        ; instruction stream; this routine only ever reads game state.
@unlatch:
        ; Re-arm the LIVE0 latch: next time this slot comes up live with no
        ; id it is a fresh stretch and gets its own record.
        lda ot_bit_masks,x
        eor #$FF
        cpx #8
        bcs @ul_hi
        and ot_live0_lo
        sta ot_live0_lo
        jmp @next
@ul_hi: and ot_live0_hi
        sta ot_live0_hi
        jmp @next

        ; --- slot is LIVE ----------------------------------------------
@live:  lda SCRIPT_ID_TABLE,x
        bne @next               ; has an id - nothing to say
        cpx #8
        bcs @lv_hi
        lda ot_bit_masks,x
        and ot_live0_lo
        bne @next               ; this stretch already reported
        lda ot_bit_masks,x
        ora ot_live0_lo
        sta ot_live0_lo
        jmp @lv_emit
@lv_hi: lda ot_bit_masks,x
        and ot_live0_hi
        bne @next
        lda ot_bit_masks,x
        ora ot_live0_hi
        sta ot_live0_hi
@lv_emit:
        lda #OT_EV_LIVE0
        jsr ot_emit

@next:  inx
        cpx #16
        beq @done
        jmp @loop               ; out of branch range from the top
@done:  rts

; Bit per slot, repeating at 8 so slots 8-15 index the same eight masks as
; slots 0-7 (the latch is two bytes: lo for slots 0-7, hi for 8-15).
; In LOWCODE, not RODATA - see the segment note in the file header.
ot_bit_masks:
        .byte $01,$02,$04,$08,$10,$20,$40,$80
        .byte $01,$02,$04,$08,$10,$20,$40,$80

; The latch is touched only by ot_observe, which runs from the main loop with
; $01=$35, so BSS at $F800 is readable there.  ot_emit never touches it.
.segment "BSS"
ot_live0_lo:  .res 1
ot_live0_hi:  .res 1

.endif
