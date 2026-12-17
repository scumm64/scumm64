; lights.s — dark rooms and the flashlight (SCUMM lights / VAR_CURRENT_LIGHTS).
; docs/archive/plan_lights.md (§4.8 = as built).  Assembles to nothing for a game
; without a game.json "lights" section (GAME_LIGHTS 0: MI1 byte-identical).
;
; ScummVM: lights(a) stores VAR_CURRENT_LIGHTS and redraws.  Without
; LIGHTMODE_room_lights_on (bit 1) the room is drawn to the back buffer only
; and the screen shows black, actors still drawn; with LIGHTMODE_flashlight_on
; (bit 2) a GAME_FLASH_W x GAME_FLASH_H strip window around the ego is blitted
; from the back buffer every frame (gfx.cpp drawFlashlight).
;
; SCUMM64: the LIT RECTANGLE (rom/romcall.h FL_WC0/WC1/R0/R1, WORLD columns x
; rows) says which cells show the room.  Every writer of view screen/colour
; RAM honours it: Bank 8's column loader keeps a column's bytes only if it
; crosses the rectangle, and then only its rows inside it; objimg_draw tests
; every cell.  A cell with screen 0 / colour 0 over $D021 0 is black whatever
; its bitmap holds, so the bitmap is never cleared and sprites stay visible.
; load_wide_view's helper install sets the rectangle from Var[9] (all or
; nothing) after the entry scripts ran, so a room paints right first time.
;
; _lights_watch, top of every main-loop pass, catches mode changes (script or
; monitor poke) and moves the window:
;   lit:   rectangle not full -> full + repaint the view (setCameraAt's redraw;
;          a ROM re-fetch of screen/colour would drop object colours);
;   dark:  rectangle not empty -> empty + clear the 720 view cells;
;   flash: window = ego cell + GAME_FLASH_COL_OFF / (ego y + ROW_OFF) >> 3,
;          clipped to the view; columns leaving it are cleared, columns
;          entering it (all of them if its rows moved) are repainted through
;          the coarse-scroll column path (column + objects + planted frames),
;          which the rectangle lights for exactly the window's rows.
;          While a message is on screen the window holds (a column repaint
;          rewrites the column's bitmap and would eat the text); when it
;          ends, the view is cleared and the window relit, since the text
;          restore may have put back old window cells.
;
; Wide (scrolling) rooms only: a single-screen view cannot be repainted
; outside the room change, so those rooms keep the full rectangle (game_
; change_room.s) and ignore lights until plan Phase 6 (Indy3 room 73).
;
; MAIN (CODE), called from main_loop only: never ROM-side, never an IRQ.

.include "game_limits.inc"

.if GAME_LIGHTS

.export _lights_watch
.import _load_wide_view, _objimg_draw_room, _objimg_redraw_live
.import _anim_repaint_column, _bmptext_cancel
.import _actor_sprites_were_visible, _actor_x, _actor_y
.import _rom_scroll_light_col, _objimg_draw_column
.import _objimg_redraw_positioned_col, _objimg_col_w
.import pusha
.importzp ptr1, ptr2

FL_WC0               = $0B3C    ; rom/romcall.h: the lit rectangle
FL_WC1               = $0B3D
FL_R0                = $0B3E
FL_R1                = $0B3F
SCROLL_X             = $CFEA    ; u16, multicolour px; camera col = >> 2
SCROLL_ENABLED       = $CFED    ; nonzero: wide (column-loaded) room
VM_PENDING_SETCAMERA = $0262
NPC_MASK_FORCE       = $0C16
MSG_GUARD_LO         = $09D6    ; $FF: no message on screen
VIEW_COLS            = 40
VIEW_ROWS            = 18
FW                   = GAME_FLASH_W
FH                   = GAME_FLASH_H

.segment "CODE"                 ; MAIN is RAM: state lives with the code
msg_up: .res 1, 0               ; a message held the window last pass
cam:    .res 1, 0               ; camera column, this pass
nwc0:   .res 1, 0               ; new window: world col, row
nr0:    .res 1, 0
owc0:   .res 1, 0               ; old window ($FF: none)
or0:    .res 1, 0
wc:     .res 1, 0               ; column loop: world col, count
p0:     .res 1, 0               ; first column to light
cnt:    .res 1, 0
tmp:    .res 1, 0
cr0:    .res 1, 0               ; clear_rows: view rows [cr0, cr1)
cr1:    .res 1, 0

_lights_watch:
        lda SCROLL_ENABLED
        beq rts0                ; single-screen room: lights not rendered
        lda VAR_CURRENT_LIGHTS_ADDR
        lsr a
        lsr a                   ; C = bit 1, room_lights_on
        bcs lit
        lsr a                   ; C = bit 2, flashlight_on
        bcc :+
        jmp flash
:       lda FL_WC0              ; ---- dark ----
        cmp FL_WC1
        beq rts0                ; already empty
        jmp set_empty_clear

; ---- lit: full rectangle, repaint unless already full --------------------------
lit:    lda FL_WC1
        cmp #$FF
        beq rts0                ; full already
        lda #0
        sta FL_WC0
        sta FL_R0
        lda #$FF
        sta FL_WC1
        lda #25
        sta FL_R1
        lda VM_PENDING_SETCAMERA
        bne rts0                ; its redraw is due this pass anyway
        jsr _bmptext_cancel     ; restore the caption's saved (dark) cells first
        jsr _load_wide_view
        jsr _objimg_draw_room
        jsr _objimg_redraw_live
        lda #$FF                ; the planted player's frames
        jsr _anim_repaint_column
        lda #0
        sta _actor_sprites_were_visible
        lda #1
        sta NPC_MASK_FORCE
rts0:   rts

; ---- empty rectangle + screen/colour RAM of view rows 0-17 to 0 ----------------
set_empty_clear:
        lda #0
        sta FL_WC0
        sta FL_WC1
        sta FL_R0
        sta FL_R1
        ldx #240                ; 720 cells = 3 x 240
:       sta $0400-1,x
        sta $0400+240-1,x
        sta $0400+480-1,x
        sta $D800-1,x
        sta $D800+240-1,x
        sta $D800+480-1,x
        dex
        bne :-
        rts

; ---- flashlight ------------------------------------------------------------------
flash:  lda MSG_GUARD_LO
        cmp #$FF
        beq @nomsg
        lda #1                  ; a message is up: hold the window
        sta msg_up
        rts
@nomsg: lda msg_up
        beq :+
        lda #0
        sta msg_up
        jsr set_empty_clear     ; the restore may have put back old window cells
:       lda FL_WC1
        cmp #$FF
        bne :+
        jsr set_empty_clear     ; coming from lit: everything off first
:
        ; camera column = scroll_x >> 2
        lda SCROLL_X+1
        sta tmp
        lda SCROLL_X
        lsr tmp
        ror a
        lsr tmp
        ror a
        sta cam
        ; window screen col = (ego x >> 2) + COL_OFF - cam, clipped 0..40-W
        lda _actor_x+1
        sta tmp
        lda _actor_x
        lsr tmp
        ror a
        lsr tmp
        ror a                   ; ego cell (< 128 in any room <= 512 units)
        clc
        adc #<GAME_FLASH_COL_OFF
        sec
        sbc cam
        bpl :+
        lda #0
:       cmp #VIEW_COLS-FW+1
        bcc :+
        lda #VIEW_COLS-FW
:       clc
        adc cam
        sta nwc0
        ; window row = (ego y + ROW_OFF) >> 3, clipped 0..18-H
        lda _actor_y
        clc
        adc #<GAME_FLASH_ROW_OFF
        tax
        lda _actor_y+1
        adc #>GAME_FLASH_ROW_OFF
        bmi @r_zero
        bne @r_max
        txa
        lsr a
        lsr a
        lsr a
        cmp #VIEW_ROWS-FH+1
        bcc @r_ok
@r_max: lda #VIEW_ROWS-FH
        jmp @r_ok
@r_zero:
        lda #0
@r_ok:  sta nr0

        ; old window, if any; unchanged -> nothing to do
        lda #$FF
        sta owc0
        lda FL_WC0
        cmp FL_WC1
        beq @set                ; empty: no old window
        cmp nwc0
        bne @old
        lda FL_R0
        cmp nr0
        bne @old
        rts                     ; the window has not moved
@old:   lda FL_WC0
        sta owc0
        lda FL_R0
        sta or0

@set:   lda nwc0                ; the new rectangle first: the repaints obey it
        sta FL_WC0
        clc
        adc #FW
        sta FL_WC1
        lda nr0
        sta FL_R0
        clc
        adc #FH
        sta FL_R1

        ; 0) rows moved: first clear the band the window leaves in every old
        ;    column, so the staggered relight below never shows cells beyond
        ;    the window (a stale row stuck out above/below until its column's
        ;    turn came)
        lda owc0
        cmp #$FF
        bne :+
        jmp @paint
