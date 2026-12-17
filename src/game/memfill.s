; Fixed-address fills and copies.
;
; These replaced the last runtime memset() calls and the fixed-size
; memcpy() calls in MAIN, so cc65's memset (93 B) is no longer linked.
; Each was a 13-16 B C call site; here it is a 3 B jsr into a 10-18 B
; routine.  Plain .s rather than inline asm: cc65's optimizer may drop a
; register load inside __asm__.  Boot-only clears are in the VM's boot seed
; table (vm/vm_fetch.s boot_seed).

        .include "game_limits.inc"
        .import  _anim_state
        .export  _anim_state_clear, _temp_to_sprite
.if GAME_VERB_LABEL_COUNT
        .export  _verb_dirty_clear
.endif

ANIM_STATE_SLOTS = 7 * 8 + 16   ; game.c ANIM_SLOTS * 8 (st0/st1 + 6 kind-2 bytes)
                                ;   + anim_planted[16]
.if GAME_TALL
.include "tall.inc"
.endif
TEMP_UPPER       = $0340        ; 63 B each (ego_sprite.s, npc_masks.s)
TEMP_LOWER       = $0380
SPRITE_BASE      = $0800
VERB_DIRTY       = $FFBF        ; romcall.h, 4 bytes, under the KERNAL
                                ; (MAIN runs at $01=$35: plain RAM)

.segment "CODE"

; anim_state[1 .. MAX_ANIMS*2] = 0   (anim_state[0] is the room tag)
_anim_state_clear:
        ldx #ANIM_STATE_SLOTS
        lda #0
@l:     sta _anim_state,x
        dex
        bne @l
        rts

.if GAME_TALL
; The eight sprite pointers of a tall_sprites build (tall.inc).
.export _tall_spr_ptrs
_tall_spr_ptrs:
        ldx #7
@l:     lda spr_blocks,x
        sta $07F8,x
        dex
        bpl @l
        rts
spr_blocks:     .byte SPRITE_BASE/64, SPRITE_BASE/64+1, SPRITE_BASE/64+2, THIRD_CELL/64
                .byte SPRITE_BASE/64+3, SPRITE_BASE/64+4, SPRITE_BASE/64+5, SPRITE_BASE/64+6
.endif

; TEMP_UPPER -> SPRITE_BASE+64, TEMP_LOWER -> SPRITE_BASE+128 (63 B each)
_temp_to_sprite:
.if GAME_TALL
        ldx #64                 ; byte 63: the shape (tall.inc)
.else
        ldx #63
.endif
@l:     lda TEMP_UPPER-1,x
        sta SPRITE_BASE+64-1,x
        lda TEMP_LOWER-1,x
        sta SPRITE_BASE+128-1,x
.if GAME_TALL
        lda TEMP_THIRD-1,x
        sta THIRD_CELL-1,x
.endif
        dex
        bne @l
        rts

.if GAME_VERB_LABEL_COUNT
; VERB_DIRTY[0..3] = 0
_verb_dirty_clear:
        ldx #4
        lda #0
@l:     sta VERB_DIRTY-1,x
        dex
        bne @l
        rts
.endif
