; ui_sentence.s — the MI1 personality's drawing routines: the sentence line
; (verb 100), the inventory window, verb_color and
; ui_verbs_changed (labels: game/verb_labels.s).
;
; Sentence line.  In MI1 the sentence line is verb 100, and SC_012
; sets its Name to the template
;     getVerb(Var[107]) " " getName(Var[108]) " " getVerb(Var[110]) " " getName(Var[109])
; (verb, first object, preposition verb 129..132, second object) whenever
; SC_023's hover or a click changes them; SC_022 places it at (160,144),
; centred, colour 3.  The template's label (game/verb_labels.s) holds the
; literal text and VERB_LABEL_GETVERB / GETNAME escapes; this renderer
; expands them against the vars at draw time, as ScummVM's drawVerb ->
; convertMessageToString does, and draws the line centred on the verb's X.
; The whole 40-column row is drawn in one call (spaces around the text), so
; a shorter sentence needs no separate clear and nothing flickers.
;
;   cutscene active, fullscreen room (fs_hover.s owns that) or
;   command UI hidden -> nothing.  Verb 100 Off -> a blank row.
;   getVerb(v): the label of verb Var[v] (verb_label_ptr; 0 = none -> "").
;   getName(v): obj_get_name(Var[v]) (0 -> ""); $FFFF is SC_004's cache-
;   invalidate sentinel, not an object, and also reads as "".

.export _ui_update_sentence, _ui_draw_inventory, _verb_color
.export _ui_verbs_changed

.import _bmptext_string, _obj_get_name, _ui_pad_line, _ui_draw_verbs
.import _verb_labels, _verb_label_ptr, _ui_cmd_visible, _room_fullscreen
.import pusha, pushax, popa
.importzp ptr1, tmp1, tmp2

.include "game_limits.inc"      ; GAME_VERB_LABEL*, GAME_VERB_SLOT, VERB_TABLE_*
VERB_LABEL_LEN = 16             ; game/ui.h
VERB_LABEL_GETVERB = $02        ; template escapes (game/verb_labels.s)
VERB_LABEL_GETNAME = $03

VM_CUTSCENE_ACTIVE = $CFA5      ; rom/romcall.h
DLG_MODE = $02DA                ; game/dialogue.h dlg_mode
OBJ_NAME_BUFFER = $03C0         ; rom/romcall.h (shared name buffer)
VERB_FLAG_ON = $01              ; rom/romcall.h
VERB_FLAG_CENTER = $02
PT_CENTRE = $20                 ; gfx/proptext.s: colour bit 5 = centred row
GLOBALS = $CC20

SENT_VERB  = 100                ; MI1's sentence verb (game fact, personality)
SENT_SLOT  = GAME_VERB_SLOT(SENT_VERB)
SENT_LABEL = GAME_VERB_LABEL(SENT_VERB)
LINE_COLS  = 40

.bss
sent_line:      .res LINE_COLS+1        ; the drawn row
sent_text:      .res LINE_COLS+1        ; the expanded template
sent_len:       .res 1
sent_src:       .res 2                  ; template being expanded
sent_si:        .res 1                  ; index into it

.segment "CODE"

_ui_update_sentence:
.if GAME_UI_STRIP_VERBS
        lda     _room_fullscreen        ; a cutscene keeps the line (SC_018)
.else
        lda     VM_CUTSCENE_ACTIVE
        ora     _room_fullscreen
.endif
        beq     :+
        rts
:       lda     _ui_cmd_visible
        bne     :+
        rts
:       lda     #0
        sta     sent_len
        lda     VERB_TABLE_FLAGS+SENT_SLOT
        and     #VERB_FLAG_ON
        beq     @place                  ; Off: a blank row
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR+SENT_SLOT
        and     #$F0
        bne     @place                  ; saved (saveVerbs): a blank row
