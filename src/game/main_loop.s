; main_loop.s — the engine's main loop.  The long WHY comments on each step
; are in git: `git log -p -- game/game.c` before 2026-11-15.  Every call keeps
; its C prototype (cc65 fastcall: last argument in A/X, the others on the C stack).
;
; void main_loop(void) — never returns.  game.c main() calls it after
; boot_init().  MAIN only (CODE): never ROM-side, never an IRQ.

.include "game_limits.inc"
.include "ego_bound.inc"        ; EGO_*: the actor the ego object represents

.export _main_loop
.export _cutscene_stuck_frames

.import pusha, pushax
.importzp ptr1

; ---- callees (C or asm, all MAIN) -----------------------------------------
.import _pass_gate, _wait_raster, _snd_main_pump, _frame_clock_tick
.import _frame_elapsed
.import _inv_rebuild, _apos_reset
.import _vm_msg_and_tick, _vm_service_queries, _save_poll
.import _drain_putact_queue, _handle_room_change
.import _load_wide_view, _objimg_draw_room, _objimg_redraw_live
.import _anim_repaint_column, _load_wide_mask, _bmptext_cancel
.import _ego_walk_step, _npc_walk_update, _cam_block
.import _get_room_info, _mask_load_view
.import _cursor_pulse_update, _update_actor, _fs_hover_label
.import _npc_chore_tick, _update_npcs, _switch_to_bitmap
.import _rom_scroll_load_wide_col, _objimg_draw_column
.import _objimg_redraw_positioned_col, _pause_menu_frame, _handle_input
.import _ui_sentence_poll, _drain_putact_and_put, _check_pending_sentence
.import _dlg_cmd_tick, _vm_all_slots_inactive, _ui_clear_area, _ui_draw
.import _set_sprite_pos, _apply_actor_mask_ex, _apply_pending_setobjname
.import _process_pending_setstate, _objimg_draw_dirty, _anim_tick
.import _resolve_getdist_pos, _walkobj_apply_dist, _rom_walk_adjust_pos
.import walk_start_ws, ws_wa, ws_x, ws_y, ws_land  ; game/npc_walk.s
.import _drain_pending_walk, _face_actor_apply
.import vd_slot_base_lo, vd_slot_base_hi
.if GAME_VERB_LABEL_COUNT
.import _ui_hover_poll, _verb_dirty_clear, _ui_verbs_changed
.endif
.if GAME_INVENTORY_SCRIPT_ADDR
.import _rom_vm_start_global_script_nested
.else
.import _ui_draw_inventory
.endif
.ifdef DEBUG_STEP
.import _dbg_step_frame
.endif
.if GAME_LIGHTS
.import _lights_watch
.endif
.ifdef ORPHANTRACE
.import ot_observe
.endif

; ---- C globals ---------------------------------------------------------------
.import _perf_loop_count, _inv_reload_pending, _view_hold, _room_width
.import _actor_sprites_were_visible, _pm_active, _wide_mask_slice_off
.import _bmptext_restored_flag, _current_room, _mask_buf_valid
.import _prev_cutscene_active, _ui_cmd_visible, _ui_restore_delay
.import _room_fullscreen, _actor_x, _actor_y
.import _ego_facing, _npc0_facing, _npc2_facing, _ego_costume

