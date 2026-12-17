; vm_msg_tick.s — the per-frame VM servicing shared by BOTH main-loop paths
; (normal and blank-screen).  In order:
;
;   ui_tick (message timeouts)
;   a pending VM message (BEFORE the tick, so WAITMSG sees msg_active):
;     id $FC (CLEAR_TEXT) -> talk_line_end + bmptext_clear, nothing shown
;     id $FE -> the VM's saved id ($1DAB): $FE player utterance at
;       DLG_DYN_TEXT[dlg_selected], $FD OP_PRINT_DYN_VAR text at
;       STRING_LOAD_BUF, else a global script's (DLG_SOURCE_BANK != 0 and
;       != room_script_bank -> fetch_dialogue_message) or the room's message
;     else the room's message
;   -> talk_line_post, ascii_to_petscii_if_rom, then by type:
;     PRINT_AT with a column: in-bitmap label (bmptext_string), persistent
;     blank screen: white text, row 1
;     PRINT_AT centred ($FF col): row (clamped, > 24 -> 1) + colour
;     actor line: talk colour (actor < 16), narrator Color() ($E0|c), else
;       white; MSG_NARRATOR; text-position anchor/row (GAME_TEXT_POSITION)
;     else ui_show_message
;   WAITMSG sync: VM_MSG_ACTIVE + Var[3] VAR_HAVE_MSG; when a line just ended:
;     redraw a pending menu, talk_line_end, VAR_TALK_ACTOR -> 255
;   WAITWALK sync: walking | queued walk (| queued walkActorToObject(ego))
;   rom_vm_tick; ego_reveal_hold = 0; loadRoom(0) this tick drops the line
;   (blank 2 -> 1, bmptext_cancel); image-verb deferred erase.
; See git history of game.c for the long-form rationale of each step.

.export _vm_msg_and_tick
.import _ui_tick, _get_room_message, _fetch_dialogue_message
.import _talk_line_post, _ascii_to_petscii_if_rom, _bmptext_string
.import _bmptext_message_color, _ui_show_message, _ui_is_message_active
.import _dlg_try_draw_options, _talk_line_end, _rom_vm_tick, _bmptext_cancel
.import _bmptext_clear
.import _prev_msg_active, _ego_reveal_hold, _walking
.import pusha, pushax
.include "game_limits.inc"      ; GS_TALK_ACTOR_ADDR, GAME_TEXT_POSITION, ...
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents
.if GAME_HAS_IMAGE_VERBS
.import _verbimg_flush
.endif

VM_PENDING_MSG    = $CF6A
VM_MSG_TYPE       = $CF6B
VM_MSG_ACTOR      = $02D5
VM_MSG_ACTIVE     = $CF92
VM_BLANK_SCREEN   = $0332
VM_PRINT_AT_COL   = $CFF9
VM_PRINT_AT_ROW   = $CFFA
VM_PRINT_AT_COLOR = $CFFB
VM_PENDING_WALK   = $CF65
VM_WALK_ACTIVE    = $CFA1
VM_PENDING_WALKOBJ_LO = $CEF8
VM_WALKOBJ_ACTOR  = $CEF7
ACTOR_TALK_COLOR_BASE = $02C4
MSG_NARRATOR      = $09EC
MSG_NEXT_ANCHOR   = $09DB
DLG_SOURCE_BANK   = $1DA8
SAVED_MSG_ID      = $1DAB       ; vm_fetch.s
ROOM_SCRIPT_BANK  = $CFE3
STRING_LOAD_BUF   = $16AA
DLG_DYN_TEXT_BASE = $FE00
DLG_MODE          = $02DA
DLG_COUNT         = $02DB
DLG_SELECTED      = $02E8
SCUMM_VAR3        = $CC26       ; VAR_HAVE_MSG
MSG_TYPE_PRINT_AT = 3
MSG_ID_DYNAMIC    = $FE
MSG_ID_DYN_STRBUF = $FD
MSG_ID_CLEAR      = $FC       ; vm_fetch.s _vm_op_clear_text

.segment "CODE"

