; verb_labels.s — text-verb labels.
;
; ScummVM keeps each verb's name in the verb itself (VerbOps Name).  This is
; that store for the verb ids game.json verb_slots.labels names: label index
; = position in its ranges (gen_game_limits GAME_VERB_LABEL_RANGES), 16 B each,
; 15 bytes + NUL, at the fixed address VERB_LABELS_ADDR (top of HIRAM).  The
; first range is the clickable grid (verb_at).
;
; The converter emits a VerbOps Name on one of those verbs as the text inline
; (VERB_TEXT_INLINE), and Bank 17 copies it here within the opcode — instant,
; as ScummVM's is — then raises VERB_DIRTY_GRIDLABEL / VERB_DIRTY_LABEL for the
; personality to repaint (ui_verbs_changed).  A label may be a template:
; VERB_LABEL_GETVERB / GETNAME followed by a global index stand for the label
; of the verb in that var / the name of the object in it, expanded at draw
; time (MI1 SC_012's sentence verb 100).  vm_fetch.s boot_seed zeroes the store.
;
; Engine core: no game facts here.  Assembled empty when a game has no labels.
;

.include "game_limits.inc"

.if GAME_VERB_LABEL_COUNT

.export _verb_labels, _verb_label_ptr
.importzp ptr2, tmp1, tmp2, tmp3, tmp4

VERB_LABEL_LEN     = 16                 ; game/ui.h
VERB_LABEL_GETVERB = $02                ; template escapes (opcodes.py), each
VERB_LABEL_GETNAME = $03                ;  followed by a global index

_verb_labels = VERB_LABELS_ADDR        ; fixed (game_limits.inc)

; Every routine here runs from the main loop only (click, hover, sentence
; draw), never from ROM-side code or an IRQ: HICODE (c64_4000.cfg HITAIL).
.segment "HICODE"

; ptr2 = &verb_labels[A] (A = label index, < 32): 16-bit, the store can
; outgrow a page.  Clobbers A.
label_addr:
        sta     ptr2
        lda     #0
        sta     ptr2+1
        asl     ptr2                    ; * 16
        rol     ptr2+1
        asl     ptr2
        rol     ptr2+1
        asl     ptr2
        rol     ptr2+1
        asl     ptr2
        rol     ptr2+1
        lda     ptr2
        clc
        adc     #<_verb_labels
        sta     ptr2
        lda     ptr2+1
        adc     #>_verb_labels
        sta     ptr2+1
        rts

; =============================================================================
; verb_at — the labelled verb whose drawn text covers a character cell, as
; ScummVM's findVerbAtPos does against each verb's curRect.  A verb counts
; when it is On, is not an
; image verb, sits on that row (Y >> 3) and the cell is inside its label:
; columns X >> 3 .. X >> 3 + strlen(label) - 1.  SCUMM64's 8-px cells make some
; 7-character labels run one cell into the next column ("Walk to" over
; "Use"), so where two labels cover the cell the one that STARTS later wins —
; the verb drawn in that cell, and what the old fixed-grid thresholds chose.
;   In: A = column, X = row.  Out: A = verb id, 0 = none.
;   Clobbers X, Y, tmp1-tmp4.  Leaves ptr1/ptr2 alone (ui_click.s keeps the
;   click position there).
; =============================================================================
.export verb_at

VERB_FLAG_ON    = $01                   ; rom/romcall.h
VERB_FLAG_IMAGE = $04

.segment "BSS"
vat_x0:         .res 1
vat_end:        .res 1

.segment "HICODE"

verb_at:
        sta     tmp1                    ; column
        stx     tmp2                    ; row
        lda     #0
        sta     tmp3                    ; best verb
        sta     tmp4                    ; best start column + 1 (0 = none)
        ldx     #GAME_VERB_LABEL_GRID-1  ; the grid range (label i = verb FIRST+i)
@slot:  lda     VERB_TABLE_FLAGS+GAME_VERB_LABEL_SLOT0,x
        and     #(VERB_FLAG_ON | VERB_FLAG_IMAGE)
        cmp     #VERB_FLAG_ON
        bne     @next
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR+GAME_VERB_LABEL_SLOT0,x
        and     #$F0                    ; saved (saveVerbs): hidden, not hit
        bne     @next
.endif
        lda     VERB_TABLE_Y+GAME_VERB_LABEL_SLOT0,x
        lsr     a
        lsr     a
        lsr     a
        cmp     tmp2
        bne     @next
        lda     VERB_TABLE_X+GAME_VERB_LABEL_SLOT0,x
        lsr     a
        lsr     a
        lsr     a
        sta     vat_x0
        lda     tmp1
        cmp     vat_x0
        bcc     @next                   ; column left of the label
        ; vat_end = x0 + strlen(label)
        lda     vat_x0
        sta     vat_end
        txa
        asl     a                       ; * VERB_LABEL_LEN (16)
        asl     a
        asl     a
        asl     a
        tay
@len:   lda     _verb_labels,y
        beq     @lend
        inc     vat_end
        iny
        bne     @len
@lend:  lda     tmp1
        cmp     vat_end
        bcs     @next                   ; column right of the label
        ldy     vat_x0                  ; covers it: keep the later start
        iny
        cpy     tmp4
        bcc     @next
        sty     tmp4
        txa
        clc
        adc     #GAME_VERB_LABEL_FIRST
        sta     tmp3
@next:  dex
        bpl     @slot
        lda     tmp3
        rts

; =============================================================================
; const char* __fastcall__ verb_label_ptr(u8 verb) — the label of a verb, for
; a template's getVerb (step 5; ScummVM convertVerbMessage): A = verb id ->
; A/X = its label, 0 = the verb has none.  Main loop only (HICODE).
; =============================================================================
.segment "RODATA"
vl_ranges:
        GAME_VERB_LABEL_RANGES          ; lo, end, first label index

.segment "HICODE"

_verb_label_ptr:
        ldx     #0
@r:     cmp     vl_ranges,x
        bcc     @next                   ; verb < lo
        cmp     vl_ranges+1,x
        bcs     @next                   ; verb >= end
        sec                             ; label = verb - lo + base
        sbc     vl_ranges,x
        clc
        adc     vl_ranges+2,x
        jsr     label_addr
        lda     ptr2
        ldx     ptr2+1
        rts
@next:  inx
        inx
        inx
        cpx     #GAME_VERB_LABEL_RANGE_COUNT*3
        bne     @r
        lda     #0
        tax
        rts

.endif
