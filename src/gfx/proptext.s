; proptext.s — proportional UI text (Bank 4).
;
; Draws a string in the game's UI font (game.json "ui_font" ->
; gfx/ui_font.inc, tools/graphics/gen_ui_font.py): glyphs 0-5 fat pixels wide, placed
; at fat-pixel x, so two glyphs can share a character cell.  Reached through
; rom_bmptext_string (romcall_asm.s), which picks it over Bank 18's fixed
; 4-pixel cells when the game has a UI font, so every bmptext_string caller
; (verbs, inventory, sentence line, dialogue options, pause menu, PRINT_AT
; labels) switches at once.  Talk text (bmptext_segment) keeps the old font.
;
; THE CELL CONTRACT.  The fixed renderer always wrote exactly strlen cells,
; and callers lean on that (tails cleared from col + len, hover recolour
; bounds, hit boxes).  This one writes max(strlen, cells the pen reached)
; cells — each one whole: background pattern $AA, screen RAM 0, colour RAM
; = colour, then the glyphs ORed in — and returns that count in RESULT.  The
; font averages 3.45 px a character over MI1's text, so the count only beats
; strlen on short m/w-heavy words ("mushroom": 9 cells for 8); callers that
; clear or recolour behind a string use the returned count.
;
; Inputs (rom_bmptext_string): string in BMPTEXT_STR_BUF ($037C, NUL-
; terminated), PARAM_E = its length, BMP_LO/HI + SCR_LO/HI = cell offsets of
; (cx, cy), PARAM_A = cx, $CF06 = colour.  Clips at column 40.
;
; Runs with the music IRQ enabled (rom_dispatch.s window, IDs < 15): the IRQ
; owns ZP $1C-$1F; this touches only $A5-$A8 (bmptext's pair, idle here —
; NOT $FB/$FC, which the Format-B player owns).

.include "game_limits.inc"
.include "ui_font_cfg.inc"      ; UI_FONT_EXT (tools/graphics/gen_ui_font.py compile)

.if GAME_UI_FONT

.export _proptext_impl, _proptalk_impl

; Shared parameter bytes: the names are rom/romcall_asm.s's (the build's
; same-address alias gate wants one name per byte).
BMPTEXT_STR_BUF = $037C         ; the string, NUL-terminated
PARAM_A     = $CF04             ; cx
PARAM_C     = $CF06             ; colour (bit 7 no background, bit 5 centred)
PT_CENTRE   = $20               ; colour bit 5: prop_centre (game/pers/mi1/ui_sentence.s)
PARAM_E     = $CF0A             ; string length
RESULT      = $CF08             ; out: cells written
BMP_LO      = $CF02             ; bitmap offset of (cx, cy)
BMP_HI      = $CF03
SCR_LO      = $CF0B             ; screen offset of (cx, cy)
SCR_HI      = $CF0E

ZP_SCR      = $A5               ; screen RAM of the pen cell (colour RAM: same
ZP_BMP      = $A7               ;  offset, page + COL_DELTA); its bitmap cell

COL_DELTA   = $D8 - $04         ; screen page -> colour-RAM page