:       lda or0
        cmp nr0
        beq @cols
        bcc @down
        lda nr0                 ; moved up: [max(nr0+FH, or0), or0+FH)
        clc
        adc #FH
        cmp or0
        bcs :+
        lda or0
:       sta cr0
        lda or0
        clc
        adc #FH
        sta cr1
        jmp @band
@down:  lda or0                 ; moved down: [or0, min(nr0, or0+FH))
        sta cr0
        clc
        adc #FH
        cmp nr0
        bcc :+
        lda nr0
:       sta cr1
@band:  lda owc0
        sta wc
        lda #FW
        sta cnt
@bnd:   lda wc
        sec
        sbc cam
        cmp #VIEW_COLS
        bcs :+                  ; scrolled off screen
        jsr clear_rows
:       inc wc
        dec cnt
        bne @bnd

        ; 1) old window columns outside the new one: clear (when on screen)
@cols:  lda owc0
        sta wc
        lda #FW
        sta cnt
@clr:   lda wc
        sec
        sbc nwc0
        cmp #FW
        bcc @clr_next           ; still a window column: its repaint fixes it
        lda wc
        sec
        sbc cam
        cmp #VIEW_COLS
        bcs @clr_next           ; scrolled off screen
        jsr clear_col
@clr_next:
        inc wc
        dec cnt
        bne @clr

        ; 2) the columns to light: all of the window when there was none or
        ;    its rows moved; else the ones it moved onto (one contiguous run,
        ;    the window keeps its width).  p0 = first world col, cnt = count.