; ---- fixed addresses (rom/romcall.h, game/game.c) -----------------------------
VIC_RASTER            = $D012
VIC_SPR_ENABLE        = $D015
RASTER_BITMAP_START   = 50
VM_INV_DIRTY          = $CF96
VM_INV_DIRTY_OWNER    = $01
VM_INV_DIRTY_PICKUP   = $02
VM_BLANK_SCREEN       = $0332
VM_PENDING_SETCAMERA  = $0262
VM_SETCAMERA_X_LO     = $0263
VM_SETCAMERA_X_HI     = $0264
SCROLL_X              = $CFEA       ; u16
SCROLL_ENABLED        = $CFED
SCROLL_RESULT2        = $CF09       ; 0 none, else coarse shift (screen col + 2)
RESULT3               = $CF0A       ; scroll_result3: column to load
NPC_MASK_FORCE        = $0C16
ROOM_INFO_RESULT      = $3F90       ; get_room_info's 8-byte copy (+0 id, 0 = none)
ROOM_INFO_FLAGS       = ROOM_INFO_RESULT + 6
ROOM_FLAG_HAS_MASK    = $02
VM_CUTSCENE_ACTIVE    = $CFA5
VM_OVERRIDE_ACTIVE    = $CFA6
VM_SLOT_FREEZE_PROOF_MASK    = $1DAD
VM_SLOT_FREEZE_PROOF_MASK_HI = $1698
DLG_MODE              = $02DA
UI_RESTORE_DELAY      = 6
FIRST_ROOM_INIT_DONE  = $CFFC
CURSOR_X_ADDR         = $1BE4       ; int
CURSOR_Y_ADDR         = $1BE6       ; int
VM_PENDING_PICKUP     = $CF95
VM_PENDING_SETOBJNAME = $19BF
VERB_DIRTY            = $FFBF       ; 4 bytes (MAIN reads RAM here: $01=$35)
VM_PENDING_WALKOBJ_LO = $CEF8
VM_PENDING_WALKOBJ_HI = $CEF9
VM_WALKOBJ_ACTOR      = $CEF7
VM_WALKOBJ_DIST       = $FFBE       ; bit 7 = walkActorToObject (no landing)
POS_B                 = $0235       ; walkobj dest: x lo, x hi, y ($FE,$00 = none)
WALK_ACTOR_ID         = $DFAD
NPC_SLOT0_ACTOR       = $02D8
NPC_SLOT1_ACTOR       = $02D9
VM_WALK_ACTIVE        = $CFA1
WALK_ACTIVE           = $CF74
SCRIPT_ID_TABLE       = $1688
VM_NUM_SLOTS          = 16
ACTOR_FACING_BASE     = $FA40
ACTOR_FACING_NONE     = $FF
VM_FACEOBJ_ACTOR      = $0BC4
VM_EGO_COSTUME_PENDING = $1FCF
GLOBALS_BASE          = $CC20       ; SCUMM Var[] lo/hi pairs
VAR20                 = GLOBALS_BASE + 20*2
MUSIC_TIMER_SRC       = $DF14       ; u16, the music IRQ's clock
VAR14                 = GLOBALS_BASE + 14*2

.segment "CODE"                 ; variables: MAIN is RAM (copied whole at boot);
                                ; HIRAM (BSS) and HITAIL (DATA) are the full regions
sr2:            .res 1, 0          ; this pass's coarse shift (latched)
sr3:            .res 1, 0
_cutscene_stuck_frames: .res 1, 0
woa:            .res 1, 0          ; walkobj: actor
land:           .res 1, 0          ; walkobj: 1 = landing walk
inv_arg:        .res 1, 0

.segment "CODE"

; A = (u8)(scroll_x >> 3)
scroll_col:
        lda SCROLL_X+1
        sta ptr1
        lda SCROLL_X
        lsr ptr1
        ror a
        lsr ptr1
        ror a
        lsr ptr1
        ror a
        rts

; load_wide_mask((u8)(scroll_x >> 3), 1)
load_mask_here:
        jsr scroll_col
load_mask_a:
        jsr pusha
        lda #1
        jmp _load_wide_mask

; X = actor id.  Z=1: no facing posted.  Else A = the posted facing, taken.
take_facing:
        lda ACTOR_FACING_BASE,x
        cmp #ACTOR_FACING_NONE
        beq @none
        pha
        lda #ACTOR_FACING_NONE
        sta ACTOR_FACING_BASE,x
        pla
        ldy #1                  ; Z=0, A kept
@none:  rts

; A = actor id of an NPC slot (0 = empty).  Z=1: none taken.
take_slot_facing:
        beq @r
        cmp #16
        bcs @none
        tax
        jmp take_facing
@none:  lda #0                  ; Z=1
@r:     rts

_main_loop:
@loop:
        jsr _pass_gate          ; >= 1 frame per pass, start in the border
.ifdef DEBUG_STEP
        jsr _dbg_step_frame     ; replay step-gate
.endif
.if GAME_LIGHTS
        jsr _lights_watch       ; dark rooms (game/lights.s)
.endif
        jsr _snd_main_pump