.endif
        ; ---- expand verb 100's template into sent_text ----
        lda     #<(_verb_labels + SENT_LABEL*VERB_LABEL_LEN)
        sta     sent_src
        lda     #>(_verb_labels + SENT_LABEL*VERB_LABEL_LEN)
        sta     sent_src+1
        lda     #0
        sta     sent_si
@tpl:   jsr     src_byte
        beq     @place
        cmp     #VERB_LABEL_GETNAME+1
        bcs     @lit
        cmp     #VERB_LABEL_GETVERB
        bcc     @lit
        pha                             ; escape kind
        jsr     src_byte                ; its var index -> A/X = Var[] (16-bit)
        jsr     read_var
        sta     tmp1
        pla
        cmp     #VERB_LABEL_GETVERB
        bne     @name
        txa                             ; getVerb: verbs are < 256
        bne     @tpl
        lda     tmp1
        beq     @tpl
        jsr     _verb_label_ptr         ; A/X = label, 0 = none
        jmp     @app
@name:  lda     tmp1                    ; getName: Var[] lo
        cpx     #$FF                    ; $FFFF sentinel -> ""
        bne     :+
        cmp     #$FF
        beq     @tpl
:       stx     tmp2
        ora     tmp2
        beq     @tpl                    ; object 0 -> ""
        lda     tmp1
        ldx     tmp2
        jsr     _obj_get_name           ; A/X = name, 0 = none
@app:   jsr     append
        jmp     @tpl
@lit:   jsr     put_char
        jmp     @tpl
@place:
.if GAME_UI_FONT
        ; Proportional font: its space is 2 fat px, not a cell, so space
        ; padding cannot place the text.  A centred line goes to the renderer
        ; as the bare text with PT_CENTRE: centred by drawn width on X, the
        ; rest of the row blanked in the same pass (gfx/proptext.s
        ; prop_centre).
        lda     VERB_TABLE_FLAGS+SENT_SLOT
        and     #VERB_FLAG_CENTER
        beq     @pad
        ldx     sent_len
        lda     #0
        sta     sent_text,x
        lda     VERB_TABLE_X+SENT_SLOT  ; centre column = X >> 3
        lsr     a
        lsr     a
        lsr     a
        jsr     pusha
        lda     VERB_TABLE_Y+SENT_SLOT
        lsr     a
        lsr     a
        lsr     a
        jsr     pusha
        lda     #<sent_text
        ldx     #>sent_text
        jsr     pushax
        lda     #SENT_SLOT
        jsr     pusha
        lda     #SENT_VERB
        jsr     _verb_color
        ora     #PT_CENTRE
        jmp     _bmptext_string         ; tail call
@pad:
.endif
        ; ---- sent_line = spaces, sent_text placed at its column ----
        ldx     #LINE_COLS-1
        lda     #' '
:       sta     sent_line,x
        dex
        bpl     :-
        lda     #0
        sta     sent_line+LINE_COLS
        lda     VERB_TABLE_X+SENT_SLOT  ; column = X >> 3 (- len/2 if centred)
        lsr     a
        lsr     a
        lsr     a
        sta     tmp1
        lda     VERB_TABLE_FLAGS+SENT_SLOT
        and     #VERB_FLAG_CENTER
        beq     @col
        lda     sent_len
        lsr     a
        sta     tmp2
        lda     tmp1
        sec
        sbc     tmp2
        bcs     :+
        lda     #0                      ; clamp at the left edge
:       sta     tmp1
@col:   ldx     tmp1
        ldy     #0
@cp:    cpy     sent_len
        bcs     @draw
        cpx     #LINE_COLS
        bcs     @draw                   ; clip at the right edge
        lda     sent_text,y
        sta     sent_line,x
        inx
        iny
        bne     @cp
@draw:  lda     #0                      ; bmptext_string(0, row, line, colour)
        jsr     pusha
        lda     VERB_TABLE_Y+SENT_SLOT
        lsr     a
        lsr     a
        lsr     a
        jsr     pusha
        lda     #<sent_line
        ldx     #>sent_line
        jsr     pushax
        lda     #SENT_SLOT
        jsr     pusha
        lda     #SENT_VERB
        jsr     _verb_color
        jmp     _bmptext_string         ; tail call

