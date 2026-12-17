; scroll_cursor.s — cursor + loading-cursor sprite bitmaps and their copier,
; in the scroll ROM bank (Bank 8) to save MAIN space.  The two 64-byte sprites
; are copied to SPRITE_BASE ($0800) by a scroll-dispatch call
; (SCROLL_FUNC_COPY_CURSOR).
;
; Pure RAM writer: runs from the scroll bank (cart on), reads its own RODATA
; ($8000-$9FFF, mapped), writes $0800 (low RAM, visible in every cart mode).
; No cart-kill, no shadow — bank-safe.  Cold path (cursor swaps + boot only).
;
; PARAM_A ($CF04): 0 = crosshair cursor, nonzero = snail (loading) cursor.

.export _scroll_copy_cursor_impl

.segment "CODE"

_scroll_copy_cursor_impl:
        lda     $CF04           ; which cursor
        bne     @snail
        ldx     #63
@cur:   lda     cursor_data,x
        sta     $0800,x         ; SPRITE_BASE
        dex
        bpl     @cur
        rts
@snail:
        ldx     #63
@sn:    lda     snail_data,x
        sta     $0800,x
        dex
        bpl     @sn
        rts

.segment "RODATA"

; Cursor sprite (64 B): generated per game by tools/build/gen_game_limits.py —
; SCUMM64's crosshair by default, or a charset glyph (game.json "cursor", plan
; M5.6: Loom's arrow is glyph 1 of CH_000, as SetCursorImg(1,1) asks).
        .include "game_limits.inc"
cursor_data:
        GAME_CURSOR_SPRITE

; Snail loading cursor (64 B).
snail_data:
        .byte $00,$00,$00,$00,$00,$00,$00,$00
        .byte $00,$CC,$00,$00,$88,$00,$00,$88
        .byte $00,$00,$48,$03,$E0,$68,$0F,$F8
        .byte $38,$1E,$3C,$3C,$1D,$DE,$3E,$3D
        .byte $EF,$03,$5E,$6F,$03,$D3,$DF,$01
        .byte $C8,$3F,$01,$EF,$FE,$00,$DF,$FD
        .byte $00,$3F,$FB,$00,$00,$00,$00,$00
        .byte $00,$00,$00,$00,$00,$00,$00,$00