.if GAME_MUSIC_TIMER_CD
        lda VAR14               ; Var[14] += the frames since the previous
        clc                     ;   pass: a CD timer (ScummVM SoundCD ticks
        adc _frame_elapsed      ;   per frame from the track start, audio or
        sta VAR14               ;   not); startSound zeroes it (conv_sound.s).
        bcc :+                  ;   _frame_elapsed is last pass's measure,
        inc VAR14+1             ;   20 ms ticks (ScummVM: 60 Hz; the scripts
:                               ;   that read it only need it to advance).
.else
        lda MUSIC_TIMER_SRC     ; Var[14] = the music-driven timer
        sta VAR14
        lda MUSIC_TIMER_SRC+1
        sta VAR14+1
.endif
        jsr _frame_clock_tick
        inc _perf_loop_count    ; perf harness pass counter (wraps)
        bne :+
        inc _perf_loop_count+1
:
        ; ---- inventory reload after a restore --------------------------------
        lda _inv_reload_pending
        beq @no_inv_reload
        lda #0
        sta _inv_reload_pending
        jsr _inv_rebuild
        lda VM_INV_DIRTY
        ora #VM_INV_DIRTY_OWNER
        sta VM_INV_DIRTY
.if !GAME_EGO_DYNAMIC
        jsr _apos_reset         ; NPC position memory is not saved
.endif                          ; (dynamic ego: saved; saveload.s did this before
                                ;  the room change, whose entry re-binds slots)
@no_inv_reload:
        ; ---- blank screen: scripts + room change only -------------------------
        lda VM_BLANK_SCREEN
        beq @not_blank