_vm_msg_and_tick:
        jsr _ui_tick
        lda VM_PENDING_MSG
        cmp #$FF
        bne @msg
        jmp sync
@msg:   tay                     ; msg_id
        lda VM_MSG_TYPE
        sta mtype
        lda #$FF
        sta VM_PENDING_MSG
        cpy #MSG_ID_CLEAR       ; CLEAR_TEXT (vm_fetch.s): end the line now,
        bne :+                  ;   the speaker's stop chore with it
        jsr _talk_line_end
        jsr _bmptext_clear
        jmp sync
:       cpy #$FE
        bne @room
        lda SAVED_MSG_ID
        cmp #MSG_ID_DYNAMIC
        bne @nd
        lda DLG_SELECTED        ; DLG_DYN_TEXT_BASE + dlg_selected * 64
        lsr a
        lsr a
        clc
        adc #>DLG_DYN_TEXT_BASE
        tax
        lda DLG_SELECTED        ; lo = (sel & 3) << 6
        lsr a
        ror a
        ror a
        and #$C0
        jmp @have
@nd:    cmp #MSG_ID_DYN_STRBUF
        bne @bank
        lda #<STRING_LOAD_BUF
        ldx #>STRING_LOAD_BUF
        bne @have               ; always
@bank:  tay
        lda DLG_SOURCE_BANK
        beq @room
        cmp ROOM_SCRIPT_BANK
        beq @room
        tya
        jsr _fetch_dialogue_message
        jmp @have
@room:  tya
        jsr _get_room_message
@have:  sta msg
        stx msg+1
        ora msg+1
        bne @show
        jmp sync

@show:  ; talk anims (ScummVM actorTalk): narrators pass >= 16
        lda #$FF
        ldx mtype
        cpx #2
        bne :+
        lda VM_MSG_ACTOR
:       jsr _talk_line_post
        lda msg
        ldx msg+1
        jsr _ascii_to_petscii_if_rom
        lda mtype
        cmp #MSG_TYPE_PRINT_AT
        bne @notlbl
        lda VM_PRINT_AT_COL
        cmp #$FF
        beq @notlbl
        jsr pusha               ; in-bitmap label: bmptext_string(col, row,
        lda VM_PRINT_AT_ROW     ;  msg, color) — persistent, blank screen too
        jsr pusha
        lda msg
        ldx msg+1
        jsr pushax
        lda VM_PRINT_AT_COLOR
        jsr _bmptext_string
        jmp sync
@notlbl:
        lda VM_BLANK_SCREEN
        beq @nb
        lda #1                  ; blank screen: white, row 1
        tay
        bne mcolor              ; always
@nb:    lda mtype
        cmp #MSG_TYPE_PRINT_AT
        bne @n3
        lda VM_PRINT_AT_ROW     ; centred PRINT_AT: row clamp, never past 24
        cmp #25
        bcc :+
        lda #1
:       ldy VM_PRINT_AT_COLOR
        jmp mcolor
@n3:    cmp #2
        bne @n2
        ldx VM_MSG_ACTOR        ; actor line
        stx MSG_NARRATOR        ; >= 16 = narrator (bmptext_timer.s)
        cpx #16
        bcs @nar
        lda ACTOR_TALK_COLOR_BASE,x
        jmp @col
@nar:   lda #1                  ; plain $FF: white narrator
        cpx #$E0
        bcc @col
        cpx #$FF
        beq @col
        txa                     ; $E0 | C64 colour: the narrator's Color()
        and #$0F
@col:   tay
.if GAME_TEXT_POSITION
        lda VM_PRINT_AT_COL     ; anchor + row staged by vm_text_slot_resolve
        sta MSG_NEXT_ANCHOR
        lda VM_PRINT_AT_ROW
.else
        lda #1
.endif
        jmp mcolor
@n2:    lda msg                 ; normal / ego message
        ldx msg+1
        jsr _ui_show_message
        jmp sync

; bmptext_message_color(msg, row = A, color = Y)
mcolor: sta row
        sty color
        lda msg
        ldx msg+1
        jsr pushax
        lda row
        jsr pusha
        lda color
        jsr _bmptext_message_color

