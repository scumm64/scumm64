;; SID downmix tune player — minimal 3-voice driver
;;
;; PSID-compatible. Called at vsync (~50 Hz PAL).
;;
;; Layout (load address $1000):
;;   $1000  jmp init        ; entry_init
;;   $1003  jmp play        ; entry_play
;;   $1006+ player body and embedded data tables (linker decides exact addrs)
;;
;; Event record (5 bytes each):
;;   +0  frame_lo   (cumulative 50 Hz frame number, lo)
;;   +1  frame_hi   (...hi)
;;   +2  voice_action:
;;         $00..$02 = NOTE_ON on V1/V2/V3
;;         $80..$82 = NOTE_OFF on V1/V2/V3
;;         $FF      = END_OF_SONG (loop back to start of event stream)
;;   +3  note number (0..127), used by NOTE_ON only
;;   +4  source channel (0..7), used by NOTE_ON to index the patch table

.import EVENT_DATA
.import FREQ_LO, FREQ_HI
.import PATCH_WAVEFORM, PATCH_AD, PATCH_SR, PATCH_PW_LO, PATCH_PW_HI

.export entry_init = init_jmp
.export entry_play = play_jmp

EVENT_REC_SIZE = 5

.zeropage
event_ptr:        .res 2
voice_waveform:   .res 3
cur_frame_lo:     .res 1
cur_frame_hi:     .res 1
on_note_tmp:      .res 1
on_src_ch_tmp:    .res 1

.code

;; The first six bytes are a tiny dispatch shim so the PSID header can
;; point at fixed addresses ($1000=init, $1003=play).
init_jmp:
        jmp     init
play_jmp:
        jmp     play

;; ---- init ----
init:
        ldx     #$18
        lda     #0
@clr:   sta     $D400, x
        dex
        bpl     @clr

        sta     voice_waveform
        sta     voice_waveform+1
        sta     voice_waveform+2
        sta     cur_frame_lo
        sta     cur_frame_hi

        lda     #<EVENT_DATA
        sta     event_ptr
        lda     #>EVENT_DATA
        sta     event_ptr+1

        lda     #$0F
        sta     $D418
        rts

;; ---- play ----
play:
        inc     cur_frame_lo
        bne     check_event
        inc     cur_frame_hi
        ;; fall through

check_event:
        ldy     #1
        lda     (event_ptr), y          ; event_frame_hi
        cmp     cur_frame_hi
        bcc     ce_past
        bne     ce_done
        dey
        lda     (event_ptr), y          ; event_frame_lo
        cmp     cur_frame_lo
        bcc     ce_past
        bne     ce_done
        ;; equal: process
        jmp     process_event
ce_past:
        jmp     advance
ce_done:
        rts

process_event:
        ldy     #2
        lda     (event_ptr), y          ; voice_action
        cmp     #$FF
        beq     do_loop_song
        cmp     #$80
        bcs     do_off
        jmp     do_on

do_on:
        ;; voice index in low 2 bits of A
        and     #$03
        tax                             ; X = voice index (0..2)
        ldy     #3
        lda     (event_ptr), y
        sta     on_note_tmp
        ldy     #4
        lda     (event_ptr), y
        sta     on_src_ch_tmp

        ;; Save the waveform-without-gate for this voice so a later
        ;; NOTE_OFF can clear gate while keeping the waveform.
        ldy     on_src_ch_tmp
        lda     PATCH_WAVEFORM, y
        sta     voice_waveform, x

        ;; Convert X from voice index (0..2) to register-base offset (0/7/14).
        lda     voice_offset_table, x
        tax

        ;; Set frequency from the note table.
        ldy     on_note_tmp
        lda     FREQ_LO, y
        sta     $D400, x
        lda     FREQ_HI, y
        sta     $D401, x

        ;; Set patch params (ADSR, PW).
        ldy     on_src_ch_tmp
        lda     PATCH_PW_LO, y
        sta     $D402, x
        lda     PATCH_PW_HI, y
        sta     $D403, x
        lda     PATCH_AD, y
        sta     $D405, x
        lda     PATCH_SR, y
        sta     $D406, x

        ;; Control register = waveform | gate
        lda     PATCH_WAVEFORM, y
        ora     #$01
        sta     $D404, x
        jmp     advance

do_off:
        ;; voice index in low 2 bits of A
        and     #$03
        tax                             ; X = voice index
        lda     voice_waveform, x       ; remembered waveform without gate
        pha
        lda     voice_offset_table, x
        tax
        pla
        sta     $D404, x                ; clear gate; release phase begins
        jmp     advance

do_loop_song:
        lda     #<EVENT_DATA
        sta     event_ptr
        lda     #>EVENT_DATA
        sta     event_ptr+1
        lda     #0
        sta     cur_frame_lo
        sta     cur_frame_hi
        jmp     check_event

advance:
        clc
        lda     event_ptr
        adc     #EVENT_REC_SIZE
        sta     event_ptr
        bcc     :+
        inc     event_ptr+1
:       jmp     check_event

voice_offset_table:
        .byte   $00, $07, $0E
