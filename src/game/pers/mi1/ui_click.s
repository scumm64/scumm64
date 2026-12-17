; ui_handle_click.s — hand-asm conversion of ui.c:ui_handle_click()
;
; MAIN RAM reclaim.  This was a "pathological" cc65 target: 9 local
; variables of 16-bit coordinate math + signed shifts, so cc65 spilled almost
; everything to the software stack (ldaxysp/staxysp/pushwysp frame traffic).
; Hand-asm keeps it all in ZP.  External calls (ui_set_verb,
; ui_send_scumm_input, ui_commit_inv_click) occur ONLY at terminal branches
; (call-then-return in the C), so they become tail JMPs — no cross-call state
; to preserve, and the body is effectively a leaf.
;
; Click dispatch (exact C semantics):
;   screen = (sprite_x-24, sprite_y-50); if screen_y < 144 (signed) -> ignore.
;   char_col = screen_x>>3 (arith), char_row = screen_y>>3 (arith).
;   verbs      : verb_at(col, row) -> ui_set_verb(verb) — the On verb whose
;                label covers the cell, from the verb table SC_022 fills
;                (game/verb_labels.s; ScummVM findVerbAtPos).
;   inventory  : row 19..24 — the inventory VERBS SC_009 lays out:
;       cols 22-23 (scroll arrows, 2x3 cells each): rows 19-21 & verb 107
;                shown, or rows 22-24 & verb 108 shown ->
;                ui_send_scumm_input(1, 107|108, 1): SC_004 moves Var[118]
;                and chains SC_009, which refills the window.
;       col >= 25: if verb 101+row shown -> ui_commit_inv_click(row-19).
;
; The cell -> verb mapping (cell_verb) is shared with ui_hover_poll, which
; highlights the verb under the cursor every frame (step 4, ScummVM
; handleMouseOver -> verbMouseOver(findVerbAtPos)).

.export _ui_handle_click, _ui_hover_poll, _verb_hover

.importzp ptr1, ptr2, tmp1, tmp2, tmp3, tmp4
.import popax
.import verb_at                  ; game/verb_labels.s
.import _ui_set_verb, _ui_send_scumm_input
.import _ui_commit_inv_click
.import _ui_draw_verbs, _ui_draw_inventory, _ui_cmd_visible, _room_fullscreen
.import pusha, pushax

.include "game_limits.inc"      ; GAME_VERB_SLOT, VERB_TABLE_FLAGS, GS_CURSORSTATE_ADDR
VERB_FLAG_ON = $01              ; rom/romcall.h
; MI1's inventory verbs (game facts, legal in the personality).
INV_VERB_FIRST = 101                    ; rows 0..5 = verbs 101..106
INV_VERB_SLOT  = GAME_VERB_SLOT(INV_VERB_FIRST)
INV_UP_VERB    = 107
INV_DOWN_VERB  = 108

; layout constants (UI grid geometry — mirror ui.h, not game-script ids)
SENT_Y_MIN  = 144      ; UI_SENTENCE_ROW(18) * 8
VERB_ROW    = 19       ; UI_VERB_ROW
; VISIBLE_INV comes from game_limits.inc
INV_COL     = 25       ; pers/mi1/ui_sentence.s INV_COL
ARROW_COL   = 22       ; ... ARROW_COL: the arrows take cells 22-23

VM_CUTSCENE_ACTIVE = $CFA5      ; rom/romcall.h
DLG_MODE           = $02DA      ; game/dialogue.h dlg_mode
CURSOR_X_ADDR      = $1BE4      ; rom/romcall.h (int)
CURSOR_Y_ADDR      = $1BE6

; ZP scratch.  sx/sy hold the cursor's sprite position, then (cursor_cell)
; the character cell: low bytes = char_col / char_row.  verb_at preserves them.
sx   = ptr1
sy   = ptr2

.bss
_verb_hover:    .res 1          ; verb under the cursor, drawn in its hicolor
hov_col:        .res 1          ; cell last looked up (skip the scan while
hov_row:        .res 1          ;  the cursor rests; $FF = none)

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
        cmp     #INV_VERB_FIRST
        bcs     :+
        jmp     _ui_set_verb    ; a grid verb (tail call, A = verb)
:       cmp     #INV_UP_VERB
        bcs     @arrow
        sbc     #INV_VERB_FIRST-1       ; C=0 here: A - 101 = inventory row
        jmp     _ui_commit_inv_click    ; tail call
@arrow: sta     tmp4            ; ui_send_scumm_input(area 1, code = verb, mode 1):
        lda     #1              ; SC_004 moves Var[118] and chains SC_009
        jsr     pusha
        lda     tmp4
        ldx     #0
        jsr     pushax
        lda     #1
        jmp     _ui_send_scumm_input    ; tail call
@ret:   rts

; ---- cursor_cell: sprite (sx, sy) -> character cell in sx/sy low bytes ----
; C=1 when the point is above the UI strip (screen_y < 144, signed).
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

;; ---- cell_verb: the On verb under cell (sx, sy) -> A (Z set when none) ----
;   a labelled verb whose text covers the cell (verb_at, step 3), else the
;   inventory window (rows 19..24): cells 22-23 hold the arrows 107 (rows
;   0-2) / 108 (rows 3-5), cells 25.. verb 101 + row.
cell_verb:
        lda     sx
        ldx     sy
        jsr     verb_at
        bne     @r
        lda     sy
        sec
        sbc     #VERB_ROW
        cmp     #VISIBLE_INV
        bcs     @none           ; row outside 19..24
        sta     tmp3            ; inventory row
        lda     sx
        cmp     #INV_COL
        bcs     @row
        cmp     #ARROW_COL
        bcc     @none
        cmp     #ARROW_COL+2
        bcs     @none
        lda     tmp3            ; an arrow cell
        cmp     #3
        bcs     :+
        ldx     #GAME_VERB_SLOT(INV_UP_VERB)
        lda     #INV_UP_VERB
        bne     @shown          ; always
:       ldx     #GAME_VERB_SLOT(INV_DOWN_VERB)
        lda     #INV_DOWN_VERB
        bne     @shown          ; always
@row:   lda     tmp3
        tax
        clc
        adc     #INV_VERB_FIRST
        pha
        txa
        clc
        adc     #INV_VERB_SLOT
        tax
        pla
@shown: tay                     ; Y = verb ; shown only when On
        lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_ON
        beq     @none
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR,x
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @none
.endif
        tya
        rts
@none:  lda     #0
@r:     rts

; =============================================================================
; void ui_hover_poll(void) — every frame (main_loop.s): draw the verb under the
; cursor in its hi colour, put the previous one back (ScummVM handleMouseOver:
; only while the cursor is shown).  The grid and the inventory repaint only
; on a change, and only the one that holds the old or new verb.
; =============================================================================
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
        ; repaint: bit 0 = the grid, bit 1 = the inventory window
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
; A = verb -> A = 0 (none), 1 (grid verb), 2 (inventory verb); X preserved
@part:  cmp     #1
        bcc     @p0
        cmp     #INV_VERB_FIRST
        lda     #1
        bcc     @p0
        lda     #2
@p0:    rts
