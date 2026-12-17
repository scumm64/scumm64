; objbits_rom.s — Bank 18 half of the whole-game object-state bitset
; ============================================================
; docs/object_state_bits.md.  SCUMM keeps every object's state for the whole
; game; SCUMM64 keeps ids >= MAX_OBJECTS (and pool ids) in EXT2, which the room
; change clears.  One "drawn" bit per such object, at OBJBITS_ADDR (HIRAM),
; carries the state between visits:
;
;   OBJBITS_FUNC_EXIT  room change, before EXT2 is cleared: each EXT2 entry
;                      sets or clears its bit; then EXT2 is emptied.
;   OBJBITS_FUNC_SEED  new room (PARAM_A = room id), before the entry script:
;                      each object listed for the room in _objbits_tab whose
;                      bit is set goes back into EXT2 as state 1 + dirty, so
;                      the entry drain draws it and the scripts see it.
;
; In Bank 18 (conv path), whose ROML tail the objimg packer does not use, so
; the code and table cost no object images (Bank 4's tail would).
; The bits are MAIN-only RAM under the KERNAL, unreadable while the cart
; is mapped, so every access goes
; through objbits_io (game/objbits.s, LOWCODE), reached by a JMP whose
; operand build_crt.py patches in (_objbits_io_jmp).  _objbits_tab is the
; per-room object list build_crt.py appends at this module's end: rows
; {room u8, nruns u8, nruns x (start id u16, count u8)}, alias redirect rows
; {alias u8, $FF, parent u8} first (the OG index's convention), 0
; terminator — the persistable objects with an object image on this cart.
;
; Runs with SEI (the conv path, ids >= $50, keeps the trampoline's I=1).
; Scratch: the ROM-call parameter bytes, owned by the callee for the call,
; and cc65's ptr1 (a ROM call clobbers it, like every other one).
; ============================================================

.include "game_limits.inc"

.export _objbits_exit_impl, _objbits_seed_impl
.export _objbits_io_jmp, _objbits_tab
.export objbits_clear_entry

.importzp ptr1

EXT2_ID_LO = $0058              ; EXT2 layout, hand-synced with
EXT2_ID_HI = $CB57              ;   gfx/conv_set_state.s / romcall.h
EXT2_VAL   = $0BC7
EXT2_CNT   = $0BEF
EXT2_SLOTS = 40
OBJ_DIRTY_FLAG = $CB44          ; objimg draw-queue arm

PARAM_X_LO = $CF00              ; ROM-call parameter bytes (romcall_asm.s
PARAM_X_HI = $CF01              ;   names), the callee's for the call
PARAM_Y_LO = $CF02
PARAM_Y_HI = $CF03
PARAM_A    = $CF04
PARAM_B    = $CF05
ob_tl  = PARAM_X_LO             ; bit index lo
ob_th  = PARAM_X_HI             ; bit index hi
ob_u   = PARAM_Y_LO             ; pool offset
ob_m   = PARAM_Y_HI             ; bit mask
ob_rm  = PARAM_A                ; room id (in), scan key
ob_i   = PARAM_B                ; loop index / runs left
PARAM_C    = $CF06
ob_n   = PARAM_C                ; objects left in the current run
RESULT     = $CF08              ; no result from these calls: scratch
RESULT2    = $CF09
ob_sl  = RESULT                 ; current id in the run, lo
ob_sh  = RESULT2                ; current id in the run, hi

.segment "CODE"

.if OBJBITS_BYTES

POOL_FIRST = CLASS_POOL_BASE + OBJBITS_POOL_LO

; ---- objbits_locate: A = id lo, X = id hi ----
; out: C=1 -> X = byte offset into the bits, A = bit mask; C=0 -> no bit.
; Preserves Y.
objbits_locate:
        sta ob_tl
        stx ob_th
        sec                     ; pool id?  t = id - POOL_FIRST
        sbc #<POOL_FIRST
        sta ob_u
        txa
        sbc #>POOL_FIRST
        bcc @ident
        bne @no                 ; past the pool block (OBJBITS_POOL < 256)
        lda ob_u
        cmp #OBJBITS_POOL
        bcs @no
        adc #<OBJBITS_IDENT     ; C=0: bit = OBJBITS_IDENT + t
        sta ob_tl
        lda #>OBJBITS_IDENT
        adc #0
        sta ob_th
        bcc @have               ; always
@ident: lda ob_tl               ; identity id?  t = id - MAX_OBJECTS
        sec
        sbc #<MAX_OBJECTS
        sta ob_tl
        lda ob_th
        sbc #>MAX_OBJECTS
        sta ob_th
        bcc @no
        cmp #>OBJBITS_IDENT
        bcc @have
        bne @no
        lda ob_tl
        cmp #<OBJBITS_IDENT
        bcs @no
@have:  lda ob_tl
        and #7
        tax
        lda objbits_mask,x
        pha
        lda ob_th               ; X = bit >> 3
        lsr
        ror ob_tl
        lsr
        ror ob_tl
        lsr
        ror ob_tl
        ldx ob_tl
        pla
        sec
        rts
@no:    clc
        rts

; ---- OBJBITS_FUNC_EXIT ----
_objbits_exit_impl:
        ldy #0
@loop:  cpy EXT2_CNT
        bcs @done
        sty ob_i
        lda EXT2_ID_LO,y
        ldx EXT2_ID_HI,y
        jsr objbits_locate
        bcc @next
        sta ob_m
        lda EXT2_VAL,y
        and #$4F                ; state nibble + POSITIONED (bit 6)
        beq @clear              ; hidden
        cmp #$40
        bcs @clear              ; positioned: never persisted (see below)
        ; A drawObject-POSITIONED entry (metaroom pieces: the forest, room
        ; 39) is placed per visit by the entry/local scripts, which park and
        ; re-stamp every piece.  Seeding it back would (a) draw it at its
        ; baked bbox, not where it was stamped, and (b) register it in EXT2
        ; in ascending-id order ahead of the script's park block, which is
        ; what sets the drain's paint order (build_room.py park-reorder):
        ; on a second forest visit the raised bridge (502) sat under tile
        ; 650 and the ravine looked crossable.
        lda ob_m                ; set: OR mask, AND $FF
        ldy #$FF
        bne @io                 ; always
@clear: lda ob_m                ; clear: OR 0, AND ~mask
        eor #$FF
        tay
        lda #0
@io:    jsr _objbits_io_jmp
@next:  ldy ob_i
        iny
        bne @loop               ; count <= 40
@done:  lda #0
        sta EXT2_CNT
        rts

; ---- OBJBITS_FUNC_SEED ----
_objbits_seed_impl:
        lda #<_objbits_tab
        sta ptr1
        lda #>_objbits_tab
        sta ptr1+1
@scan:  ldy #0
        lda (ptr1),y            ; room
        bne :+                  ; 0 = terminator: room has no list
        jmp @out
:
        cmp ob_rm
        php
        iny
        lda (ptr1),y            ; n, or $FF = alias redirect row
        cmp #$FF
        bne @real
        plp
        bne @skip3
        iny
        lda (ptr1),y            ; parent: retarget (alias rows come first)
        sta ob_rm
@skip3: lda #3
        bne @adv                ; always
@real:  plp
        beq @found
        sta ob_n                ; skip 2 + 3n (n <= 84 checked at build)
        asl
        adc ob_n                ; C=0 after asl (n < 128)
        adc #2
@adv:   clc
        adc ptr1
        sta ptr1
        bcc @scan
        inc ptr1+1
        bne @scan               ; always
@found: sta ob_i                ; runs in this row
        lda #2                  ; ptr1 -> first run
@step:  clc                     ; ptr1 += A
        adc ptr1
        sta ptr1
        bcc :+
        inc ptr1+1
:       lda ob_i
        bne :+
        jmp @out
:
        dec ob_i
        ldy #0                  ; run: start lo/hi -> ob_sl/ob_sh, count
        lda (ptr1),y
        sta ob_sl
        iny
        lda (ptr1),y
        sta ob_sh
        iny
        lda (ptr1),y
        sta ob_n
@obj:   lda ob_sl
        ldx ob_sh
        jsr objbits_locate
        bcc @nx
        sta ob_m
        lda #0                  ; read: OR 0, AND $FF
        ldy #$FF
        jsr _objbits_io_jmp
        and ob_m
        beq @nx
        ldx EXT2_CNT
        cpx #EXT2_SLOTS
        bcs @nx                 ; table full: the seed is dropped
        lda ob_sl
        sta EXT2_ID_LO,x
        lda ob_sh
        sta EXT2_ID_HI,x
        lda #$81                ; state 1, dirty: the entry drain draws it
        sta EXT2_VAL,x
        inx
        stx EXT2_CNT
        stx OBJ_DIRTY_FLAG      ; X != 0 arms the drain
@nx:    inc ob_sl               ; next id in the run
        bne :+
        inc ob_sh
:       dec ob_n
        beq :+
        jmp @obj
:
        lda #3                  ; next run
        jmp @step
@out:   rts

; ---- objbits_clear_entry: Y = EXT2 index; preserves Y ----
; gfx/conv_set_state.s, when a dead (state 0) EXT2 slot is taken over: the
; room-exit sync will not see that entry, so clear its bit now.
objbits_clear_entry:
        tya
        pha
        lda EXT2_ID_LO,y
        ldx EXT2_ID_HI,y
        jsr objbits_locate
        bcc @out
        eor #$FF                ; clear: OR 0, AND ~mask
        tay
        lda #0
        jsr _objbits_io_jmp
@out:   pla
        tay
        rts

objbits_mask: .byte $01, $02, $04, $08, $10, $20, $40, $80

.else
_objbits_exit_impl:
_objbits_seed_impl:
objbits_clear_entry:
        rts
.endif

; build_crt.py patches the operand with game/objbits.s objbits_io.
_objbits_io_jmp:
        jmp $FFFF

; ---- the per-room object lists: appended by build_crt.py right here ----
.segment "OBJTAB"
_objbits_tab:
