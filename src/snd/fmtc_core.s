;; -------------------------------------------------------------------------
;; MI64 Format C player: compiled iMUSE songs, two slots.
;;
;; SHARED between the cart driver and the host test (tools/audio/sid/fmtc_host.s).  Under
;; py65 it must produce exactly the SID writes of tools/audio/formatc.py Driver, the
;; executable spec: fix behaviour there and here together, never fork.
;;
;; The includer defines FMTC and provides fmtb_read, snd_sid_write, snd_zp_ptr(2),
;; snd_zp_tmp, snd_sid_shadow, fmtb_bank, fmtb_base(2), and:
;;   fc_lookup   A = sound id -> C clear, A = bank, X/Y = address lo/hi of the song
;;               C set = no such song.
;;
;; Entry points: fc_reset; fc_frame, once a frame; fc_command, with fc_cmd filled.
;;
;; Commands, fc_cmd = op, then its arguments:
;;   7 id track beat tick_lo tick_hi   jump        12 id class value   set hook
;;   8 id   start                      9 id  stop
;;   13 id nibble   fade to nothing: release the song's voices at that rate
;;   6 id speed     128 is normal, 0 holds the song      11   stop all, queue cleared
;; A queue command only touches RAM, so on a cart the VM's soundKludge body runs it
;; (fmtc_queue.s, vm/conv_sound.s); this core takes the queue's commands off at markers.
;; -------------------------------------------------------------------------

FC_SPEED   = 6
FC_JUMP    = 7
FC_START   = 8
FC_STOP    = 9
FC_STOPALL = 11
FC_HOOK    = 12
FC_FADE    = 13
FC_TRIGGER = 14

.include "fmtb_core.s"

fc_xbase:  .byte 0, 3
fc_xvoice: .byte 0, 1, 2, 0, 1, 2

fc_reset:
        ldx     #FC_RAM_END - FC_RAM - 1
        lda     #0
:       sta     FC_RAM,x
        dex
        bne     :-
        sta     FC_RAM
        lda     #$FF
        sta     fc_owner
        sta     fc_owner+1
        sta     fc_owner+2
        lda     #0
        sta     fc_triggers
        rts

;; A = slot: its song becomes the one fmtb_read and the core see.
fc_select:
        sta     fc_cur
        tax
        lda     fc_bank,x
        sta     fmtb_bank
        lda     fc_basel,x
        sta     fmtb_base
        lda     fc_baseh,x
        sta     fmtb_base+1
        lda     fc_xbase,x
        clc
        adc     #3
        sta     fc_xend
        rts

;; ---- one frame -----------------------------------------------------------
fc_frame:
        lda     #0
        sta     fc_i
@slot:  ldx     fc_i
        lda     fc_id,x
        beq     @next
        ;; A frame of song per 128 of speed.  The sum has 9 bits; its top 2 are the frames.
        lda     fc_acc,x
        clc
        adc     fc_speed,x
        tay
        and     #$7F
        sta     fc_acc,x
        tya
        rol     a
        rol     a
        and     #3
        beq     @next
        sta     fc_steps
@step:  lda     fc_i
        jsr     fc_select
        jsr     fc_control
        bcc     @next               ; the song stopped
        ldx     fc_cur
        lda     fc_xbase,x
        tax
        jsr     fmtb_frame
        dec     fc_steps
        bne     @step
@next:  inc     fc_i
        lda     fc_i
        cmp     #2
        bcc     @slot
        rts

;; X = voice of the current slot: may it write?
fc_voice_setup:
        ldy     fc_xvoice,x
        lda     fc_owner,y
        cmp     fc_cur
        beq     :+
        lda     #0
        sta     fc_mine
        rts
:       lda     #$80
        sta     fc_mine
        rts

;; ---- a note-on: take the voice if its holder lets go ----------------------
;; Preserves X.  A voice only passes from old to new; tail holds it till the end.
fc_claim:
        ldy     fc_xvoice,x
        lda     fc_owner,y
        cmp     fc_cur
        beq     @mine
        cmp     #$FF
        beq     @take
        sty     fc_t2
        tay                         ; Y = holder
        lda     fc_serial,y
        stx     fc_t0
        ldx     fc_cur
        sec
        sbc     fc_serial,x
        ldx     fc_t0
        cmp     #1
        bmi     :+                  ; holder not newer (signed, serials wrap)
        jmp     @deny
:       lda     fc_tail,y
        ldy     fc_t2
        and     fc_bit,y
        bne     @deny
