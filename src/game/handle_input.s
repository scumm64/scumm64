; handle_input.s — void handle_input(void), once per main-loop pass
; (game/main_loop.s).  Earlier history is in git (game.c before 2026-11-20).
;
; Order of work, as the C did it:
;   1. mirror the cursor into the SCUMM mouse globals (every pass)
;   2. CURSORSTATE / USERPUT interactive-play invariant
;   3. apply an OP_SETSCREEN request (room_fullscreen, room_y_max)
;   4. debug-agent keys (game/dbg_keys.s), SPACE = cutscene skip
;   5. consume the IRQ's sticky click edge
;   6. plain cutscene: block; cutscene + override: a click clears the line
;   7. dialogue menu (dlg_mode != 0): hover recolour, arrows, choice click
;   8. normal play: cursor sprite on/off, click dispatch, keys
;
; One deliberate difference from the C: the dialogue row/column and the
; UI-area test use the screen coordinates stored in step 1 (VAR_MOUSE_X/Y)
; instead of re-reading cursor_x/cursor_y, which the IRQ may have moved a
; few hundred cycles later.  ui_handle_click still gets the live cursor.
;
; Main loop only (never ROM-side, never an IRQ).  Scratch bytes live in
; CODE (MAIN), to spare HIRAM BSS on MI1.

.export _handle_input
.import _room_fullscreen, _room_y_max
.import _dbg_key_hook, _bmptext_clear, _rom_conv_recolor_option
.import _ui_commit_scene_click
.import _ui_handle_click, _ui_scene_click
.import pusha, pushax
.include "game_limits.inc"
.if GAME_DIALOGUE_MENU
.import _dlg_try_draw_options, _ui_commit_dialogue_page, _ui_commit_dialogue_choice
.endif
.if GAME_XNPC
.import xn_ptr_show, xn_ptr_off   ; game/npc_extra.s
.endif
.if GAME_INPUT_MENU
.import _input_menu_click
.endif
.if GAME_KEY_INPUT
.import _ui_poll_keys
.endif

CURSOR_X          = $1BE4       ; int (romcall.h CURSOR_X_ADDR)
CURSOR_Y          = $1BE6       ; int
INPUT_CLICK_PENDING = $1BE2     ; sticky fire edge (snd/snd_irq.s sets it)
SCROLL_X          = $CFEA       ; u16
VM_SETSCREEN_REQ  = $1539       ; $FF = no request
VM_CUTSCENE_ACTIVE = $CFA5
VM_OVERRIDE_ACTIVE = $CFA6
VM_SKIP_REQUESTED = $CFA9
VM_DIALOGUE_CMD   = $CF8D
VIC_SPR_ENABLE    = $D015
CIA1_PRB          = $DC01
; SCUMM v4 VAR_MOUSE_X/Y (gids 44/45) and the VAR_VIRT_MOUSE_X/Y mirrors
GLOBALS_BASE      = $CC20
VAR_MOUSE_X       = GLOBALS_BASE + 2*44
VAR_MOUSE_Y       = GLOBALS_BASE + 2*45
VAR_VIRT_MOUSE_X  = GLOBALS_BASE + 2*GS_VIRT_MOUSE_X_SLOT
VAR_VIRT_MOUSE_Y  = GLOBALS_BASE + 2*GS_VIRT_MOUSE_Y_SLOT
; dialogue.h
DLG_MODE          = $02DA
DLG_COUNT         = $02DB
DLG_SELECTED      = $02E8
DLG_SCROLL        = $02E9
DLG_HAS_MORE      = $02EB
DLG_ROW_BASE      = $0C18       ; dlg_row_to_option[6]
DLG_DIRTY         = $19A0
DLG_PAGE_UP       = $0304
DLG_PAGE_DOWN     = $0305
COLOR_OPTION_NORMAL = 15
COLOR_OPTION_HILITE = 1
; ui.h / game.c
UI_VERB_ROW       = 19
GAME_HEIGHT       = 144
RASTER_BITMAP_START = 50
.if GAME_UI_FONT
DLG_UP_LAST_ROW   = UI_VERB_ROW + 2     ; arrows: the 2x3 glyphs in cells 0-1
DLG_DOWN_FIRST_ROW = UI_VERB_ROW + 3
.else
DLG_UP_LAST_ROW   = UI_VERB_ROW         ; arrows: col 38-39, first/last row
DLG_DOWN_FIRST_ROW = 23
.endif

