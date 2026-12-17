; bmptext_save_region.s — block save/restore of the bmptext message background.
;
; Hand-written 6502, carved out of the two #pragma optimize(off) functions
; bmptext_save() / bmptext_restore() in gfx/bmptext.c to reclaim MAIN space.
; Those functions are pragma-off because their per-row memcpy loop tripped a
; cc65 regbank-clobber miscompile, which forced every local
; onto the software stack and bloated them to ~400 B each.  Moving the copy
; loop to ASM removes the bug class entirely; the thin C wrappers that remain
; (callbacks, cy clamp, guard, flags) stay pragma-off but are now tiny.
;
; The three saved regions are CONTIGUOUS because BITMAP_COLS == VIEW_COLS == 40,
; so each is a single straight block copy from a cy-derived base — no per-row
; stride loop:
;     bitmap: $2000 + cy*320  <->  $C000 + 0
;     screen: $0400 + cy*40   <->  $C000 + rows*320
;     color : $D800 + cy*40   <->  $C000 + rows*320 + rows*40
;
; TWO LAYOUTS share the one buffer, selected by the entry point (tmp4 = index
; into the tables at the bottom).  Only ONE may be held at a time — the
; interlock lives in C (bmptext_save() hands the artwork back before it takes
; the buffer).
;
;   0  bmptext message background, MAX_MSG_ROWS = 5 rows
;      bitmap $D000 len 1600 | screen $D640 len 200 | color $D708 len 200
;      ends $D7D0, ALL under I/O (colour via bmpc_xfer_io's per-byte $01
;      bounce).  cy clamped to <=20 by the caller.  Until 2026-10-19 this
;      was $C000-$C7CF, on top of the z-mask: while text was up no sprite
;      could be masked, so NPCs froze and looping props (the lookout's fire,
;      the intro clouds) blitted unmasked in front of the walk-behinds they
;      sit behind.  Now the z-mask survives a message.
;   1  fullscreen dialogue menu background, rows 18-24 = 7 rows (cy is always
;      UI_SENTENCE_ROW, so ui_clear_area's own row span is covered exactly)
;      bitmap $D000 len 2240 | screen $D8C0 len 280  (RAM UNDER I/O, copied
;      with $01=$34 + SEI) | color $C9D8 len 280 (colour RAM is I/O itself).
;      It used to be bitmap $C000 / screen $C8C0, i.e. $C000-$CAF0 -- straight
;      over $C800-$C8E3, the live VM state: slots 4-7, their locals, the eval
;      stack and the slot 0-7 eval saves.  A menu opened while a script ran in
;      slot 4-7 destroyed it: the game's ending (SC_135 in slot 4, room 89)
;      never read the dialogue pick and hung in the fireworks loop.  7 rows
;      (2800 B) cannot fit in $C000-$CAF0 around that hole; nothing else in
;      the engine banks I/O out, so $D000-$DEFF is otherwise unused.  The
;      colour block ends $CAF0 -- clear of the wide-mask write cap ($CB41),
;      OBJ_AUX ($CB44) and Var[] ($CC20).  Source ends: bitmap $3F40, screen $07E8 (just under
;      the sprite pointers at $07F8), color $DBE8 (exactly the end of colour
;      RAM) — 7 rows is the most that fits without wrapping any of the three.
;
; Layout 1's colour block ($C9D8) still lands in the z-mask buffer, so its
; callers (dlg_bg.s) reset wide_mask_slice_off / mask_buf_valid; layout 0
; touches nothing below $D000 and leaves the mask alone.
;
; Addresses are inline literals: the build's same-address alias check rejects
; new named equates at addresses already owned by BITMAP_ADDR ($2000) /
; SCREEN_RAM ($0400) / COLOR_RAM ($D800), so no `BMP = $2000`-style symbols.
;
; cc65 ABI: single u8 arg (cy) in A.  Uses cc65 scratch ZP (ptr1-4, tmp1-4),
; which the ABI lets any called function clobber; makes no C calls itself.
; (tmp4 carries the layout index — see the two layouts above.)

.export _bmptext_save_region
.export _bmptext_restore_region
.export _dlg_bg_save_region
.export _dlg_bg_restore_region
.export _bmptext_guard_take, _bmptext_restore_text
.import _objimg_tee_lo          ; gfx/objimg_draw.s (blit2_draw text guard)
.import tee_buf                 ; gfx/objimg_draw.s: the staged cell
.export _bmptext_tee_cell
.include "game_limits.inc"      ; GAME_VSP
.importzp ptr1, ptr2, ptr3, ptr4, tmp1, tmp2, tmp3, tmp4

.segment "CODE"

; void bmptext_save_region(u8 cy);      RAM    -> buffer   layout 0
; void bmptext_restore_region(u8 cy);   buffer -> RAM      layout 0
; void dlg_bg_save_region(u8 cy);       RAM    -> buffer   layout 1
; void dlg_bg_restore_region(u8 cy);    buffer -> RAM      layout 1
; cy arrives in A and is untouched by the LDX/LDY selectors below.
_bmptext_save_region:
        ldx     #0              ; layout 0 = 5-row message background
        ldy     #0              ; dir 0 = save
        jmp     bmpc_core
_bmptext_restore_region:
        ldx     #0
        ldy     #1              ; dir 1 = restore
        jmp     bmpc_core
_dlg_bg_save_region:
        ldx     #1              ; layout 1 = 7-row dialogue background
        ldy     #0
        jmp     bmpc_core
_dlg_bg_restore_region:
        ldx     #1
        ldy     #1
bmpc_core:
        sty     tmp3            ; tmp3 = direction
        stx     tmp4            ; tmp4 = layout index

        ; scr_base = cy*40 -> ptr4 ; bmp_base = cy*320 (= scr_base*8) -> ptr3
        sta     tmp1            ; cy
        asl     a               ; 2*cy
        asl     a               ; 4*cy
        clc
        adc     tmp1            ; 5*cy  (cy<=20 -> <=100, fits a byte)
        sta     ptr4
        lda     #0
        sta     ptr4+1
        asl     ptr4            ; *2
        rol     ptr4+1
        asl     ptr4            ; *4
        rol     ptr4+1
        asl     ptr4            ; *8  -> ptr4 = cy*40
        rol     ptr4+1
        lda     ptr4
        sta     ptr3
        lda     ptr4+1
        sta     ptr3+1
        asl     ptr3            ; *2
        rol     ptr3+1
        asl     ptr3            ; *4
        rol     ptr3+1
        asl     ptr3            ; *8  -> ptr3 = cy*320
        rol     ptr3+1

        ; Both layouts park bitmap + screen UNDER I/O ($D000-...): both
        ; sides of those two copies are plain RAM, so bank I/O out for them
        ; (SEI -- the IRQ handler touches VIC/SID/CIA).  Colour RAM IS I/O,
        ; so block 3 runs after $01 is restored.  See the layout note above.
        php
        sei
        lda     $01
        pha
        lda     #$34            ; RAM at $A000-$FFFF incl. $D000 (I/O off)
        sta     $01

        ; --- block 1: bitmap  $2000+ptr3 <-> tbl_bmpbuf  len tbl_bmplen ---
        clc
        lda     ptr3
        adc     #$00            ; lo($2000)
        sta     ptr1
        lda     ptr3+1
        adc     #$20            ; hi($2000)
        sta     ptr1+1
        lda     #$00            ; buffer $C000 / $D000 (page-aligned)
        sta     ptr2
        ldx     tmp4
        lda     tbl_bmpbuf_hi,x
        sta     ptr2+1
        lda     tbl_bmplen_lo,x
        sta     tmp1
        lda     tbl_bmplen_hi,x
        sta     tmp2
        jsr     bmpc_xfer

        ; --- block 2: screen  $0400+ptr4 <-> tbl_scrbuf  len tbl_sclen ---
        clc
        lda     ptr4
        adc     #$00            ; lo($0400)
        sta     ptr1
        lda     ptr4+1
        adc     #$04            ; hi($0400)
        sta     ptr1+1
        ldx     tmp4
        lda     tbl_scrbuf_lo,x
        sta     ptr2
        lda     tbl_scrbuf_hi,x
        sta     ptr2+1
        lda     tbl_sclen_lo,x
        sta     tmp1
        lda     tbl_sclen_hi,x
        sta     tmp2
        jsr     bmpc_xfer

        pla
        sta     $01             ; I/O back in for colour RAM
        plp

        ; --- block 3: color   $D800+ptr4 <-> tbl_colbuf  len tbl_sclen ---
        clc
        lda     ptr4
        adc     #$00            ; lo($D800)
        sta     ptr1
        lda     ptr4+1
        adc     #$D8            ; hi($D800)
        sta     ptr1+1
        ldx     tmp4
        lda     tbl_colbuf_lo,x
        sta     ptr2
        lda     tbl_colbuf_hi,x
        sta     ptr2+1
        lda     tbl_sclen_lo,x
        sta     tmp1
        lda     tbl_sclen_hi,x
        sta     tmp2
        lda     tbl_colio,x
        bne     bmpc_xfer_io    ; layout 0: colour parks under I/O too (tail call)
        jsr     bmpc_xfer
        rts

; Colour RAM <-> RAM under I/O, one byte at a time: colour RAM is I/O itself,
; so the two sides are never visible together.  Each byte is read with I/O in
; (the caller's $01, $35 in the main loop) and written with I/O out ($34), or
; the reverse on restore, bouncing through A.  Length < 256 (tmp1; tmp2 = 0).
; ptr1 = colour RAM, ptr2 = buffer; tmp3 = direction (0 save, else restore).
; SEI throughout: the IRQ handler touches VIC/SID/CIA.  ~20 cycles a byte.
bmpc_xfer_io:
        php
        sei
        lda     $01
        sta     tmp2            ; I/O-visible $01 (length hi is 0 here)
        ldy     #0
        lda     tmp3
        bne     @rs
@sv:    ldx     tmp2
        stx     $01             ; I/O in
        lda     (ptr1),y        ; colour RAM
        ldx     #$34
        stx     $01             ; I/O out
        sta     (ptr2),y        ; RAM under I/O
        iny
        cpy     tmp1
        bne     @sv
        beq     @io_done        ; always
@rs:    ldx     #$34
        stx     $01             ; I/O out
        lda     (ptr2),y        ; RAM under I/O
        ldx     tmp2
        stx     $01             ; I/O in
        sta     (ptr1),y        ; colour RAM
        iny
        cpy     tmp1
        bne     @rs
@io_done:
        lda     tmp2
        sta     $01
        plp
        rts

; Per-layout geometry.  Index 0 = bmptext (5 rows), 1 = dialogue (7 rows).
; Kept in the CODE segment (always RAM in MAIN context) rather than RODATA,
; which lives in the KERNAL-shadowed $E000 image.
; Index 2 = layout 0 restoring fewer rows (bmptext_restore_rows patches its
; two lengths).
tbl_bmplen_lo:  .byte <1600, <2240, 0
tbl_bmplen_hi:  .byte >1600, >2240, 0
tbl_bmpbuf_hi:  .byte $D0, $D0, $D0 ; $D000 / $D000 (RAM under I/O)
tbl_scrbuf_lo:  .byte $40, $C0, $40 ; $D640 / $D8C0 (RAM under I/O)
tbl_scrbuf_hi:  .byte $D6, $D8, $D6
tbl_colbuf_lo:  .byte $08, $D8, $08 ; $D708 (under I/O) / $C9D8
tbl_colbuf_hi:  .byte $D7, $C9, $D7
tbl_colio:      .byte 1, 0, 1       ; colour buffer under I/O -> bmpc_xfer_io
tbl_sclen_lo:   .byte <200, <280, 0
tbl_sclen_hi:   .byte >200, >280, 0

; Copy tmp2:tmp1 (hi:lo count) bytes between ptr1 (RAM) and ptr2 (buffer).
; tmp3=0 -> ptr1->ptr2 (save) ; tmp3!=0 -> ptr2->ptr1 (restore, via swap).
; Clobbers A,X,Y,ptr1,ptr2,tmp1,tmp2 ; preserves ptr3,ptr4,tmp3.
bmpc_xfer:
        lda     tmp3
        beq     @nosw
        ldx     ptr1            ; restore: swap src/dst
        lda     ptr2
        sta     ptr1
        stx     ptr2
        ldx     ptr1+1
        lda     ptr2+1
        sta     ptr1+1
        stx     ptr2+1
@nosw:
        ldy     #0
        ldx     tmp2            ; full pages
        beq     @rem
@page:
        lda     (ptr1),y
        sta     (ptr2),y
        iny
        bne     @page
        inc     ptr1+1
        inc     ptr2+1
        dex
        bne     @page
@rem:
        ldx     tmp1            ; remaining bytes (< 256)
        beq     @done
        ldy     #0
@rl:
        lda     (ptr1),y
        sta     (ptr2),y
        iny
        dex
        bne     @rl
@done:
        rts

.segment "HICODE"

; void bmptext_guard_take(void): disarm the text guard (romcall.h MSG_GUARD_*),
; keeping its rows [LO, HI) for bmptext_restore_text.
; void bmptext_restore_text(u8 cy): buffer -> RAM, layout 0, but only the saved
; rows down to the text's last one when the guard was armed: the rows saved
; below the text keep what was drawn there meanwhile (a planted figure that
; settled just under a line lost its top to the full restore).  Unarmed
; (mid-render, never armed) or rows outside the save: all 5 rows.  Layout 2 =
; layout 0 with its two lengths patched here.  HICODE: reached only from
; bmptext_restore on the main loop (c64_4000.cfg eligibility rules).
_bmptext_guard_take:
        lda     $09D6           ; MSG_GUARD_LO ($FF = unarmed)
        sta     gt_lo
        lda     $09D7           ; MSG_GUARD_HI
        sta     gt_hi
        lda     #$FF
        sta     $09D6
        sta     _objimg_tee_lo  ; stop teeing objimg cells into the save
        rts
_bmptext_restore_text:
        sta     tmp1            ; cy
        ldx     gt_lo
        inx
        beq     rt_full                     ; unarmed
        cmp     gt_lo
        beq     :+
        bcs     rt_full                     ; text starts above the save
:       lda     gt_hi
        sec
        sbc     tmp1            ; n = HI - cy
        beq     rt_full
        cmp     #5              ; MAX_MSG_ROWS: all of them = the plain path
        bcs     rt_full
        tay
        lda     rows320_lo-1,y
        sta     tbl_bmplen_lo+2
        lda     rows320_hi-1,y
        sta     tbl_bmplen_hi+2
        lda     rows40-1,y
        sta     tbl_sclen_lo+2
        lda     tmp1
        ldx     #2
        ldy     #1
        jmp     bmpc_core
rt_full:
        lda     tmp1
        jmp     _bmptext_restore_region
; bmptext_tee_cell: one object-image cell drawn while a message is up, into
; the layout-0 save at its place, so bmptext_restore hands back the picture as
; it is now (objimg_draw.s blit2_draw's text guard).  Called ONLY from
; objimg_draw.s tee_write with
; SEI and $01=$34 already set: everything is RAM then, this HICODE body and
; the buffer under I/O both.  tee_buf = bitmap[8], screen, colour; the cell is
; (oid_sc $2C, oid_row $2B); the save starts at row objimg_tee_lo.
_bmptext_tee_cell:
        lda     $2B             ; oid_row
        sec
        sbc     _objimg_tee_lo  ; r = row - save cy
        cmp     #5              ; MAX_MSG_ROWS: outside the save -> nothing
        bcs     @out
        tay
        lda     rows40-1,y      ; 40r (the 0 before rows40 serves r = 0)
        clc
        adc     $2C             ; + oid_sc: t <= 199
        tax
        lda     tee_buf+8
        sta     $D640,x         ; screen save
        lda     tee_buf+9
        sta     $D708,x         ; colour save
        txa
        asl     a
        asl     a
        asl     a
        sta     @st+1           ; lo(t*8)
        txa
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        lsr     a               ; hi(t*8) = t >> 5
        ora     #$D0
        sta     @st+2
        ldy     #7
:       lda     tee_buf,y
@st:    sta     $D000,y         ; bitmap save (operand patched above)
        dey
        bpl     :-
@out:   rts

gt_lo:  .byte   $FF
gt_hi:  .byte   0
rows320_lo:     .byte <320, <640, <960, <1280, <1600
rows320_hi:     .byte >320, >640, >960, >1280, >1600
                .byte 0         ; rows40-1: r = 0 for _bmptext_tee_cell
rows40:         .byte 40, 80, 120, 160, 200