@paint: lda nwc0
        sta p0
        lda #FW
        sta cnt
        lda owc0
        cmp #$FF
        beq @light
        lda or0
        cmp nr0
        bne @light
        lda nwc0
        sec
        sbc owc0                ; columns moved (signed, |d| < FW here or not)
        beq @done
        bcc @left
        cmp #FW                 ; moved right by d: light owc0+FW .. nwc0+FW
        bcs @light              ; jumped a whole width or more: all of it
        sta cnt
        lda owc0
        clc
        adc #FW
        sta p0
        jmp @light
@left:  eor #$FF                ; moved left by d = -(A): light nwc0 .. owc0
        clc
        adc #1
        cmp #FW
        bcs @light
        sta cnt
@light: jsr light_cols
@done:  rts

; A = screen column: its 18 view cells' screen + colour RAM to 0
clear_col:
        ldx #0
        stx cr0
        ldx #VIEW_ROWS
        stx cr1
; A = screen column: its view rows [cr0, cr1) to 0
clear_rows:
        sta ptr1
        sta ptr2
        lda #>$0400
        sta ptr1+1
        lda #>$D800
        sta ptr2+1
        ldx #0
        ldy #0
@l:     cpx cr0
        bcc @n
        cpx cr1
        bcs @n
        lda #0
        sta (ptr1),y
        sta (ptr2),y
@n:     tya
        clc
        adc #VIEW_COLS
        tay
        bcc :+
        inc ptr1+1
        inc ptr2+1
:       inx
        cpx #VIEW_ROWS
        bne @l
        rts

; light world columns p0 .. p0+cnt-1: each one's screen + colour bytes from
; the room's column (no bitmap: the one on screen is already the room's, dark
; cells only lost their colours), then the objects and planted frames
; crossing them, as a coarse scroll's column load does (game/main_loop.s) --
; the two object passes once for the whole run (_objimg_col_w), since each
; pays a full object scan.  The lit rectangle decides which cells show.
light_cols:
        lda p0
        sta wc
        lda cnt
        sta tmp
@col:   lda wc
        jsr pusha
        lda wc
        sec
        sbc cam                 ; screen column
        jsr _rom_scroll_light_col
        lda wc
        jsr _anim_repaint_column
        inc wc
        dec tmp
        bne @col
        lda cnt
        sta _objimg_col_w
        lda p0
        jsr _objimg_draw_column
        lda p0
        jsr _objimg_redraw_positioned_col
        lda #1
        sta _objimg_col_w
        rts

.endif