.segment "CODE"

_handle_input:
        ; ---- 1. SCUMM mouse globals.  Full-res SCUMM X = (cursor_x - 24)
        ; + 2*scroll_x; Y is screen-relative.  VAR_VIRT_MOUSE_X/Y are
        ; remapped per game (game.json global_space.mouse_mirror) because
        ; Var[20]/[21] are SCUMM64's startScript arg slots.  VAR_MOUSE_X/Y are
        ; MI1 EGA v4 gids 44/45 (not v5's 42/43).
        lda CURSOR_X
        sec
        sbc #24
        sta VAR_MOUSE_X
        lda CURSOR_X+1
        sbc #0
        sta VAR_MOUSE_X+1
        lda SCROLL_X
        asl a
        tax
        lda SCROLL_X+1
        rol a
        tay
        txa
        clc
        adc VAR_MOUSE_X
        sta VAR_VIRT_MOUSE_X
        tya
        adc VAR_MOUSE_X+1
        sta VAR_VIRT_MOUSE_X+1
        lda CURSOR_Y
        sec
        sbc #RASTER_BITMAP_START
        sta VAR_MOUSE_Y
        sta VAR_VIRT_MOUSE_Y
        lda CURSOR_Y+1
        sbc #0
        sta VAR_MOUSE_Y+1
        sta VAR_VIRT_MOUSE_Y+1

        ; ---- 2. CURSORSTATE interactive-play invariant (ScummVM "not in a
        ; cutscene => cursor active").  A cutscene's CursorSoftOff is not
        ; always paired by a SoftOn (MI1's intro leaves one unmatched), so
        ; Var[52] nets to <= 0 in play and gates off SC_023's hover loop.
        ; Every interactive pass: remember the last positive value, restore
        ; it when the cursor was left soft-hidden.  Inert in cutscenes, and
        ; under an override (a timed window: the script owns the cursor
        ; there, room 25's cannibals) unless a menu is up -- a menu needs
        ; the cursor (MI1 SC_116, MI2 SC_48 hide it, arm a bare override and
        ; open a conversation).  Signed test as (u8)(v - 1) < 127.
        lda VM_CUTSCENE_ACTIVE
        bne @cs_done
        lda VM_OVERRIDE_ACTIVE
        beq @cs_do
        lda DLG_MODE
        beq @cs_done
@cs_do: ldx GS_CURSORSTATE_ADDR
        dex
        cpx #127
        bcs @cs_hidden
        inx
        stx cs_saved
        bcc @cs_up              ; always (C clear from the cpx)
@cs_hidden:
        lda cs_saved
        sta GS_CURSORSTATE_ADDR
        lda #0
        sta GS_CURSORSTATE_ADDR+1       ; VM cursor ops touch lo only
@cs_up: ; Same invariant for the userput refcount the click gate reads
        ; (an unmatched UserputSoftOff, or a cutscene owner killed before
        ; SC_019, would leave every later interactive wait deaf).  Lo only.
        ldx GS_USERPUT_ADDR
        dex
        cpx #127
        bcc @cs_done
        lda #1
        sta GS_USERPUT_ADDR
@cs_done:

        ; ---- 3. OP_SETSCREEN handoff (vm_rom.c cannot link room_fullscreen)
        lda VM_SETSCREEN_REQ
        cmp #$FF
        beq @ss_done
        sta _room_fullscreen
        ldx #GAME_HEIGHT - 1
        tay
        beq :+
        ldx #199
:       stx _room_y_max
        lda #$FF
        sta VM_SETSCREEN_REQ
@ss_done:

        ; ---- 4. debug-agent keys (docs/debugging.md "Agentic Debug Loop")
        jsr _dbg_key_hook
        tax
        bne @ret
        ; SPACE skips while an override is armed (ScummVM abortCutscene acts
        ; on the override alone; a bare override is a skippable timed
        ; window).  cia_init drives column 7 low, so SPACE = $DC01 bit 4.
        ; vm_tick consumes the request only under an override.
        lda CIA1_PRB
        and #$10
        bne @nospace
        lda VM_OVERRIDE_ACTIVE
        beq @nospace
        lda #1
        sta VM_SKIP_REQUESTED
@ret:   rts
@nospace:

        ; ---- 5. consume the sticky fire edge once per pass (the debug-hook
        ; return above leaves it alone, so a poked key never eats a click)
        lda INPUT_CLICK_PENDING
        sta click
        beq :+
        lda #0
        sta INPUT_CLICK_PENDING
:
        ; ---- 6. plain cutscene (no override, no menu): fire and SPACE only.
        ; Cutscene + override is SCUMM's interactive cutscene (SC_120's
        ; world map): fall through.  dlg_mode is the other idiom and needs
        ; no override (SC_075 opens a menu inside its cutscene).  A click
        ; there CLEARS any line (restores its background; cancel would
        ; leave it burnt into the room).
        lda VM_CUTSCENE_ACTIVE
        beq @chk_dlg
        lda DLG_MODE
        bne @dlg
        lda VM_OVERRIDE_ACTIVE
        beq @ret
        lda click
        beq @chk_dlg
        jsr _bmptext_clear
@chk_dlg:
        lda DLG_MODE
        bne @dlg
        jmp @normal

        ; ---- 7. dialogue menu.  Entered on dlg_mode alone, so the window
        ; between rounds still swallows input.  cursor_tick moves the
        ; pointer; all that is left here is making it visible.
@dlg:   jsr spr0_show
.if GAME_INPUT_MENU
        ; An input menu (game/input_menu.s) belongs to the room's input
        ; script; while a cutscene runs (LS_200 echoing) it takes nothing.
        lda DLG_MODE
        cmp #2
        bne @not_menu
        lda VM_CUTSCENE_ACTIVE
        bne @ret
        beq @hover
@not_menu:
.endif
        ; Between rounds: fire only skips the current talk line.
        lda DLG_COUNT
        bne @hover
        lda click
        beq @ret
        jmp _bmptext_clear

.if GAME_DIALOGUE_MENU
@hover: ; row = (VAR_MOUSE_Y >> 3) as the C's (int)(cursor_y - 50) >> 3
        lda VAR_MOUSE_Y
        sta row
        lda VAR_MOUSE_Y+1
        jsr sar3_row
        ldx #$FF                ; hovered = none
        lda row
        sec
        sbc #UI_VERB_ROW
        cmp #24 - UI_VERB_ROW + 1
        bcs :+
        tay
        ldx DLG_ROW_BASE,y
:       cpx DLG_SELECTED
        beq @dclick
        stx hovered
        lda DLG_SELECTED        ; de-highlight the old selection
        cmp #$FF
        beq :+
        jsr pusha
        lda #COLOR_OPTION_NORMAL
        jsr _rom_conv_recolor_option
:       lda hovered
        sta DLG_SELECTED
        cmp #$FF
        beq @dclick
        jsr pusha
        lda #COLOR_OPTION_HILITE
        jsr _rom_conv_recolor_option

@dclick:
        ; Only while the VM is ready for a choice: DLG_ADD still running
        ; (cmd != 0), or a deferred repaint pending (the rows on screen
        ; are not the new options yet) -> ignore the click.
        lda click
        beq @ret2
        lda VM_DIALOGUE_CMD
        ora DLG_DIRTY
        bne @ret2
        ; Scroll arrows: within a page scroll the rendered window, at the
        ; page edge flip via the script's registered page verb.
        lda VAR_MOUSE_X
        sta col
        lda VAR_MOUSE_X+1
        ldx #col - row
        jsr sar3
.if GAME_UI_FONT
        cmp #2
        bcs @option
.else
        cmp #38
        bcc @option
.endif
        lda row
        sec
        sbc #UI_VERB_ROW
        cmp #DLG_UP_LAST_ROW - UI_VERB_ROW + 1
        bcs @down
        lda DLG_SCROLL
        beq @up_page
        dec DLG_SCROLL
        jmp _dlg_try_draw_options
@up_page:
        lda DLG_PAGE_UP
        beq @down
        jmp _ui_commit_dialogue_page
@down:  lda row
        cmp #DLG_DOWN_FIRST_ROW
        bcc @option
        lda DLG_HAS_MORE
        beq @down_page
        inc DLG_SCROLL
        jmp _dlg_try_draw_options
@down_page:
        lda DLG_PAGE_DOWN
        beq @option
        jmp _ui_commit_dialogue_page
@option:
.if GAME_INPUT_MENU
        lda DLG_MODE            ; an input menu: a choice is a verb click
        cmp #2
        bne :+
        jmp _input_menu_click
:
.endif
        ; Commit the choice (posts the verb id to the script's dialogue
        ; slot; replay_record.py breaks on this label).  $FF >= any count.
        lda DLG_SELECTED
        cmp DLG_COUNT
        bcs @ret2
        jmp _ui_commit_dialogue_choice
.else
@hover:                         ; game.json dialect dialogue_menu false: no
        rts                     ;   menu ever opens (gen_game_limits.py check)
.endif
@ret2:  rts

        ; ---- 8. normal play.  Cursor: hide in a cutscene OR an override
        ; whose CURSORSTATE reads hidden, else show.  Outside both, step 2
        ; has already restored a positive CURSORSTATE (the backstop for MI1's
        ; unbalanced intro SoftOn), so free play always shows it.  The
        ; override term: Loom's intro (SC_044) runs under beginOverride, not
        ; a cutscene, and opens with CursorHide -- ScummVM hides the pointer
        ; for the whole intro, SCUMM64 showed it.
@normal:
        lda VM_CUTSCENE_ACTIVE
        ora VM_OVERRIDE_ACTIVE
        beq @show
        ldx GS_CURSORSTATE_ADDR
        dex
        cpx #127
        bcc @show
        jsr spr0_hide
        jmp @click
@show:  jsr spr0_show
@click: ; Clicks: never in a plain cutscene; in cutscene + override only
        ; while the userput refcount is > 0 (ScummVM checkExecVerbs: SC_119's
        ; ESC-skippable intro must not dispatch a stale WalkTo, SC_100's
        ; navigator head hides the cursor but takes clicks).
        lda click
        beq @keys
        lda VM_CUTSCENE_ACTIVE
        beq @play
        lda VM_OVERRIDE_ACTIVE
        beq @keys
        ldx GS_USERPUT_ADDR
        dex
        cpx #127
        bcs @keys
        ; Interactive cutscene (SC_120's map): the script staged its own
        ; handler in VAR_VERB_SCRIPT; ship the click straight to it.
        lda #0
        tax
        jsr _ui_commit_scene_click
        jmp @keys
@play:  ; (int)screen_y > room_y_max -> the UI area (never in a fullscreen
        ; room: room_y_max is 199 there); else the personality's scene click
        lda VAR_MOUSE_Y+1
        bmi @scene
        bne @ui
        lda _room_y_max
        cmp VAR_MOUSE_Y
        bcs @scene
@ui:    lda CURSOR_X
        ldx CURSOR_X+1
        jsr pushax
        lda CURSOR_Y
        ldx CURSOR_Y+1
        jsr _ui_handle_click
        jmp @keys
@scene: jsr _ui_scene_click
@keys:
.if GAME_KEY_INPUT
        ; Keys -> the input script's area 4 under the same userput rule.
        ldx GS_USERPUT_ADDR
        dex
        cpx #127
        bcs :+
        jmp _ui_poll_keys
:
.endif
        rts

; sar3_row / sar3: (A:hi, row+X:lo) arithmetic >> 3; returns the lo byte
; in A.  The C did these shifts on a signed int.
sar3_row:
        ldx #0
sar3:   ldy #3
:       cmp #$80
        ror a
        ror row,x
        dey
        bne :-
        lda row,x
        rts

; Sprite 0 (the pointer) on/off.
spr0_show:
.if GAME_XNPC
        jsr xn_ptr_show         ; sprite 0 may be drawing an NPC
.endif
        lda VIC_SPR_ENABLE
        ora #$01
        bne spr0_put            ; always
spr0_hide:
.if GAME_XNPC
        lda #1
        sta xn_ptr_off
        lda VM_XN_ACTOR+1       ; that sprite is an NPC's now
        bne spr0_r
.endif
        lda VIC_SPR_ENABLE
        and #$FE
spr0_put:
        sta VIC_SPR_ENABLE
spr0_r: rts

cs_saved: .byte 1               ; last positive CURSORSTATE
click:    .res 1
hovered:  .res 1
row:      .res 1
col:      .res 1                ; = row + 1 (sar3 indexes from row)