tmp1 = $12                      ; cc65 caller-saved scratch (MAIN's zeropage)
tmp2 = $13
tmp3 = $14
tmp4 = $15
ptr3 = $0E
ptr4 = $10

; Talk lines (_proptalk_impl): rom/romcall.h / gfx/seg_place.s names.
BT_CX       = $09C8             ; line start, then end (exclusive)
MSG_ANCHOR  = $09DA             ; col << 1 | left
MSG_WAIT_COLOR = $09D4          ; the message's colour

; Working state in RAM (this code runs from ROM): bmptext's working block
; $09C0-$09C7 (BT_COUNT .. BT_LEN), idle during this call — Bank 18's string
; renderer, its other user, is not running.  $09CD+ is live message state:
; stay below $09CB.
BT_COUNT_ADDR = $09C0           ; gfx/bmptext_font.s's name for the block base
pt_si       = BT_COUNT_ADDR + 0 ; string index; then the pad target
pt_xsub     = BT_COUNT_ADDR + 1 ; pen x inside its cell, fat px (0-3)
pt_cell     = BT_COUNT_ADDR + 2 ; pen cell, relative to cx
pt_inited   = BT_COUNT_ADDR + 3 ; cells written so far
pt_limit    = BT_COUNT_ADDR + 4 ; cells available: 40 - cx
pt_glyph    = BT_COUNT_ADDR + 5 ; glyph index
pt_v        = BT_COUNT_ADDR + 6 ; one glyph row, shifted
pt_both     = BT_COUNT_ADDR + 7 ; 1 = the glyph reaches the next cell

.segment "CODE"

_proptext_impl:
        lda     PARAM_C
        and     #PT_CENTRE
        beq     :+
        jmp     prop_centre
:       lda     #0              ; pen starts at the cell's left edge
        sta     pt_v
proptext_off:                   ; pt_v = starting pen offset (fat px, 0-3)
        jsr     pt_setup
        jmp     pt_draw

; ---- pt_setup: pointers from BMP/SCR, limit from PARAM_A, counters ----
; ---- zeroed, the pen at cell 0 with pt_xsub = pt_v                  ----
pt_setup:
        lda     BMP_LO
        sta     ZP_BMP
        lda     BMP_HI
        clc
        adc     #$20            ; bitmap base $2000
        sta     ZP_BMP+1
        lda     SCR_LO
        sta     ZP_SCR
        lda     SCR_HI
        clc
        adc     #$04            ; screen base $0400
        sta     ZP_SCR+1
        lda     #40
        sec
        sbc     PARAM_A
        sta     pt_limit
        lda     pt_v
        sta     pt_xsub
        lda     #0
        sta     pt_si
        sta     pt_cell
        sta     pt_inited
        rts

pt_draw:
@next:  ldx     pt_si
        lda     BMPTEXT_STR_BUF,x
        beq     @pad
        inc     pt_si
        jsr     glyph_index     ; A -> glyph index
        sta     pt_glyph
        lda     pt_cell
        cmp     pt_limit
        bcs     @pad            ; the pen is past column 39
        jsr     ensure_cur
        jsr     draw_glyph
        ldx     pt_glyph        ; advance the pen
        lda     ui_font_adv,x
        clc
        adc     pt_xsub
@carry: cmp     #4
        bcc     @inx
        sbc     #4              ; C = 1 here
        pha
        jsr     next_cell
        pla
        jmp     @carry
@inx:   sta     pt_xsub
        jmp     @next

        ; Pad to strlen cells (the cell contract) — never past column 39.
@pad:   lda     PARAM_E
        cmp     pt_limit
        bcc     :+
        lda     pt_limit
:       sta     pt_si           ; target cell count
@padlp: lda     pt_inited
        cmp     pt_si
        bcs     @done
        cmp     pt_cell
        bne     :+              ; pen cell already written: step on
        jsr     ensure_cur
        jmp     @padlp
:       jsr     next_cell
        jmp     @padlp
@done:  lda     pt_inited
        sta     RESULT
        rts

; ---- glyph_index: string byte A -> glyph index A (gen_ui_font.py layout) --
;   $11-$1A arrow pieces -> 95..104;  32-64 -> c-32 ('@' = SCUMM's blank
;   name padding, a zero-width glyph);  65-90 = cc65 PETSCII lowercase ->
;   'a'..'z';  91-126 ASCII -> c-32;  193-218 = PETSCII capitals -> 'A'..'Z';
;   $80..$80+UI_FONT_EXT-1 (a font with accented letters, CP437 codes) ->
;   105..;  anything else -> space.
glyph_index:
        cmp     #$11
        bcc     @sp
        cmp     #$1B
        bcs     :+
        adc     #95-$11         ; C = 0
        rts
:       cmp     #32
        bcc     @sp
        cmp     #65
        bcc     @sub32
        cmp     #91
        bcc     @ret            ; PETSCII lowercase: index = c ('a' = 65)
        cmp     #127
        bcc     @sub32
.if UI_FONT_EXT
        cmp     #$80 + UI_FONT_EXT
        bcs     @hi
        cmp     #$80
        bcc     @sp
        sbc     #$80 - 105      ; C = 1: A - $80 + 105
        rts
@hi:
.endif
        cmp     #193
        bcc     @sp
        cmp     #219
        bcs     @sp
        sbc     #160-1          ; C = 0: A - 160 ('A' = 33)
        rts
@sub32: sec
        sbc     #32
@ret:   rts
@sp:    lda     #0
        rts

; ---- next_cell: the pen moves one cell right; the cell it leaves is ----
; ---- written first, so a wide advance never skips one              ----
next_cell:
        jsr     ensure_cur
        inc     pt_cell
        lda     ZP_BMP
        clc
        adc     #8
        sta     ZP_BMP
        bcc     :+
        inc     ZP_BMP+1
:       inc     ZP_SCR
        bne     :+
        inc     ZP_SCR+1
:       rts

; ---- ensure_cur / ensure_next: write the pen cell / the next one, once ----
ensure_cur:
        lda     pt_inited
        cmp     pt_cell
        bne     :+              ; already written (cells go left to right)
        ldy     #0
        jmp     init_cell
:       rts

; C = 1: the next cell is past column 39 (the caller clips that half).
ensure_next:
        lda     pt_cell
        clc
        adc     #1
        cmp     pt_limit
        bcs     @r
        cmp     pt_inited
        bne     @ok             ; already written
        ldy     #8
        jsr     init_cell
@ok:    clc
@r:     rts

;; init_cell: Y = 0 (pen cell) or 8 (the next).  Counts the cell.
; Solid (colour bit 7 clear): background bits, screen byte 0, the colour.
; No background (bit 7 set, patches.json "label_no_bg"): the picture stays.
; Glyphs are always drawn as %11 (colour RAM), so colour RAM must become the
; text colour without recolouring the picture's own %11 pixels:
;   colour RAM already the text colour, or no %11 pixel: just set it;
;   else move the %11 pixels to a pair value the cell does not use (%01 =
;   screen high nibble, %10 = low nibble) and give that nibble the old
;   colour; all four values in use: a solid cell after all.
; Scratch: cc65's caller-saved tmp1-4 / ptr3-4 (the IRQ owns $1C-$1F only).
init_cell:
        bit     PARAM_C
        bmi     @clear
@solid: ldx     #8
        lda     #$AA
:       sta     (ZP_BMP),y
        iny
        dex
        bne     :-
        jsr     scr_index       ; Y = screen offset of the cell
        lda     #0
        sta     (ZP_SCR),y
@setc:  lda     PARAM_C
        jsr     set_col
@cnt:   inc     pt_inited
        rts

@clear: sty     tmp4            ; the cell's bitmap offset (0 / 8)
        jsr     get_col         ; ptr4 = colour RAM's colour
        lda     PARAM_C
        eor     ptr4
        and     #$0F
        beq     @cnt            ; already the text colour
        ldy     tmp4            ; which pair values does the picture use?
        lda     #0              ; (each at the low bit of its pair)
        sta     tmp1            ; %11
        sta     tmp2            ; %01
        sta     tmp3            ; %10
        ldx     #8
@scan:  lda     (ZP_BMP),y
        sta     ptr4+1          ; b
        lsr     a
        sta     ptr3            ; b >> 1: each pair's high bit
        and     ptr4+1
        ora     tmp1
        sta     tmp1
        lda     ptr3
        eor     #$FF
        and     ptr4+1
        ora     tmp2
        sta     tmp2
        lda     ptr4+1
        eor     #$FF
        and     ptr3
        ora     tmp3
        sta     tmp3
        iny
        dex
        bne     @scan
        lda     tmp1
        and     #$55
        beq     @tset           ; no %11 pixel
        ldx     #1              ; X = 1: move to %01 (high nibble)
        lda     tmp2
        and     #$55
        beq     @remap
        dex                     ; X = 0: move to %10 (low nibble)
        lda     tmp3
        and     #$55
        beq     @remap
        ldy     tmp4            ; all four used
        jmp     @solid
@remap: stx     ptr3
        ldy     tmp4
        ldx     #8
@rl:    lda     (ZP_BMP),y
        sta     ptr4+1
        lsr     a
        and     ptr4+1
        and     #$55            ; the %11 pairs' low bits
        sta     tmp1
        lda     ptr3
        beq     :+
        asl     tmp1            ; %01: clear the high bit instead
:       lda     tmp1
        eor     #$FF
        and     ptr4+1
        sta     (ZP_BMP),y
        iny
        dex
        bne     @rl
        jsr     scr_index
        lda     ptr4            ; the old colour into the freed nibble
        ldx     ptr3
        beq     @lo
        asl     a
        asl     a
        asl     a
        asl     a
        sta     tmp1
        lda     (ZP_SCR),y
        and     #$0F
        bpl     @nib            ; always
@lo:    sta     tmp1
        lda     (ZP_SCR),y
        and     #$F0
@nib:   ora     tmp1
        sta     (ZP_SCR),y
        jmp     @setc
@tset:  ldy     tmp4
        jsr     cell_index
        jmp     @setc

; scr_index: Y = 8 / 16 (after a pass over the cell) -> screen offset 0 / 1.
scr_index:
        tya
        lsr     a
        lsr     a
        lsr     a
        tay
        dey
        rts
; cell_index: Y = 0 / 8 -> screen offset 0 / 1.
cell_index:
        tya
        lsr     a
        lsr     a
        lsr     a
        tay
        rts

; get_col: Y = 0 / 8 -> ptr4 = that cell's colour-RAM colour (low nibble).
get_col:
        jsr     cell_index
        jsr     col_page
        lda     (ZP_SCR),y
        and     #$0F
        sta     ptr4
        jmp     scr_page

; set_col: A = colour (low nibble used), Y = screen offset.
set_col:
        and     #$0F
        sta     tmp1
        jsr     col_page
        lda     tmp1
        sta     (ZP_SCR),y
scr_page:
        lda     ZP_SCR+1
        sec
        sbc     #COL_DELTA
        sta     ZP_SCR+1
        rts
col_page:
        lda     ZP_SCR+1
        clc
        adc     #COL_DELTA
        sta     ZP_SCR+1
        rts

; ---- draw_glyph: OR glyph pt_glyph into the pen cell (+ the next one) ----
; Glyph rows are 1 bit per fat pixel, MSB = leftmost; shifted right by the
; pen offset (<= 3, ink <= 5 px: fits a byte), the high nibble lands in the
; pen cell, the low nibble in the next; nib_expand turns 4 fat pixels into
; one multicolour byte of %11 (colour RAM) pixels.
draw_glyph:
        ldx     pt_glyph
        lda     #0              ; does any row reach the next cell?
        .repeat 8, R
        ora     ui_font_bits + R * UI_FONT_GLYPHS, x
        .endrepeat
        ldy     pt_xsub
        beq     :++
:       lsr     a
        dey
        bne     :-
:       and     #$0F
        beq     :+              ; pt_both = 0
        jsr     ensure_next     ; C = 1: column 40 clips it
        lda     #0
        rol     a
        eor     #1
:       sta     pt_both
        .repeat 8, R            ; the fetch is unrolled (planar rows,
        ldx     pt_glyph        ;  one index), the work is not
        lda     ui_font_bits + R * UI_FONT_GLYPHS, x
        ldx     #R
        jsr     put_row
        .endrepeat
        rts

; put_row: A = glyph row bits, X = row (0-7).  OR them, shifted by the pen
; offset, into that row of the pen cell and (pt_both) of the next cell.
put_row:
        cmp     #0              ; (flags are the caller's ldx #R)
        beq     @r              ; an empty row writes nothing
        ldy     pt_xsub
        beq     @ns
@sh:    lsr     a
        dey
        bne     @sh
@ns:    sta     pt_v
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        tay
        lda     nib_expand,y    ; high nibble -> the pen cell
        pha
        txa
        tay
        pla
        ora     (ZP_BMP),y
        sta     (ZP_BMP),y
        lda     pt_both
        beq     @r
        lda     pt_v
        and     #$0F
        tay
        lda     nib_expand,y    ; low nibble -> the next cell
        pha
        txa
        ora     #8
        tay
        pla
        ora     (ZP_BMP),y
        sta     (ZP_BMP),y
@r:     rts

;; ---------------------------------------------------------------------------
; _proptalk_impl — one talk-text line (BMPTEXT_FUNC_SEGMENT's job for a game
; with a UI font).  rom_bmptext_segment has the line in BMPTEXT_STR_BUF (var
; escapes already substituted) and the offsets of (0, MSG_LINE_CY) in
; BMP/SCR.  Measures the line in fat pixels, places it from MSG_ANCHOR as
; gfx/seg_place.s does but in cells of the DRAWN width, centres the ink in
; those cells with a starting pen offset, draws it in MSG_WAIT_COLOR, and
; leaves BT_CX (end, exclusive) and BT_LEN (cells) for the wrapper's
; object-image guard box — the same outputs the fixed renderer leaves.
; ---------------------------------------------------------------------------
_proptalk_impl:
        jsr     pt_measure
        lda     pt_xsub         ; cells = (width + 3) >> 2, at most 40
        clc
        adc     #3
        sta     pt_glyph
        lda     pt_cell
        adc     #0
        lsr     a
        ror     pt_glyph
        lsr     a
        ror     pt_glyph
        tay                     ; Z from A, not from the ror
        bne     @full           ; >= 256 cells?  (never; clamp anyway)
        lda     pt_glyph
        cmp     #41
        bcc     :+
@full:  lda     #40
:       sta     PARAM_E         ; the pad length = the drawn cells
        asl     a               ; pen offset = (4 * cells - width) / 2
        asl     a
        sec
        sbc     pt_xsub
        lsr     a
        and     #3
        sta     pt_v
        ; --- start column: seg_place's rule on the drawn width ---
        lda     #40
        sec
        sbc     PARAM_E
        sta     pt_limit        ; rightmost start that still fits
        lda     MSG_ANCHOR
        lsr     a               ; C = left-aligned, A = anchor column
        bcs     @have
        asl     a               ; centred: (2 * col - cells) >> 1
        sec
        sbc     PARAM_E
        bcs     :+
        lda     #0
:       lsr     a
@have:  cmp     pt_limit
        bcc     :+
        lda     pt_limit
:       sta     BT_CX
        sta     PARAM_A
        clc                     ; screen offset += cx
        adc     SCR_LO
        sta     SCR_LO
        bcc     :+
        inc     SCR_HI
:       lda     #0              ; bitmap offset += cx * 8
        sta     pt_cell
        lda     BT_CX
        asl     a
        asl     a
        asl     a
        rol     pt_cell
        clc
        adc     BMP_LO
        sta     BMP_LO
        lda     pt_cell
        adc     BMP_HI
        sta     BMP_HI
        lda     MSG_WAIT_COLOR
        sta     PARAM_C
        jsr     proptext_off
        lda     RESULT          ; cells written
        sta     BT_COUNT_ADDR + 7       ; BT_LEN
        clc
        adc     BT_CX
        sta     BT_CX
        rts

; ---- pt_measure: the string's drawn width in fat px -> pt_xsub (lo) : ----
; ---- pt_cell (hi).  Clobbers pt_si, A, X.                              ----
pt_measure:
        lda     #0
        sta     pt_xsub
        sta     pt_cell
        sta     pt_si
@meas:  ldx     pt_si
        lda     BMPTEXT_STR_BUF,x
        beq     @r
        inc     pt_si
        jsr     glyph_index
        tax
        lda     ui_font_adv,x
        clc
        adc     pt_xsub
        sta     pt_xsub
        bcc     @meas
        inc     pt_cell
        bne     @meas           ; always
@r:     rts

;; ---------------------------------------------------------------------------
; prop_centre — colour bit 5 (PT_CENTRE) set: the string is centred on the
; LEFT EDGE of column cx (cx * 4 fat px) by its drawn width, and the whole
; 40-cell row is written in the same pass (blank cells before and after the
; ink), so a line that changes length needs no separate clear and nothing
; flickers.  For a centred line whose leading spaces would otherwise set its
; position: the font's space is 2 fat px, not a cell, so space padding put
; MI1's sentence line (SC_022: verb 100 at x=160, centred) left of centre.
; Returns RESULT = 40.
; ---------------------------------------------------------------------------
prop_centre:
        lda     PARAM_C
        eor     #PT_CENTRE
        sta     PARAM_C
        jsr     pt_measure
        lsr     pt_cell         ; half the width
        ror     pt_xsub
        lda     PARAM_A         ; start px = 4 * cx - width / 2, at least 0
        asl     a               ; (cx <= 39: fits a byte)
        asl     a
        sec
        sbc     pt_xsub
        tax
        lda     #0
        sbc     pt_cell
        bcs     :+
        ldx     #0
:       stx     pt_v            ; start px, for now
        lda     SCR_LO          ; offsets of (cx, cy) -> (0, cy)
        sec
        sbc     PARAM_A
        sta     SCR_LO
        bcs     :+
        dec     SCR_HI
:       lda     #0
        sta     pt_cell
        lda     PARAM_A
        asl     a
        asl     a
        asl     a
        rol     pt_cell
        sta     pt_xsub
        lda     BMP_LO
        sec
        sbc     pt_xsub
        sta     BMP_LO
        lda     BMP_HI
        sbc     pt_cell
        sta     BMP_HI
        lda     #0
        sta     PARAM_A
        lda     #40             ; pad the whole row
        sta     PARAM_E
        lda     pt_v
        pha
        and     #3
        sta     pt_v            ; pen offset inside the start cell
        jsr     pt_setup
        pla
        lsr     a
        lsr     a
        sta     pt_glyph        ; blank cells before the start cell
@skip:  lda     pt_cell
        cmp     pt_glyph
        bcs     :+
        jsr     next_cell       ; writes the cell it leaves
        jmp     @skip
:       jmp     pt_draw

.segment "RODATA"

nib_expand:                     ; bit 3..0 -> pixel pairs 0..3 = %11
        .repeat 16, N
        .byte ((N & 8) * 24) | ((N & 4) * 12) | ((N & 2) * 6) | ((N & 1) * 3)
        .endrepeat

.include "ui_font.inc"

.endif
