; ui_click.s - the MI2 personality's click and hover routines (from pers/indy3;
; docs/archive/plan_mi2_boot_slice.md M6).
;
; A strip click lands on the labelled verb whose drawn text covers the cell
; (label_at below: every label except the sentence verb, as ScummVM's
; findVerbAtPos does against each verb's curRect), or on an inventory slot or
; arrow (inv_at).  A hit goes to SC_4 as (area 1, code = verb, mode 0) through
; ui_set_verb.

.export _ui_handle_click, _ui_hover_poll, _verb_hover
.export label_at
.import _inv_count

.importzp ptr1, ptr2, tmp1, tmp2, tmp3, tmp4
.import popax
.import _verb_labels             ; game/verb_labels.s (the label store)
.import _ui_set_verb
.import _ui_draw_verbs, _ui_draw_inventory, _ui_cmd_visible, _room_fullscreen

.include "game_limits.inc"      ; GAME_VERB_LABEL_*, VERB_TABLE_*, GS_CURSORSTATE_ADDR
VERB_FLAG_ON    = $01           ; rom/romcall.h
VERB_FLAG_CENTER = $02          ; rom/romcall.h
VERB_FLAG_IMAGE = $04           ; = VERB_FLAG_DIM on a text verb: dimmed, not clickable
VERB_LABEL_LEN  = 16            ; game/ui.h

; MI2's verbs (game facts, legal in the personality).
SENT_VERB      = 100            ; the sentence line (a template, never clicked)

; layout constants (UI grid geometry — mirror ui.h, not game-script ids)
SENT_Y_MIN  = 144      ; UI_SENTENCE_ROW(18) * 8

VM_CUTSCENE_ACTIVE = $CFA5      ; rom/romcall.h
DLG_MODE           = $02DA      ; game/dialogue.h dlg_mode
CURSOR_X_ADDR      = $1BE4      ; rom/romcall.h (int)
CURSOR_Y_ADDR      = $1BE6

; ZP scratch.  sx/sy hold the cursor's sprite position, then (cursor_cell)
; the character cell: low bytes = char_col / char_row.
sx   = ptr1
sy   = ptr2

.segment "RODATA"
label_verbs:    GAME_VERB_LABEL_VERBS   ; label index -> verb id
label_slots:    GAME_VERB_LABEL_SLOTS   ; label index -> verb-table slot

.bss
_verb_hover:    .res 1          ; verb under the cursor, drawn in its hicolor
hov_col:        .res 1          ; cell last looked up (skip the scan while
hov_row:        .res 1          ;  the cursor rests; $FF = none)
lat_x0:         .res 1
lat_end:        .res 2
lat_idx:        .res 1

.code

; void ui_handle_click(int sprite_x, int sprite_y)
;   fastcall: sprite_y in A=lo / X=hi ; sprite_x popped via popax
_ui_handle_click:
        sta     sy
        stx     sy+1
        jsr     popax           ; sprite_x -> A=lo X=hi
        sta     sx
        stx     sx+1
        jsr     cursor_cell
        bcs     @ret            ; above the UI strip
        jsr     cell_verb       ; A = verb under the cell, 0 = none
        beq     @ret
        jmp     _ui_set_verb    ; (area 1, code = verb): tail call, A = verb
@ret:   rts

cursor_cell:
        lda     sx              ; screen_x = sprite_x - 24
        sec
        sbc     #24
        sta     sx
        lda     sx+1
        sbc     #0
        sta     sx+1
        lda     sy              ; screen_y = sprite_y - 50
        sec
        sbc     #50
        sta     sy
        lda     sy+1
        sbc     #0
        sta     sy+1
        sec                     ; screen_y < SENT_Y_MIN (signed 16-bit)?
        lda     sy
        sbc     #<SENT_Y_MIN
        lda     sy+1
        sbc     #>SENT_Y_MIN
        bvc     :+
        eor     #$80
:       bpl     :+              ; N^V clear -> screen_y >= 144
        sec
        rts
:       ldx     #3              ; char_col/row = screen >> 3 (arithmetic)
@shx:   lda     sx+1
        cmp     #$80            ; carry = sign bit
        ror     sx+1
        ror     sx
        dex
        bne     @shx
        ldx     #3
@shy:   lda     sy+1
        cmp     #$80
        ror     sy+1
        ror     sy
        dex
        bne     @shy
        clc
        rts

; cell_verb: A = the verb under cell (sx, sy), 0 = none.
cell_verb:
        lda     sx
        ldx     sy
        jsr     label_at
        beq     inv_at
        rts

; inv_at: the image verb under cell (sx, sy), 0 = none.  SC_51's layout: slots
; 200..207 are 5 x 3 cells from (20, 19), 4 across; arrows 208/209 are 2 x 3
; cells at (18, 19) and (18, 22).  SC_22 hovers the same grid.
INV_VERB      = 200
INV_SLOT      = GAME_VERB_SLOT(INV_VERB)
GLOBALS       = $CC20
V119          = GLOBALS + 2 * 119       ; SC_9's inventory page
inv_at:
        lda     sy
        sec
        sbc     #19
        cmp     #6
        bcs     @none                   ; not rows 19..24
        ldx     #0                      ; tmp1 = 0 upper row, 1 lower
        cmp     #3
        bcc     :+
        inx
:       stx     tmp1
        lda     sx
        cmp     #20
        bcs     @slot
        cmp     #18
        bcc     @none
        ; Arrows: SC_9's page rule.  It Dim()s a dead arrow, but Dim shares the
        ; IMAGE bit in a mixed-verb game, so a dead one is On with a blank image.
        ldx     V119                    ; page
        lda     tmp1
        bne     @down
        txa                             ; up: page > 0
        beq     @none
        lda     #8
        bne     @chk                    ; always
@down:  lda     _inv_count              ; down: page < (count - 1) / 4 - 1
        sec
        sbc     #1
        bcc     @none
        lsr     a
        lsr     a
        sec
        sbc     #1
        bcc     @none
        stx     tmp1
        cmp     tmp1
        beq     @none
        bcc     @none
        lda     #9
        bne     @chk                    ; always
@slot:  sec
        sbc     #20
        ldx     #$FF                    ; X = column = (col - 20) / 5
:       inx
        sec
        sbc     #5
        bcs     :-
        txa
        ldx     tmp1
        beq     @chk
        clc
        adc     #4
@chk:   tax
        lda     VERB_TABLE_FLAGS+INV_SLOT,x
        and     #VERB_FLAG_ON
        beq     @none
        lda     VERB_TABLE_HICOLOR+INV_SLOT,x
        and     #$F0                    ; saved: hidden
        bne     @none
        txa
        clc
        adc     #INV_VERB
        rts
@none:  lda     #0
        rts

; =============================================================================
; label_at — the labelled verb whose drawn text covers a character cell, over
; EVERY label but the sentence verb (game/verb_labels.s's verb_at covers the
; grid range only).  A verb counts when it is On, is not an image verb, sits
; on that row (Y >> 3) and the cell is inside its label: columns X >> 3 ..
; X >> 3 + strlen(label) - 1.  Where two labels cover the cell the one that
; STARTS later wins (the verb drawn there).
;   In: A = column, X = row.  Out: A = verb id, 0 = none.  Clobbers X, Y,
;   tmp1-tmp4; leaves sx/sy alone.
; =============================================================================
label_at:
        sta     tmp1                    ; column
        stx     tmp2                    ; row
        lda     #0
        sta     tmp3                    ; best verb
        sta     tmp4                    ; best start column + 1 (0 = none)
        ldx     #GAME_VERB_LABEL_COUNT-1
@lbl:   lda     label_verbs,x
        cmp     #SENT_VERB
        beq     @far
        ldy     label_slots,x
        lda     VERB_TABLE_FLAGS,y
        and     #(VERB_FLAG_ON | VERB_FLAG_IMAGE)
        cmp     #VERB_FLAG_ON
        bne     @far
        lda     VERB_TABLE_HICOLOR,y
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @far
        lda     VERB_TABLE_Y,y
        lsr     a
        lsr     a
        lsr     a
        cmp     tmp2
        beq     @row
@far:   jmp     @next
@row:
        stx     lat_idx                 ; lat_end = strlen(label)
        txa
        asl     a                       ; * VERB_LABEL_LEN (16)
        asl     a
        asl     a
        asl     a
        tax
        lda     #0
        sta     lat_end
@len:   lda     _verb_labels,x
        beq     @lend0
        inc     lat_end
        inx
        bne     @len
@lend0: ldx     lat_idx
        lda     VERB_TABLE_X,y          ; x0: Center()ed labels sit len*4 left
        sta     lat_x0
        lda     VERB_TABLE_FLAGS,y
        and     #VERB_FLAG_CENTER
        beq     @cell
        lda     lat_end
        asl     a
        asl     a
        sta     lat_end+1
        lda     lat_x0
        sec
        sbc     lat_end+1
        bcs     :+
        lda     #0
:       sta     lat_x0
@cell:  lda     lat_x0
        lsr     a
        lsr     a
        lsr     a
        sta     lat_x0
        clc
        adc     lat_end
        sta     lat_end
        lda     tmp1
        cmp     lat_x0
        bcc     @next                   ; column left of the label
@lend:  lda     tmp1
        cmp     lat_end
        bcs     @next                   ; column right of the label
        ldy     lat_x0                  ; covers it: keep the later start
        iny
        cpy     tmp4
        bcc     @next
        sty     tmp4
        lda     label_verbs,x
        sta     tmp3
@next:  dex
        bmi     :+
        jmp     @lbl
:       lda     tmp3
        rts

; void ui_hover_poll(void) — every frame (main_loop.s): draw the verb under the
; cursor in its hi colour, the previous one back in its own.  Looks the cell
; up only when the cursor moves to another cell.
_ui_hover_poll:
        lda     VM_CUTSCENE_ACTIVE
        ora     DLG_MODE
        ora     _room_fullscreen
        bne     @hidden
        lda     _ui_cmd_visible
        beq     @hidden         ; strip not drawn: nothing to highlight
        lda     GS_CURSORSTATE_ADDR+1
        bmi     @keep           ; cursor hidden (refcount <= 0): no update
        ora     GS_CURSORSTATE_ADDR
        beq     @keep
        lda     CURSOR_X_ADDR
        sta     sx
        lda     CURSOR_X_ADDR+1
        sta     sx+1
        lda     CURSOR_Y_ADDR
        sta     sy
        lda     CURSOR_Y_ADDR+1
        sta     sy+1
        jsr     cursor_cell
        bcc     @ui
        lda     #$FF            ; over the room: no verb, forget the cell
        sta     hov_row
        lda     #0
        beq     @look           ; always
@ui:    lda     sx
        cmp     hov_col
        bne     :+
        lda     sy
        cmp     hov_row
        beq     @keep           ; same cell as last frame
:       lda     sx
        sta     hov_col
        lda     sy
        sta     hov_row
        jsr     cell_verb
@look:  cmp     _verb_hover
        beq     @keep
        ldx     _verb_hover     ; X = old, A = new
        sta     _verb_hover
        jmp     _ui_draw_verbs          ; repaint: tail call (icons don't highlight)
@hidden:
        lda     #$FF            ; look the cell up again when it returns
        sta     hov_row
        lda     #0              ; the strip repaints whole when it returns
        sta     _verb_hover
@keep:  rts