.if SAVE_BOOT_MENU
        ; The boot load menu (a hub cart's SC_1, saveload.s $10) opens while
        ; the screen is still blank from boot: it owns the frame here too.
        lda _pm_active
        beq :+
        jsr _pause_menu_frame
        jmp @loop
:
.endif
        lda #0
        sta VIC_SPR_ENABLE
        jsr _vm_msg_and_tick
        jsr _vm_service_queries
        jsr _save_poll
        lda #1
        jsr _drain_putact_queue
        jsr _handle_room_change
        jmp @loop
@not_blank:
        ; ---- setCameraAt: instant reposition ----------------------------------
        lda VM_PENDING_SETCAMERA
        beq @no_setcam
        lda SCROLL_ENABLED
        beq @no_setcam
        jsr setcamera
@no_setcam:
        ; ---- a moved object was hidden: repaint the view (objimg_dirty.s) -----
        ; Only a scrolling room asks.  A request that outlives its room into
        ; a single-screen one (no column loader there) waits, and costs the
        ; next scrolling room one redundant repaint.
        lda _repaint_req
        and SCROLL_ENABLED
        beq :+
        jsr repaint_view
:
        ; ---- walk, camera, sprites (frozen while the pause menu is up) --------
        lda #0
        sta sr2
        lda _pm_active
        bne @paused
        jsr _ego_walk_step
        jsr _npc_walk_update
        jsr _cam_block
        lda SCROLL_ENABLED
        beq :+
        lda SCROLL_RESULT2
        sta sr2
:       lda RESULT3
        sta sr3
        lda sr2
        beq @no_shift
        jsr _bmptext_cancel
        jsr scroll_col
        cmp _wide_mask_slice_off
        beq @no_shift
        jsr load_mask_a
@no_shift:
        lda _bmptext_restored_flag
        beq @no_restore
        jsr mask_after_restore
@no_restore:
        jsr _cursor_pulse_update
        jsr _update_actor
        jsr _fs_hover_label
        jsr _npc_chore_tick
        jsr _update_npcs
@paused:
        jsr _switch_to_bitmap   ; VIC mode re-assert (also while paused)
        lda sr2
        beq @no_col
        lda sr3                 ; rom_scroll_load_wide_col(sr3, (sr2 - 2) & 39)
        jsr pusha
        lda sr2
        sec
        sbc #2
        and #39
        jsr _rom_scroll_load_wide_col
        lda sr3
        jsr _objimg_draw_column
        lda sr3
        jsr _objimg_redraw_positioned_col
        lda sr3
        jsr _anim_repaint_column
@no_col:
        jsr _pause_menu_frame
        tax
        beq :+
        jmp @loop
:       jsr _handle_input
.if GAME_VERB_LABEL_COUNT
        jsr _ui_hover_poll
.endif
        jsr _save_poll
        jsr _ui_sentence_poll
        jsr _vm_msg_and_tick
        lda _view_hold          ; if (view_hold && !vm_pending_setcamera) view_hold = 0
        beq :+
        lda VM_PENDING_SETCAMERA
        bne :+
        sta _view_hold
:       jsr _drain_putact_and_put
        lda VM_BLANK_SCREEN
        beq :+
        jsr _vm_service_queries
        jmp @loop
:       jsr _check_pending_sentence
        jsr _dlg_cmd_tick
        jsr cutscene_watchdog
        jsr scene_ui
        ; ---- room change ---------------------------------------------------------
        jsr _handle_room_change
        tax
        beq @no_room
        lda FIRST_ROOM_INIT_DONE
        bne @no_room
        jsr first_room_init
@no_room:
        lda #0
        sta VM_PENDING_PICKUP
        lda VM_PENDING_SETOBJNAME
        beq :+
        jsr _apply_pending_setobjname
:       lda VM_INV_DIRTY
        beq :+
        jsr inv_dirty
:
.if GAME_VERB_LABEL_COUNT
        lda VERB_DIRTY
        ora VERB_DIRTY+1
        ora VERB_DIRTY+2
        ora VERB_DIRTY+3
        beq :+
        pha
        jsr _verb_dirty_clear
        pla
        jsr _ui_verbs_changed
:
.endif
        jsr _process_pending_setstate
        jsr _objimg_draw_dirty
        jsr _anim_tick
        jsr _vm_service_queries
        lda VM_PENDING_WALKOBJ_LO
        ora VM_PENDING_WALKOBJ_HI
        beq :+
        jsr walkobj
:       jsr _drain_pending_walk
        lda WALK_ACTIVE
        sta VM_WALK_ACTIVE
.ifdef ORPHANTRACE
        jsr ot_observe
.endif
        ; ---- clear SCRIPT_ID_TABLE entries of stopped slots ------------------------
        ; vm_start_impl does not maintain the table, so a dead slot's id would
        ; make isScriptRunning match it after the slot is reused.
        ldx #0
@siclr: lda vd_slot_base_lo,x
        sta ptr1
        lda vd_slot_base_hi,x
        sta ptr1+1
        ldy #2                  ; slot STATE
        lda (ptr1),y
        bne :+
        sta SCRIPT_ID_TABLE,x
:       inx
        cpx #VM_NUM_SLOTS
        bne @siclr
        ; ---- facings posted by the VM -> the sprite slots -------------------------
        EGO_LDX
        jsr take_facing
        beq :+
        sta _ego_facing
:       lda NPC_SLOT0_ACTOR
        jsr take_slot_facing
        beq :+
        sta _npc0_facing
:       lda NPC_SLOT1_ACTOR
        jsr take_slot_facing
        beq :+
        sta _npc2_facing
:
.if GAME_XNPC
        lda VM_XN_ACTOR
        jsr take_slot_facing
        beq :+
        sta _npc2_facing+1      ; npc_walk.s _npc_facing[2]
:       lda VM_XN_ACTOR+1
        jsr take_slot_facing
        beq :+
        sta _npc2_facing+2
:
.endif
        lda VM_FACEOBJ_ACTOR
        beq :+
        jsr _face_actor_apply
:       lda VM_EGO_COSTUME_PENDING
        beq :+
        sta _ego_costume
        lda #0
        sta VM_EGO_COSTUME_PENDING
:
        jmp @loop

; ---- setCameraAt -------------------------------------------------------------
; cam_x = target - 80 (0 if target <= 80), clamped to room_width - 160.
setcamera:
        lda VM_SETCAMERA_X_LO
        sec
        sbc #80
        tay
        lda VM_SETCAMERA_X_HI
        sbc #0
        bmi @zero               ; target < 80
        bne @pos
        cpy #0
        bne @pos
@zero:  ldy #0
        tya
@pos:   sta ptr1+1              ; ptr1 = cam_x
        sty ptr1
        lda _room_width         ; A:X = room_width - 160
        sec
        sbc #160
        tay
        lda _room_width+1
        sbc #0
        tax
        tya                     ; if (cam_x > limit) cam_x = limit
        cmp ptr1
        txa
        sbc ptr1+1              ; limit - cam_x < 0 -> clamp
        bpl @clamped
        sty ptr1
        stx ptr1+1
@clamped:
        lda ptr1
        cmp SCROLL_X
        bne @move
        lda ptr1+1
        cmp SCROLL_X+1
        bne @move
        lda _view_hold
        bne @move
        lda #0
        sta VM_PENDING_SETCAMERA
        rts
@move:  lda ptr1
        sta SCROLL_X
        lda ptr1+1
        sta SCROLL_X+1
        ; fall through
; ---- repaint the view at the current camera: background, room objects,
; live objects, the planted player's frames and the mask.  The tail of a
; camera jump, and also what objimg_dirty.s asks for (_repaint_req) when it
; hides a drawObject-moved object, whose baked background belongs elsewhere.
; Both pending flags drop (the main loop has run setcamera already when a
; repaint request is served; clearing view_hold is the pass's own rule when
; no setCameraAt is pending).  bmptext_cancel restores nothing, so where it
; runs in here does not matter; a line the same tick printed shows after
; this, since the message tick runs later in the pass.
repaint_view:
        jsr _load_wide_view
        jsr _objimg_draw_room
        jsr _objimg_redraw_live
        lda #$FF                ; the planted player's frames
        jsr _anim_repaint_column
        jsr load_mask_here
        lda #0
        sta VM_PENDING_SETCAMERA
        sta _view_hold          ; drawn at the script's camera: show it
        sta _repaint_req
        jsr _bmptext_cancel
        lda #0
        sta _actor_sprites_were_visible
        lda #1
        sta NPC_MASK_FORCE
        rts

.export _repaint_req
_repaint_req: .byte 0           ; set by objimg_dirty.s (CODE: MAIN is RAM)

; ---- a text restore repainted the bitmap: the mask may be stale ---------------
mask_after_restore:
        lda _current_room
        jsr _get_room_info
        lda ROOM_INFO_RESULT
        beq @done
        lda ROOM_INFO_FLAGS
        and #ROOM_FLAG_HAS_MASK
        beq @done
        lda SCROLL_ENABLED
        beq @single
        lda _mask_buf_valid
        beq @wide
        jsr scroll_col
        cmp _wide_mask_slice_off
        beq @done
        jsr load_mask_a
        jmp @done
@wide:  jsr load_mask_here
        jmp @done
@single:
        lda _mask_buf_valid
        bne @done
        jsr _mask_load_view
@done:  lda #0
        sta _bmptext_restored_flag
        sta _actor_sprites_were_visible
        lda #1
        sta NPC_MASK_FORCE
        rts

; ---- cutscene / override watchdog -----------------------------------------------
; Both flags drop once every slot is inactive, or after 45 passes in which no
; freeze-proof slot runs.
cutscene_watchdog:
        lda VM_CUTSCENE_ACTIVE
        ora VM_OVERRIDE_ACTIVE
        beq @reset
        jsr _vm_all_slots_inactive
        tax
        bne @drop
        lda VM_SLOT_FREEZE_PROOF_MASK
        ora VM_SLOT_FREEZE_PROOF_MASK_HI
        bne @r
        inc _cutscene_stuck_frames
        lda _cutscene_stuck_frames
        cmp #46
        bcc @r
@drop:  lda #0
        sta VM_CUTSCENE_ACTIVE
        sta VM_OVERRIDE_ACTIVE
@reset: lda #0
        sta _cutscene_stuck_frames
@r:     rts

; ---- scene start / end: the UI strip ---------------------------------------------
scene_ui:
.if GAME_UI_STRIP_VERBS
        ldx DLG_MODE            ; X = scene_active
        beq :+
        ldx #1
:
.else
        ldx #1
        lda VM_CUTSCENE_ACTIVE
        ora DLG_MODE
        bne @have
        lda VM_OVERRIDE_ACTIVE
        beq @none
        lda GS_CURSORSTATE_ADDR
        sec
        sbc #1
        cmp #127
        bcs @have
@none:  ldx #0
@have:
.endif
.if GAME_UI_STRIP_VERBS
        txa
        bne @scene
        lda _ui_cmd_visible
        ora _ui_restore_delay
        ora _room_fullscreen
        bne @noscene
        lda #UI_RESTORE_DELAY
        sta _ui_restore_delay
        bne @noscene            ; always
.endif
@scene_test:
        txa
        beq @noscene
@scene:
.if !GAME_UI_STRIP_SCRIPT
        lda _prev_cutscene_active
        ora _room_fullscreen
        bne :+
        txa
        pha
        jsr _ui_clear_area
        pla
        tax
:
.endif
        lda #UI_RESTORE_DELAY
        sta _ui_restore_delay
        bne @out                ; always
@noscene:
        lda _ui_restore_delay
        beq @out
        dec _ui_restore_delay
        bne @out
        lda _room_fullscreen
        bne @out
        txa
        pha
        jsr _ui_draw
        pla
        tax
@out:   stx _prev_cutscene_active
        rts

; ---- first room after boot: cursor + NPC sprites + ego mask --------------------
first_room_init:
        lda #0
        jsr pusha
        lda CURSOR_X_ADDR
        sec
        sbc #GAME_CURSOR_HOTSPOT_X
        tay
        lda CURSOR_X_ADDR+1
        sbc #0
        tax
        tya
        jsr pushax
        lda CURSOR_Y_ADDR
        sec
        sbc #GAME_CURSOR_HOTSPOT_Y
        tay
        lda CURSOR_Y_ADDR+1
        sbc #0
        tax
        tya
        jsr _set_sprite_pos
        jsr _update_npcs
        lda #0
        sta _actor_sprites_were_visible
        lda #1                  ; force: mask the ego at once
        jsr _apply_actor_mask_ex
        lda #1
        sta FIRST_ROOM_INIT_DONE
        rts

; ---- inventory changed: rebuild, then the game's inventory script -------------
inv_dirty:
        and #VM_INV_DIRTY_PICKUP
        sta inv_arg
        lda #0
        sta VM_INV_DIRTY
        jsr _inv_rebuild        ; re-derives inventory[] from obj_state
.if GAME_INVENTORY_SCRIPT_ADDR
        lda GAME_INVENTORY_SCRIPT_ADDR
        beq @r
        cmp #200
        bcs @r
        tay                     ; Var[20] = 1 for a pick-up, 0 otherwise,
        lda VAR20+1             ; restored after the nested run
        pha
        lda VAR20
        pha
        ldx #0
        stx VAR20+1
        lda inv_arg
        beq :+
        inx
:       stx VAR20
        tya
        jsr _rom_vm_start_global_script_nested
        pla
        sta VAR20
        pla
        sta VAR20+1
@r:     rts
.else
        jmp _ui_draw_inventory
.endif

; ---- walkActorToObject / walkActorToActor: resolve + start -----------------------
walkobj:
        lda #1
        jsr _drain_putact_queue
        lda VM_WALKOBJ_ACTOR
        sta woa
        ldx #1
        lda VM_WALKOBJ_DIST
        bpl :+
        dex
:       stx land
        lda VM_PENDING_WALKOBJ_LO
        ldx VM_PENDING_WALKOBJ_HI
        jsr _resolve_getdist_pos
        jsr _walkobj_apply_dist
        lda POS_B
        cmp #$FE
        bne @go
        lda POS_B+1
        beq @done
@go:    lda POS_B           ; walk_start_ws's arguments: ws_x / ws_y
        sta ws_x
        lda POS_B+1
        sta ws_x+1
        lda POS_B+2
        sta ws_y
        lda #0
        sta ws_y+1
        lda woa
        sta WALK_ACTOR_ID       ; kBoxPlayerOnly
        ldx land
        beq @adjust
        EGO_CMP
        beq @adjust
        cmp NPC_SLOT0_ACTOR
        beq @adjust
        cmp NPC_SLOT1_ACTOR
        bne @start
@adjust:
        lda #<ws_x
        ldx #>ws_x
        jsr pushax
        lda #<ws_y
        ldx #>ws_y
        jsr _rom_walk_adjust_pos
@start: lda woa                 ; walk_start_ws(woa, x, y, land)
        sta ws_wa
        lda land
        sta ws_land
        jsr walk_start_ws
@done:  lda #0
        sta VM_PENDING_WALKOBJ_LO
        sta VM_PENDING_WALKOBJ_HI
        rts
