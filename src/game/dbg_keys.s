; dbg_keys.s — the debug-agent keyboard hooks of handle_input (handle_input.s).
;
; u8 dbg_key_hook(void): if the KERNAL key buffer holds one of the agent keys
; (docs/debugging.md "Agentic Debug Loop"; tools/emulator/vice_drive.py, replay_play.py,
; perf_walk_time.py), act on it, drain the buffer and return non-zero so
; handle_input returns at once.  Otherwise return 0 and touch nothing.
;
;   '@' $40  ui_debug_scene_commit()            (Var[107..109] pre-poked)
;   '#' $23  ui_debug_inv_click($0278)          if $0278 < VISIBLE_INV
;   '^' $5E  ui_debug_input()                   (drains the buffer itself)
;   '$' $24  ui_debug_verb_click($0278)         if 1 <= $0278 <= 12
;   '%' $25  ui_commit_dialogue_choice($0278)   if $0278 < dlg_count
;   '&' $26  vm_skip_requested = 1              if vm_override_active
;   '*' $2A  walk ego to ($0278|$0279<<8, $027A)
;
; '@' and '$0277' are cleared because MI1's SC_004 reads $0277 itself for its
; cheat keys.  Ported from C (234 B -> this) to make room in MAIN.

.export _dbg_key_hook
.import _ui_debug_scene_commit, _ui_debug_inv_click, _ui_debug_input
.import _ui_debug_verb_click
.import _ego_walk_kick_npcs, _rom_walk_start
.import _actor_x, _actor_y, _walking
.import pusha, pushax
.include "game_limits.inc"      ; VISIBLE_INV
.if GAME_DIALOGUE_MENU
.import _ui_commit_dialogue_choice
.endif

KEYCNT   = $C6
KEYBUF   = $0277
KEYARG   = $0278
DLG_COUNT          = $02DB      ; dialogue.h dlg_count (DLG_STATE_BASE + 1)
VM_OVERRIDE_ACTIVE = $CFA6      ; romcall.h
VM_SKIP_REQUESTED  = $CFA9      ; romcall.h
WALK_ACTIVE        = $CF74      ; romcall.h walk_active

.segment "CODE"

_dbg_key_hook:
        lda     KEYCNT
        beq     @none
        lda     KEYBUF
        cmp     #$5E
        beq     @input
        ldx     #5
@find:  cmp     keys,x
        beq     @hit
        dex
        bpl     @find
@none:  lda     #0
        tax
        rts

@input: jsr     _ui_debug_input
        jmp     @yes

@hit:   lda     #0
        sta     KEYCNT
        sta     KEYBUF
        cpx     #5
        beq     @walk           ; '*' keeps $0278-$027A until read
        ldy     KEYARG
        sta     KEYARG
        txa
        asl     a
        tax
        lda     handlers+1,x
        pha
        lda     handlers,x
        pha
        tya                     ; A = the pre-poked argument
        rts                     ; -> handler (address - 1 in the table)

@walk:  jsr     pusha           ; slot 0 (A = 0)
        lda     KEYARG
        ldx     KEYARG+1
        jsr     pushax          ; target x
        lda     KEYARG+2
        ldx     #0
        jsr     pushax          ; target y
        jsr     _ego_walk_kick_npcs
        lda     #<_actor_x
        ldx     #>_actor_x
        jsr     pushax
        lda     #<_actor_y
        ldx     #>_actor_y
        jsr     _rom_walk_start
        lda     WALK_ACTIVE
        sta     _walking
        ; fall through
@yes:
h_done: lda     #1
        ldx     #0
        rts

h_scene:
        jsr     _ui_debug_scene_commit
        jmp     h_done
h_inv:  cmp     #VISIBLE_INV
        bcs     h_done
        jsr     _ui_debug_inv_click
        jmp     h_done
h_verb: cmp     #1
        bcc     h_done
        cmp     #13
        bcs     h_done
        jsr     _ui_debug_verb_click
        jmp     h_done
.if GAME_DIALOGUE_MENU
h_dlg:  cmp     DLG_COUNT
        bcs     h_done
        jsr     _ui_commit_dialogue_choice
        jmp     h_done
.else
h_dlg   = h_done                ; no menu (game.json dialect dialogue_menu)
.endif
h_skip: lda     VM_OVERRIDE_ACTIVE
        beq     h_done
        lda     #1
        sta     VM_SKIP_REQUESTED
        bne     h_done

; Tables in CODE, not RODATA: RODATA lives in HITAIL.
keys:   .byte   $40, $23, $24, $25, $26, $2A        ; '*' last (index 5)
handlers:
        .word   h_scene-1, h_inv-1, h_verb-1, h_dlg-1, h_skip-1