; A = next template byte (Z set at the end); advances sent_si.
src_byte:
        lda     sent_src
        sta     ptr1
        lda     sent_src+1
        sta     ptr1+1
        ldy     sent_si
        inc     sent_si
        lda     (ptr1),y
        rts

; A = var index -> A/X = Var[index] (16-bit).
read_var:
        ldx     #0
        stx     ptr1+1
        asl     a
        rol     ptr1+1
        adc     #<GLOBALS               ; C = 0 after the rol
        sta     ptr1
        lda     ptr1+1
        adc     #>GLOBALS
        sta     ptr1+1
        ldy     #1
        lda     (ptr1),y
        tax
        dey
        lda     (ptr1),y
        rts

; append the string at A/X (0 = none) to sent_text, skipping a nested
; template's escape pairs (a label used by getVerb is plain text).
append:
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        beq     @r
        ldy     #0
@l:     lda     (ptr1),y
        beq     @r
        cmp     #VERB_LABEL_GETNAME+1
        bcs     @c
        cmp     #VERB_LABEL_GETVERB
        bcc     @c
        iny                             ; skip the escape's operand
        bne     @n
@c:     jsr     put_char
@n:     iny
        bne     @l
@r:     rts

; sent_text[sent_len++] = A while it fits.  Keeps Y.
put_char:
        ldx     sent_len
        cpx     #LINE_COLS
        bcs     :+
        sta     sent_text,x
        inc     sent_len
:       rts

;; =============================================================================
; ui_draw_inventory — the inventory window, drawn from the inventory verbs
; SC_009 lays out (was C in ui_pers.c).
;   rows 0..5 = verbs 101..106: On + NAMEVAR -> the name of the object in
;   Var[TEXT], in the verb's colour (hi colour under the cursor, verb_color),
;   at INV_COL; the row is cleared after the cells the name took.
;   Cells 22-23 = the scroll arrows 107 (rows 0-2) / 108 (rows 3-5) when On:
;   the original's own glyph art.  SC_022 names verb 107 "\1\2 / \5\6 /
;   \7\8" and 108 "\9\10 / \5\6 / \3\4" in charset 1 (three lines, two
;   pieces each); the UI font carries those pieces at $11-$1A
;   (gfx/proptext.s), and the original draws them between the verbs
;   and the inventory, as here.
; SCUMM64 geometry: one column at INV_COL, rows 19..24 (the original's 2x3 grid
; does not fit 40 cells).
; =============================================================================
.import _obj_get_name, _bmptext_string, _ui_pad_line
.import _verb_hover

INV_COL      = 25               ; names: cells 25..39
ARROW_COL    = 22               ; arrows: cells 22-23
INV_ROW      = 19               ; UI_VERB_ROW
INV_ROWS     = 6                ; VISIBLE_INV
INV_COLOR    = 3                ; UI_INV_COLOR (blank cells)
INV_VERB     = 101
INV_SLOT     = GAME_VERB_SLOT(INV_VERB)
UP_VERB      = 107
DOWN_VERB    = 108
NAMEVAR_ON   = $09              ; VERB_FLAG_NAMEVAR | VERB_FLAG_ON

.bss
dinv_row:       .res 1
dinv_str:       .res 2

.rodata
; one row of an arrow = two glyph pieces; rows 0-2 up (107), 3-5 down (108)
arrow_rows:
        .byte $11,$12,0, $15,$16,0, $17,$18,0     ; up:   /\  ||  \/ foot
        .byte $19,$1A,0, $15,$16,0, $13,$14,0     ; down: top  ||  \/
arrow_blank:
        .byte " "," ",0

.segment "CODE"

_ui_draw_inventory:
.if GAME_UI_STRIP_VERBS
        lda     _room_fullscreen        ; a cutscene keeps the window (SC_018)
