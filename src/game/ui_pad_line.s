; ui_pad_line — clear a run of bitmap text cells on one row.
; Hand-written 6502, converted from cc65 C to reclaim MAIN space (the per-cell
; clear loops compiled badly: a `tosumula0` runtime call for row*40, `shlax3`
; for *8, and 16-bit pointer churn with a memset() call inside the loop).
;
;   void ui_pad_line(u8 row, u8 start_col, u8 color);       cols [start_col, 39]
; (ui_inv_clear_row, which stopped at col 38 for MI1's old col-39 inventory
; arrows, went with them.)
;
; Writes, for each cleared cell col:
;   - 8 bitmap bytes  ($2000 + (row*40+col)*8) = $00   (transparent)
;   - 1 screen byte   ($0400 + row*40+col)      = $00
;   - 1 color byte     ($D800 + row*40+col)      = color
; The bitmap cells of one text row are contiguous (cell n at +n*8), so the
; bitmap clear is one straight run — no interleave.
;
; cc65 convention for 3 byte args: rightmost (color) arrives in A, the other
; two are on the cc65 software stack — `jsr popa` pops start_col first, then
; row (rightmost-in-A, pop right-to-left; same idiom as romcall_asm.s).
;
; Pure RAM writer, leaf (only popa).  Uses cc65 scratch zeropage (ptr1-4 /
; tmp1-4), which the ABI lets any function clobber.

.include "game_limits.inc"      ; GAME_VSP
.export _ui_pad_line
.export _ui_str_len
.import popa
.importzp sp, ptr1, ptr2, ptr3, ptr4, tmp1, tmp2, tmp3, tmp4

; High bytes of the three target regions are used inline (no named equates —
; the build's same-address alias check rejects new symbol names at addresses
; already owned by SCREEN_RAM/COLOR_RAM/BITMAP_ADDR):
;   bitmap $2000 -> hi $20   screen $0400 -> hi $04   color $D800 -> hi $D8

.segment "CODE"

; tmp1 = color   tmp2 = start_col   tmp3 = row (then cell counter)
; tmp4 = end-column limit (cells cleared are [start_col, limit-1])

_ui_pad_line:
        sta     tmp1            ; color (rightmost arg, in A)
        jsr     popa
        sta     tmp2            ; start_col
        jsr     popa
        sta     tmp3            ; row
        lda     #40             ; pad to end of line
        sta     tmp4            ; end-column limit

        ; Nothing to do if start_col >= limit (C loop runs 0 times).
        lda     tmp2
        cmp     tmp4
        bcc     @go
        rts
@go:

        ; ----- ptr2 = row*40 + start_col  (16-bit attr offset) -----
        ; row <= 24 so row*40 <= 960; build it by repeated add (no mul helper).
        lda     #0
        sta     ptr2
        sta     ptr2+1
        ldx     tmp3            ; row counter
        beq     @addcol
@mul40:
        clc
        lda     ptr2
        adc     #40
        sta     ptr2
        bcc     @mulnc
        inc     ptr2+1
@mulnc:
        dex
        bne     @mul40
@addcol:
        clc
        lda     ptr2
        adc     tmp2            ; + start_col
        sta     ptr2
        bcc     @attrok
        inc     ptr2+1
@attrok:

        ; ----- ptr1 = BITMAP + (attr << 3) -----
        lda     ptr2
        sta     ptr1
        lda     ptr2+1
        sta     ptr1+1
        asl     ptr1
        rol     ptr1+1
        asl     ptr1
        rol     ptr1+1
        asl     ptr1
        rol     ptr1+1
        lda     ptr1+1
        clc
        adc     #$20            ; >$2000 bitmap base
        sta     ptr1+1

        ; ----- ptr3 = $0400 (screen) + attr -----
        lda     ptr2
        sta     ptr3
        lda     ptr2+1
        clc
        adc     #$04            ; >$0400 screen base
        sta     ptr3+1

        ; ----- ptr4 = $D800 (color) + attr -----
        lda     ptr2
        sta     ptr4
        lda     ptr2+1
        clc
        adc     #$D8            ; >$D800 color base
        sta     ptr4+1

        ; ----- cell count n = limit - start_col  (>= 1; start_col < limit) -----
        lda     tmp4
        sec
        sbc     tmp2
        sta     tmp3            ; reuse tmp3 as the down-counter

@cell:
        ; 8 bitmap bytes = 0
        lda     #0
        ldy     #7
@bmp8:  sta     (ptr1),y
        dey
        bpl     @bmp8
        ; ptr1 += 8
        lda     ptr1
        clc
        adc     #8
        sta     ptr1
        bcc     @bmpnc
        inc     ptr1+1
@bmpnc:
        ; screen byte = 0
        ldy     #0
        lda     #0
        sta     (ptr3),y
        inc     ptr3
        bne     @scrnc
        inc     ptr3+1
@scrnc:
        ; color byte = color   (Y still 0)
        lda     tmp1
        sta     (ptr4),y
        inc     ptr4
        bne     @colnc
        inc     ptr4+1
@colnc:
        dec     tmp3
        bne     @cell
        rts

; ----------------------------------------------------------------------------
; u8 __fastcall__ ui_str_len(const char* s)   -- A/X = s; NULL -> 0.
; String length for the sentence line / option wrapping.  Hand-asm
; (56 B of C -> 22 B; MAIN).  ptr2: ui_sentence.s, a caller, keeps ptr1 live
; around its calls and never touches ptr2; C callers hold nothing across a
; call.  Strings are < 256 B (MSG_BUFFER_SIZE 164), so Y never wraps.
; ----------------------------------------------------------------------------
.segment "CODE"

_ui_str_len:
        sta     ptr2
        stx     ptr2+1
        ora     ptr2+1
        beq     @zero                   ; NULL: A is already 0
        ldy     #0
@loop:  lda     (ptr2),y
        beq     @done
        iny
        bne     @loop
@done:  tya
@zero:  ldx     #0
        rts
