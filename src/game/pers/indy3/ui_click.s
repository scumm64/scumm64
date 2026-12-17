; ui_click.s — the Indy3 personality's click and hover routines (copy of
; pers/mi1/ui_click.s with the hit-test driven by the verb table instead of
; MI1's geometry; docs/plans/plan_indy3_ega_v3.md M6, game/verb_labels.s).
;
; A strip click lands on the labelled verb whose drawn text covers the cell
; (label_at below: every label except the sentence verb, as ScummVM's
; findVerbAtPos does against each verb's curRect) or on the inventory row
; whose SetXY cell range covers it (inv_at: name-var verbs 101..106, each
; INV_COLS wide).  Every hit goes to SC_004 the same way, (area 1, code =
; verb, mode 1) — ui_set_verb — because that is Indy3's input protocol for
; grid verbs, inventory rows and arrows alike.
;
; ui_hover_poll (every frame, main_loop.s): the verb under the cursor is drawn in
; its hi colour and the previous one put back (ScummVM handleMouseOver ->
; verbMouseOver), through _verb_hover and verb_color (ui_sentence.s).

.export _ui_handle_click, _ui_hover_poll, _verb_hover
.export label_at, inv_at

.importzp ptr1, ptr2, tmp1, tmp2, tmp3, tmp4
.import popax
.import _verb_labels             ; game/verb_labels.s (the label store)
.import _ui_set_verb
.import _ui_draw_verbs, _ui_draw_inventory, _ui_cmd_visible, _room_fullscreen

.include "game_limits.inc"      ; GAME_VERB_LABEL_*, VERB_TABLE_*, GS_CURSORSTATE_ADDR
VERB_FLAG_ON    = $01           ; rom/romcall.h
VERB_FLAG_IMAGE = $04           ; = VERB_FLAG_DIM on a text verb: dimmed, not clickable
VERB_LABEL_LEN  = 16            ; game/ui.h

; The game's verbs (game.json text_verb_ui; Indy3 100 / 101.. / 19 cells,
; Zak the same ids and geometry: columns at x 0 / 168, arrows at x 152).
SENT_VERB      = GAME_TV_SENTENCE_VERB  ; the sentence line (a template, never clicked)
INV_VERB_FIRST = GAME_TV_INV_FIRST_VERB ; rows 0..INV_ROWS-1
INV_VERB_SLOT  = GAME_VERB_SLOT(INV_VERB_FIRST)
INV_ROWS       = GAME_TV_INV_ROWS
INV_COLS       = GAME_TV_INV_COLS       ; cells per inventory column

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
lat_end:        .res 1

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

; cell_verb: A = the verb under cell (sx, sy), 0 = none — a labelled verb
; first, else an inventory row.
cell_verb:
.if GAME_TV_SENTENCE_CLICK
        ; game.json text_verb_ui.sentence_clickable (Zak): the sentence
        ; line's row is the sentence verb while it is On.
        lda     VERB_TABLE_FLAGS+GAME_VERB_SLOT(SENT_VERB)
        and     #VERB_FLAG_ON
        beq     @nosent
        lda     VERB_TABLE_Y+GAME_VERB_SLOT(SENT_VERB)
        lsr     a
        lsr     a
        lsr     a
        cmp     sy
        bne     @nosent
        lda     #SENT_VERB
        rts
@nosent:
.endif
        lda     sx
        ldx     sy
        jsr     label_at
        bne     @r
        lda     sx
        ldx     sy
        jsr     inv_at
@r:     rts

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
        beq     @next
        ldy     label_slots,x
        lda     VERB_TABLE_FLAGS,y
        and     #(VERB_FLAG_ON | VERB_FLAG_IMAGE)
        cmp     #VERB_FLAG_ON
        bne     @next
        lda     VERB_TABLE_HICOLOR,y
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @next
        lda     VERB_TABLE_Y,y
        lsr     a
        lsr     a
        lsr     a
        cmp     tmp2
        bne     @next
        lda     VERB_TABLE_X,y
        lsr     a
        lsr     a
        lsr     a
        sta     lat_x0
        lda     tmp1
        cmp     lat_x0
        bcc     @next                   ; column left of the label
        lda     lat_x0                  ; lat_end = x0 + strlen(label)
        sta     lat_end
        txa
        asl     a                       ; * VERB_LABEL_LEN (16)
        asl     a
        asl     a
        asl     a
        tay
@len:   lda     _verb_labels,y
        beq     @lend
        inc     lat_end
        iny
        bne     @len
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
        bpl     @lbl
        lda     tmp3
        rts

; =============================================================================
; inv_at — the inventory row (verb 101..106) whose cell range covers a
; character cell: the verb is On and name-var, sits on row Y >> 3, and the
; column is in [X >> 3, X >> 3 + INV_COLS).  In: A = column, X = row.
; Out: A = verb id, 0 = none.  Clobbers X, Y, tmp1, tmp2.
; =============================================================================
inv_at:
        sta     tmp1
        stx     tmp2
        ldx     #INV_ROWS-1
@row:   lda     VERB_TABLE_FLAGS+INV_VERB_SLOT,x
        and     #VERB_FLAG_ON
        beq     @next
        lda     VERB_TABLE_HICOLOR+INV_VERB_SLOT,x
        and     #$F0                    ; saved: hidden
        bne     @next
        lda     VERB_TABLE_Y+INV_VERB_SLOT,x
        lsr     a
        lsr     a
        lsr     a
        cmp     tmp2
        bne     @next
        lda     VERB_TABLE_X+INV_VERB_SLOT,x
        lsr     a
        lsr     a
        lsr     a
        sta     lat_x0
        lda     tmp1
        cmp     lat_x0
        bcc     @next
        lda     lat_x0
        clc
        adc     #INV_COLS
        cmp     tmp1
        bcc     @next                   ; column past the row's cells
        beq     @next
        txa
        clc
        adc     #INV_VERB_FIRST
        rts
@next:  dex
        bpl     @row
        lda     #0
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
        ; repaint: bit 0 = the labelled verbs, bit 1 = the inventory rows
        jsr     @part
        sta     tmp2
        txa
        jsr     @part
        ora     tmp2
        pha
        lsr     a
        bcc     :+
        jsr     _ui_draw_verbs
:       pla
        and     #2
        beq     @keep
        jmp     _ui_draw_inventory      ; tail call
@hidden:
        lda     #$FF            ; look the cell up again when it returns
        sta     hov_row
        lda     #0              ; the strip repaints whole when it returns
        sta     _verb_hover
@keep:  rts
; A = verb -> A = 0 (none), 1 (labelled verb), 2 (inventory row); X preserved
@part:  cmp     #1
        bcc     @p0
        cmp     #INV_VERB_FIRST
        lda     #1
        bcc     @p0
        cmp     #INV_VERB_FIRST+INV_ROWS
        bcs     @p0             ; the arrows 107/108 are labelled verbs (1)
        lda     #2
@p0:    rts
