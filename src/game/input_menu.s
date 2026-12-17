; input_menu.s — the engine side of an INPUT MENU (dlg_mode 2), HICODE.
;
; An input menu is a dialogue-choice menu that no script waits on: its
; choices are plain verbs of the room's input script (VAR_VERB_SCRIPT), which
; the room turns On and Off itself.  That is SCUMM's own model (ScummVM
; checkExecVerbs -> runInputScript(kVerbClickArea, verb)); SCUMM64's menu only
; draws them.  MI2's card drawer (room 32) is the one case: its entry script
; builds "different drawer / had it", then ends, and LS_200 takes both the
; card clicks and the choices.
;
;   converter   scumm2mi64/ls.py _room_input_menu: an ADD with choice 0 right
;               after the BEGIN marks the menu; a choice verb's VerbOps On is
;               an ADD, its Off an ADD with msg DLG_MSG_REMOVE ($F9).
;   VM          vm/vm_rom.c OP_DIALOGUE_ADD: the marker sets dlg_mode 2 and
;               drops the owner slot.
;   room load   game/roomload_rom.c: dlg_mode 2 -> 1 (ownerless), which
;               dlg_cmd.s tears down on its next tick.
;   main loop   dlg_cmd.s keeps a mode-2 menu up and hands a REMOVE to
;               input_menu_remove; handle_input.s hands clicks to
;               input_menu_click.
;
; All of it is compiled in by GAME_INPUT_MENU (game.json dialect
; "input_menu").  HICODE: reached only from the main loop (dlg_cmd_tick,
; handle_input), never ROM-side or from an IRQ — c64_4000.cfg's rule.

.include "game_limits.inc"

.if GAME_INPUT_MENU

.export _input_menu_remove, _input_menu_click
.import _ui_send_scumm_input, _ui_scene_click, _room_y_max
.import pusha, pushax
.import tab64                           ; dlg_cmd.s
.importzp ptr1, ptr2

VM_DIALOGUE_CHOICE_ID = $CF8E
VM_DIALOGUE_MSG_ID    = $CF8F
DLG_COUNT       = $02DB                 ; dialogue.h DLG_STATE_BASE + 1
DLG_CHOICE_IDS  = $02DC                 ; 6 B
DLG_MSG_IDS     = $02E2                 ; 6 B
DLG_SELECTED    = $02E8
DLG_DIRTY       = $19A0
DLG_DYN_TEXT_BASE = $FE00               ; 6 x 64 B (romcall.h)
MSG_ID_DYNAMIC  = $FE
MSG_REMOVE      = $F9                   ; scumm2mi64/util.py DLG_MSG_REMOVE
CURSOR_Y        = $1BE6                 ; romcall.h CURSOR_Y_ADDR (int)
RASTER_BITMAP_START = 50                ; as handle_input.s

.segment "HICODE"

; input_menu_remove — dlg_cmd_tick, on an ADD (cmd 2) of a verb (choice
; >= 120).  Out: C=1 when it was a REMOVE (handled), C=0 for an ordinary add.
; A REMOVE drops choice VM_DIALOGUE_CHOICE_ID from the menu (absent:
; nothing), closing the gap: ids, msg ids and, for a dynamic-text option, its
; 64 B text slot move down one; deferred repaint.  DLG_MSGID_HI_BITS, which
; only SC_056-style oversized dialogue scripts set, is not shifted.
_input_menu_remove:
        lda VM_DIALOGUE_MSG_ID
        cmp #MSG_REMOVE
        beq :+
        clc
        rts
:       ldx #0
@find:  cpx DLG_COUNT
        bcs @done                       ; not in the menu (C=1)
        lda DLG_CHOICE_IDS,x
        cmp VM_DIALOGUE_CHOICE_ID
        beq @shift
        inx
        bne @find                       ; always
@shift: inx
        cpx DLG_COUNT
        bcs @last
        lda DLG_CHOICE_IDS,x
        sta DLG_CHOICE_IDS-1,x
        lda DLG_MSG_IDS,x
        sta DLG_MSG_IDS-1,x
        cmp #MSG_ID_DYNAMIC
        bne @shift
        ; slot x's 64 B text -> slot x-1 (ptr2 = slot x, ptr1 = slot x-1)
        txa
        lsr a
        lsr a
        ora #>DLG_DYN_TEXT_BASE
        sta ptr2+1
        lda tab64,x
        sta ptr2
        sec
        sbc #$40
        sta ptr1
        lda ptr2+1
        sbc #0
        sta ptr1+1
        ldy #63
@cp64:  lda (ptr2),y
        sta (ptr1),y
        dey
        bpl @cp64
        bmi @shift                      ; always
@last:  dec DLG_COUNT
        lda #$FF
        sta DLG_SELECTED                ; rows move: nothing highlighted
        lda #1
        sta DLG_DIRTY
        sec
@done:  rts

; input_menu_click — handle_input, on a click in an input menu that the arrow
; test did not take.  A choice is a verb click for the input script, as
; SCUMM's checkExecVerbs sends one: ui_send_scumm_input(1, verb, 1).  Else a
; click in the room (screen y <= room_y_max, as handle_input.s tests it) is a scene
; click (cards, drawer tabs).
_input_menu_click:
        ldx DLG_SELECTED
        cpx DLG_COUNT                   ; $FF or past the end: no choice
        bcs @room
        lda #1
        jsr pusha
        ldx DLG_SELECTED
        lda DLG_CHOICE_IDS,x
        ldx #0
        jsr pushax
        lda #1
        jmp _ui_send_scumm_input        ; tail call
@room:  lda CURSOR_Y
        sec
        sbc #RASTER_BITMAP_START
        tax
        lda CURSOR_Y+1
        sbc #0
        bmi @scene                      ; above the view
        bne @rts
        cpx _room_y_max
        beq @scene
        bcs @rts
@scene: jmp _ui_scene_click             ; tail call
@rts:   rts

.endif
