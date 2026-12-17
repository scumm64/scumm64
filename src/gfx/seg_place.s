; =============================================================================
; seg_place — steps 2+3 of bmptext_segment_impl (Bank 18)
;
; Places one message line: picks its start column from MSG_ANCHOR and writes
; the renderer's cursor (BT_CX) and screen/bitmap offsets (BT_SCR / BT_BMP).
;
; MSG_ANCHOR = col << 1 | left.  The default, 40, is "centred on column 20",
; which is exactly the old (40 - len) >> 1 for every length.
;   centred:  cx = (2*col - len) >> 1, clamped at 0
;   left:     cx = col
;   both:     clamped so the line ends by column 40 (ScummVM clips instead,
;             but our wrap column is fixed, so clipping would lose text)
;
; The offsets are NOT recomputed from MSG_LINE_CY: _rom_bmptext_segment
; (rom/romcall_asm.s) runs bmptext_compute_offsets for (0, MSG_LINE_CY) just
; before this ROM call and leaves them in BMP_LO/HI ($CF02/3) and
; SCR_LO/HI ($CF0B/$CF0E).  Only cx is added here.
; =============================================================================

; (names shared with gfx/bmptext_font.s: the alias gate wants one name per byte)
BT_BMP_LO_ADDR = $09C3
BT_BMP_HI_ADDR = $09C4
BT_SCR_LO_A    = $09C5
BT_SCR_HI_A    = $09C6
BT_LEN     = $09C7
BT_CX      = $09C8
MSG_ANCHOR = $09DA              ; rom/romcall.h
BMP_LO = $CF02
BMP_HI = $CF03
SCR_LO = $CF0B
SCR_HI = $CF0E

.export _seg_place

.segment "CODE"

_seg_place:
        lda #40
        sec
        sbc BT_LEN
        bcs :+
        lda #0
:       tax                     ; X = rightmost cx that still fits
        lda MSG_ANCHOR
        lsr a                   ; C = left-aligned, A = anchor column
        bcs @have
        asl a                   ; A = 2 * col
        sec
        sbc BT_LEN
        bcs :+
        lda #0
:       lsr a
@have:  sta BT_CX
        cpx BT_CX
        bcs :+
        stx BT_CX
:       lda BT_CX
        clc
        adc SCR_LO
        sta BT_SCR_LO_A
        lda SCR_HI
        adc #0
        sta BT_SCR_HI_A
        lda #0
        sta BT_BMP_HI_ADDR
        lda BT_CX               ; cx * 8 (cx <= 39, so only the 3rd shift carries)
        asl a
        asl a
        asl a
        rol BT_BMP_HI_ADDR
        clc
        adc BMP_LO
        sta BT_BMP_LO_ADDR
        lda BT_BMP_HI_ADDR
        adc BMP_HI
        sta BT_BMP_HI_ADDR
        rts