.else
        lda     VM_CUTSCENE_ACTIVE
        ora     _room_fullscreen
.endif
        beq     :+
        rts
:       lda     _ui_cmd_visible
        bne     :+
        rts
:       lda     #0
        sta     dinv_row
@row:   ldx     dinv_row
        lda     VERB_TABLE_FLAGS+INV_SLOT,x
        and     #NAMEVAR_ON
        cmp     #NAMEVAR_ON
        bne     @empty
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR+INV_SLOT,x
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @empty
.endif
        lda     #0              ; ptr1 = GLOBALS + 2 * var
        sta     ptr1+1
        lda     VERB_TABLE_TEXT+INV_SLOT,x
        asl     a
        rol     ptr1+1
        adc     #<GLOBALS       ; C = 0 (var < 128... or the rol cleared it)
        sta     ptr1
        lda     ptr1+1
        adc     #>GLOBALS
        sta     ptr1+1
        ldy     #1
        lda     (ptr1),y
        tax
        dey
        lda     (ptr1),y
        jsr     _obj_get_name   ; A/X = name, 0 = none
        sta     dinv_str
        stx     dinv_str+1
        ora     dinv_str+1
        beq     @empty
        lda     #INV_COL        ; bmptext_string(INV_COL, row, name, colour)
        jsr     pusha
        jsr     push_row
        lda     dinv_str
        ldx     dinv_str+1
        jsr     pushax
        lda     dinv_row
        clc
        adc     #INV_SLOT
        jsr     pusha
        lda     dinv_row
        clc
        adc     #INV_VERB
        jsr     _verb_color
        jsr     _bmptext_string ; A = cells written (proptext's cell contract)
        clc
        adc     #INV_COL        ; clear the rest of the row
        bne     @clear          ; always
@empty: lda     #INV_COL
@clear: pha
        jsr     push_row
        pla
        jsr     pusha
        lda     #INV_COLOR
        jsr     _ui_pad_line    ; [start, 39]
        ; the arrow piece of this row (or blanks)
        lda     #ARROW_COL
        jsr     pusha
        jsr     push_row
        lda     dinv_row
        cmp     #3
        ldx     #GAME_VERB_SLOT(UP_VERB)
        ldy     #UP_VERB
        bcc     :+
        ldx     #GAME_VERB_SLOT(DOWN_VERB)
        ldy     #DOWN_VERB
:       sty     tmp1
        lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_ON
        beq     @blank
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR,x
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @blank
.endif
        txa
        pha                     ; slot, for verb_color
        lda     dinv_row        ; arrow_rows + 3 * row
        asl     a
        adc     dinv_row        ; C = 0 (row < 6)
        adc     #<arrow_rows
        tay
        lda     #>arrow_rows
        adc     #0
        tax
        tya
        jsr     pushax
        pla
        jsr     pusha
        lda     tmp1            ; colour = verb_color(slot, verb)
        jsr     _verb_color
        jmp     @put
@blank: lda     #<arrow_blank
        ldx     #>arrow_blank
        jsr     pushax
        lda     #INV_COLOR
@put:   jsr     _bmptext_string
        inc     dinv_row
        lda     dinv_row
        cmp     #INV_ROWS
        bcs     @ret
        jmp     @row
@ret:   rts

push_row:
        lda     dinv_row
        clc
        adc     #INV_ROW
        jmp     pusha           ; tail call

; =============================================================================
; u8 __fastcall__ verb_color(u8 slot, u8 verb) — a verb's draw colour (step 4):
; its hi colour while it is under the cursor (verb_hover, ui_click.s —
; ScummVM drawVerb mode 1), else its own colour, which SC_023 changes to light
; the hovered object's default verb.  C64 indices: the converter maps SC_022's
; EGA ones.  A slot left at colour 0 falls back to the dim colour.  The
; selected verb is not highlighted: the sentence line shows it, as in the
; original.  A = verb, slot on the C stack.  HICODE: main loop only.
; =============================================================================
VERB_UI_DIM_COLOR = $1538       ; rom/romcall.h

.segment "HICODE"

_verb_color:
        sta     tmp1            ; verb
        jsr     popa
        tax                     ; slot
        lda     tmp1
        cmp     _verb_hover
        bne     @own
        lda     VERB_TABLE_HICOLOR,x
.if GAME_VERB_SAVE_RESTORE
        and     #$0F                    ; high nibble = save id (OP_SAVE_VERBS)
.endif
        bne     @r
@own:   lda     VERB_TABLE_FLAGS,x
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        bne     @r
        lda     VERB_UI_DIM_COLOR
@r:     rts

; =============================================================================
; void __fastcall__ ui_verbs_changed(u8 what) — the verb table changed
; (main_loop.s, romcall.h VERB_DIRTY bits; personality contract):
;   VERB_DIRTY_SHOWN  — a grid verb switched on or off needs its cells
;     cleared, so then the whole strip is redrawn (room 42's game-over gag
;     hides six verbs; SC_022 turns the grid on while the strip is still
;     hidden); otherwise the inventory window repaints in place.
;   VERB_DIRTY_GRIDLABEL — a grid verb's label changed (SC_022 at boot,
;     room 42's gag): the old text may be longer, so the whole strip redraws.
;   VERB_DIRTY_COLOUR — a script recoloured a verb (SC_023 lights the hovered
;     object's default verb): the grid repaints.
;   VERB_DIRTY_LABEL  — another label changed (SC_012 rewrites the sentence
;     verb 100 on every hover change; the prepositions): the sentence line.
; =============================================================================
.import _ui_draw, _ui_draw_verbs

GRID_SLOTS = 12                 ; slots 0..11 = verbs 1..12 (ui_pers.c)

.bss
vc_what:        .res 1
grid_shown:     .res 2          ; On bits of the grid slots, last seen

.segment "CODE"

_ui_verbs_changed:
        sta     vc_what
        and     #(2|4)          ; VERB_DIRTY_SHOWN | VERB_DIRTY_GRIDLABEL
        beq     @colour
        lda     #0
        sta     tmp1
        sta     tmp2
        ldx     #GRID_SLOTS-1
@bit:
.if GAME_VERB_SAVE_RESTORE
        lda     VERB_TABLE_HICOLOR,x
        cmp     #$10            ; C = saved (save id in the high nibble)
        lda     VERB_TABLE_FLAGS,x
        bcc     :+
        lda     #0              ; a saved verb counts as Off
:
.else
        lda     VERB_TABLE_FLAGS,x
.endif
        lsr     a               ; C = shown
        rol     tmp1
        rol     tmp2
        dex
        bpl     @bit
        lda     vc_what
        and     #4              ; a grid label changed: redraw whole
        bne     @grid
        lda     tmp1
        cmp     grid_shown
        bne     @grid
        lda     tmp2
        cmp     grid_shown+1
        beq     @inv
@grid:  lda     tmp1
        sta     grid_shown
        lda     tmp2
        sta     grid_shown+1
.if GAME_UI_STRIP_VERBS
        lda     DLG_MODE        ; a cutscene keeps the strip (SC_018)
.else
        lda     VM_CUTSCENE_ACTIVE
        ora     DLG_MODE
.endif
        ora     _room_fullscreen
        bne     @inv
        lda     _ui_cmd_visible
        beq     @inv
        jmp     _ui_draw        ; whole strip (covers a colour change too)
@inv:   jsr     _ui_draw_inventory
@colour:
        lda     vc_what
        lsr     a               ; VERB_DIRTY_COLOUR
        bcc     :+
        jsr     _ui_draw_verbs  ; gates itself on a hidden strip
:       lda     vc_what
        and     #(8|1)          ; VERB_DIRTY_LABEL, or COLOUR: the line is
        beq     :+              ;  drawn in verb 100's colour (LS_218 flashes it)
        jmp     _ui_update_sentence     ; gates itself too
:       rts
