; ui_sentence.s — the Indy3 personality's drawing routines (copied from pers/mi1): the sentence line
; (verb 100), the inventory window, verb_color and
; ui_verbs_changed (labels: game/verb_labels.s).
;
; Sentence line.  In Indy3 the sentence line is verb 100, and SC_016 sets
; its Name to the template
;     getVerb(Var[59]) " " getName(Var[60]) " " getVerb(Var[62]) " " getName(Var[61])
; (verb, first object, preposition verb 129..132, second object) whenever
; SC_004 / SC_020 change them; SC_096 places it at (0,144), left-aligned,
; colour 3.  Same template machinery as MI1's (pers/mi1/ui_sentence.s).  The template's label (game/verb_labels.s) holds the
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
VERB_FLAG_DIM = $04             ; text verbs: dimmed (ScummVM curmode 2)
GLOBALS = $CC20

SENT_VERB  = GAME_TV_SENTENCE_VERB   ; the game's sentence verb (game.json text_verb_ui)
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
        lda     VM_CUTSCENE_ACTIVE
        ora     _room_fullscreen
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
        lda     VERB_TABLE_HICOLOR+SENT_SLOT
        and     #$F0
        bne     @place                  ; saved (saveVerbs): a blank row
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
        ; ---- sent_line = spaces, sent_text placed at its column ----
@place: ldx     #LINE_COLS-1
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

; =============================================================================
; void ui_draw_inventory(void) — the inventory rows, from the verb table.
; Indy3's SC_096 New()s verbs 101..106 as name-var labels
; (Text(getName(Var[83+i])), VERB_FLAG_NAMEVAR) at SetXY(Var[68+i], Var[75+i])
; — SC_118 fills those with a 2 x 3 layout, x 0 / 168 and y 176 / 184 / 192
; — and SC_012 switches each On when its slot holds an object.  Each row is
; drawn at ITS OWN cell (X >> 3, Y >> 3), INV_COLS cells wide, padded with
; spaces so a shorter or vanished name clears its old cells; an Off row draws
; blank.  The arrows 107/108 are labelled verbs (ui_draw_verbs).
; =============================================================================
.import _obj_get_name, _ui_put_string, _verb_hover

INV_VERB     = GAME_TV_INV_FIRST_VERB
INV_SLOT     = GAME_VERB_SLOT(INV_VERB)
INV_ROWS     = GAME_TV_INV_ROWS   ; = VISIBLE_INV
INV_COLS     = GAME_TV_INV_COLS   ; cells per column (ui_click.s inv_at)
INV_COLOR    = 3                ; UI_INV_COLOR (blank rows)
NAMEVAR_ON   = $09              ; VERB_FLAG_NAMEVAR | VERB_FLAG_ON

.bss
dinv_row:       .res 1
dinv_str:       .res 2
inv_line:       .res INV_COLS+1

.segment "CODE"

_ui_draw_inventory:
        lda     VM_CUTSCENE_ACTIVE
        ora     _room_fullscreen
        beq     :+
        rts
:       lda     _ui_cmd_visible
        bne     :+
        rts
:       lda     #0
        sta     dinv_row
@row:   ldx     #INV_COLS-1             ; inv_line = INV_COLS spaces
        lda     #' '
:       sta     inv_line,x
        dex
        bpl     :-
        lda     #0
        sta     inv_line+INV_COLS
        ldx     dinv_row
        lda     VERB_TABLE_FLAGS+INV_SLOT,x
        and     #NAMEVAR_ON
        cmp     #NAMEVAR_ON
        bne     @blank
        lda     VERB_TABLE_HICOLOR+INV_SLOT,x
        and     #$F0                    ; saved (saveVerbs): hidden
        bne     @blank
        lda     #0              ; ptr1 = GLOBALS + 2 * var
        sta     ptr1+1
        lda     VERB_TABLE_TEXT+INV_SLOT,x
        asl     a
        rol     ptr1+1
        adc     #<GLOBALS       ; C = 0 after the rol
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
        sta     ptr1
        stx     ptr1+1
        ora     ptr1+1
        beq     @blank
        ldy     #0              ; copy up to INV_COLS chars
@cp:    lda     (ptr1),y
        beq     @copied
        sta     inv_line,y
        iny
        cpy     #INV_COLS
        bne     @cp
@copied:
        ldx     dinv_row        ; colour = verb_color(slot, verb)
        txa
        clc
        adc     #INV_SLOT
        jsr     pusha
        lda     dinv_row
        clc
        adc     #INV_VERB
        jsr     _verb_color
        jmp     @put
@blank: lda     #INV_COLOR
@put:   pha
        ldx     dinv_row        ; ui_put_string(Y >> 3, X >> 3, inv_line, colour)
        lda     VERB_TABLE_Y+INV_SLOT,x
        lsr     a
        lsr     a
        lsr     a
        jsr     pusha
        ldx     dinv_row
        lda     VERB_TABLE_X+INV_SLOT,x
        lsr     a
        lsr     a
        lsr     a
        jsr     pusha
        lda     #<inv_line
        ldx     #>inv_line
        jsr     pushax
        pla
        jsr     _ui_put_string
        inc     dinv_row
        lda     dinv_row
        cmp     #INV_ROWS
        bcs     @ret
        jmp     @row
@ret:   rts

; =============================================================================
; u8 __fastcall__ verb_color(u8 slot, u8 verb) — a verb's draw colour (step 4):
; its hi colour while it is under the cursor (verb_hover, ui_click.s —
; ScummVM drawVerb mode 1), else its own colour.  C64 indices: the converter
; maps SC_096's EGA ones.  A slot left at colour 0 falls back to the dim colour.  The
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
        and     #$0F                    ; high nibble = save id (OP_SAVE_VERBS)
        bne     @r
@own:   lda     VERB_TABLE_FLAGS,x
        and     #VERB_FLAG_DIM          ; dimmed (VerbOps Dim): the dim colour
        bne     @dim
        lda     VERB_TABLE_FLAGS,x
        lsr     a
        lsr     a
        lsr     a
        lsr     a
        bne     @r
@dim:   lda     VERB_UI_DIM_COLOR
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

GRID_SLOTS = GAME_VERB_LABEL_GRID   ; the grid's slots (contiguous from GAME_VERB_LABEL_SLOT0)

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
.if GAME_TV_SAVED_REPAINT
@bit:   lda     VERB_TABLE_HICOLOR+GAME_VERB_LABEL_SLOT0,x
        and     #$F0            ; saved (saveVerbs) = not shown
        beq     :+
        lda     #0
        beq     @bit1           ; always (A = 0: not On)
:       lda     VERB_TABLE_FLAGS+GAME_VERB_LABEL_SLOT0,x
@bit1:  lsr     a               ; C = On
.else
@bit:   lda     VERB_TABLE_FLAGS+GAME_VERB_LABEL_SLOT0,x
        lsr     a               ; C = On
.endif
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
        lda     VM_CUTSCENE_ACTIVE
        ora     DLG_MODE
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
        and     #8              ; VERB_DIRTY_LABEL
        beq     :+
        jmp     _ui_update_sentence     ; gates itself too
:       rts
