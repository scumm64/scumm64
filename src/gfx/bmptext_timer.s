; bmptext_timer.s — message layout flag + narrator dismiss timer
;
; Helpers for gfx/bmptext.c's bmptext_message_color / bmptext_tick, in asm
; because the same logic in C cost ~220 B of MAIN.  Not HICODE, to spare a
; DEBUG_STEP build's HITAIL; the three state bytes live in low RAM (romcall.h)
; to spare its HIRAM BSS.
;
;   msg_wrap_setup       per message: skip a WIDE_TEXT_MARKER, set
;                        MSG_WRAP_COL, latch + clear MSG_NARRATOR, zero
;                        the timer's high byte.
;   msg_timer_narrator   a narrator line's dismiss timer: SCUMM's talk delay,
;                        60 + len * VAR_CHARINC jiffies (ScummVM string.cpp)
;                        in PAL frames, 16-bit and uncapped.  MI1's SC_117/118
;                        "Meanwhile" captions sit under a script delay of 480
;                        and are cleared by the script itself; SCUMM64's speech
;                        timer (2 s + 15 ms/char, <= 4.8 s) dropped them after
;                        3.4 s.  game.json "text".narrator_charinc.
;   msg_timer_tick       16-bit wall-clock countdown of _msg_timer.
;
; The timer is _msg_timer (bmptext.c's u8, every C writer stays 8-bit) plus
; msg_timer_hi here, which only msg_timer_narrator ever sets non-zero and
; msg_wrap_setup clears for every new message.

        .include "game_limits.inc"

        .export _msg_wrap_setup, _msg_timer_narrator, _msg_timer_tick
        .import _msg_timer, _frame_elapsed
        .importzp ptr1, tmp1

MSG_PTR_LO       = $09CD        ; romcall.h
MSG_PTR_HI       = $09CE
MSG_OFFSET       = $09CF
MSG_WRAP_COL     = $09D8        ; romcall.h: this message's wrap column
WIDE_TEXT_MARKER = $02          ; keep = romcall.h / scumm2mi64 opcodes.py
MSG_WRAP_OFF     = $FF

MSG_NARRATOR     = $09EC        ; romcall.h: the speaking actor byte
msg_narr         = $09ED        ; latched for the current message
msg_timer_hi     = $09EE        ; high byte of _msg_timer

.segment "CODE"

; void msg_wrap_setup(void) — MSG_PTR_LO/HI already point at the message.
_msg_wrap_setup:
        lda     MSG_PTR_LO
        sta     ptr1
        lda     MSG_PTR_HI
        sta     ptr1+1
        ldy     #0
        sty     msg_timer_hi
        ldx     #GAME_TEXT_WRAP_COL
        lda     (ptr1),y
        cmp     #WIDE_TEXT_MARKER
        bne     @plain
        iny                     ; start drawing past the marker
        ldx     #MSG_WRAP_OFF   ; its lines are already broken
@plain: sty     MSG_OFFSET
        stx     MSG_WRAP_COL
        lda     MSG_NARRATOR
        sta     msg_narr
        lda     #0
        sta     MSG_NARRATOR
        rts

; u8 __fastcall__ msg_timer_narrator(u8 len) — 0 = not a narrator line (the
; caller sets its own timer); else _msg_timer/msg_timer_hi are set.
;   frames = 50 + (len * GAME_NARRATOR_FRAC8) >> 3
; FRAC8 = VAR_CHARINC jiffies per char in 1/8 PAL frames (x 50/60 x 8).
_msg_timer_narrator:
.if GAME_NARRATOR_CHARINC
        ldx     msg_narr
        cpx     #16
        bcc     @no             ; an actor's own line (or none)
        sta     tmp1
        lda     #0
        sta     _msg_timer
        sta     msg_timer_hi
        ldx     #GAME_NARRATOR_FRAC8
@mul:   lda     _msg_timer      ; len * FRAC8 by repeated add (<= 255 * 27)
        clc
        adc     tmp1
        sta     _msg_timer
        bcc     :+
        inc     msg_timer_hi
:       dex
        bne     @mul
        ldx     #3
@shr:   lsr     msg_timer_hi    ; 1/8 frames -> frames
        ror     _msg_timer
        dex
        bne     @shr
        lda     _msg_timer
        clc
        adc     #50             ; SCUMM's 60-jiffy base
        sta     _msg_timer
        bcc     :+
        inc     msg_timer_hi
:       lda     #1
        rts
@no:
.endif
        lda     #0
        tax
        rts

; u8 msg_timer_tick(void) — advance the countdown by _frame_elapsed; 1 when
; it runs out on this pass, else 0 (also when idle at 0).
_msg_timer_tick:
        ldx     #0
        lda     _msg_timer
        ora     msg_timer_hi
        beq     @ret            ; idle: A = 0
        lda     _msg_timer
        sec
        sbc     _frame_elapsed
        tay
        lda     msg_timer_hi
        sbc     #0
        bcc     @out            ; went below zero
        sty     _msg_timer
        sta     msg_timer_hi
        ora     _msg_timer
        beq     @out            ; exactly zero
        txa                     ; still running: A = 0
        rts
@out:   stx     _msg_timer
        stx     msg_timer_hi
        lda     #1
@ret:   rts