@take:  ldy     fc_xvoice,x
        jsr     fc_gate_off
        ldy     fc_xvoice,x
        lda     fc_cur
        sta     fc_owner,y
@mine:  lda     #$80
        sta     fc_mine
        rts
@deny:  lda     #0
        sta     fc_mine
        rts

fc_bit: .byte 1, 2, 4
fc_ctl: .byte $04, $0B, $12

;; Y = voice: release it if its gate is up.  Preserves X.
fc_gate_off:
        lda     fc_ctl,y
        tay
        lda     snd_sid_shadow,y
        lsr     a
        bcc     :+
        asl     a
        jmp     snd_sid_write
:       rts

;; ---- control stream --------------------------------------------------------
;; -> C set: the current slot still plays.
fc_control:
        ldx     fc_cur
        lda     fc_cwait,x
        beq     @read
        dec     fc_cwait,x
        bne     @alive
@read:  lda     fc_serial,x
        sta     fc_run_serial
@loop:  ldx     fc_cur
        lda     fc_id,x
        beq     @dead
        lda     fc_serial,x
        cmp     fc_run_serial
        bne     @dead
        jsr     fc_cget
        cmp     #$80
        bcc     @rec
        and     #$7F
        sta     fc_cwait,x
@alive: sec
        rts
@dead:  clc
        rts
@rec:   cmp     #1
        bcc     @end
        beq     @marker
        cmp     #2
        beq     @hook
        cmp     #4
        beq     @beat
        jsr     fc_cget             ; $03 GOTO label
        jsr     fc_go
        jmp     @loop
@end:   lda     fc_cur
        jsr     fc_free
        clc
        rts
@marker:
        jsr     fc_cget
        jsr     fc_marker
        jmp     @loop
@beat:  jsr     fc_cget
        sta     fc_beat,x
        jmp     @loop
@hook:  jsr     fc_cget
        sta     fc_t0               ; id
        jsr     fc_cget
        sta     fc_t1               ; label
        lda     fc_hook0,x
        cmp     fc_t0
        bne     @loop
        lda     fc_t0
        bmi     :+                  ; hooks >= $80 stay armed
        lda     fc_hook1,x
        sta     fc_hook0,x
        lda     #0
        sta     fc_hook1,x
:       lda     fc_t1
        jsr     fc_go
        jmp     @loop

;; next control byte of the current slot -> A; X = the slot.
fc_cget:
        ldx     fc_cur
        lda     fc_ctrll,x
        sta     snd_zp_ptr
        lda     fc_ctrlh,x
        sta     snd_zp_ptr+1
        ldy     #0
        jsr     fmtb_read
        inc     fc_ctrll,x
        bne     :+
        inc     fc_ctrlh,x
:       rts

;; ---- labels ------------------------------------------------------------------
;; A = label: the current slot jumps there; what it was sounding is cut.
fc_go:  pha
        ldy     #0
@v:     lda     fc_owner,y
        cmp     fc_cur
        bne     :+
        sty     fc_t2
        jsr     fc_gate_off
        ldy     fc_t2
:       iny
        cpy     #3
        bcc     @v
        pla
        ;; falls through
;; A = label: point the current slot's voices and control stream at it.
fc_enter:
        ldx     #0
        stx     fc_t1
        asl     a
        rol     fc_t1
        asl     a
        rol     fc_t1
        asl     a
        rol     fc_t1
        sta     fc_t0               ; fc_t1:fc_t0 = label * 8
        lda     fmtb_base
        sta     snd_zp_ptr
        lda     fmtb_base+1
        sta     snd_zp_ptr+1
        ldy     #6
        jsr     fmtb_read
        clc
        adc     fc_t0
        sta     fc_t0
        iny
        jsr     fmtb_read
        adc     fc_t1
        sta     fc_t1
        lda     fc_t0
        clc
        adc     fmtb_base
        sta     snd_zp_ptr
        lda     fc_t1
        adc     fmtb_base+1
        sta     snd_zp_ptr+1        ; -> the label's row
        ldx     fc_cur
        lda     fc_xbase,x
        tax
        ldy     #0