sync:   ; WAITMSG: VM_MSG_ACTIVE and SCUMM Var[3] VAR_HAVE_MSG (hi byte 0)
        jsr _ui_is_message_active
        sta now
        sta VM_MSG_ACTIVE
        sta SCUMM_VAR3
        lda #0
        sta SCUMM_VAR3+1
        lda _prev_msg_active
        beq @live
        lda now
        bne @live
        ; a line just ended: redraw a pending menu (fullscreen defers inside)
        lda DLG_MODE
        beq :+
        lda DLG_COUNT
        beq :+
        jsr _dlg_try_draw_options
:       jsr _talk_line_end      ; ScummVM stopTalk: the speaker's stop chore
.if GS_TALK_ACTOR_ADDR
        lda GS_TALK_ACTOR_ADDR  ; an ACTOR's line ended: talking actor -> 255
        beq @live
        bmi @live
        lda #$FF
        sta GS_TALK_ACTOR_ADDR
.endif
@live:  lda now
        sta _prev_msg_active

        ; WAITWALK: the ego mirror, or a walk still QUEUED this pass
        lda _walking
        ora VM_PENDING_WALK
        sta VM_WALK_ACTIVE
.if GAME_WAIT_QUEUED_WALKOBJ
        lda VM_PENDING_WALKOBJ_LO       ; ...or a queued walkActorToObject(ego)
        ora VM_PENDING_WALKOBJ_LO+1
        beq :+
        lda VM_WALKOBJ_ACTOR
        EGO_CMP
        bne :+
        sta VM_WALK_ACTIVE
:
.endif
        jsr vm_scroll_budget    ; scrolling: one running script per tick
        jsr _rom_vm_tick
        lda #0
        sta _ego_reveal_hold    ; the loading script has had its slice
        lda VM_BLANK_SCREEN     ; loadRoom(0) this tick: drop the old line
        cmp #2                  ;  without restoring it (ScummVM startScene)
        bne :+
        lda #1
        sta VM_BLANK_SCREEN
        jsr _bmptext_cancel
:
.if GAME_HAS_IMAGE_VERBS
        jmp _verbimg_flush      ; deferred image-verb erase
.else
        rts
.endif

; ---------------------------------------------------------------------------
; vm_scroll_budget - while the screen scrolls, the VM services ONE running
; script per tick (round-robin, Bank 17 _vm_run_all_slots).
;
; A scrolling pass is the most expensive one (the column shift) and the one
; where a lower script cadence is least visible; the pause menu (VM off,
; scroll on) pans the bar 48% faster (measured 2026-11-10).  Rationing per
; pass, not skipping whole passes, keeps every pass equally light: a
; skip-every-other-pass prototype made the camera's column steps alternate
; long/short, which showed as stutter in the bar.  Only RUNNING
; scripts are rationed: phase 1 still counts every waiting script's delay
; every pass, so script time is unchanged; a running script just gets its
; turn every N-th scrolling pass (N = running scripts, ~7 in the bar).
;
; "Scrolling" = scroll_x changed this pass (cam_block runs first, so follow
; camera and script pans alike); never in a cutscene, whose pans are
; choreographed against actor walks that keep stepping every pass.
; ---------------------------------------------------------------------------
SCROLL_X           = $CFEA      ; u16 (rom/romcall.h)
VM_CUTSCENE_ACTIVE = $CFA5
VM_SCROLL_BUDGET   = $1BF5      ; read by Bank 17's scheduler
vm_scroll_budget:
        ldx #0                  ; X = flag (0 = full rate)
        lda SCROLL_X
        cmp vsb_sx
        bne @moved
        lda SCROLL_X+1
        cmp vsb_sx+1
        beq @set
@moved: lda SCROLL_X
        sta vsb_sx
        lda SCROLL_X+1
        sta vsb_sx+1
        lda VM_CUTSCENE_ACTIVE
        bne @set
        inx
@set:   stx VM_SCROLL_BUDGET
        rts
vsb_sx: .word 0

; locals (CODE, to spare HITAIL)
msg:    .word 0
mtype:  .byte 0
row:    .byte 0
color:  .byte 0
now:    .byte 0
