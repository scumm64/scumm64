; dlg_cmd.s — the main loop's dialogue-command consumer.
;
; void dlg_cmd_tick(void): consume one VM dialogue command from the CMD
; channel ($CF8D cmd / $CF8E choice id / $CF8F msg id) and keep the menu state
; in step.  The channel is lossless: every VM-side writer (DIALOGUE_BEGIN/
; ADD/ADD_DYN/END) yields until CMD is 0 again, so at most one command arrives
; per tick.
;   1    DIALOGUE_BEGIN: dlg_mode on, options cleared; an arrow-driven rebuild
;        (dlg_keep_scroll) keeps dlg_scroll and the outgoing list on screen.
;   2/5  DIALOGUE_ADD / ADD_DYN: append one option (5: text from
;        STRING_LOAD_BUF into the slot's 64 B at DLG_DYN_TEXT_BASE).  A static
;        ADD with choice < 120 and msg = DLG_MSG_PAGE_UP/DOWN registers the
;        page-arrow verb instead (dialogue.h).
;   4    DIALOGUE_END: dlg_mode off, area cleared.
;   2 with choice >= 120 and msg DLG_MSG_REMOVE ($F9): take that choice out of
;        the menu again (GAME_INPUT_MENU: game/input_menu.s).
; Then: the owning script's slot died without END -> same teardown; an INPUT
; MENU (dlg_mode 2, game/input_menu.s) has no owner and is kept.  And the
; deferred repaint on the first frame with no command (dialogue.h dlg_dirty).

.include "game_limits.inc"

.export _dlg_cmd_tick, tab64
.import _dlg_clear_area, _vm_is_dlg_slot_active, _dlg_try_draw_options
.import vd_bit_masks
.importzp ptr1
.if GAME_INPUT_MENU
.import _input_menu_remove
.endif

VM_DIALOGUE_CMD        = $CF8D
VM_DIALOGUE_CHOICE_ID     = $CF8E
VM_DIALOGUE_MSG_ID        = $CF8F
DLG_MODE       = $02DA          ; dialogue.h DLG_STATE_BASE + 0
DLG_COUNT      = $02DB
DLG_CHOICE_IDS = $02DC          ; 6 B
DLG_MSG_IDS    = $02E2          ; 6 B
DLG_SELECTED   = $02E8
DLG_SCROLL     = $02E9
DLG_ROW_BASE = $0C18          ; 6 B
; KNOWN ALIAS (grandfathered in mem_alias_baseline.txt): the page
; verbs share $0304/$0305 with game_change_room.s PARAM_ROOM/PARAM_SX_LO and
; sit in the $0300-$033B loader-blob stomp zone.  Pre-existing (dialogue.h
; dlg_page_up_verb); needs a safe home.
DLG_PAGE_UP    = $0304
DLG_PAGE_DOWN  = $0305
DLG_DIRTY      = $19A0
DLG_KEEP_SCROLL = $19A1
STRING_LOAD_LEN = $16A9
STRING_LOAD_BUF = $16AA
DLG_DYN_TEXT_BASE = $FE00       ; 6 x 64 B (romcall.h)
MSGID_HI_FETCH = $CB42
DLG_MSGID_HI_BITS = $CB43
MSG_ID_DYNAMIC = $FE
MSG_PAGE_UP    = $FA
MSG_PAGE_DOWN  = $FB
MAX_CHOICES    = 6

.segment "CODE"

_dlg_cmd_tick:
        lda VM_DIALOGUE_CMD
        sta cmd
        cmp #1
        beq @begin
        cmp #2
        beq @add
        cmp #5
        beq @add
        cmp #4
        beq @end
        jmp @owner
@end:
        ; ---- 4: DIALOGUE_END.  dlg_dirty / dlg_keep_scroll are deliberately
        ; left alone: a pending repaint is a no-op once dlg_mode is 0, and
        ; BEGIN clears/consumes them before the next menu.
        lda #0
        sta VM_DIALOGUE_CMD
        sta DLG_COUNT
        jsr teardown
        jmp @owner

@begin: ; ---- 1: DIALOGUE_BEGIN
        lda #0
        sta VM_DIALOGUE_CMD
        sta DLG_COUNT
        sta DLG_DIRTY           ; nothing to repaint yet
        sta DLG_PAGE_UP         ; a fresh dialogue has no pages until the
        sta DLG_PAGE_DOWN       ;  owning script re-registers them
        sta DLG_MSGID_HI_BITS   ; SC_056 per-choice msg-id high bits
        lda #1
        sta DLG_MODE
        lda #$FF
        sta DLG_SELECTED        ; no option highlighted
        ldx #MAX_CHOICES-1      ; stale options AND their row map: options
@clr:   lda #0                  ;  arrive over several frames before the
        sta DLG_CHOICE_IDS,x    ;  deferred repaint rebuilds the map
        lda #$FF
        sta DLG_MSG_IDS,x
        sta DLG_ROW_BASE,x
        dex
        bpl @clr
        lda DLG_KEEP_SCROLL     ; a REBUILD (arrow): keep the scroll and the
        beq @fresh              ;  outgoing list on screen
        lda #0
        sta DLG_KEEP_SCROLL
        jmp @owner
@fresh: sta DLG_SCROLL          ; A = 0
        jsr _dlg_clear_area
        jmp @owner

@add:   ; ---- 2 / 5: DIALOGUE_ADD / ADD_DYN
        lda #0
        sta VM_DIALOGUE_CMD
        lda cmd
        cmp #2
        bne @opt
        lda VM_DIALOGUE_CHOICE_ID
        cmp #120
.if GAME_INPUT_MENU
        bcc @page
        jsr _input_menu_remove  ; C=1: it was a REMOVE, done
        bcc @opt
        jmp @owner
@page:
.else
        bcs @opt
.endif
        lda VM_DIALOGUE_MSG_ID
        cmp #MSG_PAGE_UP
        beq @pgup
        cmp #MSG_PAGE_DOWN
        bne @opt
        lda VM_DIALOGUE_CHOICE_ID
        sta DLG_PAGE_DOWN
        jmp @pgdirty
@pgup:  lda VM_DIALOGUE_CHOICE_ID
        sta DLG_PAGE_UP
@pgdirty:
        lda DLG_MODE            ; arrow glyph changed
        beq @owner
        sta DLG_DIRTY           ; A = dlg_mode != 0
        bne @owner              ; always
@opt:   lda DLG_MODE
        beq @owner
        ldx DLG_COUNT
        cpx #MAX_CHOICES
        bcs @owner
        lda cmd
        cmp #5
        bne @static
        ; dynamic text: slot * 64 into DLG_DYN_TEXT_BASE, NUL-terminated
        ; (OP_LOADSTR_LIT clamps to 95; MI1's longest line is ~62)
        txa
        lsr a
        lsr a
        ora #>DLG_DYN_TEXT_BASE ; $FE + slot/4 (slot < 6)
        sta ptr1+1
        lda tab64,x
        sta ptr1
        ldy #0
@cp:    cpy STRING_LOAD_LEN
        beq @nul
        lda STRING_LOAD_BUF,y
        sta (ptr1),y
        iny
        bne @cp
@nul:   lda #0
        sta (ptr1),y
        lda #MSG_ID_DYNAMIC
        bne @store              ; always
@static:
        lda MSGID_HI_FETCH      ; this choice's msg-id high bit (OP_MSGHI)
        and #1
        beq @nohi
        lda DLG_MSGID_HI_BITS
        ora vd_bit_masks,x
        sta DLG_MSGID_HI_BITS
@nohi:  lda #0
        sta MSGID_HI_FETCH
        lda VM_DIALOGUE_MSG_ID
@store: sta DLG_MSG_IDS,x
        lda VM_DIALOGUE_CHOICE_ID
        sta DLG_CHOICE_IDS,x
        inx
        stx DLG_COUNT
        lda #1
        sta DLG_DIRTY           ; deferred repaint

@owner: ; ---- the owning script's slot died without DIALOGUE_END
        lda DLG_MODE
        beq @repaint
.if GAME_INPUT_MENU
        cmp #2                  ; an input menu has no owner (input_menu.s)
        beq @repaint
.endif
        jsr _vm_is_dlg_slot_active
        tax
        bne @repaint
        jsr teardown
@repaint:
        ; ---- deferred repaint: first frame that consumed no command, after
        ; the teardowns so an ended menu is never painted back
        lda DLG_DIRTY
        beq @done
        lda cmd
        bne @done
        sta DLG_DIRTY           ; A = 0
        jmp _dlg_try_draw_options
@done:  rts

; dlg_mode off, nothing selected, scroll home, artwork back
teardown:
        lda #0
        sta DLG_MODE
        sta DLG_SCROLL
        lda #$FF
        sta DLG_SELECTED
        jmp _dlg_clear_area

tab64:  .byte $00, $40, $80, $C0, $00, $40
cmd:    .byte 0                 ; this tick's command (CODE, to spare HITAIL)