@voice: jsr     fmtb_read
        clc
        adc     fmtb_base
        sta     fmtb_ptrl,x
        iny
        jsr     fmtb_read
        adc     fmtb_base+1
        sta     fmtb_ptrh,x
        iny
        lda     #0
        sta     fmtb_reth,x
        lda     #1
        sta     fmtb_wait,x
        lda     #$FF
        sta     fmtb_arpa,x
        sta     fmtb_arpb,x
        inx
        cpy     #6
        bcc     @voice
        ldx     fc_cur
        jsr     fmtb_read
        clc
        adc     fmtb_base
        sta     fc_ctrll,x
        iny
        jsr     fmtb_read
        adc     fmtb_base+1
        sta     fc_ctrlh,x
        lda     #0
        sta     fc_cwait,x
        rts

;; A = slot: silence and free it.
fc_free:
        sta     fc_t0
        ldy     #0
@v:     lda     fc_owner,y
        cmp     fc_t0
        bne     :+
        sty     fc_t2
        jsr     fc_gate_off
        ldy     fc_t2
        lda     #$FF
        sta     fc_owner,y
:       iny
        cpy     #3
        bcc     @v
        ldx     fc_t0
        lda     #0
        sta     fc_id,x
        rts

;; A = sound id -> C clear, X = its slot.  Preserves A.
fc_find:
        ldx     #1
:       cmp     fc_id,x
        beq     @yes
        dex
        bpl     :-
        sec
        rts
@yes:   clc
        rts

;; ---- markers and the queue --------------------------------------------------
;; A = marker of the current slot.
fc_marker:
        sta     fc_t1
        ldx     fc_cur
        lda     fc_id,x
        sta     fc_t0
        lda     fc_qhead
        cmp     fc_qtail
        beq     @out
        lda     fc_adding
        beq     :+
        lda     fc_add_id
        cmp     fc_t0
        bne     :+
        lda     fc_add_mk
        cmp     fc_t1
        beq     @out
:       ldy     fc_qhead
        lda     fc_queue,y
        cmp     #FC_TRIGGER
        bne     @out
        lda     fc_queue+1,y
        cmp     fc_t0
        bne     @out
        lda     fc_queue+2,y
        cmp     fc_t1
        bne     @out
        jsr     fc_qpop
        dec     fc_triggers
@run:   ldy     fc_qhead
        cpy     fc_qtail
        beq     @out
        lda     fc_queue,y
        cmp     #FC_TRIGGER
        beq     @out
        ldx     #0
:       lda     fc_queue,y
        sta     fc_cmd,x
        iny
        inx
        cpx     #6
        bcc     :-
        jsr     fc_qpop
        jsr     fc_command
        jmp     @run
@out:   rts

fc_qpop:
        lda     fc_qhead
        clc
        adc     #6
        cmp     #FC_Q_BYTES
        bcc     :+
        lda     #0
:       sta     fc_qhead
        rts

;; ---- commands ------------------------------------------------------------------
;; Runs fc_cmd.  The current slot survives, so a marker's commands can run inside
;; the control stream.
fc_command:
        lda     fc_cur
        pha
        jsr     @dispatch
        pla
        jmp     fc_select
@dispatch:
        lda     fc_cmd
        cmp     #FC_START
        bne     :+
        jmp     fc_c_start
:
        cmp     #FC_STOP
        bne     :+
        jmp     fc_c_stop
:       cmp     #FC_JUMP
        bne     :+
        jmp     fc_c_jump
:       cmp     #FC_HOOK
        bne     :+
        jmp     fc_c_hook
:       cmp     #FC_FADE
        bne     :+
        jmp     fc_c_fade
:       cmp     #FC_SPEED
        bne     :+
        jmp     fc_c_speed
:       cmp     #FC_STOPALL
        bne     :+
        jmp     fc_c_stopall
:
.ifdef FMTC_HOST
        cmp     #FC_TRIGGER
        bne     :+
        jmp     fc_c_trigger
:       cmp     #FC_ENQUEUE
        bne     :+
        jmp     fc_c_enqueue
:       cmp     #FC_CLOSE
        bne     :+
        jmp     fc_c_close
:       cmp     #FC_CLEAR
        bne     :+
        jmp     fc_c_clear
:
.endif
        rts


fc_c_stop:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     :+
        txa
        jmp     fc_free
:       rts

fc_c_speed:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     :+
        lda     fc_cmd+2
        sta     fc_speed,x
:       rts

fc_c_stopall:
        lda     #0
        jsr     fc_free
        lda     #1
        jsr     fc_free
        lda     #0
        sta     fc_qhead
        sta     fc_qtail
        sta     fc_adding
        sta     fc_triggers
        rts

