; pers/loom/ui_click.s — Loom's keyboard (plan_loom_ega_v3.md M5.7).
; ui_handle_click / ui_update_sentence are C (ui_pers.c); this file holds the
; key poll, which posts SCUMM input area 4 to the input script SC_5 with the
; key codes its area-4 branch tests (ScummVM key codes):
;   q w e r t y u i  /  c d e f g a b C   -> notes 1..8 (113.. / 99.., 'C' 67)
;   RUN/STOP -> 27 (ESC)   SHIFT+, -> '<' 60   SHIFT+. -> '>' 62 (text speed)
;   F1 -> 320 (Loom's F6: music/sfx)   F3 -> 321 (Loom's F7: animation speed)
; F5 stays SCUMM64's save/load menu (decision Q4, pause_menu.c), and
; Loom's F8 (restart) is not mapped.
;
; void ui_poll_keys(void) is called once per main-loop pass from handle_input
; (handle_input.s, GAME_KEY_INPUT) when user input is enabled.  Edge-triggered: a key
; posts once when it goes down; holding it, or a second key while one is
; held, posts nothing.
;
; KERNAL GETIN is dead (pause_f5.s): CIA1 idles with DDRA=$80 / PRA=$7F.  The
; scan widens DDRA under SEI and restores the idle state, as pm_f5_down does.

.export _ui_poll_keys
.import _ui_send_scumm_input
.import pusha, pushax

CIA1_PRA  = $DC00
CIA1_PRB  = $DC01
CIA1_DDRA = $DC02

; HICODE (the $E000 high-RAM image, c64_4000.cfg): the poll runs only from
; the main loop (handle_input, $01=$35), never from ROM-side code or an IRQ,
; which is the HICODE rule — and Loom's MAIN is the tight budget.
.segment "HICODE"

; Table: column mask (PRA value, one bit low), row bit, code (u16) plain,
; code (u16) shifted (0 = the key means nothing).  Standard C64 matrix.
KEY_N = 19
k_col:  .byte $7F,$FD,$FD,$FB,$FB,$F7,$F7,$EF   ; q w e r t y u i
        .byte $FB,$FB,$FB,$F7,$FD,$F7           ; c d f g a b
        .byte $DF,$DF,$7F,$FE,$FE                ; , . RUN/STOP F1 F3
k_row:  .byte $40,$02,$40,$02,$40,$02,$40,$02
        .byte $10,$04,$20,$04,$04,$10
        .byte $80,$10,$80,$10,$20
k_lo:   .byte 113,119,101,114,116,121,117,105
        .byte  99,100,102,103, 97, 98
        .byte   0,  0, 27,<320,<321
k_hi:   .byte 0,0,0,0,0,0,0,0
        .byte 0,0,0,0,0,0
        .byte 0,0,0,>320,>321
k_slo:  .byte 113,119,101,114,116,121,117,105   ; shifted (SHIFT+C = 'C' 67)
        .byte  67,100,102,103, 97, 98
        .byte  60, 62, 27,<320,<321
k_shi:  .byte 0,0,0,0,0,0,0,0
        .byte 0,0,0,0,0,0
        .byte 0,0,0,>320,>321

key_held:   .byte 0             ; a table key was down on the last pass
key_shift:  .byte 0

_ui_poll_keys:
        php
        sei
        lda     #$FF
        sta     CIA1_DDRA
        lda     #$FD            ; left SHIFT: column 1, row 7
        sta     CIA1_PRA
        lda     CIA1_PRB
        and     #$80
        eor     #$80
        sta     key_shift
        lda     #$BF            ; right SHIFT: column 6, row 4
        sta     CIA1_PRA
        lda     CIA1_PRB
        and     #$10
        eor     #$10
        ora     key_shift
        sta     key_shift
        ldx     #0
@scan:  lda     k_col,x
        sta     CIA1_PRA
        lda     CIA1_PRB
        and     k_row,x
        beq     @hit            ; row bit low = pressed
        inx
        cpx     #KEY_N
        bne     @scan
        ldx     #$FF            ; none
@hit:   lda     #$7F            ; idle: column 7 driven (SPACE), DDRA=$80
        sta     CIA1_PRA
        lda     #$80
        sta     CIA1_DDRA
        plp
        cpx     #$FF
        bne     @down
        lda     #0
        sta     key_held
        rts
@down:  lda     key_held
        bne     @held
        inc     key_held
        lda     key_shift
        beq     @plain
        lda     k_slo,x
        ldy     k_shi,x
        jmp     @code
@plain: lda     k_lo,x
        ldy     k_hi,x
@code:  sta     tmp_lo_of_code
        sty     tmp_hi
        ora     tmp_hi
        beq     @held           ; this key means nothing (with this shift)
        lda     #4              ; ui_send_scumm_input(area 4, code, mode 0)
        jsr     pusha
        lda     tmp_lo_of_code
        ldx     tmp_hi
        jsr     pushax
        lda     #0
        jmp     _ui_send_scumm_input
@held:  rts

tmp_hi:         .byte 0
tmp_lo_of_code: .byte 0
