; coord_xform.s — game<->sprite coordinate transforms.
;
; Hand-written 6502, converted from cc65 C to reclaim MAIN space.  All four are
; pure-math leaves (no calls) — the ideal ASM target (cf. facing_delta.s).
; Byte-faithful to the former C bodies in game/game.c:
;
;   int game_to_sprite_x(int gx) { return ((gx - (int)scroll_x) << 1) + 24; }
;   int game_to_sprite_y(int gy) { return gy + RASTER_BITMAP_START; }       // +50
;   int sprite_to_game_x(int sx) { return ((sx - 24) >> 1) + (int)scroll_x; }
;   int sprite_to_game_y(int sy) { return sy - RASTER_BITMAP_START; }       // -50
;
; cc65 ABI: single int arg in A(lo)/X(hi); int return in A(lo)/X(hi).  Leaves,
; so free to clobber A/X and cc65 scratch (tmp1).  scroll_x is *(u16*)$CFEA.
; The >>1 in sprite_to_game_x is a SIGNED shift → arithmetic shift right
; (cmp #$80 / ror), matching cc65's signed `int >> 1`.

.export _game_to_sprite_x
.export _game_to_sprite_y
.export _sprite_to_game_x
.export _sprite_to_game_y
.importzp tmp1

SCROLL_X          = $CFEA          ; u16 (lo/hi)
RASTER_BITMAP_START = 50

.segment "CODE"

; int game_to_sprite_x(int gx) → ((gx - scroll_x) << 1) + 24
_game_to_sprite_x:
        sec
        sbc SCROLL_X            ; A = gx_lo - scroll_lo
        sta tmp1
        txa
        sbc SCROLL_X+1         ; A = gx_hi - scroll_hi  (diff hi)
        asl tmp1               ; diff << 1 (16-bit): lo first, C = old bit7
        rol                    ; A = diff_hi<<1 | carry
        tax                    ; X = result hi
        lda tmp1
        clc
        adc #24                ; + 24 (lo)
        sta tmp1
        txa
        adc #0                 ; hi + carry
        tax
        lda tmp1               ; A = lo
        rts

; int game_to_sprite_y(int gy) → gy + 50
_game_to_sprite_y:
        clc
        adc #RASTER_BITMAP_START
        bcc :+
        inx                    ; carry into hi
:       rts

; int sprite_to_game_x(int sx) → ((sx - 24) >> 1) + scroll_x
_sprite_to_game_x:
        sec
        sbc #24                ; A = sx_lo - 24
        sta tmp1
        txa
        sbc #0                 ; A = sx_hi - borrow  (diff hi)
        cmp #$80               ; C = sign bit of diff (arithmetic >> 1)
        ror                    ; diff_hi >> 1, bit7 = sign, C = old bit0
        tax
        ror tmp1               ; diff_lo >> 1, bit7 = old hi bit0
        lda tmp1
        clc
        adc SCROLL_X           ; + scroll_x (lo)
        sta tmp1
        txa
        adc SCROLL_X+1
        tax
        lda tmp1               ; A = lo
        rts

; int sprite_to_game_y(int sy) → sy - 50
_sprite_to_game_y:
        sec
        sbc #RASTER_BITMAP_START
        sta tmp1
        txa
        sbc #0                 ; hi - borrow
        tax
        lda tmp1               ; A = lo
        rts