;; The SID has no per-voice volume: the voices let go at a rate as long as the fade,
;; and the slot is free for what comes next.  fc_cmd: 13, id, release nibble.
fc_c_fade:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     @out
        stx     fc_t0
        ldx     #0
@v:     lda     fc_owner,x
        cmp     fc_t0
        bne     @n
        ldy     fc_ctl,x
        iny
        iny                         ; control -> sustain/release
        lda     snd_sid_shadow,y
        and     #$F0
        ora     fc_cmd+2
        jsr     snd_sid_write
@n:     inx
        cpx     #3
        bcc     @v
        lda     fc_t0
        jmp     fc_free
@out:   rts

fc_c_hook:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     @out
        lda     fc_cmd+2
        bne     @out                ; part hooks: ignored for the spike
        lda     fc_cmd+3
        cmp     fc_hook0,x
        beq     @out
        lda     fc_hook0,x
        sta     fc_hook1,x
        lda     fc_cmd+3
        sta     fc_hook0,x
@out:   rts

fc_c_jump:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     @out
        txa
        jsr     fc_select
        lda     fmtb_base
        sta     snd_zp_ptr
        lda     fmtb_base+1
        sta     snd_zp_ptr+1
        ldy     #5
        jsr     fmtb_read
        beq     @out                ; no keys
        sta     fc_t2
        ldy     #8
        jsr     fmtb_read
        clc
        adc     fmtb_base
        pha
        iny
        jsr     fmtb_read
        adc     fmtb_base+1
        sta     snd_zp_ptr+1
        pla
        sta     snd_zp_ptr
@key:   ldy     #0
        ldx     #0
@cmp:   jsr     fmtb_read
        cmp     fc_cmd+2,x
        bne     @miss
        iny
        inx
        cpx     #4
        bcc     @cmp
        jsr     fmtb_read           ; Y = 4: the label
        jmp     fc_go
@miss:  lda     snd_zp_ptr
        clc
        adc     #5
        sta     snd_zp_ptr
        bcc     :+
        inc     snd_zp_ptr+1
:       dec     fc_t2
        bne     @key
@out:   rts

fc_c_start:
        lda     fc_cmd+1
        jsr     fc_find
        bcs     :+                  ; already playing: nothing to do
        rts
:       jsr     fc_lookup
        bcc     :+
        rts
:       pha
        stx     fc_t0
        sty     fc_t1
        ;; a free slot, else the one holding fewer voices
        ldx     #0
        lda     fc_id
        beq     @got
        inx
        lda     fc_id+1
        beq     @got
        ldx     #0
        ldy     #2
        lda     #0
        sta     fc_t2
@count: lda     fc_owner,y
        beq     @c0
        cmp     #1
        bne     @cn
        dec     fc_t2
        jmp     @cn
@c0:    inc     fc_t2
@cn:    dey
        bpl     @count
        lda     fc_t2
        beq     :+
        bmi     :+
        ldx     #1                  ; slot 0 holds more
:       txa
        pha
        lda     fc_t0
        pha
        lda     fc_t1
        pha
        txa
        jsr     fc_free
        pla
        sta     fc_t1
        pla
        sta     fc_t0
        pla
        tax
@got:   pla
        sta     fc_bank,x
        lda     fc_t0
        sta     fc_basel,x
        lda     fc_t1
        sta     fc_baseh,x
        lda     fc_cmd+1
        sta     fc_id,x
        lda     #0
        sta     fc_hook0,x
        sta     fc_hook1,x
        sta     fc_acc,x
        sta     fc_beat,x
        lda     #128
        sta     fc_speed,x
        inc     fc_next_serial
        lda     fc_next_serial
        sta     fc_serial,x
        txa
        jsr     fc_select
        lda     fmtb_base
        sta     snd_zp_ptr
        lda     fmtb_base+1
        sta     snd_zp_ptr+1
        ldy     #10
        jsr     fmtb_read
        ldx     fc_cur
        sta     fc_tail,x
        lda     fc_xbase,x
        tax
        ldy     #3
        lda     #0
:       sta     fmtb_inst,x
        sta     fmtb_wf,x
        inx
        dey
        bne     :-
        lda     #0
        jsr     fc_enter
        lda     fc_volume_set
        bne     @out
        inc     fc_volume_set
        lda     #$0F
        ldy     #$18
        jmp     snd_sid_write
@out:   rts

.ifdef FMTC_HOST
.include "fmtc_queue.s"
.endif
